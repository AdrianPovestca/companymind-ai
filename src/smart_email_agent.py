"""Smart email classification and safe auto-reply decisions."""

import os

from src.email_database import get_connection
from src.gmail_accounts import get_gmail_account


class SmartEmailAgent:
    def __init__(self, account_id=None):
        self.account_id = account_id
        self.categories = {
            "sales": [
                "price",
                "quote",
                "offer",
                "discount",
                "buy",
                "purchase",
            ],
            "support": [
                "help",
                "issue",
                "problem",
                "error",
                "not working",
                "broken",
            ],
            "billing": [
                "invoice",
                "payment",
                "refund",
                "charge",
                "bill",
            ],
            "inquiry": [
                "when",
                "where",
                "how",
                "what",
                "status",
                "track",
            ],
            "complaint": [
                "angry",
                "upset",
                "unacceptable",
                "terrible",
                "worst",
            ],
        }

        self.promotion_markers = (
            "unsubscribe",
            "sale",
            "% off",
            "promo",
            "promotion",
            "newsletter",
            "marketing",
            "deal of the day",
            "job alert",
            "job alerts",
            "new jobs",
            "hiring alert",
        )

        self.delivery_failure_markers = (
            "delivery status notification",
            "delivery status notification (failure)",
            "delivery failure",
            "message not delivered",
            "mail delivery subsystem",
            "address not found",
            "recipient address rejected",
            "undelivered mail",
            "delivery incomplete",
            "mailbox unavailable",
            "couldn't be delivered",
            "could not be delivered",
        )

        self.automated_markers = (
            "no-reply@",
            "noreply@",
            "mailer-daemon@",
            "do-not-reply",
            "automated message",
            "automatic reply",
            "this is an automated message",
            "this is an automated email",
            "system notification",
        )

        self.spam_markers = (
            "casino",
            "lottery winner",
            "you have won",
            "claim your prize",
            "viagra",
            "bitcoin giveaway",
            "crypto giveaway",
            "get rich quick",
        )

    def detect_language(self, text):
        text = text.lower()

        if any(
            word in text
            for word in (
                "sunt",
                "este",
                "pentru",
                "care",
            )
        ):
            return "ro"

        if any(
            word in text
            for word in (
                "ist",
                "haben",
                "können",
                "bitte",
            )
        ):
            return "de"

        if any(
            word in text
            for word in (
                "это",
                "что",
                "как",
                "для",
            )
        ):
            return "ru"

        return "en"

    def is_delivery_failure(self, subject, body):
        text = f"{subject} {body}".lower()

        return any(
            marker in text
            for marker in self.delivery_failure_markers
        )

    def is_automated_email(self, subject, body, sender):
        text = (
            f"{subject} {body} {sender}"
        ).lower()

        return any(
            marker in text
            for marker in self.automated_markers
        )

    def is_spam(self, subject, body):
        text = f"{subject} {body}".lower()

        return any(
            marker in text
            for marker in self.spam_markers
        )

    def is_promotion(self, subject, body):
        text = f"{subject} {body}".lower()

        return any(
            marker in text
            for marker in self.promotion_markers
        )

    def categorize_email(
        self,
        subject,
        body,
        sender="",
    ):
        text = f"{subject} {body}".lower()

        if self.is_delivery_failure(
            subject,
            body,
        ):
            return "delivery_failure"

        if self.is_spam(
            subject,
            body,
        ):
            return "spam"

        if self.is_automated_email(
            subject,
            body,
            sender,
        ):
            return "automated"

        if self.is_promotion(
            subject,
            body,
        ):
            return "promotion"

        scores = {
            name: sum(
                keyword in text
                for keyword in words
            )
            for name, words in self.categories.items()
        }

        if not scores:
            return "general"

        highest = max(
            scores.values()
        )

        if highest == 0:
            return "general"

        return max(
            scores,
            key=scores.get,
        )

    def determine_urgency(
        self,
        subject,
        body,
        category,
    ):
        text = f"{subject} {body}".lower()

        if category in (
            "promotion",
            "spam",
            "automated",
            "delivery_failure",
        ):
            return "low"

        markers = (
            "urgent",
            "asap",
            "immediately",
            "emergency",
            "!",
            "broken",
        )

        count = sum(
            marker in text
            for marker in markers
        )

        if count >= 2:
            return "high"

        if category in (
            "complaint",
            "support",
        ):
            return "high"

        if "important" in text:
            return "medium"

        return "low"

    def process_email(self, email):
        subject = email.get(
            "subject",
            "",
        )

        body = email.get(
            "body",
            "",
        )

        sender = email.get(
            "sender",
            "",
        )

        category = self.categorize_email(
            subject,
            body,
            sender,
        )

        urgency = self.determine_urgency(
            subject,
            body,
            category,
        )

        safe_categories_for_reply = (
            "sales",
            "inquiry",
            "general",
        )

        should_reply = (
            category
            in safe_categories_for_reply
            and urgency != "high"
        )

        return {
            "category": category,
            "language": self.detect_language(
                f"{subject} {body}"
            ),
            "urgency": urgency,
            "should_auto_reply": should_reply,
        }

    def update_email_db(
        self,
        message_id,
        decision,
    ):
        if decision["should_auto_reply"]:
            action = "auto_reply"

        elif decision["category"] == "promotion":
            action = "ignored_promotion"

        elif decision["category"] == "spam":
            action = "ignored_spam"

        elif decision["category"] == "automated":
            action = "ignored_automated"

        elif decision["category"] == "delivery_failure":
            action = "ignored_delivery_failure"

        else:
            action = "human_review"

        requires_human = int(
            action == "human_review"
        )

        if action == "human_review":
            human_review_status = "pending"
        else:
            human_review_status = None

        conn = get_connection()

        try:
            conn.execute(
                """
                UPDATE emails
                SET
                    status = 'processed',
                    decision_action = ?,
                    decision_reason = ?,
                    decision_urgency = ?,
                    decision_intent = ?,
                    requires_human = ?,
                    human_review_status = ?
                WHERE message_id = ?
                  AND (
                        ? IS NULL
                        OR account_id = ?
                  )
                """,
                (
                    action,
                    f"Category: {decision['category']}",
                    decision["urgency"],
                    decision["category"],
                    requires_human,
                    human_review_status,
                    message_id,
                    self.account_id,
                    self.account_id,
                ),
            )

            conn.commit()

        finally:
            conn.close()


