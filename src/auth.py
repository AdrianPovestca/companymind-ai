"""
PlatRemo identity, workspace and RBAC foundation.

Level 2 introduces:
- users
- workspaces
- workspace memberships
- Owner / Admin / Manager / Member roles
- revocable server-tracked sessions
- CSRF tokens
- bootstrap owner account from environment
- workspace switching
- permission checks

The database is intentionally isolated from the existing email/campaign
databases so this layer can later migrate cleanly to PostgreSQL.
"""

import hashlib
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash


DB_PATH = os.getenv("PLATREMO_AUTH_DB_PATH", "auth.db")
SESSION_TTL_HOURS = int(os.getenv("PLATREMO_SESSION_TTL_HOURS", "24"))
SESSION_COOKIE_NAME = "platremo_session"

ROLE_PERMISSIONS = {
    "owner": {
        "workspace.read",
        "workspace.manage",
        "members.read",
        "members.manage",
        "accounts.read",
        "accounts.manage",
        "email.read",
        "email.manage",
        "campaigns.read",
        "campaigns.manage",
        "automation.read",
        "automation.manage",
        "notifications.read",
        "notifications.manage",
        "settings.read",
        "settings.manage",
        "audit.read",
    },
    "admin": {
        "workspace.read",
        "workspace.manage",
        "members.read",
        "members.manage",
        "accounts.read",
        "accounts.manage",
        "email.read",
        "email.manage",
        "campaigns.read",
        "campaigns.manage",
        "automation.read",
        "automation.manage",
        "notifications.read",
        "notifications.manage",
        "settings.read",
        "settings.manage",
        "audit.read",
    },
    "manager": {
        "workspace.read",
        "members.read",
        "accounts.read",
        "email.read",
        "email.manage",
        "campaigns.read",
        "campaigns.manage",
        "automation.read",
        "automation.manage",
        "notifications.read",
        "notifications.manage",
        "settings.read",
    },
    "member": {
        "workspace.read",
        "accounts.read",
        "email.read",
        "email.manage",
        "campaigns.read",
        "campaigns.manage",
        "notifications.read",
        "settings.read",
    },
}


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


