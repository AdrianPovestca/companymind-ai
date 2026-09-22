"""
SQLite database layer for the email agent.

Responsibilities:
- Create and maintain the emails database
- Store incoming Gmail messages
- Prevent duplicate Gmail messages
- Store processing / decision metadata
- Store human-review information
- Store outgoing replies
- Provide statistics and history queries
- Respect DB_PATH when configured
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.email_models import Email


# ================================================================
# PATHS
# ================================================================

BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULT_DB_PATH = BASE_DIR / "emails.db"


def get_db_path() -> Path:
    """
    Return the configured SQLite database path.

    DB_PATH can be either:
    - an absolute path
    - a relative path, resolved from the project root
    """

    configured_path = os.getenv(
        "DB_PATH",
        "",
    ).strip()

    if not configured_path:
        return DEFAULT_DB_PATH

    path = Path(
        configured_path
    )

    if not path.is_absolute():
        path = BASE_DIR / path

    return path


# ================================================================
# CONNECTION
# ================================================================

def get_connection() -> sqlite3.Connection:
    """
    Create a SQLite connection.

    Row factory allows callers to access columns by name.
    Foreign keys are enabled for every connection.
    """

    db_path = get_db_path()

    db_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    connection = sqlite3.connect(
        str(db_path),
        timeout=30,
        check_same_thread=False,
    )

    connection.row_factory = sqlite3.Row

    connection.execute(
        "PRAGMA foreign_keys = ON"
    )

    connection.execute(
        "PRAGMA busy_timeout = 30000"
    )

    return connection


# ================================================================
# SCHEMA HELPERS
# ================================================================

def _table_exists(
    conn: sqlite3.Connection,
    table_name: str,
) -> bool:
    row = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        """,
        (table_name,),
    ).fetchone()

    return row is not None


def _column_exists(
    conn: sqlite3.Connection,
    table_name: str,
    column_name: str,
) -> bool:
    rows = conn.execute(
        f"PRAGMA table_info({table_name})"
    ).fetchall()

    return any(
        row["name"] == column_name
        for row in rows
    )


def _ensure_column(
    conn: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    """
    Add a missing column without destroying existing data.
    """

    if not _column_exists(
        conn,
        table_name,
        column_name,
    ):
        conn.execute(
            f"""
            ALTER TABLE {table_name}
            ADD COLUMN {column_name}
            {column_definition}
            """
        )


# ================================================================
# DATABASE INITIALIZATION
# ================================================================

def init_email_db() -> None:
    """
    Create the email database and upgrade an existing database
    without deleting existing messages.
    """

    conn = get_connection()

    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS emails (
                id INTEGER PRIMARY KEY AUTOINCREMENT,

                message_id TEXT UNIQUE,

                account_id INTEGER,

                workspace_id INTEGER,

                thread_id TEXT,

                sender TEXT,

                recipient TEXT,

                subject TEXT,

                body TEXT,

                timestamp TEXT,

                attachments TEXT,

                status TEXT DEFAULT 'new',

                created_at TEXT
                    DEFAULT CURRENT_TIMESTAMP,

                decision_action TEXT,

                decision_reason TEXT,

                decision_intent TEXT,

                decision_urgency TEXT,

                requires_human INTEGER
                    DEFAULT 0,

                human_review_status TEXT,

                human_review_note TEXT,

                reviewed_at TEXT,

                message_type TEXT
                    DEFAULT 'email'
            )
            """
        )

        # --------------------------------------------------------
        # Upgrade databases created by older versions.
        # --------------------------------------------------------

        required_columns = {
            "message_id": "TEXT",
            "account_id": "INTEGER",
            "workspace_id": "INTEGER",
            "thread_id": "TEXT",
            "sender": "TEXT",
            "recipient": "TEXT",
            "subject": "TEXT",
            "body": "TEXT",
            "timestamp": "TEXT",
            "attachments": "TEXT",
            "status": "TEXT DEFAULT 'new'",
            "created_at": "TEXT",
            "decision_action": "TEXT",
            "decision_reason": "TEXT",
            "decision_intent": "TEXT",
            "decision_urgency": "TEXT",
            "requires_human": "INTEGER DEFAULT 0",
            "human_review_status": "TEXT",
            "human_review_note": "TEXT",
            "reviewed_at": "TEXT",
            "message_type": "TEXT DEFAULT 'email'",
        }

        for column_name, definition in required_columns.items():
            _ensure_column(
                conn,
                "emails",
                column_name,
                definition,
            )

        # --------------------------------------------------------
        # Indexes
        # --------------------------------------------------------

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_message_id
            ON emails(message_id)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_thread_id
            ON emails(thread_id)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_status
            ON emails(status)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_message_type
            ON emails(message_type)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_timestamp
            ON emails(timestamp)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_emails_category
            ON emails(decision_intent)
            """
        )

        conn.commit()

    finally:
        conn.close()


