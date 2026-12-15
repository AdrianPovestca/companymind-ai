import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

# Load a local .env (git-ignored) BEFORE any configuration is read.
load_dotenv()

from flask import Flask, jsonify, redirect, render_template, request, session
from flask_cors import CORS
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from src.email_database import (
    get_connection,
    init_email_db,
    get_email_history,
    get_email_stats,
    get_history_stats,
    get_human_review_queue,
)
from src.gmail_reply_sender import send_replies
from src.gmail_email_connector import GmailEmailConnector
from src.gmail_accounts import (
    init_gmail_accounts_db,
    list_gmail_accounts,
    get_gmail_account,
    set_default_gmail_account,
    remove_gmail_account,
    upsert_gmail_account,
    get_default_gmail_account,
    get_token_json,
)
from src.notifications import check_and_notify, send_event_notification
from src.campaign_database import (
    get_campaign_analytics,
    init_campaign_db,
    get_campaign,
)
from src.campaign_sender import CampaignSender
from src.app_notifications import (
    create_notification,
    init_notifications_db,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_read,
)
from src.settings_store import get_settings, init_settings_db, save_settings
from src.audit_log import init_audit_db, list_audit, record_audit
from src.auth import (
    authenticate_user,
    create_session,
    current_auth,
    get_memberships,
    init_auth_db,
    revoke_session,
    setup_auth,
    switch_session_workspace,
    require_permission,
    list_workspace_members,
    get_membership,
    create_workspace,
    update_membership_role,
    remove_workspace_member,
    invite_workspace_member,
)


# ============================================================
# PATHS
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[2]

TEMPLATE_DIR = BASE_DIR / "src" / "dashboard" / "templates"
STATIC_DIR = BASE_DIR / "src" / "static"

app = Flask(
    __name__,
    template_folder=str(TEMPLATE_DIR),
    static_folder=str(STATIC_DIR),
    static_url_path="/static",
)
secret_key = os.environ.get("PLATREMO_SECRET_KEY", "").strip()
if not secret_key:
    raise RuntimeError(
        "PLATREMO_SECRET_KEY must be configured before starting PlatRemo."
    )
app.config["SECRET_KEY"] = secret_key
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("PLATREMO_SESSION_COOKIE_SECURE", "true").lower()
    not in {"0", "false", "no", "off"}
)

app.config["MAX_CONTENT_LENGTH"] = int(
    os.environ.get(
        "PLATREMO_MAX_REQUEST_BYTES",
        str(25 * 1024 * 1024),
    )
)

cors_origins = [
    origin.strip()
    for origin in os.environ.get("PLATREMO_CORS_ORIGINS", "").split(",")
    if origin.strip()
]
if cors_origins:
    CORS(app, origins=cors_origins)


@app.after_request
def apply_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(413)
def request_too_large(_error):
    return jsonify({"ok": False, "error": "Request is too large."}), 413


# ============================================================
# LEVEL 2 — IDENTITY / WORKSPACE / RBAC
# ============================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        auth = current_auth()
        if auth:
            return redirect("/dashboard")
        return render_template("login.html")

    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))

    if not email or not password:
        return jsonify({
            "ok": False,
            "error": "Email and password are required.",
        }), 400

    user = authenticate_user(email, password)
    if not user:
        return jsonify({
            "ok": False,
            "error": "Invalid email or password.",
        }), 401

    memberships = get_memberships(user["id"])
    if not memberships:
        return jsonify({
            "ok": False,
            "error": "Your account is not assigned to a workspace.",
        }), 403

    selected = memberships[0]
    token, csrf_token = create_session(
        user["id"],
        selected["workspace_id"],
        request.remote_addr or "",
        request.headers.get("User-Agent", ""),
    )

    session.clear()
    session["auth_token"] = token
    session["csrf_token"] = csrf_token
    session.permanent = True

    try:
        record_audit(
            action="user.login",
            actor="user",
            entity_type="user",
            entity_id=str(user["id"]),
            metadata={
                "email": user["email"],
                "workspace_id": selected["workspace_id"],
            },
        )
    except Exception:
        app.logger.exception("Could not write login audit event.")

    return jsonify({
        "ok": True,
        "redirect": "/dashboard",
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
        },
        "workspace": selected,
    })


@app.route("/logout", methods=["GET", "POST"])
def logout():
    token = session.get("auth_token")
    if token:
        revoke_session(token)

    session.clear()
    response = redirect("/login")
    response.delete_cookie("platremo_csrf")
    return response


@app.route("/api/auth/me")
def auth_me():
    auth = current_auth()
    if not auth:
        return jsonify({
            "ok": False,
            "authenticated": False,
        }), 401

    memberships = get_memberships(auth["user_id"])
    return jsonify({
        "ok": True,
        "authenticated": True,
        "user": {
            "id": auth["user_id"],
            "email": auth["email"],
            "name": auth["name"],
        },
        "workspace": {
            "id": auth["workspace_id"],
            "name": auth["workspace_name"],
            "slug": auth["workspace_slug"],
            "role": auth["role"],
        },
        "workspaces": memberships,
        "csrf_token": auth["csrf_token"],
    })


@app.route("/api/auth/workspaces")
def auth_workspaces():
    auth = current_auth()
    if not auth:
        return jsonify({
            "ok": False,
            "error": "Authentication required.",
        }), 401

    return jsonify({
        "ok": True,
        "workspaces": get_memberships(auth["user_id"]),
        "active_workspace_id": auth["workspace_id"],
    })


@app.route("/api/auth/workspaces/<int:workspace_id>/switch", methods=["POST"])
def auth_switch_workspace(workspace_id):
    auth = current_auth()
    if not auth:
        return jsonify({
            "ok": False,
            "error": "Authentication required.",
        }), 401

    supplied_csrf = request.headers.get("X-CSRF-Token")
    if supplied_csrf != auth["csrf_token"]:
        return jsonify({
            "ok": False,
            "error": "Invalid CSRF token.",
        }), 403

    csrf_token = switch_session_workspace(
        auth["token_hash"] if "token_hash" in auth else session.get("auth_token"),
        auth["user_id"],
        workspace_id,
    )
    if not csrf_token:
        return jsonify({
            "ok": False,
            "error": "You are not a member of that workspace.",
        }), 403

    session["csrf_token"] = csrf_token
    return jsonify({
        "ok": True,
        "workspace": next(
            (
                item
                for item in get_memberships(auth["user_id"])
                if item["workspace_id"] == workspace_id
            ),
            None,
        ),
        "csrf_token": csrf_token,
    })


# ============================================================
# LEVEL 2B — TEAM MANAGEMENT
# ============================================================

@app.route("/api/team/members")
@require_permission("members.read")
def team_members():
    auth = current_auth()
    return jsonify({
        "ok": True,
        "members": list_workspace_members(auth["workspace_id"]),
        "workspace": {
            "id": auth["workspace_id"],
            "name": auth["workspace_name"],
        },
    })


