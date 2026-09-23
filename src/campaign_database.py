"""
Database helpers for email campaigns.

This module is the single source of truth for campaign data.

Tables:
    campaigns
    campaign_recipients
    campaign_logs
    campaign_attachments

The module also contains a safe migration path from the older
single-table campaign schema used by the first dashboard version.
"""

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional


BASE_DIR = Path(__file__).resolve().parent.parent


# ============================================================
# DATABASE PATH
# ============================================================

def get_db_path() -> Path:
    """Return the configured SQLite database path."""

    configured_path = os.environ.get("DB_PATH")

    if configured_path:
        return Path(
            configured_path
        ).expanduser()

    return BASE_DIR / "emails.db"


def get_connection() -> sqlite3.Connection:
    """Create a SQLite connection with dictionary-like rows."""

    db_path = get_db_path()

    db_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    conn = sqlite3.connect(
        str(db_path)
    )

    conn.row_factory = sqlite3.Row

    conn.execute(
        "PRAGMA foreign_keys = ON"
    )

    return conn


# ============================================================
# SCHEMA HELPERS
# ============================================================

def _table_exists(
    conn: sqlite3.Connection,
    table_name: str,
) -> bool:
    """Return True when a table exists."""

    row = conn.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE
            type = 'table'
            AND name = ?
        """,
        (table_name,),
    ).fetchone()

    return row is not None


def _get_columns(
    conn: sqlite3.Connection,
    table_name: str,
) -> List[str]:
    """Return column names for a table."""

    rows = conn.execute(
        f"PRAGMA table_info({table_name})"
    ).fetchall()

    return [
        row["name"]
        for row in rows
    ]


def _is_legacy_campaign_table(
    conn: sqlite3.Connection,
) -> bool:
    """
    Detect the old campaign schema.

    The old dashboard stored recipients directly inside the
    campaigns table as JSON.
    """

    if not _table_exists(
        conn,
        "campaigns",
    ):
        return False

    columns = set(
        _get_columns(
            conn,
            "campaigns",
        )
    )

    legacy_columns = {
        "id",
        "name",
        "subject",
        "body",
        "recipients",
        "status",
        "created_at",
    }

    canonical_columns = {
        "sender_email",
        "recipient_count",
        "speed_setting",
        "scheduled_at",
        "started_at",
        "completed_at",
    }

    return (
        legacy_columns.issubset(columns)
        and not canonical_columns.intersection(
            columns
        )
    )


# ============================================================
# LEGACY MIGRATION
# ============================================================

def _migrate_legacy_campaigns(
    conn: sqlite3.Connection,
) -> None:
    """
    Migrate the old campaigns table into the normalized schema.

    The legacy table is renamed to campaigns_legacy_backup first,
    so no existing data is silently destroyed.
    """

    if not _is_legacy_campaign_table(
        conn
    ):
        return

    backup_name = "campaigns_legacy_backup"

    if _table_exists(
        conn,
        backup_name,
    ):
        suffix = uuid.uuid4().hex[:8]

        backup_name = (
            f"campaigns_legacy_backup_{suffix}"
        )

    print(
        "Legacy campaign database detected."
    )

    print(
        f"Migrating old campaigns table to {backup_name}..."
    )

    conn.execute(
        f"""
        ALTER TABLE campaigns
        RENAME TO {backup_name}
        """
    )

    conn.commit()

    rows = conn.execute(
        f"""
        SELECT
            id,
            name,
            subject,
            body,
            recipients,
            status,
            created_at
        FROM {backup_name}
        ORDER BY id ASC
        """
    ).fetchall()

    conn.execute(
        """
        CREATE TABLE campaigns (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            sender_email TEXT NOT NULL,
            workspace_id INTEGER,
            account_id INTEGER,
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

    migrated_campaigns = 0
    migrated_recipients = 0

    for row in rows:

        campaign_id = str(
            uuid.uuid4()
        )

        name = (
            str(row["name"] or "")
            .strip()
        )

        subject = (
            str(row["subject"] or "")
            .strip()
        )

        body = str(
            row["body"] or ""
        )

        legacy_status = (
            str(row["status"] or "draft")
            .strip()
            .lower()
        )

        if legacy_status not in {
            "draft",
            "scheduled",
            "started",
            "completed",
            "failed",
        }:
            legacy_status = "draft"

        conn.execute(
            """
            INSERT INTO campaigns (
                id,
                name,
                subject,
                body,
                sender_email,
                workspace_id,
                account_id,
                recipient_count,
                speed_setting,
                status,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                campaign_id,
                name or "Migrated Campaign",
                subject,
                body,
                "",
                None,
                None,
                len([]),
                "normal",
                legacy_status,
                row["created_at"],
            ),
        )

        migrated_campaigns += 1

        raw_recipients = row["recipients"]

        if not raw_recipients:
            continue

        try:
            recipients = json.loads(
                raw_recipients
            )

        except (
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ):
            print(
                "Could not parse legacy recipients "
                f"for campaign {row['id']}."
            )
            continue

        if not isinstance(
            recipients,
            list,
        ):
            continue

        for recipient in recipients:

            if not isinstance(
                recipient,
                dict,
            ):
                continue

            email = str(
                recipient.get(
                    "email",
                    "",
                )
                or ""
            ).strip()

            if not email:
                continue

            recipient_id = str(
                uuid.uuid4()
            )

            name = str(
                recipient.get(
                    "name",
                    "",
                )
                or ""
            ).strip()

            personalization_data = (
                recipient.get(
                    "personalization_data"
                )
            )

            if isinstance(
                personalization_data,
                dict,
            ):
                personalization_data = json.dumps(
                    personalization_data
                )

            elif personalization_data is not None:
                personalization_data = str(
                    personalization_data
                )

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
                    email,
                    name,
                    personalization_data,
                ),
            )

            migrated_recipients += 1

        conn.execute(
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

    print(
        "Campaign migration complete."
    )

    print(
        f"Migrated campaigns: {migrated_campaigns}"
    )

    print(
        f"Migrated recipients: {migrated_recipients}"
    )

    print(
        f"Legacy backup table: {backup_name}"
    )


# ============================================================
# RECIPIENT ID REPAIR
# ============================================================

def _repair_missing_recipient_ids(
    conn: sqlite3.Connection,
) -> None:
    """
    Repair campaign recipients that were created without IDs.
    """

    rows = conn.execute(
        """
        SELECT rowid AS row_id
        FROM campaign_recipients
        WHERE id IS NULL
        ORDER BY rowid ASC
        """
    ).fetchall()

    if not rows:
        return

    repaired = 0

    for row in rows:

        recipient_id = str(
            uuid.uuid4()
        )

        cursor = conn.execute(
            """
            UPDATE campaign_recipients
            SET id = ?
            WHERE
                rowid = ?
                AND id IS NULL
            """,
            (
                recipient_id,
                row["row_id"],
            ),
        )

        repaired += cursor.rowcount

    if repaired:

        conn.commit()

        print(
            "Campaign recipient ID repair complete."
        )

        print(
            f"Repaired recipient IDs: {repaired}"
        )


# ============================================================
# INITIALIZATION
# ============================================================

def init_campaign_db() -> None:
    """Create campaign tables and indexes."""

    conn = get_connection()

    try:

        _migrate_legacy_campaigns(
            conn
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                sender_email TEXT NOT NULL,
                workspace_id INTEGER,
                account_id INTEGER,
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

        try:
            conn.execute(
                "ALTER TABLE campaigns ADD COLUMN workspace_id INTEGER"
            )
        except sqlite3.OperationalError:
            pass

        try:
            conn.execute(
                "ALTER TABLE campaigns ADD COLUMN account_id INTEGER"
            )
        except sqlite3.OperationalError:
            pass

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

        # ------------------------------------------------------------
        # CAMPAIGN ATTACHMENTS
        # ------------------------------------------------------------

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaign_attachments (
                id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT,
                size INTEGER NOT NULL DEFAULT 0,
                file_data BLOB NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (campaign_id)
                    REFERENCES campaigns(id)
                    ON DELETE CASCADE
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_workspace
            ON campaigns(workspace_id)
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

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
            idx_campaign_attachments_campaign
            ON campaign_attachments(campaign_id)
            """
        )

        conn.commit()

        _repair_missing_recipient_ids(
            conn
        )

    finally:
        conn.close()


# ============================================================
# CAMPAIGNS
# ============================================================

def create_campaign(
    campaign_id: str,
    name: str,
    subject: str,
    body: str,
    sender_email: str,
    recipient_count: int,
    speed_setting: str = "normal",
    account_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
    scheduled_at: Optional[str] = None,
) -> bool:
    """Create a campaign in draft or scheduled state."""

    if not campaign_id:
        return False

    if not name or not subject or not body:
        return False

    if not sender_email:
        return False

    if recipient_count < 0:
        return False

    speed = (
        speed_setting or "normal"
    ).lower()

    if speed not in {
        "slow",
        "normal",
        "fast",
    }:
        speed = "normal"

    status = (
        "scheduled"
        if scheduled_at
        else "draft"
    )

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
                workspace_id,
                account_id,
                recipient_count,
                speed_setting,
                scheduled_at,
                status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                campaign_id,
                name,
                subject,
                body,
                sender_email,
                workspace_id,
                account_id,
                recipient_count,
                speed,
                scheduled_at,
                status,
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
    """Return campaigns."""

    if limit <= 0:
        return []

    init_campaign_db()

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
    """Update campaign status."""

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


# ============================================================
# RECIPIENTS
# ============================================================

def add_campaign_recipient(
    recipient_id: str,
    campaign_id: str,
    email: str,
    name: Optional[str] = None,
    personalization_data: Optional[str] = None,
) -> bool:
    """Add one recipient to a campaign."""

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

        conn.execute(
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
    """Update one recipient status."""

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
                SET status = ?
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


# ============================================================
# CAMPAIGN ATTACHMENTS
# ============================================================

def add_campaign_attachment(
    attachment_id: str,
    campaign_id: str,
    filename: str,
    mime_type: Optional[str],
    size: int,
    file_data: bytes,
) -> bool:
    """
    Store one campaign attachment as a SQLite BLOB.

    The attachment is persisted in the database so it survives
    Railway redeploys and container restarts.
    """

    if not attachment_id:
        return False

    if not campaign_id:
        return False

    if not filename:
        return False

    if not isinstance(
        file_data,
        bytes,
    ):
        return False

    if len(file_data) <= 0:
        return False

    if size <= 0:
        size = len(file_data)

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
                "Cannot add attachment. "
                f"Campaign not found: {campaign_id}"
            )

            return False

        conn.execute(
            """
            INSERT INTO campaign_attachments (
                id,
                campaign_id,
                filename,
                mime_type,
                size,
                file_data
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                attachment_id,
                campaign_id,
                filename,
                mime_type,
                size,
                sqlite3.Binary(
                    file_data
                ),
            ),
        )

        conn.commit()

        return True

    except sqlite3.IntegrityError as exc:

        print(
            f"Error adding campaign attachment: {exc}"
        )

        return False

    except Exception as exc:

        print(
            f"Error adding campaign attachment: {exc}"
        )

        return False

    finally:
        conn.close()


def get_campaign_attachments(
    campaign_id: str,
) -> List[dict]:
    """
    Return attachment metadata for a campaign.

    File bytes are intentionally not returned here.
    """

    if not campaign_id:
        return []

    init_campaign_db()

    conn = get_connection()

    try:

        rows = conn.execute(
            """
            SELECT
                id,
                campaign_id,
                filename,
                mime_type,
                size,
                created_at
            FROM campaign_attachments
            WHERE campaign_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (campaign_id,),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def get_campaign_attachment(
    attachment_id: str,
) -> Optional[dict]:
    """
    Return one campaign attachment including its BLOB data.
    """

    if not attachment_id:
        return None

    init_campaign_db()

    conn = get_connection()

    try:

        row = conn.execute(
            """
            SELECT
                id,
                campaign_id,
                filename,
                mime_type,
                size,
                file_data,
                created_at
            FROM campaign_attachments
            WHERE id = ?
            """,
            (attachment_id,),
        ).fetchone()

        return (
            dict(row)
            if row
            else None
        )

    finally:
        conn.close()


def get_campaign_attachment_files(
    campaign_id: str,
) -> List[dict]:
    """
    Return all campaign attachments including their BLOB data.

    This function is used by CampaignSender when a campaign is
    actually sent. The sender materializes these BLOBs into
    temporary files before passing them to Gmail.
    """

    if not campaign_id:
        return []

    init_campaign_db()

    conn = get_connection()

    try:

        rows = conn.execute(
            """
            SELECT
                id,
                campaign_id,
                filename,
                mime_type,
                size,
                file_data,
                created_at
            FROM campaign_attachments
            WHERE campaign_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (campaign_id,),
        ).fetchall()

        return [
            dict(row)
            for row in rows
        ]

    finally:
        conn.close()


def delete_campaign_attachment(
    attachment_id: str,
) -> bool:
    """Delete one campaign attachment."""

    if not attachment_id:
        return False

    init_campaign_db()

    conn = get_connection()

    try:

        cursor = conn.execute(
            """
            DELETE FROM campaign_attachments
            WHERE id = ?
            """,
            (attachment_id,),
        )

        conn.commit()

        return cursor.rowcount > 0

    except Exception as exc:

        print(
            f"Error deleting campaign attachment: {exc}"
        )

        return False

    finally:
        conn.close()


def delete_campaign_attachments(
    campaign_id: str,
) -> bool:
    """Delete all attachments belonging to a campaign."""

    if not campaign_id:
        return False

    init_campaign_db()

    conn = get_connection()

    try:

        conn.execute(
            """
            DELETE FROM campaign_attachments
            WHERE campaign_id = ?
            """,
            (campaign_id,),
        )

        conn.commit()

        return True

    except Exception as exc:

        print(
            f"Error deleting campaign attachments: {exc}"
        )

        return False

    finally:
        conn.close()


# ============================================================
# STATISTICS
# ============================================================

def _parse_campaign_datetime(
    value,
) -> Optional[datetime]:
    """
    Parse a campaign datetime into an aware UTC datetime.

    SQLite timestamps may be stored with or without timezone
    information. Naive timestamps are interpreted as UTC.
    """

    if not value:
        return None

    try:

        parsed = datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        return parsed.astimezone(
            timezone.utc
        )

    except (
        TypeError,
        ValueError,
    ):
        return None


def _format_duration(
    seconds: Optional[float],
) -> Optional[str]:
    """Format duration seconds for human-readable campaign analytics."""

    if seconds is None:
        return None

    total_seconds = max(
        0,
        int(round(seconds)),
    )

    hours, remainder = divmod(
        total_seconds,
        3600,
    )

    minutes, seconds = divmod(
        remainder,
        60,
    )

    if hours:
        return (
            f"{hours}h "
            f"{minutes}m "
            f"{seconds}s"
        )

    if minutes:
        return (
            f"{minutes}m "
            f"{seconds}s"
        )

    return f"{seconds}s"


def get_campaign_stats(
    campaign_id: str,
) -> dict:
    """Return campaign recipient statistics."""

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
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE campaign_id = ?
            """,
            (campaign_id,),
        ).fetchone()["count"]

        sent = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'sent'
            """,
            (campaign_id,),
        ).fetchone()["count"]

        failed = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'failed'
            """,
            (campaign_id,),
        ).fetchone()["count"]

        pending = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status IN (
                    'pending',
                    'sending'
                )
            """,
            (campaign_id,),
        ).fetchone()["count"]

        skipped = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE
                campaign_id = ?
                AND status = 'skipped'
            """,
            (campaign_id,),
        ).fetchone()["count"]

        return {
            "total": total,
            "sent": sent,
            "failed": failed,
            "pending": pending,
            "skipped": skipped,
        }

    finally:
        conn.close()


