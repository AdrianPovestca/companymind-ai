"""Workspace-scoped Gmail account registry and secure OAuth token storage."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from cryptography.fernet import Fernet


BASE_DIR = Path(__file__).resolve().parent.parent


def _db_path() -> Path:
    return Path(
        os.environ.get(
            "PLATREMO_AUTH_DB_PATH",
            str(BASE_DIR / "auth.db"),
        )
    ).expanduser()


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _fernet() -> Fernet:
    secret = os.environ.get("PLATREMO_SECRET_KEY", "").strip()
    if not secret:
        raise RuntimeError("PLATREMO_SECRET_KEY is required for Gmail token encryption.")
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def _decrypt(value: str) -> str:
    return _fernet().decrypt(value.encode("utf-8")).decode("utf-8")


def init_gmail_accounts_db() -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS gmail_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                workspace_id INTEGER NOT NULL,
                user_id INTEGER,
                provider TEXT NOT NULL DEFAULT 'gmail',
                email TEXT NOT NULL,
                display_name TEXT,
                token_encrypted TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'connected',
                is_default INTEGER NOT NULL DEFAULT 0,
                last_checked_at TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(workspace_id, provider, email)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_gmail_accounts_workspace ON gmail_accounts(workspace_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_gmail_accounts_default ON gmail_accounts(workspace_id, is_default)"
        )

        # Repair legacy rows before enforcing the one-default invariant.
        workspace_rows = conn.execute(
            "SELECT DISTINCT workspace_id FROM gmail_accounts"
        ).fetchall()
        for workspace_row in workspace_rows:
            workspace_id = workspace_row["workspace_id"]
            connected_defaults = conn.execute(
                """
                SELECT id
                FROM gmail_accounts
                WHERE workspace_id = ? AND status = 'connected' AND is_default = 1
                ORDER BY id ASC
                """,
                (workspace_id,),
            ).fetchall()
            chosen_id = connected_defaults[0]["id"] if connected_defaults else None
            conn.execute(
                "UPDATE gmail_accounts SET is_default = 0 WHERE workspace_id = ?",
                (workspace_id,),
            )
            if chosen_id is None:
                first_connected = conn.execute(
                    """
                    SELECT id
                    FROM gmail_accounts
                    WHERE workspace_id = ? AND status = 'connected'
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (workspace_id,),
                ).fetchone()
                chosen_id = first_connected["id"] if first_connected else None
            if chosen_id is not None:
                conn.execute(
                    "UPDATE gmail_accounts SET is_default = 1 WHERE id = ?",
                    (chosen_id,),
                )

        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_gmail_accounts_one_default
            ON gmail_accounts(workspace_id)
            WHERE is_default = 1
            """
        )
        conn.commit()
    finally:
        conn.close()


def _public(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "workspace_id": int(row["workspace_id"]),
        "user_id": row["user_id"],
        "provider": row["provider"],
        "email": row["email"],
        "display_name": row["display_name"] or row["email"],
        "status": row["status"],
        "is_default": bool(row["is_default"]),
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_gmail_accounts(workspace_id: int) -> list[dict[str, Any]]:
    init_gmail_accounts_db()
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT *
            FROM gmail_accounts
            WHERE workspace_id = ?
            ORDER BY is_default DESC, email ASC
            """,
            (workspace_id,),
        ).fetchall()
        return [_public(row) for row in rows]
    finally:
        conn.close()