# ================================================================
# EMAIL SAVE
# ================================================================

def save_email(
    email: Email,
    status: str = "new",
    account_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
) -> None:
    """
    Save an incoming Gmail email.

    Existing Gmail message IDs are ignored.
    This makes repeated synchronization safe.
    """

    init_email_db()

    conn = get_connection()

    try:
        timestamp = email.timestamp

        if timestamp is None:
            timestamp_value = ""

        elif hasattr(
            timestamp,
            "isoformat",
        ):
            timestamp_value = timestamp.isoformat()

        else:
            timestamp_value = str(
                timestamp
            )

        attachments = ",".join(
            str(item)
            for item in (
                email.attachments or []
            )
        )

        conn.execute(
            """
            INSERT OR IGNORE INTO emails (
                message_id,
                account_id,
                workspace_id,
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
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email.message_id,
                account_id,
                workspace_id,
                email.thread_id,
                email.sender,
                email.recipient,
                email.subject,
                email.body,
                timestamp_value,
                attachments,
                status,
                "email",
            ),
        )

        conn.commit()

    finally:
        conn.close()


# ================================================================
# SCOPING HELPERS
# ================================================================

def _account_scope(account_ids: Optional[List[int]]) -> tuple[str, tuple[int, ...]]:
    """Build a safe account_id filter for workspace-scoped queries."""
    if not account_ids:
        return "1 = 0", ()
    ids = tuple(sorted({int(value) for value in account_ids}))
    placeholders = ", ".join("?" for _ in ids)
    return f"account_id IN ({placeholders})", ids

# ================================================================
# EMAIL LOOKUP
# ================================================================

def get_email(
    message_id: str,
    account_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """
    Return one email by Gmail message ID.
    """

    init_email_db()

    conn = get_connection()

    try:
        row = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE message_id = ?
              AND (? IS NULL OR account_id = ?)
            LIMIT 1
            """,
            (message_id, account_id, account_id),
        ).fetchone()

        if row is None:
            return None

        return dict(row)

    finally:
        conn.close()


# ================================================================
# EMAIL STATUS
# ================================================================

def update_email_status(
    message_id: str,
    status: str,
    account_id: Optional[int] = None,
) -> None:
    """
    Update processing status.
    """

    init_email_db()

    conn = get_connection()

    try:
        conn.execute(
            """
            UPDATE emails
            SET status = ?
            WHERE message_id = ?
              AND (? IS NULL OR account_id = ?)
            """,
            (
                status,
                message_id,
                account_id,
                account_id,
            ),
        )

        conn.commit()

    finally:
        conn.close()


# ================================================================
# DECISION METADATA
# ================================================================

def save_decision_metadata(
    message_id: str,
    action: str,
    reason: str,
    intent: str,
    urgency: str,
    requires_human: bool,
    account_id: Optional[int] = None,
) -> None:
    """
    Store the AI decision for an email.
    """

    init_email_db()

    conn = get_connection()

    try:
        human_review_status = (
            "pending"
            if requires_human
            else None
        )

        conn.execute(
            """
            UPDATE emails
            SET
                decision_action = ?,
                decision_reason = ?,
                decision_intent = ?,
                decision_urgency = ?,
                requires_human = ?,
                human_review_status = ?
            WHERE message_id = ?
              AND (? IS NULL OR account_id = ?)
            """,
            (
                action,
                reason,
                intent,
                urgency,
                1 if requires_human else 0,
                human_review_status,
                message_id,
                account_id,
                account_id,
            ),
        )

        conn.commit()

    finally:
        conn.close()


