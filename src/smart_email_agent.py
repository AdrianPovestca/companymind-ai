"""Smart email classification and safe auto-reply decisions."""

from src.email_database import get_connection


class SmartEmailAgent:
    def __init__(self):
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

    def categorize_email(self, subject, body):
        text = f"{subject} {body}".lower()

        if any(
            marker in text
            for marker in self.promotion_markers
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

        highest = max(scores.values())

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

        if category == "promotion":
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

        category = self.categorize_email(
            subject,
            body,
        )

        urgency = self.determine_urgency(
            subject,
            body,
            category,
        )

        should_reply = (
            category != "promotion"
            and urgency != "high"
            and category not in (
                "complaint",
                "support",
                "billing",
            )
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
            """,
            (
                action,
                f"Category: {decision['category']}",
                decision["urgency"],
                decision["category"],
                requires_human,
                human_review_status,
                message_id,
            ),
        )

        conn.commit()
        conn.close()


def main():
    agent = SmartEmailAgent()

    conn = get_connection()

    emails = conn.execute(
        """
        SELECT
            message_id,
            subject,
            sender,
            body
        FROM emails
        WHERE status NOT IN ('processed', 'sent')
          AND message_type = 'email'
        LIMIT 25
        """
    ).fetchall()

    conn.close()

    print(
        f"Smart Email Agent: "
        f"{len(emails)} email(s) waiting for processing."
    )

    for row in emails:
        message_id = row["message_id"]
        subject = row["subject"]
        sender = row["sender"]
        body = row["body"]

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

        print(
            f"Processed: {sender} | "
            f"{subject[:50]} | "
            f"{decision['category']} / "
            f"{decision['urgency']} / "
            f"auto_reply="
            f"{decision['should_auto_reply']}"
        )


if __name__ == "__main__":
    main()