@app.route("/api/team/members/invite", methods=["POST"])
@require_permission("members.manage")
def team_invite():
    auth = current_auth()
    payload = request.get_json(silent=True) or {}

    try:
        result = invite_workspace_member(
            auth["workspace_id"],
            payload.get("email"),
            payload.get("name"),
            payload.get("role", "member"),
        )
        record_audit(
            "member_invited",
            actor=auth["email"],
            entity_type="workspace_member",
            entity_id=str(result["user_id"]),
            metadata={
                "email": str(payload.get("email", "")).strip().lower(),
                "role": str(payload.get("role", "member")).lower(),
                "status": result["status"],
            },
        )
        return jsonify({
            "ok": True,
            "member": result,
        }), 201
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Invite workspace member failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/team/members/<int:user_id>/role", methods=["POST"])
@require_permission("members.manage")
def team_change_role(user_id):
    auth = current_auth()
    payload = request.get_json(silent=True) or {}
    role = str(payload.get("role", "")).strip().lower()

    if user_id == auth["user_id"]:
        return jsonify({
            "ok": False,
            "error": "You cannot change your own role.",
        }), 400

    try:
        membership = get_membership(auth["workspace_id"], user_id)
        if not membership:
            return jsonify({
                "ok": False,
                "error": "Workspace member not found.",
            }), 404

        ok = update_membership_role(
            auth["workspace_id"],
            user_id,
            role,
        )
        if not ok:
            return jsonify({
                "ok": False,
                "error": "Workspace member not found.",
            }), 404

        record_audit(
            "member_role_changed",
            actor=auth["email"],
            entity_type="workspace_member",
            entity_id=str(user_id),
            metadata={"from_role": membership["role"], "to_role": role},
        )
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Change member role failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/team/members/<int:user_id>", methods=["DELETE"])
@require_permission("members.manage")
def team_remove_member(user_id):
    auth = current_auth()

    if user_id == auth["user_id"]:
        return jsonify({
            "ok": False,
            "error": "You cannot remove yourself from the workspace.",
        }), 400

    try:
        membership = get_membership(auth["workspace_id"], user_id)
        if not membership:
            return jsonify({
                "ok": False,
                "error": "Workspace member not found.",
            }), 404

        ok = remove_workspace_member(
            auth["workspace_id"],
            user_id,
        )
        if not ok:
            return jsonify({
                "ok": False,
                "error": "Workspace member not found.",
            }), 404

        record_audit(
            "member_removed",
            actor=auth["email"],
            entity_type="workspace_member",
            entity_id=str(user_id),
            metadata={"role": membership["role"]},
        )
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Remove workspace member failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/workspaces", methods=["POST"])
@require_permission("workspace.manage")
def workspace_create():
    auth = current_auth()
    payload = request.get_json(silent=True) or {}

    try:
        workspace_id = create_workspace(
            payload.get("name"),
            auth["user_id"],
        )
        record_audit(
            "workspace_created",
            actor=auth["email"],
            entity_type="workspace",
            entity_id=str(workspace_id),
            metadata={"name": str(payload.get("name", "")).strip()},
        )
        return jsonify({
            "ok": True,
            "workspace_id": workspace_id,
        }), 201
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Create workspace failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


# ============================================================
# GMAIL CONFIGURATION
# ============================================================

setup_auth(app)

try:
    init_auth_db()
except Exception:
    app.logger.exception("Initial authentication database setup failed.")

GMAIL_CREDENTIALS_PATH = Path(
    os.environ.get(
        "GMAIL_CREDENTIALS_PATH",
        str(BASE_DIR / "gmail_oauth_credentials.json"),
    )
)

GMAIL_OAUTH_STATE_TTL_SECONDS = 10 * 60

def credentials_available(workspace_id=None, account_id=None):
    """
    Report Gmail OAuth readiness.

    OAuth client credentials are needed to connect/reconnect an account.
    Runtime token readiness comes from the workspace-scoped Gmail account
    registry, not from a global GMAIL_TOKEN_JSON environment variable.
    """
    credentials_json = os.environ.get("GMAIL_CREDENTIALS_JSON", "").strip()
    credentials_ok = bool(credentials_json) or GMAIL_CREDENTIALS_PATH.is_file()

    token_ok = False
    if workspace_id is not None:
        account = (
            get_gmail_account(account_id, workspace_id)
            if account_id is not None
            else get_default_gmail_account(workspace_id)
        )
        token_ok = bool(
            account
            and account.get("status") == "connected"
            and get_token_json(
                int(account["id"]),
                workspace_id,
            )
        )

    return credentials_ok, token_ok


# ============================================================
# DATABASE INITIALIZATION
# ============================================================

def initialize_databases():
    """
    Initialize both the email database and campaign database.
    """

    try:
        init_email_db()
    except Exception:
        app.logger.exception(
            "Email database initialization failed."
        )

    try:
        init_campaign_db()
    except Exception:
        app.logger.exception(
            "Campaign database initialization failed."
        )

    try:
        init_notifications_db()
    except Exception:
        app.logger.exception(
            "Notification database initialization failed."
        )

    try:
        init_settings_db()
    except Exception:
        app.logger.exception(
            "Settings database initialization failed."
        )

    try:
        init_audit_db()
    except Exception:
        app.logger.exception(
            "Audit database initialization failed."
        )

    try:
        init_auth_db()
    except Exception:
        app.logger.exception(
            "Authentication database initialization failed."
        )
    try:
        init_gmail_accounts_db()
    except Exception:
        app.logger.exception(
            "Gmail accounts database initialization failed."
        )


# ============================================================
# AGENT STATE
# ============================================================

agent_state = {
    "running": False,
    "started_at": None,
    "last_run": None,
    "last_error": None,
    "last_output": None,
    "workspace_id": None,
    "account_id": None,
    "processes": [],
}


# ============================================================
# CAMPAIGN STATE
# ============================================================

campaign_threads = {}

campaign_scheduler_thread = None
campaign_scheduler_started = False
campaign_scheduler_lock = threading.Lock()

CAMPAIGN_SCHEDULER_INTERVAL = 10


# ============================================================
# CAMPAIGN ATTACHMENTS
# ============================================================

ALLOWED_ATTACHMENT_EXTENSIONS = {
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".svg",
    ".txt",
    ".csv",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
}

MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_SIZE = 20 * 1024 * 1024


def validate_uploaded_attachments(files):
    """
    Validate uploaded campaign attachments.

    Returns:
        (validated_files, error_message)
    """

    validated = []
    total_size = 0

    for uploaded_file in files:

        if uploaded_file is None:
            continue

        filename = str(
            uploaded_file.filename or ""
        ).strip()

        if not filename:
            return [], "Attachment filename is missing."

        safe_name = Path(filename).name

        if safe_name != filename:
            filename = safe_name

        extension = Path(filename).suffix.lower()

        if extension not in ALLOWED_ATTACHMENT_EXTENSIONS:
            return [], (
                f"Attachment '{filename}' is not supported. "
                f"Allowed types: "
                f"{', '.join(sorted(ALLOWED_ATTACHMENT_EXTENSIONS))}."
            )

        try:
            file_data = uploaded_file.read()
        except Exception as exc:
            return [], (
                f"Could not read attachment "
                f"'{filename}': {exc}"
            )

        if not file_data:
            return [], (
                f"Attachment '{filename}' is empty."
            )

        file_size = len(file_data)

        if file_size > MAX_ATTACHMENT_SIZE:
            return [], (
                f"Attachment '{filename}' exceeds the "
                f"20 MB maximum size."
            )

        total_size += file_size

        if total_size > MAX_TOTAL_ATTACHMENT_SIZE:
            return [], (
                "Total attachment size exceeds the "
                "20 MB campaign limit."
            )

        mime_type = (
            uploaded_file.mimetype
            or "application/octet-stream"
        )

        validated.append(
            {
                "filename": filename,
                "mime_type": mime_type,
                "size": file_size,
                "data": file_data,
            }
        )

    return validated, None


