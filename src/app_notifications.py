"""Persistent in-app notifications for PlatRemo.

Keeps product events such as scheduled campaigns, sends, completions,
failures, and urgent email alerts in one lightweight notification inbox.
"""

import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DB_PATH", str(BASE_DIR / "emails.db"))).expanduser()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_notifications_db() -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_notifications (
                id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                entity_type TEXT,
                entity_id TEXT,
                read_at TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_notifications_created
            ON app_notifications(created_at DESC)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_app_notifications_unread
            ON app_notifications(read_at)
            """
        )
        conn.commit()
    finally:
        conn.close()


def create_notification(
    event_type: str,
    title: str,
    message: str,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
) -> str:
    init_notifications_db()
    notification_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()

    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO app_notifications (
                id,
                event_type,
                title,
                message,
                entity_type,
                entity_id,
                read_at,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                notification_id,
                str(event_type or "system"),
                str(title or "PlatRemo"),
                str(message or ""),
                entity_type,
                entity_id,
                created_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return notification_id


def list_notifications(limit: int = 50, unread_only: bool = False):
    init_notifications_db()
    limit = max(1, min(int(limit or 50), 200))

    conn = get_connection()
    try:
        if unread_only:
            rows = conn.execute(
                """
                SELECT *
                FROM app_notifications
                WHERE read_at IS NULL
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT *
                FROM app_notifications
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        unread = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM app_notifications
            WHERE read_at IS NULL
            """
        ).fetchone()["count"]

        return {
            "notifications": [dict(row) for row in rows],
            "unread_count": int(unread or 0),
        }
    finally:
        conn.close()


def mark_notification_read(notification_id: str) -> bool:
    if not notification_id:
        return False

    init_notifications_db()
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE app_notifications
            SET read_at = ?
            WHERE id = ?
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                notification_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def mark_all_notifications_read() -> int:
    init_notifications_db()
    conn = get_connection()
    try:
        cursor = conn.execute(
            """
            UPDATE app_notifications
            SET read_at = ?
            WHERE read_at IS NULL
            """,
            (datetime.now(timezone.utc).isoformat(),),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()
