import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

from src.email_database import get_connection, init_email_db
from src.gmail_reply_sender import send_replies
from src.notifications import check_and_notify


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

CORS(app)


# ============================================================
# GMAIL CONFIGURATION
# ============================================================

GMAIL_CREDENTIALS_PATH = Path(
    os.environ.get(
        "GMAIL_CREDENTIALS_PATH",
        str(BASE_DIR / "gmail_oauth_credentials.json"),
    )
)

GMAIL_TOKEN_PATH = Path(
    os.environ.get(
        "GMAIL_TOKEN_PATH",
        str(BASE_DIR / "gmail_token.json"),
    )
)


def credentials_available():
    """
    Check whether Gmail credentials are available.

    Supports both:
    - Secret files
    - Environment variables containing JSON
    """

    credentials_json = os.environ.get("GMAIL_CREDENTIALS_JSON")
    token_json = os.environ.get("GMAIL_TOKEN_JSON")

    credentials_ok = bool(credentials_json) or GMAIL_CREDENTIALS_PATH.is_file()
    token_ok = bool(token_json) or GMAIL_TOKEN_PATH.is_file()

    return credentials_ok, token_ok


# ============================================================
# AGENT STATE
# ============================================================

agent_state = {
    "running": False,
    "started_at": None,
    "last_run": None,
    "last_error": None,
    "last_output": None,
    "processes": [],
}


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


def _run_command(command):
    """
    Run one pipeline command.
    """

    env = os.environ.copy()

    env["GMAIL_CREDENTIALS_PATH"] = str(
        GMAIL_CREDENTIALS_PATH
    )

    env["GMAIL_TOKEN_PATH"] = str(
        GMAIL_TOKEN_PATH
    )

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


def _pipeline():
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

            return_code, output = _run_command(command)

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
# BASIC PAGES
# ============================================================

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/dashboard")
def dashboard():
    return render_template("index.html")


@app.route("/intro")
def intro():
    return render_template("intro.html")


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

    credentials_ok, token_ok = credentials_available()

    return jsonify(
        {
            "running": agent_state["running"],
            "started_at": agent_state["started_at"],
            "last_run": agent_state["last_run"],
            "last_error": agent_state["last_error"],
            "last_output": agent_state["last_output"],
            "credentials_available": credentials_ok,
            "token_available": token_ok,
            "credentials_path": str(
                GMAIL_CREDENTIALS_PATH
            ),
            "token_path": str(
                GMAIL_TOKEN_PATH
            ),
            "status": (
                "Running"
                if agent_state["running"]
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
def start_agent():

    if agent_state["running"]:
        return jsonify(
            {
                "ok": False,
                "message": "Agent is already running.",
            }
        )

    credentials_ok, token_ok = credentials_available()

    if not credentials_ok:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Gmail credentials are not available."
                ),
            }
        ), 400

    if not token_ok:
        return jsonify(
            {
                "ok": False,
                "error": (
                    "Gmail token is not available."
                ),
            }
        ), 400

    thread = threading.Thread(
        target=_pipeline,
        daemon=True,
    )

    thread.start()

    return jsonify(
        {
            "ok": True,
            "message": "Agent started.",
        }
    )


# ============================================================
# STOP AGENT
# ============================================================

@app.route(
    "/api/agent/stop",
    methods=["POST"],
)
def stop_agent():

    agent_state["running"] = False

    return jsonify(
        {
            "ok": True,
            "message": "Stop requested.",
        }
    )


# ============================================================
# STATS
# ============================================================

