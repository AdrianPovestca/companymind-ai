"""Send urgent email notifications via Telegram."""

import html
import json
import os
from urllib import error, request

from src.email_database import (
    get_connection,
    init_email_db,
)
from src.gmail_accounts import get_gmail_account


TELEGRAM_API_BASE = (
    "https://api.telegram.org/bot"
)


def ensure_notification_column() -> None:
    """Ensure the database has the urgent notification tracking column."""

    init_email_db()

    conn = get_connection()

    try:
        columns = conn.execute(
            "PRAGMA table_info(emails)"
        ).fetchall()

        column_names = {
            row["name"] if hasattr(row, "keys") else row[1]
            for row in columns
        }

        if "urgent_notified_at" not in column_names:
            conn.execute(
                """
                ALTER TABLE emails
                ADD COLUMN urgent_notified_at TEXT
                """
            )

            conn.commit()

            print(
                "Added missing column: "
                "urgent_notified_at"
            )

    finally:
        conn.close()


def send_telegram_notification(
    title: str,
    message: str,
) -> bool:
    """Send a notification through the Telegram Bot API."""

    token = os.environ.get(
        "TELEGRAM_BOT_TOKEN"
    )

    chat_id = os.environ.get(
        "TELEGRAM_CHAT_ID"
    )

    if not token or not chat_id:
        print(
            "Telegram credentials not set."
        )
        return False

    url = (
        f"{TELEGRAM_API_BASE}"
        f"{token}/sendMessage"
    )

    payload = {
        "chat_id": chat_id,
        "text": (
            f"<b>{title}</b>\n\n"
            f"{message}"
        ),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    try:
        data = json.dumps(
            payload
        ).encode("utf-8")

        http_request = request.Request(
            url,
            data=data,
            headers={
                "Content-Type": (
                    "application/json"
                )
            },
            method="POST",
        )

        with request.urlopen(
            http_request,
            timeout=15,
        ) as response:

            response_body = (
                response.read()
                .decode("utf-8")
            )

            if response.status != 200:
                print(
                    "Telegram API returned "
                    f"HTTP {response.status}"
                )
                return False

            try:
                result = json.loads(
                    response_body
                )
            except json.JSONDecodeError:
                print(
                    "Telegram returned "
                    "invalid JSON."
                )
                return False

            if not result.get(
                "ok",
                False,
            ):
                print(
                    "Telegram API rejected "
                    "the notification: "
                    f"{result}"
                )
                return False

            return True

    except error.HTTPError as exc:
        try:
            error_body = (
                exc.read()
                .decode("utf-8")
            )
        except Exception:
            error_body = ""

        print(
            "Telegram HTTP error "
            f"{exc.code}: {error_body}"
        )

        return False

    except error.URLError as exc:
        print(
            "Telegram connection failed: "
            f"{exc.reason}"
        )
        return False

    except Exception as exc:
        print(
            "Telegram notification failed: "
            f"{exc}"
        )
        return False


def send_event_notification(
    title: str,
    message: str,
) -> bool:
    """Send a non-urgent product event to the configured Telegram inbox."""
    enabled = os.environ.get(
        "TELEGRAM_EVENT_NOTIFICATIONS",
        "true",
    ).strip().lower()

    if enabled in {"0", "false", "no", "off"}:
        return False

    return send_telegram_notification(
        title,
        message,
    )


def check_and_notify() -> int:
    """
    Find urgent emails waiting for human review
    and send Telegram notifications.
    """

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

    # The current email database schema did not originally
    # include this tracking column. Create it automatically
    # if this is the first notification run.
    ensure_notification_column()

    conn = get_connection()

    try:
        rows = conn.execute(
            """
            SELECT
                message_id,
                sender,
                subject
            FROM emails
            WHERE
                decision_urgency = 'high'
                AND decision_action = 'human_review'
                AND status = 'processed'
                AND urgent_notified_at IS NULL
                AND (? IS NULL OR account_id = ?)
            ORDER BY created_at DESC
            LIMIT 20
            """,
            (account_id, account_id),
        ).fetchall()

    finally:
        conn.close()

    if not rows:
        print(
            "No urgent email notifications pending."
        )
        return 0

    print(
        f"Found {len(rows)} urgent "
        "email notification(s)."
    )

    sent = 0

    for row in rows:
        message_id = row["message_id"]

        sender = (
            row["sender"]
            or "(unknown sender)"
        )

        subject = (
            row["subject"]
            or "(no subject)"
        )

        safe_sender = html.escape(
            str(sender)
        )

        safe_subject = html.escape(
            str(subject)
        )

        title = "🚨 URGENT EMAIL"

        message = (
            f"<b>From:</b> "
            f"{safe_sender}\n"
            f"<b>Subject:</b> "
            f"{safe_subject}\n\n"
            "<i>Needs immediate attention</i>"
        )

        print(
            "Sending urgent notification: "
            f"{subject} | {sender}"
        )

        if not send_telegram_notification(
            title,
            message,
        ):
            print(
                "Notification failed for "
                f"{message_id}. "
                "It will remain pending."
            )
            continue

        conn = get_connection()

        try:
            cursor = conn.execute(
                """
                UPDATE emails
                SET urgent_notified_at =
                    CURRENT_TIMESTAMP
                WHERE
                    message_id = ?
                    AND urgent_notified_at IS NULL
                    AND (? IS NULL OR account_id = ?)
                """,
                (message_id, account_id, account_id),
            )

            conn.commit()

            if cursor.rowcount > 0:
                sent += 1

                print(
                    "Urgent notification sent "
                    f"for {message_id}."
                )

        finally:
            conn.close()

    print(
        f"Urgent notifications sent: {sent}"
    )

    return sent


def main() -> int:
    """Run the urgent notification check."""

    return check_and_notify()


if __name__ == "__main__":
    raise SystemExit(
        main()
    )