def get_campaign_analytics(
    campaign_id: str,
) -> dict:
    """
    Return complete analytics for one campaign.

    Analytics are calculated from the existing campaign and
    campaign_recipients data.
    """

    empty_result = {
        "total": 0,
        "sent": 0,
        "failed": 0,
        "pending": 0,
        "skipped": 0,
        "success_rate": 0.0,
        "failure_rate": 0.0,
        "pending_rate": 0.0,
        "skipped_rate": 0.0,
        "started_at": None,
        "completed_at": None,
        "duration_seconds": None,
        "duration": None,
    }

    if not campaign_id:
        return empty_result

    init_campaign_db()

    conn = get_connection()

    try:

        campaign = conn.execute(
            """
            SELECT
                id,
                started_at,
                completed_at,
                status
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        if not campaign:
            return empty_result

        stats = conn.execute(
            """
            SELECT
                COUNT(*) AS total,

                SUM(
                    CASE
                        WHEN status = 'sent'
                        THEN 1
                        ELSE 0
                    END
                ) AS sent,

                SUM(
                    CASE
                        WHEN status = 'failed'
                        THEN 1
                        ELSE 0
                    END
                ) AS failed,

                SUM(
                    CASE
                        WHEN status IN (
                            'pending',
                            'sending'
                        )
                        THEN 1
                        ELSE 0
                    END
                ) AS pending,

                SUM(
                    CASE
                        WHEN status = 'skipped'
                        THEN 1
                        ELSE 0
                    END
                ) AS skipped

            FROM campaign_recipients
            WHERE campaign_id = ?
            """,
            (campaign_id,),
        ).fetchone()

        total = stats["total"] or 0
        sent = stats["sent"] or 0
        failed = stats["failed"] or 0
        pending = stats["pending"] or 0
        skipped = stats["skipped"] or 0

        if total > 0:

            success_rate = round(
                (sent / total) * 100,
                2,
            )

            failure_rate = round(
                (failed / total) * 100,
                2,
            )

            pending_rate = round(
                (pending / total) * 100,
                2,
            )

            skipped_rate = round(
                (skipped / total) * 100,
                2,
            )

        else:

            success_rate = 0.0
            failure_rate = 0.0
            pending_rate = 0.0
            skipped_rate = 0.0

        started_at_value = campaign[
            "started_at"
        ]

        completed_at_value = campaign[
            "completed_at"
        ]

        started_at = _parse_campaign_datetime(
            started_at_value
        )

        completed_at = _parse_campaign_datetime(
            completed_at_value
        )

        duration_seconds = None

        if started_at and completed_at:

            duration_seconds = round(
                (
                    completed_at
                    - started_at
                ).total_seconds(),
                2,
            )

            if duration_seconds < 0:
                duration_seconds = None

        return {
            "total": total,
            "sent": sent,
            "failed": failed,
            "pending": pending,
            "skipped": skipped,
            "success_rate": success_rate,
            "failure_rate": failure_rate,
            "pending_rate": pending_rate,
            "skipped_rate": skipped_rate,
            "started_at": started_at_value,
            "completed_at": completed_at_value,
            "duration_seconds": duration_seconds,
            "duration": _format_duration(
                duration_seconds
            ),
        }

    finally:
        conn.close()


def update_campaign_recipient_count(
    campaign_id: str,
) -> bool:
    """Synchronize recipient_count with actual recipients."""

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


# ============================================================
# LOGGING
# ============================================================

def add_campaign_log(
    log_id: str,
    campaign_id: str,
    event_type: str,
    message: str,
) -> bool:
    """Add one campaign event to the log."""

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
    """Return recent campaign logs."""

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


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

    init_campaign_db()

    print(
        "Campaign database initialized successfully."
    )

    print(
        f"Database path: {get_db_path()}"
    )
