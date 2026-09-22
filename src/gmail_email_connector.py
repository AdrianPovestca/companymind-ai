"""
Gmail email connector.

Handles:
- Gmail OAuth authentication
- Reading Gmail messages
- Paginated Gmail synchronization
- Gmail API rate-limit protection
- Sending plain-text emails
- Sending emails with attachments
- Railway environment-variable based OAuth credentials
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import time
from email import encoders
from email.mime.application import MIMEApplication
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from src.email_database import save_email
from src.email_models import Email
from src.gmail_accounts import (
    get_default_gmail_account,
    get_gmail_account,
    get_token_json,
    update_gmail_account_token,
)


SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify"
]


BASE_DIR = Path(__file__).resolve().parent.parent


DEFAULT_CREDENTIALS_PATH = (
    BASE_DIR / "gmail_oauth_credentials.json"
)

DEFAULT_TOKEN_PATH = (
    BASE_DIR / "gmail_token.json"
)


# ================================================================
# GMAIL API RATE LIMIT SETTINGS
# ================================================================

# Keep the initial sync intentionally small.
DEFAULT_SYNC_LIMIT = 50

# Maximum number of times one Gmail request will be retried.
MAX_RATE_LIMIT_RETRIES = 4

# Initial delay before retrying a rate-limited request.
INITIAL_BACKOFF_SECONDS = 2

# Never wait longer than this for one retry.
MAX_BACKOFF_SECONDS = 30


class GmailRateLimitError(RuntimeError):
    """Raised when Gmail API quota/rate limiting is encountered."""


class GmailEmailConnector:
    """
    Gmail API connector.

    Authentication can use:

    1. GMAIL_TOKEN_JSON
    2. GMAIL_TOKEN_PATH
    3. GMAIL_CREDENTIALS_JSON
    4. GMAIL_CREDENTIALS_PATH

    Railway deployments should preferably use the JSON
    environment variables because the container filesystem
    is not guaranteed to contain local credential files.
    """

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
        account_id: Optional[int] = None,
        workspace_id: Optional[int] = None,
    ) -> None:

        self.account_id = (
            int(account_id)
            if account_id is not None
            else (
                int(os.getenv("PLATREMO_GMAIL_ACCOUNT_ID"))
                if os.getenv("PLATREMO_GMAIL_ACCOUNT_ID", "").isdigit()
                else None
            )
        )
        self.workspace_id = (
            int(workspace_id)
            if workspace_id is not None
            else (
                int(os.getenv("PLATREMO_WORKSPACE_ID"))
                if os.getenv("PLATREMO_WORKSPACE_ID", "").isdigit()
                else None
            )
        )

        self.credentials_path = Path(
            credentials_path
            or os.getenv(
                "GMAIL_CREDENTIALS_PATH",
                str(DEFAULT_CREDENTIALS_PATH),
            )
        )

        self.token_path = Path(
            token_path
            or os.getenv(
                "GMAIL_TOKEN_PATH",
                str(DEFAULT_TOKEN_PATH),
            )
        )

        self.service = self._authenticate()

    # ============================================================
    # JSON HELPERS
    # ============================================================

    @staticmethod
    def _load_json_environment(
        variable_name: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Read a JSON object from an environment variable.

        Returns None when the variable does not exist.

        Raises ValueError when the variable exists but contains
        invalid JSON.
        """

        raw_value = os.getenv(variable_name)

        if not raw_value:
            return None

        raw_value = raw_value.strip()

        if not raw_value:
            return None

        try:

            parsed = json.loads(raw_value)

        except json.JSONDecodeError as exc:

            raise ValueError(
                f"{variable_name} contains invalid JSON: {exc}"
            ) from exc

        if not isinstance(parsed, dict):

            raise ValueError(
                f"{variable_name} must contain a JSON object."
            )

        return parsed

    # ============================================================
    # AUTHENTICATION
    # ============================================================

    def _load_token_credentials(self) -> Optional[Credentials]:
        """
        Load Gmail OAuth token.

        Railway:
            GMAIL_TOKEN_JSON

        Local/file fallback:
            GMAIL_TOKEN_PATH
        """

        token_data = None

        selected_account_id = self.account_id

        if selected_account_id is None:
            default_account = get_default_gmail_account(
                self.workspace_id
            )
            if default_account:
                selected_account_id = int(default_account["id"])

        if selected_account_id is not None:
            account = get_gmail_account(
                selected_account_id,
                self.workspace_id,
            )
            if not account:
                raise ValueError(
                    "The selected Gmail account is not available in this workspace."
                )

            stored_token = get_token_json(
                selected_account_id,
                self.workspace_id,
            )
            if not stored_token:
                raise RuntimeError(
                    "The selected Gmail account has no usable OAuth token."
                )

            try:
                token_data = json.loads(stored_token)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "Stored Gmail account token contains invalid JSON."
                ) from exc

            try:
                credentials = Credentials.from_authorized_user_info(
                    token_data,
                    SCOPES,
                )
            except Exception as exc:
                raise ValueError(
                    "Stored Gmail account token could not be loaded as Google OAuth credentials."
                ) from exc

            if credentials.expired:
                if not credentials.refresh_token:
                    raise RuntimeError(
                        "The selected Gmail account is expired and has no refresh token. Reconnect the account."
                    )
                try:
                    credentials.refresh(Request())
                except Exception as exc:
                    raise RuntimeError(
                        "The selected Gmail account could not be refreshed. Reconnect the account if the problem continues."
                    ) from exc
                update_gmail_account_token(
                    selected_account_id,
                    self.workspace_id,
                    credentials.to_json(),
                )

            if credentials.valid:
                return credentials

            raise RuntimeError(
                "The selected Gmail account has invalid OAuth credentials. Reconnect the account."
            )

        env_token_data = self._load_json_environment(
            "GMAIL_TOKEN_JSON"
        )

        if env_token_data:
            try:
                return Credentials.from_authorized_user_info(
                    env_token_data,
                    SCOPES,
                )
            except Exception as exc:
                raise ValueError(
                    "GMAIL_TOKEN_JSON could not be loaded as "
                    f"Google OAuth credentials: {exc}"
                ) from exc

        if self.token_path.exists():

            try:

                return Credentials.from_authorized_user_file(
                    str(self.token_path),
                    SCOPES,
                )

            except Exception as exc:

                raise ValueError(
                    "Gmail token file could not be loaded: "
                    f"{self.token_path}. Error: {exc}"
                ) from exc

        return None

    def _load_client_credentials(self) -> Optional[Dict[str, Any]]:
        """
        Load OAuth client credentials.

        Railway:
            GMAIL_CREDENTIALS_JSON

        Local/file fallback:
            GMAIL_CREDENTIALS_PATH
        """

        credentials_data = self._load_json_environment(
            "GMAIL_CREDENTIALS_JSON"
        )

        if credentials_data:
            return credentials_data

        if self.credentials_path.exists():

            try:

                return json.loads(
                    self.credentials_path.read_text(
                        encoding="utf-8"
                    )
                )

            except json.JSONDecodeError as exc:

                raise ValueError(
                    "Gmail OAuth credentials file contains "
                    f"invalid JSON: {self.credentials_path}"
                ) from exc

        return None

    def _authenticate(self):
        """
        Authenticate with Gmail OAuth.

        On Railway, the normal path is:

            GMAIL_TOKEN_JSON
                ↓
            Credentials
                ↓
            refresh if necessary
                ↓
            Gmail API

        No browser-based OAuth flow is attempted automatically
        on Railway because the server has no interactive browser.
        """

        credentials = self._load_token_credentials()

        if credentials:
            if credentials.valid:
                return build(
                    "gmail",
                    "v1",
                    credentials=credentials,
                    cache_discovery=False,
                )

        client_credentials = (
            self._load_client_credentials()
        )

        if not client_credentials:

            raise FileNotFoundError(
                "Gmail OAuth credentials are not configured. "
                "Set GMAIL_CREDENTIALS_JSON and GMAIL_TOKEN_JSON "
                "in Railway Variables, or provide the corresponding "
                "credential files."
            )

        raise RuntimeError(
            "Gmail OAuth client credentials were found, but there "
            "is no valid GMAIL_TOKEN_JSON. A first-time interactive "
            "OAuth login is required before the agent can run on "
            "Railway. Generate the Gmail token locally and add its "
            "JSON as GMAIL_TOKEN_JSON."
        )

    def _save_credentials(
        self,
        credentials: Credentials,
    ) -> None:
        """
        Persist OAuth credentials locally when possible.

        Railway environment variables remain the source of truth.
        """

        try:

            self.token_path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )

            self.token_path.write_text(
                credentials.to_json(),
                encoding="utf-8",
            )

        except Exception as exc:

            print(
                "Warning: could not persist Gmail token to "
                f"{self.token_path}: {exc}"
            )

    # ============================================================
    # GMAIL API REQUEST HELPER
    # ============================================================

    def _execute_with_backoff(
        self,
        request: Any,
        operation: str,
    ) -> Dict[str, Any]:
        """
        Execute a Gmail API request with exponential backoff.

        Gmail can return HTTP 403 rateLimitExceeded when the
        per-user quota is temporarily exhausted.

        We retry a small number of times and then stop cleanly
        instead of continuing to hammer the Gmail API.
        """

        delay = INITIAL_BACKOFF_SECONDS

        for attempt in range(
            MAX_RATE_LIMIT_RETRIES + 1
        ):

            try:

                return request.execute()

            except HttpError as exc:

                status_code = getattr(
                    exc.resp,
                    "status",
                    None,
                )

                error_text = str(exc)

                is_rate_limit = (
                    status_code in (403, 429)
                    and (
                        "rateLimitExceeded"
                        in error_text
                        or "Quota exceeded"
                        in error_text
                        or "userRateLimitExceeded"
                        in error_text
                    )
                )

                if not is_rate_limit:

                    raise

                if attempt >= MAX_RATE_LIMIT_RETRIES:

                    raise GmailRateLimitError(
                        "Gmail API rate limit reached during "
                        f"{operation}. Stopping sync to avoid "
                        "sending more requests."
                    ) from exc

                print(
                    "Gmail API rate limit reached during "
                    f"{operation}. "
                    f"Retry {attempt + 1}/"
                    f"{MAX_RATE_LIMIT_RETRIES} "
                    f"in {delay}s..."
                )

                time.sleep(delay)

                delay = min(
                    delay * 2,
                    MAX_BACKOFF_SECONDS,
                )

        raise GmailRateLimitError(
            f"Gmail API rate limit reached during {operation}."
        )

    # ============================================================
    # DATABASE HELPERS
    # ============================================================

    @staticmethod
    def _message_exists_in_database(
        message_id: str,
    ) -> bool:
        """
        Check whether a Gmail message is already stored.

        This prevents unnecessary Gmail messages.get() calls
        on messages that have already been synchronized.
        """

        if not message_id:
            return False

        try:

            from src.email_database import get_email

            existing = get_email(
                message_id,
                account_id=self.account_id,
            )

            return existing is not None

        except Exception as exc:

            print(
                "Warning: could not check existing Gmail message "
                f"{message_id}: {exc}"
            )

            # If the database check itself fails, do not silently
            # skip the Gmail message.
            return False

    # ============================================================
    # BODY / MESSAGE HELPERS
    # ============================================================

    @staticmethod
    def _decode_body(
        payload: Dict[str, Any],
    ) -> str:
        """
        Decode the readable text body from a Gmail message payload.
        """

        body_data = (
            payload
            .get("body", {})
            .get("data")
        )

        if body_data:

            try:

                return base64.urlsafe_b64decode(
                    body_data
                ).decode(
                    "utf-8",
                    errors="replace",
                )

            except Exception:

                return ""

        parts = (
            payload.get("parts", [])
            or []
        )

        plain_text_parts: List[str] = []
        html_parts: List[str] = []

        for part in parts:

            mime_type = (
                part.get("mimeType", "")
                or ""
            )

            nested_parts = part.get(
                "parts"
            )

            if nested_parts:

                nested_body = (
                    GmailEmailConnector._decode_body(
                        part
                    )
                )

                if nested_body:

                    if mime_type == "text/plain":

                        plain_text_parts.append(
                            nested_body
                        )

                    elif mime_type == "text/html":

                        html_parts.append(
                            nested_body
                        )

                    else:

                        plain_text_parts.append(
                            nested_body
                        )

                continue

            data = (
                part
                .get("body", {})
                .get("data")
            )

            if not data:
                continue

            try:

                decoded = (
                    base64.urlsafe_b64decode(
                        data
                    )
                    .decode(
                        "utf-8",
                        errors="replace",
                    )
                )

            except Exception:

                continue

            if mime_type == "text/plain":

                plain_text_parts.append(
                    decoded
                )

            elif mime_type == "text/html":

                html_parts.append(
                    decoded
                )

        if plain_text_parts:

            return "\n".join(
                part.strip()
                for part in plain_text_parts
                if part.strip()
            ).strip()

        if html_parts:

            return "\n".join(
                part.strip()
                for part in html_parts
                if part.strip()
            ).strip()

        return ""

    @staticmethod
    def _get_header(
        headers: List[Dict[str, Any]],
        name: str,
    ) -> str:

        target = name.lower()

        for header in headers:

            if (
                str(
                    header.get("name", "")
                ).lower()
                == target
            ):

                return str(
                    header.get("value", "")
                )

        return ""

    @staticmethod
    def _get_attachments(
        payload: Dict[str, Any],
    ) -> List[str]:
        """
        Return attachment filenames.
        """

        attachments: List[str] = []

        def walk(
            current_payload: Dict[str, Any]
        ) -> None:

            filename = (
                current_payload.get(
                    "filename"
                )
                or ""
            ).strip()

            if filename:

                attachments.append(
                    filename
                )

            for part in (
                current_payload.get(
                    "parts",
                    []
                )
                or []
            ):

                walk(part)

        walk(payload)

        return attachments

    def _message_to_email(
        self,
        message: Dict[str, Any],
    ) -> Email:

        payload = (
            message.get(
                "payload"
            )
            or {}
        )

        headers = (
            payload.get(
                "headers",
                []
            )
            or []
        )

        sender = self._get_header(
            headers,
            "From",
        )

        recipient = self._get_header(
            headers,
            "To",
        )

        subject = self._get_header(
            headers,
            "Subject",
        )

        timestamp = self._get_header(
            headers,
            "Date",
        )

        body = self._decode_body(
            payload
        )

        attachments = self._get_attachments(
            payload
        )

        return Email(
            message_id=str(
                message.get(
                    "id",
                    ""
                )
            ),
            thread_id=str(
                message.get(
                    "threadId",
                    ""
                )
            ),
            sender=sender,
            recipient=recipient,
            subject=subject,
            body=body,
            timestamp=timestamp,
            attachments=attachments,
        )

    # ============================================================
    # READ GMAIL
    # ============================================================

    def get_emails(
        self,
        query: Optional[str] = None,
        max_results: int = DEFAULT_SYNC_LIMIT,
    ) -> List[Email]:
        """
        Retrieve Gmail messages using pagination.

        max_results is the total number of NEW Gmail messages
        requested for synchronization.

        Existing messages are skipped before messages.get()
        so we do not waste Gmail API quota fetching them again.
        """

        if max_results <= 0:

            return []

        message_refs: List[Dict[str, Any]] = []

        page_token: Optional[str] = None

        while len(message_refs) < max_results:

            remaining = (
                max_results
                - len(message_refs)
            )

            page_size = min(
                remaining,
                100,
            )

            request_kwargs = {
                "userId": "me",
                "q": query or "",
                "maxResults": page_size,
            }

            if page_token:

                request_kwargs[
                    "pageToken"
                ] = page_token

            try:

                response = (
                    self._execute_with_backoff(
                        self.service
                        .users()
                        .messages()
                        .list(
                            **request_kwargs
                        ),
                        "messages.list",
                    )
                )

            except GmailRateLimitError as exc:

                print(
                    f"Stopping Gmail sync: {exc}"
                )

                break

            page_messages = (
                response.get(
                    "messages",
                    []
                )
                or []
            )

            if not page_messages:

                break

            message_refs.extend(
                page_messages
            )

            page_token = (
                response.get(
                    "nextPageToken"
                )
            )

            if not page_token:

                break

        message_refs = message_refs[
            :max_results
        ]

        emails: List[Email] = []

        for index, message_ref in enumerate(
            message_refs,
            start=1,
        ):

            message_id = (
                message_ref.get(
                    "id"
                )
            )

            if not message_id:

                continue

            # ----------------------------------------------------
            # IMPORTANT:
            # Do not call Gmail messages.get() for messages
            # already stored in our database.
            # ----------------------------------------------------

            if self._message_exists_in_database(
                message_id
            ):

                print(
                    f"Skipping existing Gmail message "
                    f"{message_id} "
                    f"({index}/{len(message_refs)})"
                )

                continue

            try:

                message = (
                    self._execute_with_backoff(
                        self.service
                        .users()
                        .messages()
                        .get(
                            userId="me",
                            id=message_id,
                            format="full",
                        ),
                        "messages.get",
                    )
                )

                emails.append(
                    self._message_to_email(
                        message
                    )
                )

                print(
                    f"Read Gmail message "
                    f"{message_id} "
                    f"({index}/{len(message_refs)})"
                )

            except GmailRateLimitError as exc:

                print(
                    f"Stopping Gmail message sync: {exc}"
                )

                break

            except Exception as exc:

                print(
                    "Failed to read Gmail message "
                    f"{message_id}: {exc}"
                )

        return emails

    # ============================================================
    # DATABASE SYNC
    # ============================================================

    def sync_to_database(
        self,
        query: str = "in:inbox",
        max_results: int = DEFAULT_SYNC_LIMIT,
    ) -> int:
        """
        Synchronize Gmail messages into SQLite.

        Returns the number of Gmail messages processed.

        Existing messages are skipped before Gmail API
        messages.get() is called.
        """

        print(
            "Starting Gmail synchronization: "
            f"query='{query}', "
            f"limit={max_results}"
        )

        emails = self.get_emails(
            query=query,
            max_results=max_results,
        )

        saved = 0

        for email in emails:

            try:

                save_email(
                    email,
                    status="new",
                    account_id=self.account_id,
                    workspace_id=self.workspace_id,
                )

                saved += 1

            except Exception as exc:

                print(
                    "Failed to save Gmail message "
                    f"{email.message_id}: {exc}"
                )

        print(
            "Gmail synchronization complete. "
            f"Processed {saved} new messages."
        )

        return saved

    # ============================================================
    # SEND EMAIL
    # ============================================================

    @staticmethod
    def _normalize_attachment(
        attachment: Any,
    ) -> Optional[Dict[str, Any]]:

        if isinstance(
            attachment,
            str,
        ):

            path = Path(
                attachment
            )

            return {
                "path": str(path),
                "filename": path.name,
                "mime_type": (
                    mimetypes.guess_type(
                        path.name
                    )[0]
                    or "application/octet-stream"
                ),
            }

        if isinstance(
            attachment,
            dict,
        ):

            path = attachment.get(
                "path"
            )

            if not path:

                return None

            path_obj = Path(
                path
            )

            return {
                "path": str(
                    path_obj
                ),
                "filename": (
                    attachment.get(
                        "filename"
                    )
                    or path_obj.name
                ),
                "mime_type": (
                    attachment.get(
                        "mime_type"
                    )
                    or mimetypes.guess_type(
                        path_obj.name
                    )[0]
                    or "application/octet-stream"
                ),
            }

        return None

    def _prepare_attachments(
        self,
        attachments: Optional[List[Any]],
    ) -> List[Dict[str, Any]]:

        prepared: List[Dict[str, Any]] = []

        for attachment in (
            attachments
            or []
        ):

            normalized = (
                self._normalize_attachment(
                    attachment
                )
            )

            if normalized is None:

                continue

            path = Path(
                normalized["path"]
            )

            if not path.exists():

                raise FileNotFoundError(
                    f"Attachment not found: {path}"
                )

            if not path.is_file():

                raise ValueError(
                    f"Attachment is not a file: {path}"
                )

            prepared.append(
                normalized
            )

        total_size = sum(
            Path(
                item["path"]
            ).stat().st_size
            for item in prepared
        )

        if total_size > 25 * 1024 * 1024:

            raise ValueError(
                "Total attachment size exceeds Gmail's 25 MB limit."
            )

        return prepared

    @staticmethod
    def _build_mime_attachment(
        attachment: Dict[str, Any],
    ) -> MIMEBase:

        path = Path(
            attachment["path"]
        )

        mime_type = (
            attachment.get(
                "mime_type"
            )
            or "application/octet-stream"
        )

        if "/" in mime_type:

            maintype, subtype = (
                mime_type.split(
                    "/",
                    1
                )
            )

        else:

            maintype = "application"
            subtype = "octet-stream"

        if maintype == "application":

            part = MIMEApplication(
                path.read_bytes(),
                _subtype=subtype,
            )

        else:

            part = MIMEBase(
                maintype,
                subtype,
            )

            part.set_payload(
                path.read_bytes()
            )

            encoders.encode_base64(
                part
            )

        part.add_header(
            "Content-Disposition",
            "attachment",
            filename=attachment[
                "filename"
            ],
        )

        return part

    def send_reply(
        self,
        message_id: str,
        reply_text: str,
    ) -> Optional[str]:
        """
        Send a threaded Gmail reply to an existing message.

        The original message is loaded for its thread ID and
        reply headers so Gmail keeps the response in the correct
        conversation.
        """

        if not message_id or not str(message_id).strip():
            raise ValueError("message_id is required.")

        original = (
            self.service
            .users()
            .messages()
            .get(
                userId="me",
                id=str(message_id).strip(),
                format="metadata",
                metadataHeaders=[
                    "From",
                    "Subject",
                    "Message-ID",
                    "References",
                ],
            )
            .execute()
        )

        payload = original.get("payload") or {}
        headers = payload.get("headers") or []

        original_headers = {
            str(header.get("name", "")).lower(): str(
                header.get("value", "")
            )
            for header in headers
        }

        recipient = original_headers.get("from", "").strip()

        if not recipient:
            raise ValueError(
                f"Could not determine the original sender for message {message_id}."
            )

        original_subject = (
            original_headers.get("subject", "").strip()
        )

        if original_subject:
            if original_subject.lower().startswith("re:"):
                reply_subject = original_subject
            else:
                reply_subject = f"Re: {original_subject}"
        else:
            reply_subject = "Re:"

        message = MIMEText(
            reply_text or "",
            "plain",
            "utf-8",
        )

        message["To"] = recipient
        message["Subject"] = reply_subject

        original_message_id = (
            original_headers.get("message-id", "").strip()
        )

        if original_message_id:
            message["In-Reply-To"] = original_message_id

            previous_references = (
                original_headers.get("references", "").strip()
            )

            if previous_references:
                message["References"] = (
                    f"{previous_references} {original_message_id}"
                )
            else:
                message["References"] = original_message_id

        raw_message = (
            base64.urlsafe_b64encode(
                message.as_bytes()
            )
            .decode("utf-8")
        )

        send_body = {
            "raw": raw_message,
        }

        thread_id = str(
            original.get("threadId") or ""
        ).strip()

        if thread_id:
            send_body["threadId"] = thread_id

        result = (
            self.service
            .users()
            .messages()
            .send(
                userId="me",
                body=send_body,
            )
            .execute()
        )

        return result.get("id")

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: Optional[str] = None,
        attachments: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """
        Send a Gmail message.
        """

        if not to_email or not str(
            to_email
        ).strip():

            raise ValueError(
                "Recipient email is required."
            )

        if attachments:

            message = MIMEMultipart(
                "mixed"
            )

            message.attach(
                MIMEText(
                    body or "",
                    "plain",
                    "utf-8",
                )
            )

            prepared = (
                self._prepare_attachments(
                    attachments
                )
            )

            for attachment in prepared:

                message.attach(
                    self._build_mime_attachment(
                        attachment
                    )
                )

        else:

            message = MIMEText(
                body or "",
                "plain",
                "utf-8",
            )

        message[
            "To"
        ] = str(
            to_email
        ).strip()

        message[
            "Subject"
        ] = subject or ""

        if sender_email:

            message[
                "From"
            ] = str(
                sender_email
            ).strip()

        raw_message = (
            base64.urlsafe_b64encode(
                message.as_bytes()
            )
            .decode(
                "utf-8"
            )
        )

        result = (
            self.service
            .users()
            .messages()
            .send(
                userId="me",
                body={
                    "raw": raw_message
                },
            )
            .execute()
        )

        return result


# ================================================================
# CLI SYNC
# ================================================================

def main() -> None:

    query = os.getenv(
        "GMAIL_SYNC_QUERY",
        "in:inbox",
    )

    max_results_raw = os.getenv(
        "GMAIL_MAX_RESULTS",
        str(DEFAULT_SYNC_LIMIT),
    )

    try:

        max_results = int(
            max_results_raw
        )

    except ValueError:

        max_results = DEFAULT_SYNC_LIMIT

    connector = GmailEmailConnector()

    saved = connector.sync_to_database(
        query=query,
        max_results=max_results,
    )

    print(
        "Gmail synchronization complete. "
        f"Processed {saved} messages."
    )


if __name__ == "__main__":
    main()