def main():
    raw_account_id = os.environ.get("PLATREMO_GMAIL_ACCOUNT_ID", "").strip()
    raw_workspace_id = os.environ.get("PLATREMO_WORKSPACE_ID", "").strip()
    if not raw_account_id.isdigit() or not raw_workspace_id.isdigit():
        raise RuntimeError("PlatRemo runtime Gmail account context is required.")

    account_id = int(raw_account_id)
    workspace_id = int(raw_workspace_id)
    account = get_gmail_account(account_id, workspace_id)
    if not account or account.get("status") != "connected":
        raise RuntimeError("Selected Gmail account is not connected to the active workspace.")

    agent = SmartEmailAgent(account_id=account_id)

    conn = get_connection()

    if account_id is None:
        raise RuntimeError("A Gmail account must be selected before processing email.")

    if account_id is None:
        emails = conn.execute(
            """
            SELECT message_id, subject, sender, body
            FROM emails
            WHERE status NOT IN ('processed', 'sent')
              AND message_type = 'email'
            LIMIT 25
            """
        ).fetchall()
    else:
        emails = conn.execute(
            """
            SELECT message_id, subject, sender, body
            FROM emails
            WHERE status NOT IN ('processed', 'sent')
              AND message_type = 'email'
              AND account_id = ?
            LIMIT 25
            """,
            (account_id,),
        ).fetchall()

    conn.close()

    print(
        f"Smart Email Agent: "
        f"{len(emails)} email(s) waiting for processing."
    )

    processed_count = 0
    failed_count = 0

    for row in emails:
        message_id = row["message_id"]
        subject = row["subject"] or ""
        sender = row["sender"] or ""
        body = row["body"] or ""

        try:
            decision = agent.process_email(
                {
                    "subject": subject,
                    "sender": sender,
                    "body": body,
                }
            )

            agent.update_email_db(
                message_id,
                decision,
            )

            processed_count += 1

            print(
                f"Processed: {sender} | "
                f"{subject[:50]} | "
                f"{decision['category']} / "
                f"{decision['urgency']} / "
                f"auto_reply="
                f"{decision['should_auto_reply']}"
            )

        except Exception as exc:
            failed_count += 1

            print(
                f"Failed to process email "
                f"{message_id}: {exc}"
            )

    print(
        "Smart Email Agent complete. "
        f"Processed {processed_count} email(s), "
        f"failed {failed_count}."
    )


if __name__ == "__main__":
    main()
