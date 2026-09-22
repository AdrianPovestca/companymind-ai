"""Dedicated campaign scheduler worker entrypoint.

For a production deployment, run this as a separate Railway service:
PLATREMO_SCHEDULER_ENABLED=true python -m src.campaign_worker

The web service can then set PLATREMO_SCHEDULER_ENABLED=false and scale
independently.
"""

import os

os.environ["PLATREMO_SCHEDULER_ENABLED"] = "true"
os.environ["PLATREMO_SCHEDULER_ROLE"] = "worker"

from src.dashboard.app import initialize_databases, start_campaign_scheduler


def main():
    initialize_databases()
    start_campaign_scheduler()

    # Keep the worker process alive while the scheduler thread runs.
    import threading
    threading.Event().wait()


if __name__ == "__main__":
    main()
