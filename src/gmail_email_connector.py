"""Gmail API connector for sending and receiving emails."""

import base64
import html as html_lib
import os
import re
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as UserCredentials
from googleapiclient.discovery import build

from src.email_database import init_email_db, save_email
from src.email_models import Email


class GmailEmailConnector:
    """Connector for Gmail API - sending and receiving emails."""

    SCOPES = [
        "https://www.googleapis.com/auth/gmail.modify"
    ]

    def __init__(self, credentials_path: str = None):
        """Initialize the Gmail connector."""

        # --------------------------------------------------------------
        # GMAIL OAUTH CREDENTIALS
        # --------------------------------------------------------------

        credentials_json = os.getenv(
            "GMAIL_CREDENTIALS_JSON"
        )

        if credentials_json:
            self.credentials_path = (
                "/tmp/gmail_oauth_credentials.json"
            )

            with open(
                self.credentials_path,
                "w",
                encoding="utf-8",
            ) as file:
                file.write(credentials_json)

        else:
            self.credentials_path = (
                credentials_path
                or os.getenv(
                    "GMAIL_CREDENTIALS_PATH",
                    "gmail_oauth_credentials.json",
                )
            )

        # --------------------------------------------------------------
        # GMAIL OAUTH TOKEN
        # --------------------------------------------------------------

        token_json = os.getenv(
            "GMAIL_TOKEN_JSON"
        )

        if token_json:
            self.token_path = "/tmp/gmail_token.json"

            with open(
                self.token_path,
                "w",
                encoding="utf-8",
            ) as file:
                file.write(token_json)

        else:
            self.token_path = os.getenv(
                "GMAIL_TOKEN_PATH",
                os.path.join(
                    os.path.dirname(
                        self.credentials_path
                    ) or ".",
                    "token.json",
                ),
            )

        self._service = None

    # ------------------------------------------------------------------
    # AUTHENTICATION
    # ------------------------------------------------------------------

    @property
    def service(self):
        """Return the authenticated Gmail API service."""

        if self._service is None:
            self._authenticate()

        return self._service

    def _authenticate(self):
        """Authenticate with Gmail using the OAuth token."""

        if not os.path.exists(
            self.credentials_path
        ):
            raise FileNotFoundError(
                "Gmail credentials file not found: "
                f"{self.credentials_path}"
            )

        if not os.path.exists(
            self.token_path
        ):
            raise FileNotFoundError(
                "Gmail token file not found: "
                f"{self.token_path}. "
                "Set GMAIL_TOKEN_JSON or "
                "GMAIL_TOKEN_PATH."
            )

        credentials = None

        # --------------------------------------------------------------
        # LOAD TOKEN
        # --------------------------------------------------------------

        try:
            credentials = (
                UserCredentials.from_authorized_user_file(
                    self.token_path,
                    self.SCOPES,
                )
            )

        except Exception as exc:
            print(
                f"Token load error: {exc}"
            )

        # --------------------------------------------------------------
        # REFRESH TOKEN
        # --------------------------------------------------------------

        if (
            credentials
            and credentials.expired
            and credentials.refresh_token
        ):
            print(
                "Refreshing Gmail OAuth token..."
            )

            try:
                credentials.refresh(
                    Request()
                )

            except Exception as exc:
                raise RuntimeError(
                    "Could not refresh Gmail OAuth token: "
                    f"{exc}"
                ) from exc

        # --------------------------------------------------------------
        # INVALID TOKEN
        # --------------------------------------------------------------

        elif (
            not credentials
            or not credentials.valid
        ):
            raise RuntimeError(
                "Gmail OAuth token is missing or invalid. "
                "Please provide a valid GMAIL_TOKEN_JSON "
                "or GMAIL_TOKEN_PATH."
            )

        # --------------------------------------------------------------
        # SAVE REFRESHED TOKEN
        # --------------------------------------------------------------

        try:
            token_dir = os.path.dirname(
                self.token_path
            )

            if token_dir:
                os.makedirs(
                    token_dir,
                    exist_ok=True,
                )

            with open(
                self.token_path,
                "w",
                encoding="utf-8",
            ) as token_file:
                token_file.write(
                    credentials.to_json()
                )

        except Exception as exc:
            print(
                "Warning: could not save refreshed "
                f"token: {exc}"
            )

        # --------------------------------------------------------------
        # BUILD SERVICE
        # --------------------------------------------------------------

        self._service = build(
            "gmail",
            "v1",
            credentials=credentials,
            cache_discovery=False,
        )

        print(
            "Gmail API connected successfully."
        )

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    @staticmethod
    def _get_header(
        headers,
        name: str,
    ) -> str:
        """Get a Gmail header case-insensitively."""

        target = name.lower()

        for header in headers:
            if (
                header.get(
                    "name",
                    "",
                ).lower()
                == target
            ):
                return header.get(
                    "value",
                    "",
                )

        return ""

    @staticmethod
    def _decode_body(
        data: str,
    ) -> str:
        """Decode Gmail base64url body data."""

        if not data:
            return ""

        try:
            padding = "=" * (
                -len(data) % 4
            )

            decoded = (
                base64.urlsafe_b64decode(
                    data + padding
                )
            )

            return decoded.decode(
                "utf-8",
                errors="replace",
            )

        except Exception as exc:
            print(
                f"Body decode error: {exc}"
            )
            return ""

    @staticmethod
    def _clean_html(
        html_text: str,
    ) -> str:
        """Convert basic HTML email content to readable text."""

        if not html_text:
            return ""

        # Remove script/style blocks completely.
        html_text = re.sub(
            r"<(script|style)[^>]*>.*?</\1>",
            " ",
            html_text,
            flags=re.IGNORECASE | re.DOTALL,
        )

        # Convert common block elements into line breaks.
        html_text = re.sub(
            r"</(p|div|br|li|tr|h[1-6])>",
            "\n",
            html_text,
            flags=re.IGNORECASE,
        )

        # Remove remaining HTML tags.
        html_text = re.sub(
            r"<[^>]+>",
            " ",
            html_text,
        )

        html_text = html_lib.unescape(
            html_text
        )

        # Normalize whitespace while preserving useful line breaks.
        html_text = re.sub(
            r"[ \t]+",
            " ",
            html_text,
        )

        html_text = re.sub(
            r"\n\s*\n+",
            "\n\n",
            html_text,
        )

        return html_text.strip()

    def _extract_body_and_attachments(
        self,
        payload,
    ):
        """
        Extract plain text / HTML body and attachment names
        from a Gmail MIME payload.
        """

        plain_parts = []
        html_parts = []
        attachments = []

        def walk(part):
            mime_type = part.get(
                "mimeType",
                "",
            )

            filename = part.get(
                "filename",
                "",
            )

            if filename:
                attachments.append(
                    filename
                )

            body = (
                part.get(
                    "body",
                    {},
                )
                or {}
            )

            data = body.get(
                "data"
            )

            if data:
                decoded = self._decode_body(
                    data
                )

                if mime_type == "text/plain":
                    plain_parts.append(
                        decoded
                    )

                elif mime_type == "text/html":
                    html_parts.append(
                        decoded
                    )

            for child in (
                part.get(
                    "parts",
                    [],
                )
                or []
            ):
                walk(child)

        walk(
            payload or {}
        )

        # --------------------------------------------------------------
        # PLAIN TEXT
        # --------------------------------------------------------------

        plain_text = "\n\n".join(
            part.strip()
            for part in plain_parts
            if part.strip()
        )

        if plain_text:
            return plain_text, attachments

        # --------------------------------------------------------------
        # HTML FALLBACK
        # --------------------------------------------------------------

        html_text = "\n\n".join(
            part.strip()
            for part in html_parts
            if part.strip()
        )

        if html_text:
            return (
                self._clean_html(
                    html_text
                ),
                attachments,
            )

        return "", attachments

    # ------------------------------------------------------------------
    # SEND REPLY
    # ------------------------------------------------------------------

    def send_reply(
        self,
        message_id: str,
        reply_text: str,
        subject: str = None,
    ) -> str:
        """
        Reply to an existing Gmail message.

        The reply is placed in the same Gmail thread whenever
        Gmail provides a thread ID.
        """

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

            payload = (
                message.get(
                    "payload",
                    {},
                )
                or {}
            )

            headers = (
                payload.get(
                    "headers",
                    [],
                )
                or []
            )

            original_sender = (
                self._get_header(
                    headers,
                    "From",
                )
            )

            original_subject = (
                self._get_header(
                    headers,
                    "Subject",
                )
            )

            original_message_id = (
                self._get_header(
                    headers,
                    "Message-ID",
                )
            )

            original_references = (
                self._get_header(
                    headers,
                    "References",
                )
            )

            if not original_sender:
                print(
                    "Could not determine "
                    "original sender."
                )
                return None

            reply_subject = (
                subject
                or original_subject
                or "Re:"
            )

            if (
                reply_subject
                and not reply_subject.lower().startswith(
                    "re:"
                )
            ):
                reply_subject = (
                    f"Re: {reply_subject}"
                )

            # ----------------------------------------------------------
            # CREATE REPLY
            # ----------------------------------------------------------

            message_body = MIMEText(
                reply_text or "",
                "plain",
                "utf-8",
            )

            message_body["To"] = (
                original_sender
            )

            message_body["Subject"] = (
                reply_subject
            )

            # ----------------------------------------------------------
            # RFC THREADING
            # ----------------------------------------------------------

            if original_message_id:
                message_body[
                    "In-Reply-To"
                ] = original_message_id

                if original_references:
                    message_body[
                        "References"
                    ] = (
                        f"{original_references} "
                        f"{original_message_id}"
                    )
                else:
                    message_body[
                        "References"
                    ] = original_message_id

            raw = (
                base64.urlsafe_b64encode(
                    message_body.as_bytes()
                )
                .decode()
            )

            request_body = {
                "raw": raw,
            }

            # ----------------------------------------------------------
            # KEEP SAME GMAIL THREAD
            # ----------------------------------------------------------

            thread_id = message.get(
                "threadId"
            )

            if thread_id:
                request_body[
                    "threadId"
                ] = thread_id

            sent_message = (
                self.service
                .users()
                .messages()
                .send(
                    userId="me",
                    body=request_body,
                )
                .execute()
            )

            sent_id = sent_message.get(
                "id"
            )

            print(
                "Reply sent successfully. "
                f"Gmail message ID: {sent_id}"
            )

            return sent_id

        except Exception as exc:
            print(
                f"Error sending reply: {exc}"
            )
            return None

    # ------------------------------------------------------------------
    # SEND NORMAL EMAIL
    # ------------------------------------------------------------------

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: str = None,
    ) -> str:
        """Send a normal Gmail message."""

        if not to_email:
            print(
                "Cannot send email: "
                "recipient is missing."
            )
            return None

        try:
            message_body = MIMEText(
                body or "",
                "plain",
                "utf-8",
            )

            message_body["To"] = (
                to_email
            )

            message_body["Subject"] = (
                subject or ""
            )

            if sender_email:
                message_body["From"] = (
                    sender_email
                )

            raw = (
                base64.urlsafe_b64encode(
                    message_body.as_bytes()
                )
                .decode()
            )

            sent_message = (
                self.service
                .users()
                .messages()
                .send(
                    userId="me",
                    body={
                        "raw": raw,
                    },
                )
                .execute()
            )

            sent_id = sent_message.get(
                "id"
            )

            print(
                "Email sent successfully. "
                f"Gmail message ID: {sent_id}"
            )

            return sent_id

        except Exception as exc:
            print(
                f"Error sending email: {exc}"
            )
            return None

    # ------------------------------------------------------------------
    # RECEIVE EMAILS
    # ------------------------------------------------------------------

    def get_emails(
        self,
        query: str = None,
        max_results: int = 10,
    ) -> list:
        """Fetch full Gmail messages matching a Gmail search query."""

        if max_results <= 0:
            return []

        try:
            response = (
                self.service
                .users()
                .messages()
                .list(
                    userId="me",
                    q=query or "",
                    maxResults=max_results,
                )
                .execute()
            )

            messages = (
                response.get(
                    "messages",
                    [],
                )
                or []
            )

            emails = []

            for message in messages:
                message_id = message.get(
                    "id"
                )

                if not message_id:
                    continue

                email_data = (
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
                    email_data
                )

            return emails

        except Exception as exc:
            print(
                f"Error fetching emails: {exc}"
            )
            raise

    # ------------------------------------------------------------------
    # SYNC GMAIL -> SQLITE
    # ------------------------------------------------------------------

    def sync_to_database(
        self,
        query: str = "in:inbox",
        max_results: int = 25,
    ) -> int:
        """
        Fetch Gmail messages and save them
        into the local email database.
        """

        print(
            "Starting Gmail -> database sync."
        )

        print(
            f"Query='{query}', "
            f"max_results={max_results}"
        )

        init_email_db()

        gmail_messages = self.get_emails(
            query=query,
            max_results=max_results,
        )

        saved_count = 0

        for message in gmail_messages:
            gmail_message_id = message.get(
                "id"
            )

            if not gmail_message_id:
                continue

            try:
                thread_id = message.get(
                    "threadId",
                    gmail_message_id,
                )

                payload = (
                    message.get(
                        "payload",
                        {},
                    )
                    or {}
                )

                headers = (
                    payload.get(
                        "headers",
                        [],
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

                date_header = self._get_header(
                    headers,
                    "Date",
                )

                body, attachments = (
                    self._extract_body_and_attachments(
                        payload
                    )
                )

                # Gmail can occasionally return
                # an empty body.
                if not body:
                    body = message.get(
                        "snippet",
                        "",
                    )

                # ------------------------------------------------------
                # TIMESTAMP
                # ------------------------------------------------------

                timestamp = datetime.now(
                    timezone.utc
                ).isoformat()

                if date_header:
                    try:
                        parsed_date = (
                            parsedate_to_datetime(
                                date_header
                            )
                        )

                        if (
                            parsed_date.tzinfo
                            is None
                        ):
                            parsed_date = (
                                parsed_date.replace(
                                    tzinfo=timezone.utc
                                )
                            )

                        timestamp = (
                            parsed_date.isoformat()
                        )

                    except Exception as exc:
                        print(
                            "Date parsing failed "
                            f"for {gmail_message_id}: "
                            f"{exc}"
                        )

                # ------------------------------------------------------
                # DATABASE MODEL
                # ------------------------------------------------------

                email = Email(
                    message_id=gmail_message_id,
                    thread_id=thread_id,
                    sender=sender,
                    recipient=recipient,
                    subject=subject,
                    body=body,
                    timestamp=timestamp,
                    attachments=attachments,
                )

                save_email(
                    email,
                    status="new",
                )

                saved_count += 1

                print(
                    "Imported Gmail message: "
                    f"{sender} | {subject}"
                )

            except Exception as exc:
                print(
                    "Error processing Gmail "
                    f"message {gmail_message_id}: "
                    f"{exc}"
                )

                # One broken message should not
                # stop the complete synchronization.
                continue

        print(
            "Gmail sync complete. "
            f"Fetched {len(gmail_messages)}, "
            f"processed {saved_count}."
        )

        return saved_count


# ----------------------------------------------------------------------
# COMMAND LINE ENTRY POINT
# ----------------------------------------------------------------------

def main():
    """
    Sync Gmail inbox into emails.db.

    Run with:

        python -m src.gmail_email_connector
    """

    try:
        query = os.getenv(
            "GMAIL_QUERY",
            "in:inbox",
        )

        try:
            max_results = int(
                os.getenv(
                    "GMAIL_MAX_RESULTS",
                    "25",
                )
            )

        except ValueError:
            print(
                "Invalid GMAIL_MAX_RESULTS. "
                "Using 25."
            )
            max_results = 25

        if max_results <= 0:
            print(
                "GMAIL_MAX_RESULTS must be "
                "greater than 0. Using 25."
            )
            max_results = 25

        connector = GmailEmailConnector()

        count = connector.sync_to_database(
            query=query,
            max_results=max_results,
        )

        print(
            "SUCCESS: "
            f"{count} Gmail messages processed."
        )

    except Exception as exc:
        print(
            f"GMAIL SYNC FAILED: {exc}"
        )
        raise


if __name__ == "__main__":
    main()
