"""SQLite database helpers for the AI email agent."""

import os
import sqlite3
from pathlib import Path
from typing import Optional

from src.email_models import Email


BASE_DIR = Path(__file__).resolve().parent.parent


def get_db_path() -> Path:
    """Return the database path from the environment or project root."""

    configured_path = os.environ.get("DB_PATH")

    if configured_path:
        return Path(
            configured_path
        ).expanduser()

    return (
        BASE_DIR / "emails.db"
    )


def get_connection() -> sqlite3.Connection:
    """Create a SQLite connection with Row access enabled."""

    db_path = get_db_path()

    db_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    conn = sqlite3.connect(
        str(db_path)
    )

    conn.row_factory = sqlite3.Row

    return conn


def _ensure_column(
    conn: sqlite3.Connection,
    column_name: str,
    column_definition: str,
) -> None:
    """Add a missing database column without affecting existing data."""

    columns = conn.execute(
        "PRAGMA table_info(emails)"
    ).fetchall()

    existing_columns = {
        column[1]
        for column in columns
    }

    if column_name not in existing_columns:
        conn.execute(
            f"ALTER TABLE emails "
            f"ADD COLUMN {column_name} "
            f"{column_definition}"
        )


def init_email_db() -> None:
    """Create the email database and required indexes."""

    conn = get_connection()

    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS emails (
                message_id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                attachments TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,

                decision_action TEXT,
                decision_reason TEXT,
                decision_intent TEXT,
                decision_urgency TEXT,

                requires_human INTEGER DEFAULT 0,
                human_review_status TEXT,
                human_review_note TEXT,
                reviewed_at TEXT,

                message_type TEXT DEFAULT 'email',

                urgent_notified_at TEXT,

                email_category TEXT DEFAULT 'normal'
            )
            """
        )

        # --------------------------------------------------------------
        # INDEXES
        # --------------------------------------------------------------

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_thread_id
            ON emails(thread_id)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_status
            ON emails(status)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_message_type
            ON emails(message_type)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_category
            ON emails(email_category)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_human_review
            ON emails(
                requires_human,
                human_review_status
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_email_decision_action
            ON emails(decision_action)
            """
        )

        # --------------------------------------------------------------
        # MIGRATION SUPPORT
        # --------------------------------------------------------------

        required_columns = {
            "decision_action": "TEXT",
            "decision_reason": "TEXT",
            "decision_intent": "TEXT",
            "decision_urgency": "TEXT",
            "requires_human": "INTEGER DEFAULT 0",
            "human_review_status": "TEXT",
            "human_review_note": "TEXT",
            "reviewed_at": "TEXT",
            "message_type": (
                "TEXT DEFAULT 'email'"
            ),
            "urgent_notified_at": "TEXT",
            "email_category": (
                "TEXT DEFAULT 'normal'"
            ),
        }

        for (
            column_name,
            column_definition,
        ) in required_columns.items():

            _ensure_column(
                conn,
                column_name,
                column_definition,
            )

        conn.commit()

    finally:
        conn.close()


def save_email(
    email: Email,
    status: str = "new",
) -> None:
    """
    Save a Gmail message.

    Existing messages are ignored so repeated Gmail syncs
    do not overwrite decisions, review status, or replies.
    """

    init_email_db()

    conn = get_connection()

    try:
        timestamp = (
            email.timestamp.isoformat()
            if hasattr(
                email.timestamp,
                "isoformat",
            )
            else str(
                email.timestamp or ""
            )
        )

        attachments = ",".join(
            str(item)
            for item in (
                email.attachments
                or []
            )
        )

        conn.execute(
            """
            INSERT OR IGNORE INTO emails (
                message_id,
                thread_id,
                sender,
                recipient,
                subject,
                body,
                timestamp,
                attachments,
                status,
                message_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email.message_id,
                email.thread_id,
                email.sender or "",
                email.recipient or "",
                email.subject or "",
                email.body or "",
                timestamp,
                attachments,
                status or "new",
                "email",
            ),
        )

        conn.commit()

    finally:
        conn.close()


def get_email(
    message_id: str,
) -> Optional[dict]:
    """Return one email as a dictionary."""

    if not message_id:
        return None

    init_email_db()

    conn = get_connection()

    try:
        row = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE message_id = ?
            """,
            (message_id,),
        ).fetchone()

        if row:
            return dict(row)

        return None

    finally:
        conn.close()


def get_emails(
    status: str = None,
    limit: int = 100,
) -> list[dict]:
    """Return emails, optionally filtered by status."""

    init_email_db()

    if limit <= 0:
        return []

    conn = get_connection()

    try:
        if status:
            rows = conn.execute(
                """
                SELECT *
                FROM emails
                WHERE status = ?
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (
                    status,
                    limit,
                ),
            ).fetchall()

        else:
            rows = conn.execute(
                """
                SELECT *
                FROM emails
                ORDER BY timestamp DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def update_email_status(
    message_id: str,
    status: str,
) -> bool:
    """Update the processing status of an email."""

    if not message_id:
        return False

    init_email_db()

    conn = get_connection()

    try:
        cursor = conn.execute(
            """
            UPDATE emails
            SET status = ?
            WHERE message_id = ?
            """,
            (
                status,
                message_id,
            ),
        )

        conn.commit()

        return cursor.rowcount > 0

    finally:
        conn.close()


def mark_human_review(
    message_id: str,
    note: str = None,
) -> bool:
    """Mark an email as waiting for human review."""

    if not message_id:
        return False

    init_email_db()

    conn = get_connection()

    try:
        cursor = conn.execute(
            """
            UPDATE emails
            SET
                requires_human = 1,
                human_review_status = 'pending',
                human_review_note = ?
            WHERE message_id = ?
            """,
            (
                note,
                message_id,
            ),
        )

        conn.commit()

        return cursor.rowcount > 0

    finally:
        conn.close()


def resolve_human_review(
    message_id: str,
    note: str = None,
) -> bool:
    """Mark a human-review item as resolved."""

    if not message_id:
        return False

    init_email_db()

    conn = get_connection()

    try:
        cursor = conn.execute(
            """
            UPDATE emails
            SET
                human_review_status = 'resolved',
                human_review_note = ?,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
            """,
            (
                note,
                message_id,
            ),
        )

        conn.commit()

        return cursor.rowcount > 0

    finally:
        conn.close()


def get_human_review_queue(
    limit: int = 100,
) -> list[dict]:
    """Return emails currently waiting for human review."""

    init_email_db()

    if limit <= 0:
        return []

    conn = get_connection()

    try:
        rows = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE
                requires_human = 1
                AND human_review_status = 'pending'
            ORDER BY
                CASE
                    WHEN decision_urgency = 'high'
                    THEN 0
                    WHEN decision_urgency = 'medium'
                    THEN 1
                    ELSE 2
                END,
                timestamp ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


if __name__ == "__main__":
    init_email_db()

    print(
        "Email database initialized successfully."
    )

    print(
        f"Database path: {get_db_path()}"
    )
