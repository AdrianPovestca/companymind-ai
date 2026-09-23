"""
Handle urgent emails.

This module:
1. Finds processed emails that require human review and are urgent.
2. Sends a preliminary reply to the sender.
3. Changes the decision to urgent_preliminary_reply.
4. Leaves the email in human review.

Telegram notifications are handled separately by src.notifications.
"""

import os

from src.email_database import (
    get_connection,
    init_email_db,
)

from src.gmail_email_connector import (
    GmailEmailConnector,
)
from src.gmail_accounts import get_gmail_account


def handle_urgent_emails():
    """
    Find urgent emails waiting for human review
    and send a preliminary reply.

    Returns:
        int: number of urgent preliminary replies sent.
    """

    # Make sure the database exists before querying it.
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

    try:
        conn = get_connection()

        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT
                message_id,
                subject,
                sender

            FROM emails

            WHERE
                decision_urgency = 'high'
                AND decision_action = 'human_review'
                AND status = 'processed'
                AND (? IS NULL OR account_id = ?)

            ORDER BY created_at ASC

            LIMIT 5
            """,
            (account_id, account_id),
        )

        emails = cursor.fetchall()

        conn.close()

    except Exception as exc:

        print(
            f"❌ DB error in urgent handler: {exc}"
        )

        return 0

    if not emails:

        print(
            "ℹ️ No urgent emails requiring "
            "preliminary replies."
        )

        return 0

    print(
        f"🚨 Found {len(emails)} urgent "
        f"email(s) requiring human review."
    )

    # Gmail access is resolved from the workspace Gmail account registry.
    gmail = GmailEmailConnector(account_id=account_id, workspace_id=workspace_id)

    sent_count = 0

    urgent_reply = (
        "Thank you for contacting us. "
        "We have received your message and "
        "have marked it as urgent. "
        "A member of our team will review "
        "your request and get back to you "
        "as soon as possible."
    )

    for row in emails:

        message_id = row["message_id"]
        subject = row["subject"] or "(no subject)"
        sender = row["sender"] or "(unknown sender)"

        print(
            f"🚨 Processing urgent email: "
            f"{subject} | {sender}"
        )

        try:

            sent_id = gmail.send_reply(
                message_id,
                urgent_reply,
            )

            if not sent_id:

                print(
                    f"❌ Failed to send urgent "
                    f"preliminary reply for "
                    f"{message_id}"
                )

                continue

            conn = get_connection()

            conn.execute(
                """
                UPDATE emails

                SET
                    decision_action =
                        'urgent_preliminary_reply',

                    decision_reason =
                        'Urgent email received. '
                        'Preliminary reply sent; '
                        'human review required.',

                    requires_human = 1,

                    human_review_status = 'pending'

                WHERE message_id = ?
                  AND (? IS NULL OR account_id = ?)
                """,
                (message_id, account_id, account_id),
            )

            conn.commit()
            conn.close()

            sent_count += 1

            print(
                f"✅ Urgent preliminary reply "
                f"sent for {message_id}"
            )

        except Exception as exc:

            print(
                f"❌ Error handling urgent email "
                f"{message_id}: {exc}"
            )

    print(
        f"🚨 Urgent handler finished. "
        f"Replies sent: {sent_count}"
    )

    return sent_count


def main():
    """
    CLI entry point.
    """

    return handle_urgent_emails()


if __name__ == "__main__":
    raise SystemExit(
        0 if main() is not None else 1
    )
