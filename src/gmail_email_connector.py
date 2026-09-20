"""Gmail API connector for sending and receiving emails."""

import os
import base64
import html as html_lib
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as UserCredentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from src.email_database import init_email_db, save_email
from src.email_models import Email


class GmailEmailConnector:
    """Connector for Gmail API - handles sending and receiving emails."""

    SCOPES = [
        "https://www.googleapis.com/auth/gmail.modify"
    ]

    def __init__(self, credentials_path: str = None):
        """Initialize Gmail connector - lazy load service on first use."""

        # Gmail OAuth credentials
        if os.getenv("GMAIL_CREDENTIALS_JSON"):
            self.credentials_path = "/tmp/gmail_oauth_credentials.json"

            with open(self.credentials_path, "w") as f:
                f.write(os.getenv("GMAIL_CREDENTIALS_JSON"))

        else:
            self.credentials_path = credentials_path or os.getenv(
                "GMAIL_CREDENTIALS_PATH",
                "gmail_oauth_credentials.json"
            )

        # Gmail OAuth token
        if os.getenv("GMAIL_TOKEN_JSON"):
            self.token_path = "/tmp/gmail_token.json"

            with open(self.token_path, "w") as f:
                f.write(os.getenv("GMAIL_TOKEN_JSON"))

        else:
            self.token_path = os.getenv(
                "GMAIL_TOKEN_PATH",
                os.path.join(
                    os.path.dirname(self.credentials_path) or ".",
                    "token.json"
                )
            )

        self._service = None

    @property
    def service(self):
        """Lazy load Gmail service on first use."""

        if self._service is None:
            self._authenticate()

        return self._service

    def _authenticate(self):
        """Authenticate with Gmail API using OAuth."""

        if not os.path.exists(self.credentials_path):
            raise FileNotFoundError(
                f"Credentials file not found: {self.credentials_path}"
            )

        creds = None

        # Load existing token
        if os.path.exists(self.token_path):
            try:
                creds = UserCredentials.from_authorized_user_file(
                    self.token_path,
                    self.SCOPES
                )
            except Exception as e:
                print(f"Token load error: {e}")
                creds = None

        # Refresh or create authentication
        if not creds or not creds.valid:

            if creds and creds.expired and creds.refresh_token:
                print("Refreshing Gmail OAuth token...")
                creds.refresh(Request())

            else:
                print("Gmail OAuth token is missing or invalid.")

                flow = InstalledAppFlow.from_client_secrets_file(
                    self.credentials_path,
                    self.SCOPES
                )

                creds = flow.run_local_server(
                    port=0,
                    open_browser=False
                )

            # Save refreshed/new token
            token_dir = os.path.dirname(self.token_path)

            if token_dir:
                os.makedirs(token_dir, exist_ok=True)

            with open(self.token_path, "w") as token:
                token.write(creds.to_json())

        self._service = build(
            "gmail",
            "v1",
            credentials=creds
        )

        print("Gmail API connected successfully.")

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    @staticmethod
    def _get_header(headers, name: str) -> str:
        """Get a Gmail header case-insensitively."""

        name = name.lower()

        for header in headers:
            if header.get("name", "").lower() == name:
                return header.get("value", "")

        return ""

    @staticmethod
    def _decode_body(data: str) -> str:
        """Decode Gmail base64url body data."""

        if not data:
            return ""

        try:
            padding = "=" * (-len(data) % 4)

            decoded = base64.urlsafe_b64decode(
                data + padding
            )

            return decoded.decode(
                "utf-8",
                errors="replace"
            )

        except Exception as e:
            print(f"Body decode error: {e}")
            return ""

    def _extract_body_and_attachments(self, payload):
        """
        Extract plain text / HTML body and attachment names
        from a Gmail MIME payload.
        """

        plain_parts = []
        html_parts = []
        attachments = []

        def walk(part):
            mime_type = part.get("mimeType", "")
            filename = part.get("filename", "")

            if filename:
                attachments.append(filename)

            body = part.get("body", {}) or {}
            data = body.get("data")

            if data:
                decoded = self._decode_body(data)

                if mime_type == "text/plain":
                    plain_parts.append(decoded)

                elif mime_type == "text/html":
                    html_parts.append(decoded)

            for child in part.get("parts", []) or []:
                walk(child)

        walk(payload)

        # Prefer plain text
        if plain_parts:
            body_text = "\n\n".join(
                part.strip()
                for part in plain_parts
                if part.strip()
            )

        # Fallback to HTML
        elif html_parts:
            html_text = "\n\n".join(
                part.strip()
                for part in html_parts
                if part.strip()
            )

            body_text = re.sub(
                r"<[^>]+>",
                " ",
                html_text
            )

            body_text = html_lib.unescape(body_text)

            body_text = re.sub(
                r"\s+",
                " ",
                body_text
            ).strip()

        else:
            body_text = ""

        return body_text, attachments

    # ------------------------------------------------------------------
    # SEND
    # ------------------------------------------------------------------

    def send_reply(
        self,
        message_id: str,
        reply_text: str,
        subject: str = None
    ) -> str:
        """Send a reply to an existing Gmail message."""

        try:
            # Get original Gmail message
            message = self.service.users().messages().get(
                userId="me",
                id=message_id,
                format="full"
            ).execute()

            headers = message.get(
                "payload",
                {}
            ).get(
                "headers",
                []
            )

            from_email = self._get_header(
                headers,
                "From"
            )

            original_subject = self._get_header(
                headers,
                "Subject"
            )

            original_message_id = self._get_header(
                headers,
                "Message-ID"
            )

            if not from_email:
                print("Could not determine original sender.")
                return None

            reply_subject = subject or original_subject

            if reply_subject and not reply_subject.lower().startswith("re:"):
                reply_subject = f"Re: {reply_subject}"

            msg = MIMEText(
                reply_text,
                "plain",
                "utf-8"
            )

            msg["To"] = from_email
            msg["Subject"] = reply_subject

            # Correct RFC email threading headers
            if original_message_id:
                msg["In-Reply-To"] = original_message_id
                msg["References"] = original_message_id

            raw = base64.urlsafe_b64encode(
                msg.as_bytes()
            ).decode()

            body = {
                "raw": raw
            }

            # Keep reply inside the same Gmail thread
            thread_id = message.get("threadId")

            if thread_id:
                body["threadId"] = thread_id

            sent_message = self.service.users().messages().send(
                userId="me",
                body=body
            ).execute()

            sent_id = sent_message.get("id")

            print(
                f"Reply sent successfully. Gmail message ID: {sent_id}"
            )

            return sent_id

        except Exception as e:
            print(f"Error sending reply: {e}")
            return None

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: str = None
    ) -> str:
        """Send a normal email."""

        try:
            msg = MIMEText(
                body,
                "plain",
                "utf-8"
            )

            msg["To"] = to_email
            msg["Subject"] = subject

            if sender_email:
                msg["From"] = sender_email

            raw = base64.urlsafe_b64encode(
                msg.as_bytes()
            ).decode()

            sent_message = self.service.users().messages().send(
                userId="me",
                body={
                    "raw": raw
                }
            ).execute()

            return sent_message.get("id")

        except Exception as e:
            print(f"Error sending email: {e}")
            return None

    # ------------------------------------------------------------------
    # RECEIVE
    # ------------------------------------------------------------------

    def get_emails(
        self,
        query: str = None,
        max_results: int = 10
    ) -> list:
        """Fetch raw emails from Gmail."""

        try:
            results = self.service.users().messages().list(
                userId="me",
                q=query or "",
                maxResults=max_results
            ).execute()

            messages = results.get(
                "messages",
                []
            )

            emails = []

            for msg in messages:

                email_data = self.service.users().messages().get(
                    userId="me",
                    id=msg["id"],
                    format="full"
                ).execute()

                emails.append(email_data)

            return emails

        except Exception as e:
            print(f"Error fetching emails: {e}")
            raise

    # ------------------------------------------------------------------
    # SYNC GMAIL -> SQLITE
    # ------------------------------------------------------------------

    def sync_to_database(
        self,
        query: str = "in:inbox",
        max_results: int = 25
    ) -> int:
        """
        Fetch Gmail messages and save them into the local email database.

        This is the missing step that connects Gmail with the agent.
        """

        print(
            f"Syncing Gmail messages. "
            f"Query='{query}', max_results={max_results}"
        )

        init_email_db()

        gmail_messages = self.get_emails(
            query=query,
            max_results=max_results
        )

        saved_count = 0

        for message in gmail_messages:

            try:
                gmail_message_id = message.get("id")

                if not gmail_message_id:
                    continue

                thread_id = message.get(
                    "threadId",
                    gmail_message_id
                )

                payload = message.get(
                    "payload",
                    {}
                )

                headers = payload.get(
                    "headers",
                    []
                )

                sender = self._get_header(
                    headers,
                    "From"
                )

                recipient = self._get_header(
                    headers,
                    "To"
                )

                subject = self._get_header(
                    headers,
                    "Subject"
                )

                date_header = self._get_header(
                    headers,
                    "Date"
                )

                body, attachments = (
                    self._extract_body_and_attachments(
                        payload
                    )
                )

                # Gmail sometimes gives an empty body.
                # Use snippet as a fallback.
                if not body:
                    body = message.get(
                        "snippet",
                        ""
                    )

                # Parse Gmail date
                timestamp = datetime.now(
                    timezone.utc
                ).isoformat()

                if date_header:
                    try:
                        parsed_date = parsedate_to_datetime(
                            date_header
                        )

                        if parsed_date.tzinfo is None:
                            parsed_date = parsed_date.replace(
                                tzinfo=timezone.utc
                            )

                        timestamp = parsed_date.isoformat()

                    except Exception:
                        pass

                email = Email(
                    message_id=gmail_message_id,
                    thread_id=thread_id,
                    sender=sender,
                    recipient=recipient,
                    subject=subject,
                    body=body,
                    timestamp=timestamp,
                    attachments=attachments
                )

                save_email(
                    email,
                    status="new"
                )

                saved_count += 1

                print(
                    f"Imported: {sender} | {subject}"
                )

            except Exception as e:
                print(
                    f"Error processing Gmail message "
                    f"{message.get('id')}: {e}"
                )

        print(
            f"Gmail sync complete. "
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

    This allows:

        python -m src.gmail_email_connector
    """

    try:
        query = os.getenv(
            "GMAIL_QUERY",
            "in:inbox"
        )

        try:
            max_results = int(
                os.getenv(
                    "GMAIL_MAX_RESULTS",
                    "25"
                )
            )
        except ValueError:
            max_results = 25

        connector = GmailEmailConnector()

        count = connector.sync_to_database(
            query=query,
            max_results=max_results
        )

        print(
            f"SUCCESS: {count} Gmail messages processed."
        )

    except Exception as e:
        print(
            f"GMAIL SYNC FAILED: {e}"
        )

        raise


if __name__ == "__main__":
    main()