def _hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def init_auth_db():
    conn = _connect()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS workspaces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS workspace_memberships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(workspace_id, user_id),
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS auth_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT NOT NULL UNIQUE,
            user_id INTEGER NOT NULL,
            workspace_id INTEGER NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            revoked_at TEXT,
            ip_address TEXT,
            user_agent TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY(workspace_id) REFERENCES workspaces(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_memberships_user
            ON workspace_memberships(user_id);

        CREATE INDEX IF NOT EXISTS idx_memberships_workspace
            ON workspace_memberships(workspace_id);

        CREATE INDEX IF NOT EXISTS idx_sessions_user
            ON auth_sessions(user_id);

        CREATE INDEX IF NOT EXISTS idx_sessions_expiry
            ON auth_sessions(expires_at);
        """
    )
    conn.commit()
    conn.close()
    bootstrap_owner()


def bootstrap_owner():
    """
    Create the first Owner + Workspace when explicitly configured.

    Required:
      PLATREMO_BOOTSTRAP_EMAIL
      PLATREMO_BOOTSTRAP_PASSWORD

    Optional:
      PLATREMO_BOOTSTRAP_NAME
      PLATREMO_BOOTSTRAP_WORKSPACE
    """
    email = os.getenv("PLATREMO_BOOTSTRAP_EMAIL", "").strip().lower()
    password = os.getenv("PLATREMO_BOOTSTRAP_PASSWORD", "")
    if not email or not password:
        return False

    conn = _connect()
    existing = conn.execute(
        "SELECT id FROM users WHERE lower(email) = ?",
        (email,),
    ).fetchone()

    if existing:
        conn.close()
        return False

    name = os.getenv("PLATREMO_BOOTSTRAP_NAME", "").strip() or email.split("@")[0]
    workspace_name = (
        os.getenv("PLATREMO_BOOTSTRAP_WORKSPACE", "").strip()
        or "My Workspace"
    )
    slug_base = "".join(
        char.lower() if char.isalnum() else "-"
        for char in workspace_name
    ).strip("-") or "workspace"
    slug = slug_base
    suffix = 2
    while conn.execute(
        "SELECT 1 FROM workspaces WHERE slug = ?",
        (slug,),
    ).fetchone():
        slug = f"{slug_base}-{suffix}"
        suffix += 1

    now = _iso(_utc_now())
    cursor = conn.execute(
        """
        INSERT INTO users(email, name, password_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (email, name, generate_password_hash(password), now, now),
    )
    user_id = cursor.lastrowid

    cursor = conn.execute(
        """
        INSERT INTO workspaces(name, slug, created_at, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (workspace_name, slug, now, now),
    )
    workspace_id = cursor.lastrowid

    conn.execute(
        """
        INSERT INTO workspace_memberships(workspace_id, user_id, role)
        VALUES (?, ?, 'owner')
        """,
        (workspace_id, user_id),
    )
    conn.commit()
    conn.close()
    return True


def get_user_by_email(email):
    conn = _connect()
    row = conn.execute(
        """
        SELECT id, email, name, password_hash, is_active
        FROM users
        WHERE lower(email) = ?
        """,
        (email.strip().lower(),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def authenticate_user(email, password):
    user = get_user_by_email(email)
    if not user or not user["is_active"]:
        return None
    if not check_password_hash(user["password_hash"], password):
        return None
    return user


def get_memberships(user_id):
    conn = _connect()
    rows = conn.execute(
        """
        SELECT
            w.id AS workspace_id,
            w.name AS workspace_name,
            w.slug AS workspace_slug,
            wm.role
        FROM workspace_memberships wm
        JOIN workspaces w ON w.id = wm.workspace_id
        WHERE wm.user_id = ?
        ORDER BY w.name COLLATE NOCASE
        """,
        (user_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def create_session(user_id, workspace_id, ip_address="", user_agent=""):
    token = secrets.token_urlsafe(48)
    csrf_token = secrets.token_urlsafe(32)
    now = _utc_now()
    expires = now + timedelta(hours=SESSION_TTL_HOURS)

    conn = _connect()
    conn.execute(
        """
        INSERT INTO auth_sessions(
            token_hash,
            user_id,
            workspace_id,
            csrf_token,
            created_at,
            last_seen_at,
            expires_at,
            ip_address,
            user_agent
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            _hash_token(token),
            user_id,
            workspace_id,
            csrf_token,
            _iso(now),
            _iso(now),
            _iso(expires),
            ip_address[:255],
            user_agent[:500],
        ),
    )
    conn.commit()
    conn.close()
    return token, csrf_token


def get_session(token):
    if not token:
        return None

    conn = _connect()
    row = conn.execute(
        """
        SELECT
            s.*,
            u.email,
            u.name,
            u.is_active,
            w.name AS workspace_name,
            w.slug AS workspace_slug,
            wm.role
        FROM auth_sessions s
        JOIN users u ON u.id = s.user_id
        JOIN workspaces w ON w.id = s.workspace_id
        JOIN workspace_memberships wm
          ON wm.user_id = s.user_id
         AND wm.workspace_id = s.workspace_id
        WHERE s.token_hash = ?
          AND s.revoked_at IS NULL
        """,
        (_hash_token(token),),
    ).fetchone()

    if not row:
        conn.close()
        return None

    data = dict(row)
    now = _utc_now()
    try:
        expires = datetime.fromisoformat(str(data["expires_at"]))
    except ValueError:
        expires = now

    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)

    if expires <= now or not data["is_active"]:
        conn.execute(
            "UPDATE auth_sessions SET revoked_at = ? WHERE id = ?",
            (_iso(now), data["id"]),
        )
        conn.commit()
        conn.close()
        return None

    conn.execute(
        "UPDATE auth_sessions SET last_seen_at = ? WHERE id = ?",
        (_iso(now), data["id"]),
    )
    conn.commit()
    conn.close()
    return data


def revoke_session(token):
    if not token:
        return
    conn = _connect()
    conn.execute(
        """
        UPDATE auth_sessions
        SET revoked_at = ?
        WHERE token_hash = ?
        """,
        (_iso(_utc_now()), _hash_token(token)),
    )
    conn.commit()
    conn.close()


