"""Send Gmail replies for emails approved for automatic reply."""

import os
import sys

from src.email_database import (
    get_connection,
    init_email_db,
)
from src.gmail_email_connector import GmailEmailConnector
from src.gmail_accounts import get_gmail_account
from src.app_notifications import create_notification


SAFE_AUTO_REPLY_CATEGORIES = {
    "sales",
    "inquiry",
    "general",
}


def get_emails_to_reply(account_id=None):
    """Return emails that are explicitly approved for automatic reply."""

    init_email_db()

    conn = get_connection()

    rows = conn.execute(
        """
        SELECT
            message_id,
            thread_id,
            subject,
            sender,
            body,
            decision_intent,
            decision_urgency
        FROM emails
        WHERE decision_action = 'auto_reply'
          AND status = 'processed'
          AND message_type = 'email'
          AND (? IS NULL OR account_id = ?)
        LIMIT 5
        """,
        (account_id, account_id),
    ).fetchall()

    conn.close()

    safe_emails = []

    for row in rows:
        email = dict(row)

        category = (
            email.get("decision_intent")
            or ""
        ).lower().strip()

        urgency = (
            email.get("decision_urgency")
            or ""
        ).lower().strip()

        if category not in SAFE_AUTO_REPLY_CATEGORIES:
            print(
                f"Auto-reply blocked for "
                f"{email['message_id']}: "
                f"category={category or 'unknown'}"
            )
            continue

        if urgency == "high":
            print(
                f"Auto-reply blocked for "
                f"{email['message_id']}: "
                f"high urgency"
            )
            continue

        safe_emails.append(email)

    return safe_emails


def mark_as_sent(message_id, account_id=None):
    """Mark an email as successfully replied to."""

    conn = get_connection()

    conn.execute(
        """
        UPDATE emails
        SET
            status = 'sent',
            decision_action = 'auto_reply_sent'
        WHERE message_id = ?
          AND (? IS NULL OR account_id = ?)
        """,
        (message_id, account_id, account_id),
    )

    conn.commit()
    conn.close()


def send_replies():
    """Send automatic Gmail replies."""

    init_email_db()

    raw_account_id = os.environ.get("PLATREMO_GMAIL_ACCOUNT_ID", "").strip()
    raw_workspace_id = os.environ.get("PLATREMO_WORKSPACE_ID", "").strip()
    if not raw_account_id.isdigit() or not raw_workspace_id.isdigit():
        raise RuntimeError("PlatRemo runtime Gmail account context is required.")
    account_id = int(raw_account_id)
    workspace_id = int(raw_workspace_id)
    account = get_gmail_account(account_id, workspace_id)
    if not account or account.get("status") != "connected":
        raise RuntimeError("Selected Gmail account is not connected to the active workspace.")
    emails_to_reply = get_emails_to_reply(account_id)

    if not emails_to_reply:
        print("No automatic replies pending.")
        return 0

    try:
        # GmailEmailConnector uses the workspace Gmail account registry.
        gmail = GmailEmailConnector(account_id=account_id, workspace_id=workspace_id)

    except Exception as exc:
        print(
            f"Gmail reply sender skipped: {exc}",
            file=sys.stderr,
        )
        return 1

    sent_count = 0

    for email in emails_to_reply:
        reply_text = (
            "Thank you for your inquiry. "
            "We will get back to you shortly."
        )

        try:
            sent_id = gmail.send_reply(
                email["message_id"],
                reply_text,
            )

            if sent_id:
                mark_as_sent(
                    email["message_id"],
                    account_id,
                )

                create_notification(
                    "email_reply_sent",
                    "AI reply sent",
                    f"PlatRemo replied to {email['sender']} about {email['subject'] or 'No subject'}.",
                    "email",
                    email["message_id"],
                )

                sent_count += 1

                print(
                    f"Reply sent to "
                    f"{email['sender']}: "
                    f"{sent_id}"
                )

            else:
                print(
                    f"Reply was not sent for "
                    f"{email['message_id']}",
                    file=sys.stderr,
                )

        except Exception as exc:
            print(
                f"Reply error for "
                f"{email['message_id']}: {exc}",
                file=sys.stderr,
            )

    print(
        f"Automatic replies sent: {sent_count}"
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(
        send_replies()
    )
