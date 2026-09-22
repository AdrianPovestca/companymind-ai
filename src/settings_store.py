"""Persistent workspace/user settings for PlatRemo."""

import json
import os
import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DB_PATH", str(BASE_DIR / "emails.db"))).expanduser()


def _connection():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_settings_db():
    conn = _connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def get_settings():
    init_settings_db()
    conn = _connection()
    try:
        rows = conn.execute(
            "SELECT key, value FROM app_settings"
        ).fetchall()
        result = {}
        for row in rows:
            try:
                result[row["key"]] = json.loads(row["value"])
            except (TypeError, ValueError, json.JSONDecodeError):
                result[row["key"]] = row["value"]
        return result
    finally:
        conn.close()


def save_settings(values):
    init_settings_db()
    conn = _connection()
    try:
        for key, value in values.items():
            if not isinstance(key, str) or not key.strip():
                continue
            conn.execute(
                """
                INSERT INTO app_settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key.strip(), json.dumps(value)),
            )
        conn.commit()
        return get_settings()
    finally:
        conn.close()
