# PlatRemo

PlatRemo is an AI email operations platform for teams that want one place to monitor, understand, reply to, schedule, and track email work.

## Core product

- Gmail OAuth email sync
- AI email categorization, language detection, urgency detection, and routing
- Automatic replies for approved low-risk messages
- Human Review queue for messages that need a person
- Persistent email history and processing stats
- Campaign creation with recipients, personalization, speed controls, attachments, send-now, and scheduled sending
- Campaign progress, recipients, logs, and analytics
- In-app notification center for urgent email, human review, scheduled campaigns, campaign sending, completed campaigns, failed campaigns, and AI replies
- Optional Telegram notifications for urgent and campaign lifecycle events
- Workspace settings with persistent backend storage
- Light and dark themes with smooth page and theme transitions
- Email account management surface and account switcher

## Product flow

### Email Agent

1. PlatRemo syncs messages from Gmail.
2. The AI analyzes category, language, intent, and urgency.
3. The system decides whether to auto-reply or require human review.
4. Approved replies are sent in the original Gmail thread.
5. The action is recorded in history and the notification center.

### Campaigns

1. Create a campaign.
2. Add recipients manually or from the available recipient workflow.
3. Write the subject and message.
4. Choose slow, normal, or fast sending.
5. Send immediately or schedule for a future date and time.
6. PlatRemo tracks recipient status, progress, logs, completion, and failures.

Scheduled campaigns are stored in SQLite and checked by the application scheduler. For production scheduling, the deployment must keep the web service running and the database on persistent storage.

## Dashboard

The dashboard provides:

- email volume and processing stats
- urgent and human-review counts
- recent activity
- agent status
- campaign status
- notification access

## Notifications

PlatRemo separates operational events from the urgent-email workflow.

The notification center can show:

- urgent emails
- human-review requests
- campaign scheduled
- campaign sending
- campaign finished
- campaign failed
- AI reply sent

This is intentionally closer to modern SaaS inbox patterns: one notification surface for work that happened, with settings controlling delivery preferences.

## Settings

Settings are stored server-side rather than only in browser localStorage.

Current settings include:

- account display name
- workspace name
- timezone
- date format
- campaign sending speed
- appearance/theme
- automation preferences

## Design direction

The interface uses a premium, restrained SaaS approach:

- persistent navigation
- clear hierarchy
- low visual noise
- dense but readable operational tables
- contextual actions
- light/dark theme support
- subtle motion
- responsive layouts

The design takes inspiration from established SaaS interaction patterns without reproducing another company's exact interface or assets.

## Production notes

- Python 3.12+
- Flask
- SQLite
- Gmail API / OAuth2
- Groq
- APScheduler
- Gunicorn is included for production deployment

The repository now includes a dedicated scheduler worker entrypoint (`src.campaign_worker`) and a production Gunicorn configuration.

For a production deployment, the recommended topology is:
- web service: Gunicorn serving Flask with `PLATREMO_SCHEDULER_ENABLED=false`
- scheduler/worker service: `python -m src.campaign_worker`
- persistent DB volume or managed database
- shared Gmail credentials/token storage

This keeps scheduled work independent from web traffic and allows the web service to scale without starting duplicate schedulers. The current worker uses the same SQLite-backed campaign state; moving to a managed relational database is the next scaling step for multi-instance production.

## Testing

The repository contains unit tests for the email database and agent workflows.

Before treating a deployment as production-ready, verify:

1. Gmail credentials and token availability
2. database persistence
3. campaign scheduling across a restart
4. campaign send and failure handling
5. AI reply sending
6. Telegram credentials if external notifications are enabled
7. Gunicorn/production process configuration
8. `PLATREMO_SECRET_KEY` is configured with a strong secret
9. `PLATREMO_CORS_ORIGINS` is restricted to trusted frontend origins when cross-origin access is required
10. `/health` and `/ready` return healthy status
11. audit events are persisted and reviewable
12. web and scheduler services use the same persistent database

## Repository

Built by Adrian Povestca.

License: MIT