@app.route("/api/stats")
def get_stats():

    try:

        init_email_db()

        conn = get_connection()

        total = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            """
        ).fetchone()["count"]

        processed = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE status = 'processed'
            """
        ).fetchone()["count"]

        sent = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE status = 'sent'
            """
        ).fetchone()["count"]

        human_review = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE requires_human = 1
            AND human_review_status = 'pending'
            """
        ).fetchone()["count"]

        urgent = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE decision_urgency = 'high'
            """
        ).fetchone()["count"]

        conn.close()

        return jsonify(
            {
                "total": total,
                "processed": processed,
                "sent": sent,
                "human_review": human_review,
                "urgent": urgent,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Stats endpoint failed"
        )

        return jsonify(
            {
                "error": str(exc),
            }
        ), 500


# ============================================================
# PENDING EMAILS
# ============================================================

@app.route("/api/pending-emails")
def pending_emails():

    try:

        init_email_db()

        conn = get_connection()

        rows = conn.execute(
            """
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
                email_category,
                created_at
            FROM emails
            WHERE
                status = 'processed'
            ORDER BY
                created_at DESC
            LIMIT 100
            """
        ).fetchall()

        conn.close()

        return jsonify(
            {
                "emails": [
                    dict(row)
                    for row in rows
                ],
                "count": len(rows),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Pending emails endpoint failed"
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

        init_email_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT
                message_id,
                sender,
                subject,
                body,
                decision_urgency,
                decision_action,
                human_review_status,
                created_at
            FROM emails
            WHERE
                requires_human = 1
                AND human_review_status = 'pending'
            ORDER BY
                CASE
                    WHEN decision_urgency = 'high'
                    THEN 0
                    ELSE 1
                END,
                created_at DESC
            LIMIT 100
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
            "Human review queue failed"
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
def resolve_email(email_id):

    try:

        init_email_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT message_id
            FROM emails
            WHERE message_id = ?
            """,
            (email_id,),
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
            """
            UPDATE emails
            SET
                human_review_status = 'resolved',
                decision_action = 'resolved',
                reviewed_at = CURRENT_TIMESTAMP,
                requires_human = 0
            WHERE message_id = ?
            """,
            (email_id,),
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
            "Resolve email failed"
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

@app.route(
    "/api/email/<email_id>"
)
def email_details(email_id):

    try:

        init_email_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE message_id = ?
            """,
            (email_id,),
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
            "Email details failed"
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
def approve_email(email_id):

    try:

        init_email_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT message_id
            FROM emails
            WHERE message_id = ?
            """,
            (email_id,),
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
            """
            UPDATE emails
            SET
                decision_action = 'approved',
                human_review_status = 'approved',
                requires_human = 0,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
            """,
            (email_id,),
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
            "Approve email failed"
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# REJECT EMAIL
# ============================================================

