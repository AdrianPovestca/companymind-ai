import logging
from typing import List, Optional

import requests

from src.email_connector import EmailConnector
from src.email_models import Email

logger = logging.getLogger(__name__)


class OutlookEmailConnector(EmailConnector):
    """Microsoft Outlook connector using Microsoft Graph API."""

    def __init__(self, access_token: str, **kwargs):
        self.access_token = access_token
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        self.base_url = "https://graph.microsoft.com/v1.0/me"
        self.timeout = float(kwargs.get("timeout", 20))
        logger.info("Outlook connector initialized")

    def fetch_unread_emails(self) -> List[Email]:
        """Fetch up to 10 unread messages from the Outlook inbox."""
        try:
            url = (
                f"{self.base_url}/mailFolders/inbox/messages"
                "?$filter=isRead eq false&$top=10"
            )
            response = requests.get(
                url,
                headers=self.headers,
                timeout=self.timeout,
            )

            if response.status_code != 200:
                logger.error(
                    "Graph API error while fetching Outlook mail: %s %s",
                    response.status_code,
                    response.text[:500],
                )
                return []

            messages = response.json().get("value", [])
            emails = []

            for message in messages:
                email_obj = self._parse_email(message)
                if email_obj:
                    emails.append(email_obj)

            logger.info("Found %d unread Outlook emails", len(emails))
            return emails

        except requests.RequestException as exc:
            logger.error("Outlook request failed: %s", exc)
            return []
        except Exception as exc:
            logger.exception("Unexpected Outlook fetch error: %s", exc)
            return []

    @staticmethod
    def _recipient_addresses(recipients: list) -> str:
        addresses = []
        for item in recipients or []:
            address = (item.get("emailAddress") or {}).get("address")
            if address:
                addresses.append(address)
        return ", ".join(addresses)

    def _parse_email(self, msg: dict) -> Optional[Email]:
        """Convert a Microsoft Graph message into the shared Email model."""
        try:
            sender = self._recipient_addresses(
                [msg.get("from")] if msg.get("from") else []
            )
            recipient = self._recipient_addresses(msg.get("toRecipients", []))

            body_data = msg.get("body") or {}
            body = body_data.get("content", "") or ""

            # Graph may return HTML. Keep it as supplied rather than
            # silently stripping content that could matter to the agent.
            return Email(
                message_id=str(msg.get("id", "")),
                thread_id=str(
                    msg.get("conversationId")
                    or msg.get("id")
                    or ""
                ),
                sender=sender,
                recipient=recipient,
                subject=str(msg.get("subject") or ""),
                body=body,
                timestamp=msg.get("receivedDateTime"),
                attachments=[],
            )

        except Exception as exc:
            logger.exception("Could not parse Outlook message: %s", exc)
            return None

    def mark_as_read(self, message_id: str) -> None:
        """Mark an Outlook message as read."""
        if not message_id:
            return

        url = f"{self.base_url}/messages/{message_id}"
        try:
            response = requests.patch(
                url,
                headers=self.headers,
                json={"isRead": True},
                timeout=self.timeout,
            )
            if response.status_code not in (200, 202, 204):
                logger.error(
                    "Graph API error while marking Outlook mail as read: %s %s",
                    response.status_code,
                    response.text[:500],
                )
                return

            logger.info("Marked Outlook message as read: %s", message_id)

        except requests.RequestException as exc:
            logger.error(
                "Outlook request failed while marking %s as read: %s",
                message_id,
                exc,
            )
