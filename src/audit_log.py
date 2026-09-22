"""Persistent audit log for PlatRemo operational actions.

Stores non-sensitive event metadata so workspace owners can review
important automation and administrative actions.
"""

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(
    os.environ.get(
        "DB_PATH",
        str(BASE_DIR / "emails.db"),
    )
).expanduser()


def _connection():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_audit_db():
    conn = _connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                entity_type TEXT,
                entity_id TEXT,
                metadata TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_audit_created
            ON audit_log(created_at DESC)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_audit_entity
            ON audit_log(entity_type, entity_id)
            """
        )
        conn.commit()
    finally:
        conn.close()


def record_audit(
    action: str,
    actor: str = "system",
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    metadata: Optional[dict] = None,
):
    init_audit_db()
    conn = _connection()
    try:
        conn.execute(
            """
            INSERT INTO audit_log (
                id,
                actor,
                action,
                entity_type,
                entity_id,
                metadata,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                actor or "system",
                action,
                entity_type,
                entity_id,
                json.dumps(metadata or {}, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_audit(limit: int = 100):
    init_audit_db()
    limit = max(1, min(int(limit or 100), 500))
    conn = _connection()
    try:
        rows = conn.execute(
            """
            SELECT *
            FROM audit_log
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["metadata"] = json.loads(item["metadata"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                item["metadata"] = {}
            result.append(item)
        return result
    finally:
        conn.close()