def get_campaign_attachment_metadata(
    conn,
    campaign_id,
):
    """
    Return attachment metadata for one campaign.
    """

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
        ORDER BY created_at ASC
        """,
        (campaign_id,),
    ).fetchall()

    return [
        dict(row)
        for row in rows
    ]


# ============================================================
# PIPELINE
# ============================================================

PYTHON = sys.executable

commands = [
    [PYTHON, "-m", "src.gmail_email_connector"],
    [PYTHON, "-m", "src.smart_email_agent"],
    [PYTHON, "-m", "src.notifications"],
    [PYTHON, "-m", "src.urgent_handler"],
    [PYTHON, "-m", "src.gmail_reply_sender"],
]


def _run_command(command, workspace_id=None, account_id=None):
    """
    Run one pipeline command.
    """

    env = os.environ.copy()

    env["GMAIL_CREDENTIALS_PATH"] = str(
        GMAIL_CREDENTIALS_PATH
    )

    selected_workspace_id = (
        str(workspace_id).strip()
        if workspace_id is not None
        else os.environ.get("PLATREMO_WORKSPACE_ID", "").strip()
    )
    if selected_workspace_id.isdigit():
        env["PLATREMO_WORKSPACE_ID"] = selected_workspace_id
        if account_id is not None:
            env["PLATREMO_GMAIL_ACCOUNT_ID"] = str(account_id)
        else:
            default_account = get_default_gmail_account(int(selected_workspace_id))
            if default_account:
                env["PLATREMO_GMAIL_ACCOUNT_ID"] = str(default_account["id"])

    env["PYTHONPATH"] = str(BASE_DIR)

    try:
        result = subprocess.run(
            command,
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
        )

        output = ""

        if result.stdout:
            output += result.stdout

        if result.stderr:
            output += "\n" + result.stderr

        return result.returncode, output.strip()

    except subprocess.TimeoutExpired:
        return 1, "Command timed out after 300 seconds."

    except Exception as exc:
        return 1, str(exc)


def _pipeline(workspace_id, account_id):
    """
    Run the complete email automation pipeline.
    """

    agent_state["running"] = True
    agent_state["started_at"] = time.time()
    agent_state["last_error"] = None
    agent_state["last_output"] = None

    try:
        for command in commands:

            if not agent_state["running"]:
                break

            print(
                "▶️ Running:",
                " ".join(command),
            )

            return_code, output = _run_command(
                command,
                workspace_id=workspace_id,
                account_id=account_id,
            )

            agent_state["last_output"] = output

            print(output)

            if return_code != 0:

                agent_state["last_error"] = (
                    f"Step {' '.join(command)} "
                    f"exited with code {return_code}. "
                    "See last_output for details."
                )

                print(
                    "❌ Pipeline step failed:",
                    agent_state["last_error"],
                )

                break

    except Exception as exc:

        agent_state["last_error"] = str(exc)

        print(
            "❌ Pipeline error:",
            exc,
        )

    finally:

        agent_state["running"] = False

        agent_state["last_run"] = time.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        print("✅ Pipeline finished.")


# ============================================================
# IN-APP NOTIFICATIONS
# ============================================================

@app.route("/api/notifications")
def api_notifications():
    try:
        limit = request.args.get("limit", default=50, type=int)
        unread_only = request.args.get("unread_only", "false").lower() == "true"
        return jsonify(list_notifications(limit=limit, unread_only=unread_only))
    except Exception as exc:
        app.logger.exception("Notifications endpoint failed.")
        return jsonify({
            "notifications": [],
            "unread_count": 0,
            "error": str(exc),
        }), 500


@app.route("/api/notifications/<notification_id>/read", methods=["POST"])
def read_notification(notification_id):
    try:
        ok = mark_notification_read(notification_id)
        if not ok:
            return jsonify({"ok": False, "error": "Notification not found."}), 404
        return jsonify({"ok": True})
    except Exception as exc:
        app.logger.exception("Mark notification read failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/api/notifications/read-all", methods=["POST"])
def read_all_notifications():
    try:
        count = mark_all_notifications_read()
        return jsonify({"ok": True, "marked_read": count})
    except Exception as exc:
        app.logger.exception("Mark all notifications read failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


# ============================================================
# SETTINGS API
# ============================================================

@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    try:
        return jsonify({"ok": True, "settings": get_settings()})
    except Exception as exc:
        app.logger.exception("Get settings failed.")
        return jsonify({"ok": False, "error": str(exc), "settings": {}}), 500


@app.route("/api/settings", methods=["POST"])
@require_permission("settings.manage")
def api_save_settings():
    try:
        data = request.get_json(silent=True) or {}
        settings = data.get("settings", data)
        if not isinstance(settings, dict):
            return jsonify({"ok": False, "error": "Settings must be an object."}), 400
        saved = save_settings(settings)
        record_audit(
            "settings_updated",
            actor="workspace_owner",
            entity_type="settings",
            metadata={"keys": sorted(settings.keys())},
        )
        return jsonify({"ok": True, "settings": saved})
    except Exception as exc:
        app.logger.exception("Save settings failed.")
        return jsonify({"ok": False, "error": str(exc)}), 500


# ============================================================
# AUDIT LOG API
# ============================================================

@app.route("/api/audit-log")
@require_permission("audit.read")
def api_audit_log():
    try:
        limit = request.args.get("limit", default=100, type=int)
        return jsonify({"ok": True, "events": list_audit(limit)})
    except Exception as exc:
        app.logger.exception("Audit log endpoint failed.")
        return jsonify({"ok": False, "error": str(exc), "events": []}), 500


# ============================================================
# BASIC PAGES
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/dashboard")
def dashboard():
    return render_template("index.html")


@app.route("/settings")
def settings():
    return render_template("settings.html")


@app.route("/accounts")
def accounts():
    return render_template("accounts.html")


@app.route("/api/accounts")
@require_permission("accounts.read")
def api_accounts():
    auth = current_auth()
    accounts = list_gmail_accounts(auth["workspace_id"])
    credentials_ok, _token_ok = credentials_available(
        auth["workspace_id"],
        get_default_gmail_account(auth["workspace_id"])["id"]
        if get_default_gmail_account(auth["workspace_id"])
        else None,
    )

    return jsonify({
        "ok": True,
        "gmail": {
            "provider": "gmail",
            "connected": bool(accounts),
            "credentials_configured": bool(credentials_ok),
            "accounts": accounts,
        },
        "outlook": {"provider": "outlook", "connected": False, "available": True},
        "yahoo": {"provider": "yahoo", "connected": False, "available": True},
    })


@app.route("/api/accounts/gmail/connect")
@require_permission("accounts.manage")
def connect_gmail_account():
    auth = current_auth()
    client_config = os.environ.get("GMAIL_CREDENTIALS_JSON", "").strip()
    if not client_config and GMAIL_CREDENTIALS_PATH.is_file():
        client_config = GMAIL_CREDENTIALS_PATH.read_text(encoding="utf-8")
    if not client_config:
        return jsonify({"ok": False, "error": "Gmail OAuth client credentials are not configured."}), 503
    try:
        client_data = json.loads(client_config)
        redirect_uri = os.environ.get("PLATREMO_GMAIL_OAUTH_REDIRECT_URI", request.url_root.rstrip("/") + "/oauth/gmail/callback")
        flow = Flow.from_client_config(client_data, scopes=["https://www.googleapis.com/auth/gmail.modify"])
        flow.redirect_uri = redirect_uri
        authorization_url, state = flow.authorization_url(access_type="offline", include_granted_scopes="true", prompt="consent")
        session["gmail_oauth_state"] = state
        session["gmail_oauth_created_at"] = time.time()
        session["gmail_oauth_workspace_id"] = auth["workspace_id"]
        session["gmail_oauth_user_id"] = auth["user_id"]
        return redirect(authorization_url)
    except Exception as exc:
        app.logger.exception("Could not start Gmail OAuth.")
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.route("/oauth/gmail/callback")
def gmail_oauth_callback():
    auth = current_auth()
    if not auth:
        return redirect("/login")
    expected_state = session.get("gmail_oauth_state")
    created_at = session.get("gmail_oauth_created_at")
    workspace_id = session.get("gmail_oauth_workspace_id")
    oauth_user_id = session.get("gmail_oauth_user_id")
    returned_state = request.args.get("state", "")

    if not expected_state or not returned_state or expected_state != returned_state:
        return "Invalid OAuth state.", 400

    try:
        oauth_age = time.time() - float(created_at)
    except (TypeError, ValueError):
        oauth_age = GMAIL_OAUTH_STATE_TTL_SECONDS + 1

    if oauth_age < 0 or oauth_age > GMAIL_OAUTH_STATE_TTL_SECONDS:
        for key in (
            "gmail_oauth_state",
            "gmail_oauth_created_at",
            "gmail_oauth_workspace_id",
            "gmail_oauth_user_id",
        ):
            session.pop(key, None)
        return "Gmail OAuth session expired. Please start the connection again.", 400

    if not workspace_id or not oauth_user_id:
        return "Gmail OAuth session expired. Please start the connection again.", 400
    if int(workspace_id) != int(auth["workspace_id"]) or int(oauth_user_id) != int(auth["user_id"]):
        return "Gmail OAuth session no longer matches the active workspace. Please start the connection again.", 403

    # OAuth state is single-use. Consume it before exchanging the code so a
    # replayed callback cannot create/update the Gmail connection twice.
    for key in (
        "gmail_oauth_state",
        "gmail_oauth_created_at",
        "gmail_oauth_workspace_id",
        "gmail_oauth_user_id",
    ):
        session.pop(key, None)

    if request.args.get("error"):
        return "Gmail authorization was cancelled.", 400

    client_config = os.environ.get("GMAIL_CREDENTIALS_JSON", "").strip()
    if not client_config and GMAIL_CREDENTIALS_PATH.is_file():
        client_config = GMAIL_CREDENTIALS_PATH.read_text(encoding="utf-8")
    if not client_config:
        return "Gmail OAuth client credentials are not configured.", 503
    try:
        client_data = json.loads(client_config)
        redirect_uri = os.environ.get("PLATREMO_GMAIL_OAUTH_REDIRECT_URI", request.url_root.rstrip("/") + "/oauth/gmail/callback")
        flow = Flow.from_client_config(client_data, scopes=["https://www.googleapis.com/auth/gmail.modify"], state=expected_state)
        flow.redirect_uri = redirect_uri
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials
        service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        profile = service.users().getProfile(userId="me").execute()
        email_address = str(profile.get("emailAddress", "")).strip().lower()
        if not email_address:
            return "Google did not return a Gmail address.", 502
        account_id = upsert_gmail_account(
            workspace_id=int(workspace_id),
            user_id=int(oauth_user_id),
            email=email_address,
            token_json=credentials.to_json(),
            display_name=email_address,
        )
        record_audit(
            "gmail_account_connected",
            actor=auth["email"],
            entity_type="gmail_account",
            entity_id=str(account_id),
            metadata={"email": email_address},
        )
        return redirect("/accounts?connected=1")
    except Exception:
        app.logger.exception("Gmail OAuth callback failed.")
        return "Gmail connection failed. Please try again.", 500


@app.route("/api/accounts/gmail/<int:account_id>/default", methods=["POST"])
@require_permission("accounts.manage")
def set_gmail_default(account_id):
    auth = current_auth()
    if not set_default_gmail_account(account_id, auth["workspace_id"]):
        return jsonify({"ok": False, "error": "Gmail account not found."}), 404
    record_audit("gmail_account_default_changed", actor=auth["email"], entity_type="gmail_account", entity_id=str(account_id), metadata={})
    return jsonify({"ok": True})


@app.route("/api/accounts/gmail/<int:account_id>", methods=["DELETE"])
@require_permission("accounts.manage")
def delete_gmail_account(account_id):
    auth = current_auth()
    account = get_gmail_account(account_id, auth["workspace_id"])
    if not account:
        return jsonify({"ok": False, "error": "Gmail account not found."}), 404
    if (
        agent_state["running"]
        and agent_state["workspace_id"] == auth["workspace_id"]
        and agent_state["account_id"] == account_id
    ):
        return jsonify({
            "ok": False,
            "error": "This Gmail account is currently used by the running email agent. Stop the agent before removing it.",
        }), 409
    if not remove_gmail_account(account_id, auth["workspace_id"]):
        return jsonify({"ok": False, "error": "Could not remove Gmail account."}), 500
    record_audit("gmail_account_removed", actor=auth["email"], entity_type="gmail_account", entity_id=str(account_id), metadata={"email": account["email"]})
    return jsonify({"ok": True})

@app.route("/intro")
def intro():
    return render_template("intro.html")


@app.route("/email-agent")
def email_agent():
    return render_template("email_agent.html")


@app.route("/notifications")
def notifications():
    return render_template("notifications.html")


@app.route("/review")
def review():
    return render_template("review.html")


@app.route("/history")
def history():
    return render_template("history.html")


@app.route("/campaigns")
def campaigns():
    return render_template("campaigns.html")


# ============================================================
# AGENT STATUS
# ============================================================

@app.route("/api/agent/status")
def agent_status():

    auth = current_auth()
    same_workspace = (
        agent_state["workspace_id"] is None
        or agent_state["workspace_id"] == auth["workspace_id"]
    )
    selected_account = None
    if same_workspace and agent_state["account_id"] is not None:
        selected_account = get_gmail_account(
            agent_state["account_id"],
            auth["workspace_id"],
        )

    credentials_ok, token_ok = credentials_available(
        auth["workspace_id"],
        selected_account["id"] if selected_account else None,
    )

    return jsonify(
        {
            "running": bool(agent_state["running"] and same_workspace),
            "started_at": agent_state["started_at"] if same_workspace else None,
            "last_run": agent_state["last_run"] if same_workspace else None,
            "last_error": agent_state["last_error"] if same_workspace else None,
            "last_output": agent_state["last_output"] if same_workspace else None,
            "credentials_available": credentials_ok,
            "token_available": token_ok,
            "account": (
                {
                    "id": selected_account["id"],
                    "email": selected_account["email"],
                    "status": selected_account["status"],
                    "is_default": bool(selected_account["is_default"]),
                }
                if selected_account
                else None
            ),
            "account_id": selected_account["id"] if selected_account else None,
            "credentials_path": str(GMAIL_CREDENTIALS_PATH),
            "token_path": None,
            "status": (
                "Running"
                if agent_state["running"] and same_workspace
                else "Stopped"
            ),
        }
    )


# ============================================================
# START AGENT
# ============================================================

@app.route(
    "/api/agent/start",
    methods=["POST"],
)
@require_permission("automation.manage")
def start_agent():

    auth = current_auth()

    if agent_state["running"]:
        if agent_state["workspace_id"] == auth["workspace_id"]:
            return jsonify(
                {
                    "ok": False,
                    "message": "Agent is already running for this workspace.",
                }
            )
        return jsonify(
            {
                "ok": False,
                "message": "The email agent is currently running for another workspace.",
            }
        ), 409

    payload = request.get_json(silent=True) or {}
    requested_account_id = payload.get("account_id")

    try:
        requested_account_id = (
            int(requested_account_id)
            if requested_account_id not in (None, "")
            else None
        )
    except (TypeError, ValueError):
        return jsonify(
            {
                "ok": False,
                "error": "Invalid Gmail account.",
            }
        ), 400

    if requested_account_id is not None:
        selected_account = get_gmail_account(
            requested_account_id,
            auth["workspace_id"],
        )
        if not selected_account or selected_account.get("status") != "connected":
            return jsonify(
                {
                    "ok": False,
                    "error": "The selected Gmail account is not available in this workspace.",
                }
            ), 400
    else:
        selected_account = get_default_gmail_account(auth["workspace_id"])

    if not selected_account:
        return jsonify(
            {
                "ok": False,
                "error": "Connect a Gmail account in Email Accounts before starting the agent.",
            }
        ), 400

    # Preflight the selected account before changing agent state.
    # This catches revoked/expired OAuth tokens synchronously instead of
    # reporting "started" while the background pipeline fails immediately.
    try:
        GmailEmailConnector(
            account_id=selected_account["id"],
            workspace_id=auth["workspace_id"],
        )
    except Exception as exc:
        app.logger.warning(
            "Gmail account %s failed agent preflight: %s",
            selected_account["id"],
            exc,
        )
        return jsonify({
            "ok": False,
            "error": str(exc),
            "account_id": selected_account["id"],
            "account_email": selected_account["email"],
        }), 400

    previous_account_id = (
        agent_state["account_id"]
        if agent_state["workspace_id"] == auth["workspace_id"]
        else None
    )

    if (
        previous_account_id is not None
        and previous_account_id != selected_account["id"]
    ):
        record_audit(
            "agent_account_changed",
            actor=auth["email"],
            entity_type="agent",
            entity_id="email-agent",
            metadata={
                "workspace_id": auth["workspace_id"],
                "from_account_id": previous_account_id,
                "to_account_id": selected_account["id"],
                "to_account_email": selected_account["email"],
            },
        )

    agent_state["workspace_id"] = auth["workspace_id"]
    agent_state["account_id"] = selected_account["id"]
    agent_state["running"] = True
    agent_state["started_at"] = time.time()
    agent_state["last_error"] = None
    agent_state["last_output"] = None

    thread = threading.Thread(
        target=_pipeline,
        args=(auth["workspace_id"], selected_account["id"]),
        daemon=True,
    )

    thread.start()

    record_audit(
        "agent_started",
        actor=auth["email"],
        entity_type="agent",
        entity_id="email-agent",
        metadata={
            "workspace_id": auth["workspace_id"],
            "account_id": selected_account["id"],
            "account_email": selected_account["email"],
        },
    )

    return jsonify(
        {
            "ok": True,
            "message": "Agent started.",
            "account": {
                "id": selected_account["id"],
                "email": selected_account["email"],
            },
        }
    )


# ============================================================
# STOP AGENT
# ============================================================

@app.route(
    "/api/agent/stop",
    methods=["POST"],
)
@require_permission("automation.manage")
def stop_agent():

    auth = current_auth()
    if not agent_state["running"]:
        return jsonify({"ok": True, "message": "Agent is already stopped."})
    if agent_state["workspace_id"] != auth["workspace_id"]:
        return jsonify(
            {
                "ok": False,
                "error": "The running email agent belongs to another workspace.",
            }
        ), 403

    agent_state["running"] = False

    record_audit(
        "agent_stop_requested",
        actor=auth["email"],
        entity_type="agent",
        entity_id="email-agent",
        metadata={
            "workspace_id": auth["workspace_id"],
            "account_id": agent_state["account_id"],
        },
    )

    return jsonify(
        {
            "ok": True,
            "message": "Stop requested.",
            "account_id": agent_state["account_id"],
        }
    )


def _workspace_gmail_account_ids(workspace_id: int) -> list[int]:
    return [
        int(account["id"])
        for account in list_gmail_accounts(workspace_id)
        if account.get("status") == "connected"
    ]


# ============================================================
# STATS
# ============================================================

@app.route("/api/stats")
def get_stats():

    try:

        auth = current_auth()
        stats = get_email_stats(
            _workspace_gmail_account_ids(
                auth["workspace_id"]
            )
        )

        return jsonify(
            {
                "total": stats.get("total", 0),
                "processed": stats.get(
                    "processed",
                    0,
                ),
                "sent": stats.get(
                    "sent",
                    0,
                ),
                "human_review": stats.get(
                    "human_review",
                    0,
                ),
                "urgent": stats.get(
                    "urgent",
                    0,
                ),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Stats endpoint failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "total": 0,
                "processed": 0,
                "sent": 0,
                "human_review": 0,
                "urgent": 0,
            }
        ), 500


# ============================================================
# HISTORY STATS
# ============================================================

@app.route("/api/history-stats")
def history_stats():

    try:

        auth = current_auth()
        stats = get_history_stats(
            account_ids=_workspace_gmail_account_ids(
                auth["workspace_id"]
            )
        )

        return jsonify(
            {
                "total": stats.get(
                    "total",
                    0,
                ),
                "auto_replies": stats.get(
                    "auto_replies",
                    0,
                ),
                "human_reviews": stats.get(
                    "human_reviews",
                    0,
                ),
                "promotions": stats.get(
                    "promotions",
                    0,
                ),
                "spam": stats.get(
                    "spam",
                    0,
                ),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "History stats failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "total": 0,
                "auto_replies": 0,
                "human_reviews": 0,
                "promotions": 0,
                "spam": 0,
            }
        ), 500


# ============================================================
# PENDING EMAILS
# ============================================================

@app.route("/api/pending-emails")
def pending_emails():

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"emails": [], "count": 0})

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        rows = conn.execute(
            f"""
            SELECT
                message_id,
                thread_id,
                sender,
                recipient,
                subject,
                body,
                timestamp,
                status,
                decision_action,
                decision_reason,
                decision_intent,
                decision_urgency,
                requires_human,
                human_review_status,
                created_at
            FROM emails
            WHERE account_id IN ({placeholders})
              AND status = 'processed'
            ORDER BY
                COALESCE(
                    NULLIF(timestamp, ''),
                    created_at
                ) DESC,
                id DESC
            LIMIT 100
            """,
            tuple(account_ids),
        ).fetchall()

        conn.close()

        emails = [
            dict(row)
            for row in rows
        ]

        return jsonify(
            {
                "emails": emails,
                "count": len(emails),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Pending emails endpoint failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "emails": [],
                "count": 0,
            }
        ), 500


# ============================================================
# HUMAN REVIEW QUEUE
# ============================================================

@app.route("/api/human-review-queue")
def human_review_queue():

    try:

        auth = current_auth()
        emails = get_human_review_queue(
            limit=100,
            account_ids=_workspace_gmail_account_ids(auth["workspace_id"]),
        )

        return jsonify(
            {
                "emails": emails,
                "count": len(emails),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Human review queue failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "emails": [],
                "count": 0,
            }
        ), 500


# ============================================================
# RESOLVE HUMAN REVIEW EMAIL
# ============================================================

@app.route(
    "/api/email/<email_id>/resolve",
    methods=["POST"],
)
@require_permission("email.manage")
def resolve_email(email_id):

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"ok": False, "error": "Email not found"}), 404

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        row = conn.execute(
            f"""
            SELECT message_id
            FROM emails
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        ).fetchone()

        if not row:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": "Email not found",
                }
            ), 404

        conn.execute(
            f"""
            UPDATE emails
            SET
                human_review_status = 'resolved',
                decision_action = 'resolved',
                reviewed_at = CURRENT_TIMESTAMP,
                requires_human = 0
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        )

        conn.commit()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "message_id": email_id,
                "status": "resolved",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Resolve email failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# EMAIL DETAILS
# ============================================================

@app.route("/api/email/<email_id>")
def email_details(email_id):

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"error": "Email not found"}), 404

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        row = conn.execute(
            f"""
            SELECT *
            FROM emails
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        ).fetchone()

        conn.close()

        if not row:
            return jsonify(
                {
                    "error": "Email not found",
                }
            ), 404

        return jsonify(
            dict(row)
        )

    except Exception as exc:

        app.logger.exception(
            "Email details failed."
        )

        return jsonify(
            {
                "error": str(exc),
            }
        ), 500


