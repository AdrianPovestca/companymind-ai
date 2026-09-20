"""Database helpers for email campaigns."""

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import List, Optional


BASE_DIR = Path(__file__).resolve().parent.parent


def get_db_path() -> Path:
    """Return the SQLite database path."""

    configured_path = os.environ.get("DB_PATH")

    if configured_path:
        return Path(
            configured_path
        ).expanduser()

    return BASE_DIR / "emails.db"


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

    # Enforce foreign-key relationships.
    conn.execute("PRAGMA foreign_keys = ON")

    return conn


def init_campaign_db() -> None:
    """Create campaign tables and indexes."""

    conn = get_connection()

    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                sender_email TEXT NOT NULL,
                recipient_count INTEGER NOT NULL DEFAULT 0,
                speed_setting TEXT NOT NULL DEFAULT 'normal',
                scheduled_at TEXT,
                started_at TEXT,
                completed_at TEXT,
                status TEXT NOT NULL DEFAULT 'draft',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaign_recipients (
                id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                email TEXT NOT NULL,
                name TEXT,
                personalization_data TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                sent_at TEXT,
                error_message TEXT,
                FOREIGN KEY (campaign_id)
                    REFERENCES campaigns(id)
                    ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaign_logs (
                id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                event_type TEXT,
                message TEXT,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (campaign_id)
                    REFERENCES campaigns(id)
                    ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_status
            ON campaigns(status)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_scheduled
            ON campaigns(scheduled_at)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_recipients_campaign
            ON campaign_recipients(campaign_id)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_recipients_status
            ON campaign_recipients(status)
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_logs_campaign
            ON campaign_logs(campaign_id)
            """
        )

        conn.commit()

    finally:
        conn.close()


def create_campaign(
    campaign_id: str,
    name: str,
    subject: str,
    body: str,
    sender_email: str,
    recipient_count: int,
    speed_setting: str = "normal",
    scheduled_at: Optional[str] = None,
) -> bool:
    """Create a new campaign in draft status."""

    if not campaign_id:
        return False

    if not name or not subject or not body:
        return False

    if not sender_email:
        return False

    if recipient_count < 0:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        conn.execute(
            """
            INSERT INTO campaigns (
                id,
                name,
                subject,
                body,
                sender_email,
                recipient_count,
                speed_setting,
                scheduled_at,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'draft')
            """,
            (
                campaign_id,
                name,
                subject,
                body,
                sender_email,
                recipient_count,
                speed_setting or "normal",
                scheduled_at,
            ),
        )

        conn.commit()

        return True

    except sqlite3.IntegrityError as exc:
        print(
            f"Campaign creation failed: {exc}"
        )
        return False

    except Exception as exc:
        print(
            f"Error creating campaign: {exc}"
        )
        return False

    finally:
        conn.close()


def add_campaign_recipient(
    recipient_id: str,
    campaign_id: str,
    email: str,
    name: Optional[str] = None,
    personalization_data: Optional[str] = None,
) -> bool:
    """Add a recipient to an existing campaign."""

    if not recipient_id:
        return False

    if not campaign_id:
        return False

    if not email:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        campaign = conn.execute(
            """
            SELECT id
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        if not campaign:
            print(
                f"Campaign not found: {campaign_id}"
            )
            return False

        conn.execute(
            """
            INSERT INTO campaign_recipients (
                id,
                campaign_id,
                email,
                name,
                personalization_data,
                status
            )
            VALUES (?, ?, ?, ?, ?, 'pending')
            """,
            (
                recipient_id,
                campaign_id,
                email.strip(),
                name,
                personalization_data,
            ),
        )

        conn.commit()

        return True

    except sqlite3.IntegrityError as exc:
        print(
            f"Error adding recipient: {exc}"
        )
        return False

    except Exception as exc:
        print(
            f"Error adding recipient: {exc}"
        )
        return False

    finally:
        conn.close()


def get_campaign(
    campaign_id: str,
) -> Optional[dict]:
    """Return one campaign by ID."""

    if not campaign_id:
        return None

    init_campaign_db()

    conn = get_connection()

    try:
        row = conn.execute(
            """
            SELECT *
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        return (
            dict(row)
            if row
            else None
        )

    finally:
        conn.close()


def get_campaigns(
    status: Optional[str] = None,
    limit: int = 50,
) -> List[dict]:
    """Return campaigns, optionally filtered by status."""

    init_campaign_db()

    if limit <= 0:
        return []

    conn = get_connection()

    try:
        if status:
            rows = conn.execute(
                """
                SELECT *
                FROM campaigns
                WHERE status = ?
                ORDER BY created_at DESC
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
                FROM campaigns
                ORDER BY created_at DESC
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


def update_campaign_status(
    campaign_id: str,
    status: str,
) -> bool:
    """Update campaign status and relevant timestamps."""

    if not campaign_id or not status:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        if status == "started":
            cursor = conn.execute(
                """
                UPDATE campaigns
                SET
                    status = ?,
                    started_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    status,
                    campaign_id,
                ),
            )

        elif status == "completed":
            cursor = conn.execute(
                """
                UPDATE campaigns
                SET
                    status = ?,
                    completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    status,
                    campaign_id,
                ),
            )

        else:
            cursor = conn.execute(
                """
                UPDATE campaigns
                SET status = ?
                WHERE id = ?
                """,
                (
                    status,
                    campaign_id,
                ),
            )

        conn.commit()

        return cursor.rowcount > 0

    except Exception as exc:
        print(
            f"Error updating campaign: {exc}"
        )
        return False

    finally:
        conn.close()


def get_campaign_recipients(
    campaign_id: str,
    status: Optional[str] = None,
) -> List[dict]:
    """Return recipients belonging to a campaign."""

    if not campaign_id:
        return []

    init_campaign_db()

    conn = get_connection()

    try:
        if status:
            rows = conn.execute(
                """
                SELECT *
                FROM campaign_recipients
                WHERE
                    campaign_id = ?
                    AND status = ?
                ORDER BY rowid ASC
                """,
                (
                    campaign_id,
                    status,
                ),
            ).fetchall()

        else:
            rows = conn.execute(
                """
                SELECT *
                FROM campaign_recipients
                WHERE campaign_id = ?
                ORDER BY rowid ASC
                """,
                (campaign_id,),
            ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def update_recipient_status(
    recipient_id: str,
    status: str,
    error_message: Optional[str] = None,
) -> bool:
    """Update the status of a campaign recipient."""

    if not recipient_id or not status:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        if status == "sent":
            cursor = conn.execute(
                """
                UPDATE campaign_recipients
                SET
                    status = ?,
                    sent_at = CURRENT_TIMESTAMP,
                    error_message = NULL
                WHERE id = ?
                """,
                (
                    status,
                    recipient_id,
                ),
            )

        elif status == "failed":
            cursor = conn.execute(
                """
                UPDATE campaign_recipients
                SET
                    status = ?,
                    error_message = ?
                WHERE id = ?
                """,
                (
                    status,
                    error_message,
                    recipient_id,
                ),
            )

        else:
            cursor = conn.execute(
                """
                UPDATE campaign_recipients
                SET
                    status = ?
                WHERE id = ?
                """,
                (
                    status,
                    recipient_id,
                ),
            )

        conn.commit()

        return cursor.rowcount > 0

    except Exception as exc:
        print(
            f"Error updating recipient: {exc}"
        )
        return False

    finally:
        conn.close()


def get_campaign_stats(
    campaign_id: str,
) -> dict:
    """Return recipient statistics for a campaign."""

    if not campaign_id:
        return {
            "total": 0,
            "sent": 0,
            "failed": 0,
            "pending": 0,
        }

    init_campaign_db()

    conn = get_connection()

    try:
        total = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM campaign_recipients
            WHERE campaign_id = ?
            """,
            (campaign_id,),
        ).fetchone()["cnt"]

        sent = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'sent'
            """,
            (campaign_id,),
        ).fetchone()["cnt"]

        failed = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'failed'
            """,
            (campaign_id,),
        ).fetchone()["cnt"]

        pending = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'pending'
            """,
            (campaign_id,),
        ).fetchone()["cnt"]

        return {
            "total": total,
            "sent": sent,
            "failed": failed,
            "pending": pending,
        }

    finally:
        conn.close()


def add_campaign_log(
    log_id: str,
    campaign_id: str,
    event_type: str,
    message: str,
) -> bool:
    """Add an event to the campaign log."""

    if not log_id or not campaign_id:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        conn.execute(
            """
            INSERT INTO campaign_logs (
                id,
                campaign_id,
                event_type,
                message
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                log_id,
                campaign_id,
                event_type,
                message,
            ),
        )

        conn.commit()

        return True

    except Exception as exc:
        print(
            f"Error adding campaign log: {exc}"
        )
        return False

    finally:
        conn.close()


def get_campaign_logs(
    campaign_id: str,
    limit: int = 100,
) -> List[dict]:
    """Return recent logs for a campaign."""

    if not campaign_id or limit <= 0:
        return []

    init_campaign_db()

    conn = get_connection()

    try:
        rows = conn.execute(
            """
            SELECT *
            FROM campaign_logs
            WHERE campaign_id = ?
            ORDER BY timestamp DESC
            LIMIT ?
            """,
            (
                campaign_id,
                limit,
            ),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def update_campaign_recipient_count(
    campaign_id: str,
) -> bool:
    """Synchronize the campaign recipient_count field."""

    if not campaign_id:
        return False

    init_campaign_db()

    conn = get_connection()

    try:
        cursor = conn.execute(
            """
            UPDATE campaigns
            SET recipient_count = (
                SELECT COUNT(*)
                FROM campaign_recipients
                WHERE campaign_id = ?
            )
            WHERE id = ?
            """,
            (
                campaign_id,
                campaign_id,
            ),
        )

        conn.commit()

        return cursor.rowcount > 0

    except Exception as exc:
        print(
            f"Error updating recipient count: {exc}"
        )
        return False

    finally:
        conn.close()


if __name__ == "__main__":
    init_campaign_db()

    print(
        "Campaign database initialized successfully."
    )

    print(
        f"Database path: {get_db_path()}"
    )