@app.route(
    "/api/email/<email_id>/reject",
    methods=["POST"],
)
def reject_email(email_id):

    try:

        init_email_db()

        conn = get_connection()

        row = conn.execute(
            """
            SELECT message_id
            FROM emails
            WHERE message_id = ?
            """,
            (email_id,),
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
            """
            UPDATE emails
            SET
                decision_action = 'rejected',
                human_review_status = 'rejected',
                requires_human = 0,
                reviewed_at = CURRENT_TIMESTAMP
            WHERE message_id = ?
            """,
            (email_id,),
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
            "Reject email failed"
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# PROCESS EMAILS
# ============================================================

@app.route(
    "/api/process-emails",
    methods=["POST"],
)
def process_emails():

    try:

        thread = threading.Thread(
            target=_pipeline,
            daemon=True,
        )

        if agent_state["running"]:
            return jsonify(
                {
                    "ok": False,
                    "error": "Agent is already running.",
                }
            ), 409

        thread.start()

        return jsonify(
            {
                "ok": True,
                "message": "Email processing started.",
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Process emails failed"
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
            "Trigger jobs failed"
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

        init_email_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT *
            FROM emails
            ORDER BY
                COALESCE(timestamp, created_at) DESC
            LIMIT 500
            """
        ).fetchall()

        conn.close()

        return jsonify(
            {
                "emails": [
                    dict(row)
                    for row in rows
                ],
                "count": len(rows),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Email history failed"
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

        init_email_db()

        conn = get_connection()

        rows = conn.execute(
            """
            SELECT *
            FROM emails
            WHERE
                email_category = 'spam'
                OR decision_intent = 'spam'
            ORDER BY
                COALESCE(timestamp, created_at) DESC
            LIMIT 500
            """
        ).fetchall()

        conn.close()

        return jsonify(
            {
                "emails": [
                    dict(row)
                    for row in rows
                ],
                "count": len(rows),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Spam emails failed"
        )

        return jsonify(
            {
                "error": str(exc),
                "emails": [],
                "count": 0,
            }
        ), 500


# ============================================================
# HISTORY STATS
# ============================================================

@app.route("/api/history-stats")
def history_stats():

    try:

        init_email_db()

        conn = get_connection()

        total = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            """
        ).fetchone()["count"]

        auto_replies = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE
                decision_action IN (
                    'auto_reply',
                    'auto_reply_sent'
                )
            """
        ).fetchone()["count"]

        human_reviews = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE
                requires_human = 1
            """
        ).fetchone()["count"]

        promotions = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE
                email_category = 'promotion'
                OR decision_action = 'ignored_promotion'
            """
        ).fetchone()["count"]

        spam = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM emails
            WHERE
                email_category = 'spam'
                OR decision_intent = 'spam'
            """
        ).fetchone()["count"]

        conn.close()

        return jsonify(
            {
                "total": total,
                "auto_replies": auto_replies,
                "human_reviews": human_reviews,
                "promotions": promotions,
                "spam": spam,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "History stats failed"
        )

        return jsonify(
            {
                "error": str(exc),
            }
        ), 500


# ============================================================
# CAMPAIGNS
# ============================================================

@app.route("/api/campaigns")
def get_campaigns():

    try:

        conn = get_connection()

        try:
            rows = conn.execute(
                """
                SELECT *
                FROM campaigns
                ORDER BY
                    created_at DESC
                """
            ).fetchall()
        except Exception:
            rows = []

        conn.close()

        return jsonify(
            {
                "campaigns": [
                    dict(row)
                    for row in rows
                ],
                "count": len(rows),
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Campaigns endpoint failed"
        )

        return jsonify(
            {
                "error": str(exc),
                "campaigns": [],
                "count": 0,
            }
        ), 500


@app.route(
    "/api/campaigns",
    methods=["POST"],
)
def create_campaign():

    data = request.get_json(
        silent=True
    ) or {}

    name = str(
        data.get("name", "")
    ).strip()

    subject = str(
        data.get("subject", "")
    ).strip()

    body = str(
        data.get("body", "")
    )

    recipients = data.get(
        "recipients",
        [],
    )

    if not name:
        return jsonify(
            {
                "ok": False,
                "error": "Campaign name is required.",
            }
        ), 400

    if not subject:
        return jsonify(
            {
                "ok": False,
                "error": "Campaign subject is required.",
            }
        ), 400

    if not isinstance(
        recipients,
        list,
    ):
        return jsonify(
            {
                "ok": False,
                "error": "Recipients must be a list.",
            }
        ), 400

    try:

        conn = get_connection()

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                subject TEXT,
                body TEXT,
                recipients TEXT,
                status TEXT DEFAULT 'draft',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        import json

        cursor = conn.execute(
            """
            INSERT INTO campaigns (
                name,
                subject,
                body,
                recipients,
                status
            )
            VALUES (?, ?, ?, ?, 'draft')
            """,
            (
                name,
                subject,
                body,
                json.dumps(recipients),
            ),
        )

        conn.commit()

        campaign_id = cursor.lastrowid

        conn.close()

        return jsonify(
            {
                "ok": True,
                "campaign_id": campaign_id,
            }
        )

    except Exception as exc:

        app.logger.exception(
            "Create campaign failed"
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# SEND CAMPAIGN
# ============================================================

@app.route(
    "/api/campaigns/<int:campaign_id>/send",
    methods=["POST"],
)
def send_campaign(campaign_id):

    try:

        conn = get_connection()

        row = conn.execute(
            """
            SELECT *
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
                    "error": "Campaign not found.",
                }
            ), 404

        credentials_json = os.environ.get(
            "GMAIL_CREDENTIALS_JSON"
        )

        if (
            not credentials_json
            and not GMAIL_CREDENTIALS_PATH.is_file()
        ):
            return jsonify(
                {
                    "ok": False,
                    "error": (
                        "Campaign sender requires "
                        "GMAIL_CREDENTIALS_PATH "
                        "file configuration."
                    ),
                }
            ), 400

        return jsonify(
            {
                "ok": False,
                "error": (
                    "Campaign sending is not "
                    "connected yet."
                ),
            }
        ), 501

    except Exception as exc:

        app.logger.exception(
            "Send campaign failed"
        )

        return jsonify(
            {
                "ok": False,
                "error": str(exc),
            }
        ), 500


# ============================================================
# HEALTH CHECK
# ============================================================

@app.route("/health")
def health():

    credentials_ok, token_ok = credentials_available()

    return jsonify(
        {
            "status": "ok",
            "credentials_available": credentials_ok,
            "token_available": token_ok,
        }
    )


# ============================================================
# MAIN
# ============================================================

if __name__ == "__main__":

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