# ============================================================
# APPROVE EMAIL
# ============================================================

@app.route(
    "/api/email/<email_id>/approve",
    methods=["POST"],
)
@require_permission("email.manage")
def approve_email(email_id):

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"ok": False, "error": "Email not found"}), 404

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        row = conn.execute(
            f"""
            SELECT message_id
            FROM emails
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        ).fetchone()

        if not row:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": "Email not found",
                }
            ), 404

        conn.execute(
            f"""
            UPDATE emails
            SET
                decision_action = 'approved',
                human_review_status = 'approved',
                requires_human = 0,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        )

        conn.commit()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "message_id": email_id,
                "status": "approved",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Approve email failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# REJECT EMAIL
# ============================================================

@app.route(
    "/api/email/<email_id>/reject",
    methods=["POST"],
)
@require_permission("email.manage")
def reject_email(email_id):

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"ok": False, "error": "Email not found"}), 404

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        row = conn.execute(
            f"""
            SELECT message_id
            FROM emails
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        ).fetchone()

        if not row:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": "Email not found",
                }
            ), 404

        conn.execute(
            f"""
            UPDATE emails
            SET
                decision_action = 'rejected',
                human_review_status = 'rejected',
                requires_human = 0,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
              AND account_id IN ({placeholders})
            """,
            (email_id, *account_ids),
        )

        conn.commit()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "message_id": email_id,
                "status": "rejected",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Reject email failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# PROCESS EMAILS
# ============================================================

@app.route(
    "/api/process-emails",
    methods=["POST"],
)
@require_permission("email.manage")
def process_emails():

    try:

        auth = current_auth()
        if agent_state["running"]:
            if agent_state["workspace_id"] == auth["workspace_id"]:
                return jsonify(
                    {
                        "ok": False,
                        "error": "Agent is already running for this workspace.",
                    }
                ), 409
            return jsonify(
                {
                    "ok": False,
                    "error": "The email agent is currently running for another workspace.",
                }
            ), 409

        default_account = get_default_gmail_account(auth["workspace_id"])
        if not default_account:
            return jsonify(
                {
                    "ok": False,
                    "error": "Connect a Gmail account before processing emails.",
                }
            ), 400

        agent_state["workspace_id"] = auth["workspace_id"]
        agent_state["account_id"] = default_account["id"]
        agent_state["running"] = True
        agent_state["started_at"] = time.time()
        agent_state["last_error"] = None
        agent_state["last_output"] = None

        thread = threading.Thread(
            target=_pipeline,
            args=(auth["workspace_id"], default_account["id"]),
            daemon=True,
        )

        thread.start()

        return jsonify(
            {
                "ok": True,
                "message": "Email processing started.",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Process emails failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# TRIGGER JOBS
# ============================================================

@app.route(
    "/api/trigger-jobs",
    methods=["POST"],
)
@require_permission("automation.manage")
def trigger_jobs():

    try:

        notification_count = check_and_notify()
        reply_count = send_replies()

        return jsonify(
            {
                "ok": True,
                "notifications": notification_count,
                "replies": reply_count,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Trigger jobs failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# EMAIL HISTORY
# ============================================================

@app.route("/api/email-history")
def email_history():

    try:

        limit_raw = request.args.get(
            "limit",
            "500",
        )

        offset_raw = request.args.get(
            "offset",
            "0",
        )

        try:
            limit = max(
                1,
                min(
                    int(limit_raw),
                    1000,
                ),
            )
        except ValueError:
            limit = 500

        try:
            offset = max(
                0,
                int(offset_raw),
            )
        except ValueError:
            offset = 0

        auth = current_auth()
        emails = get_email_history(
            limit=limit,
            offset=offset,
            account_ids=_workspace_gmail_account_ids(auth["workspace_id"]),
        )

        return jsonify(
            {
                "emails": emails,
                "count": len(emails),
                "limit": limit,
                "offset": offset,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Email history failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "emails": [],
                "count": 0,
            }
        ), 500


# ============================================================
# SPAM EMAILS
# ============================================================

@app.route("/api/spam-emails")
def spam_emails():

    try:

        auth = current_auth()
        account_ids = _workspace_gmail_account_ids(auth["workspace_id"])
        if not account_ids:
            return jsonify({"emails": [], "count": 0})

        init_email_db()

        conn = get_connection()
        placeholders = ", ".join("?" for _ in account_ids)

        rows = conn.execute(
            f"""
            SELECT *
            FROM emails
            WHERE account_id IN ({placeholders})
              AND
                LOWER(
                    COALESCE(
                        decision_intent,
                        ''
                    )
                ) = 'spam'
            ORDER BY
                CASE
                    WHEN timestamp IS NULL
                         OR timestamp = ''
                    THEN created_at
                    ELSE timestamp
                END DESC,
                id DESC
            LIMIT 500
            """
        ).fetchall()

        conn.close()

        emails = [
            dict(row)
            for row in rows
        ]

        return jsonify(
            {
                "emails": emails,
                "count": len(emails),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Spam emails failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "emails": [],
                "count": 0,
            }
        ), 500

# ============================================================
# CAMPAIGN HELPERS
# ============================================================

EMAIL_PATTERN = re.compile(
    r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
)


def valid_email(email):
    return bool(
        EMAIL_PATTERN.match(
            str(email).strip()
        )
    )


def normalize_recipients(recipients):
    """
    Normalize recipient input.
    """

    normalized = []
    seen = set()

    for item in recipients:

        if isinstance(item, str):

            email = item.strip()
            name = ""

        elif isinstance(item, dict):

            email = str(
                item.get("email", "")
            ).strip()

            name = str(
                item.get("name", "")
            ).strip()

        else:
            continue

        if not valid_email(email):
            continue

        key = email.lower()

        if key in seen:
            continue

        seen.add(key)

        personalization = {}

        if name:
            personalization["name"] = name

        normalized.append(
            {
                "email": email,
                "name": name,
                "personalization_data": personalization,
            }
        )

    return normalized


def normalize_scheduled_at(value):
    """
    Convert a scheduled datetime into UTC ISO format.
    """

    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    try:

        parsed = datetime.fromisoformat(
            value.replace(
                "Z",
                "+00:00",
            )
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        parsed = parsed.astimezone(
            timezone.utc
        )

        return parsed.isoformat()

    except ValueError:
        return None


def scheduled_time_is_future(value):

    if not value:
        return False

    try:

        scheduled = datetime.fromisoformat(
            value.replace(
                "Z",
                "+00:00",
            )
        )

        if scheduled.tzinfo is None:
            scheduled = scheduled.replace(
                tzinfo=timezone.utc
            )

        now = datetime.now(
            timezone.utc
        )

        return scheduled > now

    except ValueError:
        return False


# ============================================================
# CAMPAIGNS - LIST
# ============================================================

@app.route("/api/campaigns")
def get_campaigns():

    try:

        auth = current_auth()
        workspace_id = auth["workspace_id"]

        init_campaign_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT
                id,
                name,
                subject,
                body,
                sender_email,
                account_id,
                workspace_id,
                recipient_count,
                speed_setting,
                scheduled_at,
                started_at,
                completed_at,
                status,
                created_at
            FROM campaigns
            WHERE workspace_id = ?
            ORDER BY created_at DESC
            """,
            (workspace_id,),
        ).fetchall()

        campaigns_data = []

        for row in rows:

            campaign = dict(row)

            campaign_id = campaign["id"]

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
                    ) AS pending
                FROM campaign_recipients
                WHERE campaign_id = ?
                """,
                (campaign_id,),
            ).fetchone()

            attachment_count = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM campaign_attachments
                WHERE campaign_id = ?
                """,
                (campaign_id,),
            ).fetchone()["count"]

            campaign["attachments"] = []

            campaign["attachment_count"] = (
                attachment_count or 0
            )

            campaign["stats"] = {
                "total": stats["total"] or 0,
                "sent": stats["sent"] or 0,
                "failed": stats["failed"] or 0,
                "pending": stats["pending"] or 0,
            }

            campaigns_data.append(
                campaign
            )

        conn.close()

        return jsonify(
            {
                "campaigns": campaigns_data,
                "count": len(campaigns_data),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaigns endpoint failed."
        )

        return jsonify(
            {
                "error": str(exc),
                "campaigns": [],
                "count": 0,
            }
        ), 500


# ============================================================
# CAMPAIGNS - CREATE
# ============================================================

@app.route(
    "/api/campaigns",
    methods=["POST"],
)
@require_permission("campaigns.manage")
def create_campaign():

    if request.content_type and (
        request.content_type.startswith(
            "multipart/form-data"
        )
    ):

        data = request.form.to_dict()

        recipients_raw = data.get(
            "recipients",
            "[]",
        )

        try:
            recipients = json.loads(
                recipients_raw
            )
        except (
            TypeError,
            json.JSONDecodeError,
        ):
            recipients = []

        uploaded_files = request.files.getlist(
            "attachments"
        )

    else:

        data = request.get_json(
            silent=True
        ) or {}

        recipients = data.get(
            "recipients",
            [],
        )

        uploaded_files = []

    name = str(
        data.get("name", "")
    ).strip()

    subject = str(
        data.get("subject", "")
    ).strip()

    body = str(
        data.get("body", "")
    )

    sender_email = str(
        data.get("sender_email", "")
    ).strip()

    speed_setting = str(
        data.get(
            "speed_setting",
            "normal",
        )
    ).strip().lower()

    scheduled_at_input = data.get(
        "scheduled_at"
    )

    action = str(
        data.get(
            "action",
            "draft",
        )
    ).strip().lower()

    if not name:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Campaign name is required."
                ),
            }
        ), 400

    if not subject:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Campaign subject is required."
                ),
            }
        ), 400

    if not body.strip():
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Campaign message is required."
                ),
            }
        ), 400

    if not sender_email:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Sender email is required."
                ),
            }
        ), 400

    if not valid_email(sender_email):
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Sender email is not valid."
                ),
            }
        ), 400

    if speed_setting not in {
        "slow",
        "normal",
        "fast",
    }:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Speed must be slow, normal, "
                    "or fast."
                ),
            }
        ), 400

    if action not in {
        "draft",
        "send",
        "schedule",
    }:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Action must be draft, send, "
                    "or schedule."
                ),
            }
        ), 400

    scheduled_at = None

    if action == "schedule":

        scheduled_at = normalize_scheduled_at(
            scheduled_at_input
        )

        if not scheduled_at:
            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "A valid future date and "
                        "time are required."
                    ),
                }
            ), 400

        if not scheduled_time_is_future(
            scheduled_at
        ):
            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Scheduled time must be "
                        "in the future."
                    ),
                }
            ), 400

    if not isinstance(
        recipients,
        list,
    ):
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Recipients must be a list."
                ),
            }
        ), 400

    normalized = normalize_recipients(
        recipients
    )

    if not normalized:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "At least one valid recipient "
                    "is required."
                ),
            }
        ), 400

    attachments, attachment_error = (
        validate_uploaded_attachments(
            uploaded_files
        )
    )

    if attachment_error:
        return jsonify(
            {
                "ok": False,
                "error": attachment_error,
            }
        ), 400

    conn = None

    try:

        auth = current_auth()
        workspace_id = auth["workspace_id"]
        gmail_account = get_default_gmail_account(workspace_id)

        if not gmail_account or gmail_account.get("status") != "connected":
            return jsonify({
                "ok": False,
                "error": "Connect a Gmail account before creating a campaign.",
            }), 400

        if sender_email.lower() != str(gmail_account.get("email", "")).lower():
            return jsonify({
                "ok": False,
                "error": "Sender email must match the selected Gmail account.",
            }), 400

        init_campaign_db()

        campaign_id = str(
            uuid.uuid4()
        )

        initial_status = (
            "scheduled"
            if action == "schedule"
            else "draft"
        )

        conn = get_connection()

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
                gmail_account["id"],
                len(normalized),
                speed_setting,
                scheduled_at,
                initial_status,
            ),
        )

        for recipient in normalized:

            recipient_id = str(
                uuid.uuid4()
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
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    recipient_id,
                    campaign_id,
                    recipient["email"],
                    recipient["name"],
                    json.dumps(
                        recipient[
                            "personalization_data"
                        ]
                    ),
                    "pending",
                ),
            )

        for attachment in attachments:

            attachment_id = str(
                uuid.uuid4()
            )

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
                    attachment["filename"],
                    attachment["mime_type"],
                    attachment["size"],
                    attachment["data"],
                ),
            )

        if action == "schedule":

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
                    str(uuid.uuid4()),
                    campaign_id,
                    "scheduled",
                    (
                        "Campaign scheduled for "
                        f"{scheduled_at}"
                    ),
                ),
            )

        if attachments:

            attachment_names = ", ".join(
                attachment["filename"]
                for attachment in attachments
            )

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
                    str(uuid.uuid4()),
                    campaign_id,
                    "attachments_added",
                    (
                        f"{len(attachments)} attachment(s): "
                        f"{attachment_names}"
                    ),
                ),
            )

        conn.commit()

        conn.close()
        conn = None

        if action == "schedule":
            create_notification(
                "campaign_scheduled",
                "Campaign scheduled",
                f"{name} is scheduled for {scheduled_at}.",
                "campaign",
                campaign_id,
            )
            send_event_notification(
                "📅 CAMPAIGN SCHEDULED",
                f"{name}\nScheduled for {scheduled_at}",
            )
        elif action == "send":
            create_notification(
                "campaign_started",
                "Campaign sending started",
                f"{name} started sending to {len(normalized)} recipient(s).",
                "campaign",
                campaign_id,
            )
            send_event_notification(
                "📤 CAMPAIGN SENDING",
                f"{name}\nSending to {len(normalized)} recipient(s).",
            )

        if action == "send":

            started = start_campaign_thread(
                campaign_id
            )

            if not started:

                return jsonify(
                    {
                        "ok": True,
                        "campaign_id": campaign_id,
                        "recipient_count": len(
                            normalized
                        ),
                        "attachment_count": len(
                            attachments
                        ),
                        "status": initial_status,
                        "scheduled_at": scheduled_at,
                        "message": (
                            "Campaign created, "
                            "but sending did not start."
                        ),
                    }
                ), 201

            return jsonify(
                {
                    "ok": True,
                    "campaign_id": campaign_id,
                    "recipient_count": len(
                        normalized
                    ),
                    "attachment_count": len(
                        attachments
                    ),
                    "status": "sending",
                    "scheduled_at": scheduled_at,
                }
            ), 201

        return jsonify(
            {
                "ok": True,
                "campaign_id": campaign_id,
                "recipient_count": len(
                    normalized
                ),
                "attachment_count": len(
                    attachments
                ),
                "status": initial_status,
                "scheduled_at": scheduled_at,
            }
        ), 201

    except Exception as exc:

        if conn is not None:

            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass

        app.logger.exception(
            "Create campaign failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# CAMPAIGN DETAILS
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>"
)
def campaign_details(campaign_id):

    try:

        auth = current_auth()
        workspace_id = auth["workspace_id"]

        init_campaign_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT
                id,
                name,
                subject,
                body,
                sender_email,
                account_id,
                workspace_id,
                recipient_count,
                speed_setting,
                scheduled_at,
                started_at,
                completed_at,
                status,
                created_at
            FROM campaigns
            WHERE id = ?
              AND workspace_id = ?
            """,
            (campaign_id, workspace_id),
        ).fetchone()

        if not row:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign not found."
                    ),
                }
            ), 404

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

        recipients = conn.execute(
            """
            SELECT
                id,
                email,
                name,
                status,
                sent_at,
                error_message
            FROM campaign_recipients
            WHERE campaign_id = ?
            ORDER BY id ASC
            """,
            (campaign_id,),
        ).fetchall()

        attachments = (
            get_campaign_attachment_metadata(
                conn,
                campaign_id,
            )
        )

        conn.close()

        campaign = dict(row)

        campaign["stats"] = {
            "total": stats["total"] or 0,
            "sent": stats["sent"] or 0,
            "failed": stats["failed"] or 0,
            "pending": stats["pending"] or 0,
            "skipped": stats["skipped"] or 0,
        }

        campaign["analytics"] = (
            get_campaign_analytics(
                campaign_id
            )
        )

        campaign["recipients"] = [
            dict(recipient)
            for recipient in recipients
        ]

        campaign["attachments"] = attachments

        campaign["attachment_count"] = len(
            attachments
        )

        return jsonify(
            {
                "ok": True,
                "campaign": campaign,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaign details failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# CAMPAIGN ANALYTICS
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>/analytics"
)
def campaign_analytics(campaign_id):

    try:

        init_campaign_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT id
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        conn.close()

        if not row:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign not found."
                    ),
                }
            ), 404

        analytics = get_campaign_analytics(
            campaign_id
        )

        return jsonify(
            {
                "ok": True,
                "campaign_id": campaign_id,
                "analytics": analytics,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaign analytics failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# CAMPAIGN SEND WORKER
# ============================================================

def _run_campaign(campaign_id):

    try:

        print(
            f"🚀 Starting campaign: {campaign_id}"
        )

        campaign = get_campaign(campaign_id) or {}
        sender = CampaignSender(
            credentials_path=str(
                GMAIL_CREDENTIALS_PATH
            ),
            account_id=campaign.get("account_id"),
            workspace_id=(
                int(os.environ["PLATREMO_WORKSPACE_ID"])
                if os.environ.get("PLATREMO_WORKSPACE_ID", "").isdigit()
                else None
            ),
        )

        result = sender.process_campaign(
            campaign_id
        )

        print(
            f"✅ Campaign finished: {campaign_id}"
        )

        print(
            "Campaign result:",
            result,
        )

        sent_count = int((result or {}).get("sent", 0) or 0)
        failed_count = int((result or {}).get("failed", 0) or 0)

        if failed_count > 0 and sent_count == 0:
            create_notification(
                "campaign_failed",
                "Campaign failed",
                f"Campaign {campaign_id} could not deliver any recipients.",
                "campaign",
                campaign_id,
            )
            send_event_notification(
                "⚠️ CAMPAIGN FAILED",
                f"Campaign {campaign_id} could not deliver any recipients.",
            )
        else:
            create_notification(
                "campaign_completed",
                "Campaign finished",
                f"Campaign {campaign_id} finished: {sent_count} sent, {failed_count} failed.",
                "campaign",
                campaign_id,
            )
            send_event_notification(
                "✅ CAMPAIGN FINISHED",
                f"Campaign {campaign_id}\n{sent_count} sent · {failed_count} failed",
            )

    except Exception as exc:

        app.logger.exception(
            f"Campaign {campaign_id} failed."
        )

        try:

            init_campaign_db()

            conn = get_connection()

            conn.execute(
                """
                UPDATE campaigns
                SET
                    status = 'failed',
                    completed_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (campaign_id,),
            )

            conn.execute(
                """
                UPDATE campaign_recipients
                SET
                    status = CASE
                        WHEN status IN (
                            'pending',
                            'sending'
                        )
                        THEN 'failed'
                        ELSE status
                    END,
                    error_message = CASE
                        WHEN status IN (
                            'pending',
                            'sending'
                        )
                        THEN ?
                        ELSE error_message
                    END
                WHERE campaign_id = ?
                """,
                (
                    str(exc),
                    campaign_id,
                ),
            )

            conn.commit()
            conn.close()

            create_notification(
                "campaign_failed",
                "Campaign failed",
                f"Campaign {campaign_id} failed: {exc}",
                "campaign",
                campaign_id,
            )
            send_event_notification(
                "⚠️ CAMPAIGN FAILED",
                f"Campaign {campaign_id} failed.\n{exc}",
            )

        except Exception:

            app.logger.exception(
                "Could not update failed campaign."
            )

    finally:

        campaign_threads.pop(
            campaign_id,
            None,
        )


