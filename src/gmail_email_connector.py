"""
Gmail email connector.

Handles:
- Gmail OAuth authentication
- Reading Gmail messages
- Paginated Gmail synchronization
- Sending plain-text emails
- Sending emails with attachments
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
from email.mime.application import MIMEApplication
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email import encoders
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from src.email_database import save_email
from src.email_models import Email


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


class GmailEmailConnector:
    """
    Gmail API connector.

    The connector supports paginated reads so the application
    can synchronize more than the first Gmail API page.
    """

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
    ) -> None:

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
    # AUTHENTICATION
    # ============================================================

    def _authenticate(self):
        """
        Authenticate with Gmail OAuth.
        """

        credentials: Optional[Credentials] = None

        if self.token_path.exists():

            credentials = Credentials.from_authorized_user_file(
                str(self.token_path),
                SCOPES,
            )

        if credentials and credentials.expired and credentials.refresh_token:

            credentials.refresh(Request())

            self._save_credentials(
                credentials
            )

        if not credentials or not credentials.valid:

            if not self.credentials_path.exists():

                raise FileNotFoundError(
                    "Gmail OAuth credentials file was not found: "
                    f"{self.credentials_path}"
                )

            flow = InstalledAppFlow.from_client_secrets_file(
                str(self.credentials_path),
                SCOPES,
            )

            credentials = flow.run_local_server(
                port=0
            )

            self._save_credentials(
                credentials
            )

        return build(
            "gmail",
            "v1",
            credentials=credentials,
            cache_discovery=False,
        )


    def _save_credentials(
        self,
        credentials: Credentials,
    ) -> None:
        """
        Persist OAuth credentials.
        """

        self.token_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.token_path.write_text(
            credentials.to_json(),
            encoding="utf-8",
        )


    # ============================================================
    # HELPERS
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

        parts = payload.get("parts", []) or []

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

                nested_body = self._decode_body(
                    part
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

                decoded = base64.urlsafe_b64decode(
                    data
                ).decode(
                    "utf-8",
                    errors="replace",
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
        max_results: int = 100,
    ) -> List[Email]:
        """
        Retrieve Gmail messages using pagination.

        max_results is the total number of messages requested,
        not merely the size of the first Gmail API page.
        """

        if max_results <= 0:
            return []

        messages: List[Dict[str, Any]] = []

        page_token: Optional[str] = None

        while len(messages) < max_results:

            remaining = (
                max_results
                - len(messages)
            )

            page_size = min(
                remaining,
                500,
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

            response = (
                self.service
                .users()
                .messages()
                .list(
                    **request_kwargs
                )
                .execute()
            )

            page_messages = (
                response.get(
                    "messages",
                    []
                )
                or []
            )

            if not page_messages:
                break

            messages.extend(
                page_messages
            )

            page_token = (
                response.get(
                    "nextPageToken"
                )
            )

            if not page_token:
                break

        messages = messages[
            :max_results
        ]

        emails: List[Email] = []

        for message_ref in messages:

            message_id = (
                message_ref.get(
                    "id"
                )
            )

            if not message_id:
                continue

            try:

                message = (
                    self.service
                    .users()
                    .messages()
                    .get(
                        userId="me",
                        id=message_id,
                        format="full",
                    )
                    .execute()
                )

                emails.append(
                    self._message_to_email(
                        message
                    )
                )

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
        max_results: int = 100,
    ) -> int:
        """
        Synchronize Gmail messages into SQLite.

        Returns the number of Gmail messages processed.
        INSERT OR IGNORE in email_database prevents duplicates.
        """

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
                )

                saved += 1

            except Exception as exc:

                print(
                    "Failed to save Gmail message "
                    f"{email.message_id}: {exc}"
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

        maintype, subtype = (
            mime_type.split(
                "/",
                1
            )
            if "/" in mime_type
            else (
                "application",
                "octet-stream",
            )
        )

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

        raw_message = base64.urlsafe_b64encode(
            message.as_bytes()
        ).decode(
            "utf-8"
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
        "1000",
    )

    try:

        max_results = int(
            max_results_raw
        )

    except ValueError:

        max_results = 1000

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