def get_gmail_account(account_id: int, workspace_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    init_gmail_accounts_db()
    conn = _connect()
    try:
        if workspace_id is None:
            row = conn.execute(
                "SELECT * FROM gmail_accounts WHERE id = ? LIMIT 1",
                (account_id,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT *
                FROM gmail_accounts
                WHERE id = ? AND workspace_id = ?
                LIMIT 1
                """,
                (account_id, workspace_id),
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_default_gmail_account(workspace_id: Optional[int] = None) -> Optional[dict[str, Any]]:
    init_gmail_accounts_db()
    conn = _connect()
    try:
        if workspace_id is not None:
            row = conn.execute(
                """
                SELECT *
                FROM gmail_accounts
                WHERE workspace_id = ? AND status = 'connected'
                ORDER BY is_default DESC, id ASC
                LIMIT 1
                """,
                (workspace_id,),
            ).fetchone()
        else:
            workspace_rows = conn.execute(
                """
                SELECT DISTINCT workspace_id
                FROM gmail_accounts
                WHERE status = 'connected'
                """
            ).fetchall()
            if len(workspace_rows) != 1:
                return None
            row = conn.execute(
                """
                SELECT *
                FROM gmail_accounts
                WHERE status = 'connected'
                ORDER BY is_default DESC, id ASC
                LIMIT 1
                """
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_token_json(account_id: int, workspace_id: Optional[int] = None) -> Optional[str]:
    row = get_gmail_account(account_id, workspace_id)
    if not row:
        return None
    try:
        return _decrypt(row["token_encrypted"])
    except Exception:
        return None


def upsert_gmail_account(
    workspace_id: int,
    user_id: Optional[int],
    email: str,
    token_json: str,
    display_name: Optional[str] = None,
) -> int:
    email = str(email or "").strip().lower()
    if not email:
        raise ValueError("Gmail account email is required.")
    if not token_json:
        raise ValueError("Gmail OAuth token is required.")

    init_gmail_accounts_db()
    encrypted = _encrypt(token_json)
    now = datetime.now(timezone.utc).isoformat()

    conn = _connect()
    try:
        existing = conn.execute(
            """
            SELECT id
            FROM gmail_accounts
            WHERE workspace_id = ? AND provider = 'gmail' AND email = ?
            LIMIT 1
            """,
            (workspace_id, email),
        ).fetchone()

        if existing:
            account_id = int(existing["id"])
            conn.execute(
                """
                UPDATE gmail_accounts
                SET
                    user_id = ?,
                    display_name = ?,
                    token_encrypted = ?,
                    status = 'connected',
                    last_checked_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    user_id,
                    display_name or email,
                    encrypted,
                    now,
                    now,
                    account_id,
                ),
            )
        else:
            count = conn.execute(
                """
                SELECT COUNT(*)
                FROM gmail_accounts
                WHERE workspace_id = ? AND status = 'connected'
                """,
                (workspace_id,),
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO gmail_accounts (
                    workspace_id,
                    user_id,
                    provider,
                    email,
                    display_name,
                    token_encrypted,
                    status,
                    is_default,
                    last_checked_at,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, 'gmail', ?, ?, ?, 'connected', ?, ?, ?, ?)
                """,
                (
                    workspace_id,
                    user_id,
                    email,
                    display_name or email,
                    encrypted,
                    1 if count == 0 else 0,
                    now,
                    now,
                    now,
                ),
            )
            account_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])

        # Keep exactly one usable default when a legacy workspace has none.
        default_row = conn.execute(
            """
            SELECT id
            FROM gmail_accounts
            WHERE workspace_id = ?
              AND status = 'connected'
              AND is_default = 1
            LIMIT 1
            """,
            (workspace_id,),
        ).fetchone()
        if not default_row:
            conn.execute(
                """
                UPDATE gmail_accounts
                SET is_default = 0
                WHERE workspace_id = ?
                """,
                (workspace_id,),
            )
            conn.execute(
                """
                UPDATE gmail_accounts
                SET is_default = 1
                WHERE id = ? AND workspace_id = ?
                """,
                (account_id, workspace_id),
            )

        conn.commit()
        return account_id
    finally:
        conn.close()


def update_gmail_account_token(
    account_id: int,
    workspace_id: Optional[int],
    token_json: str,
) -> bool:
    """Persist a refreshed OAuth token for a workspace-scoped account."""
    if not token_json:
        return False

    init_gmail_accounts_db()
    encrypted = _encrypt(token_json)
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    try:
        if workspace_id is None:
            cursor = conn.execute(
                """
                UPDATE gmail_accounts
                SET token_encrypted = ?, status = 'connected',
                    last_checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (encrypted, now, now, account_id),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE gmail_accounts
                SET token_encrypted = ?, status = 'connected',
                    last_checked_at = ?, updated_at = ?
                WHERE id = ? AND workspace_id = ?
                """,
                (encrypted, now, now, account_id, workspace_id),
            )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def mark_gmail_account_reauth_required(
    account_id: int,
    workspace_id: Optional[int],
) -> bool:
    """Mark a Gmail account as requiring OAuth reconnection."""
    init_gmail_accounts_db()
    now = datetime.now(timezone.utc).isoformat()
    conn = _connect()
    try:
        if workspace_id is None:
            cursor = conn.execute(
                """
                UPDATE gmail_accounts
                SET status = 'reauthorization_required',
                    last_checked_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (now, now, account_id),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE gmail_accounts
                SET status = 'reauthorization_required',
                    last_checked_at = ?,
                    updated_at = ?
                WHERE id = ? AND workspace_id = ?
                """,
                (now, now, account_id, workspace_id),
            )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def set_default_gmail_account(account_id: int, workspace_id: int) -> bool:
    init_gmail_accounts_db()
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT id
            FROM gmail_accounts
            WHERE id = ? AND workspace_id = ? AND status = 'connected'
            """,
            (account_id, workspace_id),
        ).fetchone()
        if not row:
            return False

        conn.execute(
            "UPDATE gmail_accounts SET is_default = 0 WHERE workspace_id = ?",
            (workspace_id,),
        )
        conn.execute(
            """
            UPDATE gmail_accounts
            SET is_default = 1, updated_at = ?
            WHERE id = ? AND workspace_id = ?
            """,
            (datetime.now(timezone.utc).isoformat(), account_id, workspace_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def remove_gmail_account(account_id: int, workspace_id: int) -> bool:
    init_gmail_accounts_db()
    conn = _connect()
    try:
        row = conn.execute(
            """
            SELECT is_default
            FROM gmail_accounts
            WHERE id = ? AND workspace_id = ?
            """,
            (account_id, workspace_id),
        ).fetchone()
        if not row:
            return False

        conn.execute(
            "DELETE FROM gmail_accounts WHERE id = ? AND workspace_id = ?",
            (account_id, workspace_id),
        )

        if row["is_default"]:
            replacement = conn.execute(
                """
                SELECT id
                FROM gmail_accounts
                WHERE workspace_id = ? AND status = 'connected'
                ORDER BY id ASC
                LIMIT 1
                """,
                (workspace_id,),
            ).fetchone()
            if replacement:
                conn.execute(
                    """
                    UPDATE gmail_accounts
                    SET is_default = 1
                    WHERE id = ?
                    """,
                    (replacement["id"],),
                )

        conn.commit()
        return True
    finally:
        conn.close()