# ============================================================
# START CAMPAIGN THREAD
# ============================================================

def start_campaign_thread(campaign_id):

    if campaign_id in campaign_threads:

        existing_thread = campaign_threads[
            campaign_id
        ]

        if existing_thread.is_alive():
            return False

        campaign_threads.pop(
            campaign_id,
            None,
        )

    thread = threading.Thread(
        target=_run_campaign,
        args=(campaign_id,),
        daemon=True,
    )

    campaign_threads[campaign_id] = thread

    thread.start()

    return True


# ============================================================
# CAMPAIGN SCHEDULER
# ============================================================

def _campaign_scheduler_loop():

    print(
        "🕒 Campaign scheduler started."
    )

    while True:

        try:

            init_campaign_db()

            now = datetime.now(
                timezone.utc
            )

            conn = get_connection()

            rows = conn.execute(
                """
                SELECT
                    id,
                    scheduled_at,
                    status
                FROM campaigns
                WHERE
                    status = 'scheduled'
                    AND scheduled_at IS NOT NULL
                ORDER BY scheduled_at ASC
                LIMIT 100
                """
            ).fetchall()

            conn.close()

            for row in rows:

                campaign_id = row["id"]

                scheduled_at = row[
                    "scheduled_at"
                ]

                if not scheduled_at:
                    continue

                try:

                    scheduled_time = (
                        datetime.fromisoformat(
                            str(
                                scheduled_at
                            ).replace(
                                "Z",
                                "+00:00",
                            )
                        )
                    )

                    if scheduled_time.tzinfo is None:

                        scheduled_time = (
                            scheduled_time.replace(
                                tzinfo=timezone.utc
                            )
                        )

                    scheduled_time = (
                        scheduled_time.astimezone(
                            timezone.utc
                        )
                    )

                except ValueError:

                    app.logger.error(
                        "Invalid scheduled_at for "
                        f"campaign {campaign_id}: "
                        f"{scheduled_at}"
                    )

                    continue

                if scheduled_time > now:
                    continue

                credentials_ok, token_ok = (
                    credentials_available()
                )

                if not credentials_ok or not token_ok:

                    app.logger.warning(
                        "Scheduled campaign "
                        f"{campaign_id} is due, but Gmail "
                        "credentials/token are unavailable."
                    )

                    continue

                with campaign_scheduler_lock:

                    check_conn = get_connection()

                    current = check_conn.execute(
                        """
                        SELECT status
                        FROM campaigns
                        WHERE id = ?
                        """,
                        (campaign_id,),
                    ).fetchone()

                    if not current:

                        check_conn.close()

                        continue

                    current_status = str(
                        current["status"]
                    ).lower()

                    if current_status != "scheduled":

                        check_conn.close()

                        continue

                    started = start_campaign_thread(
                        campaign_id
                    )

                    check_conn.close()

                    if started:

                        create_notification(
                            "campaign_started",
                            "Scheduled campaign is sending",
                            f"Scheduled campaign {campaign_id} is now sending.",
                            "campaign",
                            campaign_id,
                        )
                        send_event_notification(
                            "📤 SCHEDULED CAMPAIGN SENDING",
                            f"Campaign {campaign_id} is now sending.",
                        )

                        print(
                            "⏰ Scheduled campaign "
                            "is due:",
                            campaign_id,
                        )

        except Exception:

            app.logger.exception(
                "Campaign scheduler error."
            )

        time.sleep(
            CAMPAIGN_SCHEDULER_INTERVAL
        )