def switch_session_workspace(token, user_id, workspace_id):
    conn = _connect()
    membership = conn.execute(
        """
        SELECT role
        FROM workspace_memberships
        WHERE user_id = ? AND workspace_id = ?
        """,
        (user_id, workspace_id),
    ).fetchone()

    if not membership:
        conn.close()
        return False

    csrf_token = secrets.token_urlsafe(32)
    conn.execute(
        """
        UPDATE auth_sessions
        SET workspace_id = ?, csrf_token = ?, last_seen_at = ?
        WHERE token_hash = ? AND user_id = ? AND revoked_at IS NULL
        """,
        (
            workspace_id,
            csrf_token,
            _iso(_utc_now()),
            _hash_token(token),
            user_id,
        ),
    )
    conn.commit()
    conn.close()
    return csrf_token


def has_permission(role, permission):
    return permission in ROLE_PERMISSIONS.get(role, set())


def list_workspace_members(workspace_id):
    conn = _connect()
    rows = conn.execute(
        """
        SELECT
            u.id AS user_id,
            u.email,
            u.name,
            u.is_active,
            wm.role,
            wm.created_at AS joined_at
        FROM workspace_memberships wm
        JOIN users u ON u.id = wm.user_id
        WHERE wm.workspace_id = ?
        ORDER BY
            CASE wm.role
                WHEN 'owner' THEN 0
                WHEN 'admin' THEN 1
                WHEN 'manager' THEN 2
                ELSE 3
            END,
            u.name COLLATE NOCASE
        """,
        (workspace_id,),
    ).fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_membership(workspace_id, user_id):
    conn = _connect()
    row = conn.execute(
        """
        SELECT workspace_id, user_id, role, created_at
        FROM workspace_memberships
        WHERE workspace_id = ? AND user_id = ?
        """,
        (workspace_id, user_id),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def create_workspace(workspace_name, owner_user_id):
    name = str(workspace_name or "").strip()
    if not name:
        raise ValueError("Workspace name is required.")

    base = "".join(
        char.lower() if char.isalnum() else "-"
        for char in name
    ).strip("-") or "workspace"

    conn = _connect()
    slug = base
    suffix = 2
    while conn.execute(
        "SELECT 1 FROM workspaces WHERE slug = ?",
        (slug,),
    ).fetchone():
        slug = f"{base}-{suffix}"
        suffix += 1

    now = _iso(_utc_now())
    cursor = conn.execute(
        """
        INSERT INTO workspaces(name, slug, created_at, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        (name, slug, now, now),
    )
    workspace_id = cursor.lastrowid
    conn.execute(
        """
        INSERT INTO workspace_memberships(workspace_id, user_id, role)
        VALUES (?, ?, 'owner')
        """,
        (workspace_id, owner_user_id),
    )
    conn.commit()
    conn.close()
    return workspace_id


def update_membership_role(workspace_id, user_id, role):
    role = str(role or "").strip().lower()
    if role not in {"admin", "manager", "member"}:
        raise ValueError("Role must be admin, manager or member.")

    conn = _connect()
    row = conn.execute(
        """
        SELECT role FROM workspace_memberships
        WHERE workspace_id = ? AND user_id = ?
        """,
        (workspace_id, user_id),
    ).fetchone()
    if not row:
        conn.close()
        return False

    if row["role"] == "owner":
        conn.close()
        raise ValueError("The workspace owner role cannot be changed here.")

    conn.execute(
        """
        UPDATE workspace_memberships
        SET role = ?
        WHERE workspace_id = ? AND user_id = ?
        """,
        (role, workspace_id, user_id),
    )
    conn.commit()
    conn.close()
    return True


def remove_workspace_member(workspace_id, user_id):
    conn = _connect()
    row = conn.execute(
        """
        SELECT role FROM workspace_memberships
        WHERE workspace_id = ? AND user_id = ?
        """,
        (workspace_id, user_id),
    ).fetchone()
    if not row:
        conn.close()
        return False

    if row["role"] == "owner":
        conn.close()
        raise ValueError("The workspace owner cannot be removed.")

    conn.execute(
        """
        DELETE FROM workspace_memberships
        WHERE workspace_id = ? AND user_id = ?
        """,
        (workspace_id, user_id),
    )
    conn.commit()
    conn.close()
    return True


def invite_workspace_member(workspace_id, email, name, role):
    email = str(email or "").strip().lower()
    name = str(name or "").strip() or email.split("@")[0]
    role = str(role or "member").strip().lower()

    if not email or "@" not in email:
        raise ValueError("A valid email address is required.")
    if role not in {"admin", "manager", "member"}:
        raise ValueError("Role must be admin, manager or member.")

    conn = _connect()
    existing_user = conn.execute(
        "SELECT id FROM users WHERE lower(email) = ?",
        (email,),
    ).fetchone()

    if existing_user:
        user_id = existing_user["id"]
        membership = conn.execute(
            """
            SELECT 1 FROM workspace_memberships
            WHERE workspace_id = ? AND user_id = ?
            """,
            (workspace_id, user_id),
        ).fetchone()
        if membership:
            conn.close()
            raise ValueError("This user is already a workspace member.")

        conn.execute(
            """
            INSERT INTO workspace_memberships(workspace_id, user_id, role)
            VALUES (?, ?, ?)
            """,
            (workspace_id, user_id, role),
        )
        conn.commit()
        conn.close()
        return {"user_id": user_id, "status": "added"}

    temp_password = secrets.token_urlsafe(18)
    now = _iso(_utc_now())
    cursor = conn.execute(
        """
        INSERT INTO users(email, name, password_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (email, name, generate_password_hash(temp_password), now, now),
    )
    user_id = cursor.lastrowid
    conn.execute(
        """
        INSERT INTO workspace_memberships(workspace_id, user_id, role)
        VALUES (?, ?, ?)
        """,
        (workspace_id, user_id, role),
    )
    conn.commit()
    conn.close()

    return {
        "user_id": user_id,
        "status": "invited",
        "temporary_password": temp_password,
    }


def current_auth():
    token = session.get("auth_token")
    return get_session(token)


def csrf_valid(auth):
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return True
    supplied = request.headers.get("X-CSRF-Token")
    if not supplied and request.is_json:
        payload = request.get_json(silent=True) or {}
        supplied = payload.get("_csrf")
    if not supplied:
        supplied = request.cookies.get("platremo_csrf")
    return bool(supplied) and secrets.compare_digest(
        str(supplied),
        str(auth["csrf_token"]),
    )


def require_permission(permission):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            auth = current_auth()
            if not auth:
                return _unauthorized()
            if not has_permission(auth["role"], permission):
                return jsonify(
                    {
                        "ok": False,
                        "error": "You do not have permission for this action.",
                    }
                ), 403
            if request.method not in {"GET", "HEAD", "OPTIONS"} and not csrf_valid(auth):
                return jsonify(
                    {
                        "ok": False,
                        "error": "Invalid CSRF token.",
                        "code": "CSRF_INVALID",
                    }
                ), 403
            return view(*args, **kwargs)

        return wrapped

    return decorator


def _unauthorized():
    if request.path.startswith("/api/") or request.is_json:
        return jsonify(
            {
                "ok": False,
                "error": "Authentication required.",
                "code": "AUTH_REQUIRED",
            }
        ), 401
    return redirect(url_for("login"))


def setup_auth(app):
    """
    Attach Level 2 authentication to the existing Flask app.

    Authentication can be temporarily disabled only with:
      PLATREMO_AUTH_ENABLED=false

    Production deployments should keep it enabled.
    """
    auth_enabled = os.getenv("PLATREMO_AUTH_ENABLED", "true").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }

    app.config["AUTH_ENABLED"] = auth_enabled
    app.config["SESSION_COOKIE_NAME"] = SESSION_COOKIE_NAME
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = (
        os.getenv("PLATREMO_SESSION_COOKIE_SECURE", "true").lower()
        not in {"0", "false", "no", "off"}
    )

    @app.before_request
    def enforce_auth():
        if not app.config.get("AUTH_ENABLED", True):
            return None

        if request.endpoint in {
            "login",
            "logout",
            "health",
            "ready",
        }:
            return None

        if request.path.startswith("/static/"):
            return None

        auth = current_auth()
        if not auth:
            return _unauthorized()

        if not csrf_valid(auth):
            return jsonify(
                {
                    "ok": False,
                    "error": "Invalid or missing CSRF token.",
                    "code": "CSRF_INVALID",
                }
            ), 403

        request.auth = auth
        return None

    @app.after_request
    def expose_csrf_cookie(response):
        auth = current_auth()
        if auth:
            response.set_cookie(
                "platremo_csrf",
                auth["csrf_token"],
                httponly=False,
                secure=app.config.get("SESSION_COOKIE_SECURE", True),
                samesite="Lax",
                max_age=SESSION_TTL_HOURS * 3600,
                path="/",
            )
        return response

    return app