def get_decision_metadata(
    message_id: str,
    account_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Return decision metadata for a workspace-scoped email."""
    init_email_db()
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT
                decision_action,
                decision_reason,
                decision_intent,
                decision_urgency,
                requires_human,
                human_review_status,
                human_review_note,
                reviewed_at
            FROM emails
            WHERE message_id = ?
              AND (? IS NULL OR account_id = ?)
            LIMIT 1
            """,
            (message_id, account_id, account_id),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ================================================================
# HUMAN REVIEW
# ================================================================

def update_human_review(
    message_id: str,
    status: str,
    note: Optional[str] = None,
    account_id: Optional[int] = None,
) -> None:
    """
    Update human-review status and note.
    """

    init_email_db()

    conn = get_connection()

    try:
        conn.execute(
            """
            UPDATE emails
            SET
                human_review_status = ?,
                human_review_note = ?,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
              AND (? IS NULL OR account_id = ?)
            """,
            (
                status,
                note,
                message_id,
                account_id,
                account_id,
            ),
        )

        conn.commit()

    finally:
        conn.close()


def get_human_review_queue(
    limit: int = 100,
    account_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Return emails currently waiting for human review.
    """

    init_email_db()

    conn = get_connection()

    try:
        scope_sql, scope_params = _account_scope(account_ids)
        rows = conn.execute(
            f"""
            SELECT *
            FROM emails
            WHERE {scope_sql}
              AND requires_human = 1
              AND (
                    human_review_status = 'pending'
                    OR human_review_status IS NULL
              )
            ORDER BY
                COALESCE(
                    NULLIF(timestamp, ''),
                    created_at
                ) DESC
            LIMIT ?
            """,
            scope_params + (
                max(
                    1,
                    int(limit),
                ),
            ),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def review_email(
    message_id: str,
    review_status: str,
    note: Optional[str] = None,
    account_id: Optional[int] = None,
) -> None:
    """Compatibility wrapper for resolving human review."""
    update_human_review(
        message_id=message_id,
        status=review_status,
        note=note,
        account_id=account_id,
    )


# ================================================================
# EMAIL HISTORY
# ================================================================

def get_email_history(
    limit: int = 500,
    offset: int = 0,
    account_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Return email history ordered newest first.
    """

    init_email_db()

    conn = get_connection()

    try:
        scope_sql, scope_params = _account_scope(account_ids)
        rows = conn.execute(
            f"""
            SELECT *
            FROM emails
            WHERE {scope_sql}
            ORDER BY
                CASE
                    WHEN timestamp IS NULL
                         OR timestamp = ''
                    THEN created_at
                    ELSE timestamp
                END DESC,
                id DESC
            LIMIT ?
            OFFSET ?
            """,
            scope_params + (
                max(
                    1,
                    int(limit),
                ),
                max(
                    0,
                    int(offset),
                ),
            ),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


# ================================================================
# PROCESSED EMAILS
# ================================================================

def get_processed_emails(
    limit: int = 100,
    account_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Return processed emails for the dashboard.
    """

    init_email_db()

    conn = get_connection()

    try:
        scope_sql, scope_params = _account_scope(account_ids)
        rows = conn.execute(
            f"""
            SELECT *
            FROM emails
            WHERE {scope_sql}
              AND status = 'processed'
            ORDER BY
                COALESCE(
                    NULLIF(timestamp, ''),
                    created_at
                ) DESC,
                id DESC
            LIMIT ?
            """,
            scope_params + (
                max(
                    1,
                    int(limit),
                ),
            ),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


# ================================================================
# DASHBOARD STATS
# ================================================================

def get_email_stats(account_ids: Optional[List[int]] = None) -> Dict[str, int]:
    """
    Return the main dashboard email statistics.
    """

    init_email_db()

    conn = get_connection()

    try:
        scope_sql, scope_params = _account_scope(account_ids)

        total = conn.execute(
            f"SELECT COUNT(*) FROM emails WHERE {scope_sql}",
            scope_params,
        ).fetchone()[0]

        processed = conn.execute(
            f"SELECT COUNT(*) FROM emails WHERE {scope_sql} AND status = 'processed'",
            scope_params,
        ).fetchone()[0]

        sent = conn.execute(
            f"SELECT COUNT(*) FROM emails WHERE {scope_sql} AND (status = 'sent' OR message_type = 'reply')",
            scope_params,
        ).fetchone()[0]

        human_review = conn.execute(
            f"SELECT COUNT(*) FROM emails WHERE {scope_sql} AND requires_human = 1 AND (human_review_status = 'pending' OR human_review_status IS NULL)",
            scope_params,
        ).fetchone()[0]

        urgent = conn.execute(
            f"SELECT COUNT(*) FROM emails WHERE {scope_sql} AND LOWER(COALESCE(decision_urgency, '')) = 'high'",
            scope_params,
        ).fetchone()[0]

        return {
            "total": int(total or 0),
            "processed": int(processed or 0),
            "sent": int(sent or 0),
            "human_review": int(
                human_review or 0
            ),
            "urgent": int(
                urgent or 0
            ),
        }

    finally:
        conn.close()


# ================================================================
# HISTORY STATS
# ================================================================

def get_history_stats(account_ids: Optional[List[int]] = None) -> Dict[str, int]:
    """Return category statistics for the workspace's Gmail accounts."""

    init_email_db()
    conn = get_connection()

    try:
        scope_sql, scope_params = _account_scope(account_ids)

        def count_where(condition: str) -> int:
            row = conn.execute(
                f"SELECT COUNT(*) FROM emails WHERE {scope_sql} AND ({condition})",
                scope_params,
            ).fetchone()
            return int(row[0] or 0)

        return {
            "total": count_where("1 = 1"),
            "auto_replies": count_where(
                "LOWER(COALESCE(decision_action, '')) IN ('auto_reply', 'auto_reply_sent', 'reply')"
            ),
            "human_reviews": count_where("requires_human = 1"),
            "promotions": count_where(
                "LOWER(COALESCE(decision_intent, '')) = 'promotion' "
                "OR LOWER(COALESCE(decision_action, '')) IN ('ignored_promotion', 'ignore_promotion')"
            ),
            "spam": count_where(
                "LOWER(COALESCE(decision_intent, '')) = 'spam'"
            ),
        }

    finally:
        conn.close()


# ================================================================
# GENERIC HISTORY QUERY
# ================================================================

def get_all_emails(
    limit: int = 500,
    offset: int = 0,
    account_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Compatibility helper used by dashboard code.
    """

    return get_email_history(
        limit=limit,
        offset=offset,
        account_ids=account_ids,
    )


# ================================================================
# DATABASE COUNT
# ================================================================

def get_email_count() -> int:
    """
    Return the total number of stored emails.
    """

    init_email_db()

    conn = get_connection()

    try:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM emails
            """
        ).fetchone()

        return int(
            row[0] or 0
        )

    finally:
        conn.close()


# ================================================================
# OUTGOING REPLIES
# ================================================================

def save_outgoing_reply(
    message_id: str,
    thread_id: Optional[str],
    sender: str,
    recipient: str,
    subject: str,
    body: str,
    timestamp: Optional[str] = None,
    account_id: Optional[int] = None,
) -> None:
    """
    Store an outgoing email/reply in the same history table.

    message_id is used as the unique Gmail identifier.
    """

    init_email_db()

    conn = get_connection()

    try:
        timestamp_value = (
            timestamp
            if timestamp is not None
            else ""
        )

        conn.execute(
            """
            INSERT OR IGNORE INTO emails (
                message_id,
                account_id,
                thread_id,
                sender,
                recipient,
                subject,
                body,
                timestamp,
                attachments,
                status,
                message_type,
                decision_action
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                account_id,
                thread_id or "",
                sender,
                recipient,
                subject,
                body,
                timestamp_value,
                "",
                "sent",
                "reply",
                "auto_reply_sent",
            ),
        )

        conn.commit()

    finally:
        conn.close()


def save_reply(
    message_id: str,
    thread_id: Optional[str],
    recipient: str,
    subject: str,
    body: str,
    account_id: Optional[int] = None,
    sender: str = "",
    timestamp: Optional[str] = None,
) -> None:
    """Compatibility wrapper for storing an outgoing reply with account ownership."""
    save_outgoing_reply(
        message_id=message_id,
        thread_id=thread_id,
        sender=sender,
        recipient=recipient,
        subject=subject,
        body=body,
        timestamp=timestamp,
        account_id=account_id,
    )


def get_replies_for_thread(
    thread_id: str,
    account_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Return outgoing replies for one Gmail account/thread."""
    if not thread_id:
        return []

    init_email_db()
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE thread_id = ?
              AND message_type = 'reply'
              AND (? IS NULL OR account_id = ?)
            ORDER BY
                COALESCE(NULLIF(timestamp, ''), created_at) ASC,
                id ASC
            """,
            (thread_id, account_id, account_id),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


# ================================================================
# THREAD HELPERS
# ================================================================

def get_thread_messages(
    thread_id: str,
    account_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Return all messages from one Gmail thread.
    """

    if not thread_id:
        return []

    init_email_db()

    conn = get_connection()

    try:
        rows = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE thread_id = ?
              AND (? IS NULL OR account_id = ?)
            ORDER BY
                CASE
                    WHEN timestamp IS NULL
                         OR timestamp = ''
                    THEN created_at
                    ELSE timestamp
                END ASC,
                id ASC
            """,
            (
                thread_id,
                account_id,
                account_id,
            ),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()