def start_campaign_scheduler():

    global campaign_scheduler_thread
    global campaign_scheduler_started

    if campaign_scheduler_started:
        return

    with campaign_scheduler_lock:

        if campaign_scheduler_started:
            return

        campaign_scheduler_started = True

        campaign_scheduler_thread = (
            threading.Thread(
                target=_campaign_scheduler_loop,
                daemon=True,
                name="campaign-scheduler",
            )
        )

        campaign_scheduler_thread.start()


# ============================================================
# SEND CAMPAIGN
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>/send",
    methods=["POST"],
)
@require_permission("campaigns.manage")
def send_campaign(campaign_id):

    try:

        init_campaign_db()

        credentials_ok, token_ok = (
            credentials_available()
        )

        if not credentials_ok:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Gmail credentials are "
                        "not available."
                    ),
                }
            ), 400

        if not token_ok:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Gmail token is not "
                        "available."
                    ),
                }
            ), 400

        conn = get_connection()

        row = conn.execute(
            """
            SELECT
                id,
                name,
                status,
                recipient_count
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        conn.close()

        if not row:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign not found."
                    ),
                }
            ), 404

        status = str(
            row["status"]
        ).lower()

        if status not in {
            "draft",
            "scheduled",
        }:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign cannot be sent "
                        f"from status '{status}'."
                    ),
                }
            ), 409

        if campaign_id in campaign_threads:

            existing_thread = (
                campaign_threads[
                    campaign_id
                ]
            )

            if existing_thread.is_alive():

                return jsonify(
                    {
                        "ok": False,
                        "error": (
                            "Campaign is already "
                            "being sent."
                        ),
                    }
                ), 409

            campaign_threads.pop(
                campaign_id,
                None,
            )

        conn = get_connection()

        recipient_count = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM campaign_recipients
            WHERE campaign_id = ?
            """,
            (campaign_id,),
        ).fetchone()["count"]

        conn.close()

        if recipient_count == 0:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign has no recipients."
                    ),
                }
            ), 400

        started = start_campaign_thread(
            campaign_id
        )

        if not started:

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign is already "
                        "being sent."
                    ),
                }
            ), 409

        return jsonify(
            {
                "ok": True,
                "message": (
                    "Campaign sending started."
                ),
                "campaign_id": campaign_id,
                "status": "sending",
                "recipient_count": recipient_count,
            }
        ), 202

    except Exception as exc:

        app.logger.exception(
            "Send campaign failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# DELETE CAMPAIGN
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>",
    methods=["DELETE"],
)
@require_permission("campaigns.manage")
def delete_campaign(campaign_id):

    try:

        init_campaign_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT
                id,
                name,
                status
            FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        ).fetchone()

        if not row:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": "Campaign not found.",
                }
            ), 404

        status = str(
            row["status"] or ""
        ).lower()

        if status in {
            "started",
            "sending",
        }:

            conn.close()

            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "A campaign that is currently sending "
                        "cannot be deleted."
                    ),
                }
            ), 409

        conn.execute(
            """
            DELETE FROM campaigns
            WHERE id = ?
            """,
            (campaign_id,),
        )

        conn.commit()
        conn.close()

        return jsonify(
            {
                "ok": True,
                "campaign_id": campaign_id,
                "message": "Campaign deleted.",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Delete campaign failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# CAMPAIGN RECIPIENTS
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>/recipients"
)
def campaign_recipients(campaign_id):

    try:

        init_campaign_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT
                id,
                email,
                name,
                status,
                sent_at,
                error_message
            FROM campaign_recipients
            WHERE campaign_id = ?
            ORDER BY id ASC
            """,
            (campaign_id,),
        ).fetchall()

        conn.close()

        recipients = [
            dict(row)
            for row in rows
        ]

        return jsonify(
            {
                "ok": True,
                "recipients": recipients,
                "count": len(recipients),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaign recipients failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
                "recipients": [],
                "count": 0,
            }
        ), 500


# ============================================================
# CAMPAIGN LOGS
# ============================================================

@app.route(
    "/api/campaigns/<campaign_id>/logs"
)
def campaign_logs(campaign_id):

    try:

        init_campaign_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT *
            FROM campaign_logs
            WHERE campaign_id = ?
            ORDER BY timestamp DESC
            LIMIT 500
            """,
            (campaign_id,),
        ).fetchall()

        conn.close()

        logs = [
            dict(row)
            for row in rows
        ]

        return jsonify(
            {
                "ok": True,
                "logs": logs,
                "count": len(logs),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaign logs failed."
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
                "logs": [],
                "count": 0,
            }
        ), 500


# ============================================================
# HEALTH CHECK
# ============================================================

@app.route("/health")
def health():
    """Liveness: the process is up. Cheap, no database access (used by hosting probes)."""
    return jsonify({"status": "ok"}), 200


@app.route("/ready")
def ready():
    """Readiness: every database this app needs can be opened."""
    checks = {}

    for name, initializer in (
        ("auth_database", init_auth_db),
        ("email_database", init_email_db),
        ("campaign_database", init_campaign_db),
        ("notifications_database", init_notifications_db),
        ("settings_database", init_settings_db),
        ("audit_database", init_audit_db),
    ):
        try:
            initializer()
            checks[name] = True
        except Exception:
            app.logger.exception("%s readiness check failed.", name)
            checks[name] = False

    is_ready = all(checks.values())

    return jsonify({
        "status": "ok" if is_ready else "degraded",
        "ready": is_ready,
        "checks": checks,
        "campaign_scheduler": campaign_scheduler_started,
    }), (200 if is_ready else 503)


# ============================================================
# START SCHEDULER
# ============================================================

scheduler_enabled = os.environ.get(
    "PLATREMO_SCHEDULER_ENABLED",
    "true",
).strip().lower() not in {"0", "false", "no", "off"}

if scheduler_enabled:
    start_campaign_scheduler()


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

    initialize_databases()

    port = int(
        os.environ.get(
            "PORT",
            "5000",
        )
    )

    app.run(
        host="0.0.0.0",
        port=port,
        debug=False,
    )
