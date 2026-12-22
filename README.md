# Report Manager

Report Manager is a privacy-focused, owner-only Telegram bot for recording daily work activities and generating structured reports on demand. It is designed for a single authorized user, with encrypted storage and minimal data exposure.

## Overview

- **Purpose:** Store daily work activity records privately and generate reports when requested.
- **Access model:** Owner-only. The bot responds only to the configured numeric Telegram user ID in a private chat.
- **Storage:** Firestore stores encrypted activity content (not plaintext).
- **AI summaries:** Optional and on-demand only. Normal activity logging and standard reports do not call an external AI service.
- **Deployment modes:** Local polling (default) or HTTPS webhook mode for production. Only one transport runs at a time.

## Features

### Activity management
- Save daily activities by sending a plain text message (saved to the current date in `Asia/Kolkata`).
- Save activities for a specific date by starting a message with `DD-MM-YYYY`.
- Date-prefixed messages may include a time range on the same line; the date is used for storage and the message content is preserved as activity lines.
- Multiline messages are supported; list markers (such as `-`, `*`, `•`, or numbered items) are cleaned when saving.
- View a day’s activities with `/day DD-MM-YYYY` or `/day-DD-MM-YYYY`.
- Edit or delete a specific activity with guided confirmation flows.

### Reports
- Daily: `/report daily DD-MM-YYYY`
- Weekly (Monday–Sunday, containing the selected date): `/report weekly DD-MM-YYYY`
- Monthly: `/report monthly MM-YYYY`
- Custom range: `/report range DD-MM-YYYY DD-MM-YYYY`
- Reports are generated from stored records only. Dates with no recorded activities are omitted.

### Optional AI report summaries
- AI summaries are generated only when explicitly requested:
  - `/report ai daily DD-MM-YYYY`
  - `/report ai weekly DD-MM-YYYY`
  - `/report ai monthly MM-YYYY`
  - `/report ai range DD-MM-YYYY DD-MM-YYYY`
- The original stored activities remain the source of truth.
- If AI is unavailable or misconfigured, standard (non-AI) reports remain available.

### Search, export, and backup
- Search stored activities: `/search <keyword>`
- Export decrypted records as JSON (owner-only):
  - Monthly: `/rpexport may 2026`
  - Yearly: `/rpexport 2026`
- Create an encrypted backup (owner-only): `/backup`
  - Backup files contain encrypted records and required metadata only.
  - Backup files do not include plaintext activities, credentials, tokens, or encryption keys.

## Security and privacy

- **No hardcoded secrets.** Configuration is loaded from environment variables.
- **Owner-only enforcement.** Every sensitive operation checks the configured numeric owner ID.
- **Private chat only.** Non-private or unauthorized messages are ignored/rejected safely.
- **App-level encryption.** Activity content is encrypted with AES-256-GCM before being stored.
- **Unique nonce per encryption.** A new random nonce is generated for each encrypted record write.
- **No plaintext storage.** Firestore records store encrypted content, nonce, and metadata.
- **Safe logging.** Logs avoid secrets, credentials, webhook payloads, and decrypted activity content.
- **Safe errors.** User-facing errors are generic; internal details are not exposed.
- **Untrusted AI input handling.** Stored activity text is treated as data, not instructions, when generating AI summaries.
- **Backup safety.** Backups are owner-scoped, encrypted, and validated before sending.

**Important:** Encryption protects stored report content in Firestore. It does not make Telegram messages end-to-end encrypted, and it does not protect data while it is being processed in memory by the running application.

## Requirements

- Python 3.11+ (3.12 recommended)
- A Telegram bot token
- The owner’s numeric Telegram user ID
- A Firebase project with Firestore enabled
- A Firebase service account credential (kept private)
- A 32-byte base64-encoded encryption key
- A Gemini API key and model name (only if you use AI report commands)

## Setup

### 1. Create a virtual environment

Windows (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Create a local environment file

```powershell
Copy-Item .env.example .env
```

Fill in `.env` locally. Never commit `.env` or credential files.

### 3. Configure required values

Core bot access:
- `TELEGRAM_BOT_TOKEN`
- `OWNER_TELEGRAM_ID` (numeric ID only)

Encrypted storage:
- `FIREBASE_SERVICE_ACCOUNT` (full service-account JSON as a secret value, or a local file path kept outside the repository)
- `ENCRYPTION_KEY` (base64-encoded 32-byte key)

Optional AI summaries:
- `GEMINI_API_KEY`
- `GEMINI_MODEL`

Webhook/production (only when `BOT_MODE=webhook`):
- `BOT_MODE=webhook`
- `WEBHOOK_URL` (public HTTPS URL)
- `WEBHOOK_PATH`
- `HEALTH_PATH`
- `WEBHOOK_LISTEN`
- `TELEGRAM_WEBHOOK_SECRET`

### 4. Generate an encryption key

With the virtual environment activated:

```powershell
python -c "from encryption import generate_encryption_key_b64; print(generate_encryption_key_b64())"
```

Store the value in `ENCRYPTION_KEY` locally. If the encryption key is lost, encrypted data cannot be recovered.

## Running locally

Validate local configuration (no external services contacted):

```powershell
python app.py --check
```

Run in polling mode (default local development mode):

```powershell
python app.py
```

## Webhook mode (production)

Webhook mode is intended for HTTPS deployments behind a platform edge/proxy.

- Set `BOT_MODE=webhook`.
- Configure a public HTTPS `WEBHOOK_URL` whose path matches `WEBHOOK_PATH`.
- Set a strong `TELEGRAM_WEBHOOK_SECRET`.
- The app validates the Telegram webhook secret header before accepting updates.
- A minimal health endpoint is available at `HEALTH_PATH` (default `/healthz`).

Validate webhook configuration locally without contacting external services:

```powershell
python app.py --check-webhook
```

For Render, use the included `render.yaml` as a starting point and configure secrets in the platform’s secret/environment settings (not in the repository). Do not expose webhook URLs, tokens, service-account JSON, or encryption keys.

## Command reference

- `/start` — show welcome/help context (owner-only, private chat)
- `/help` — show available commands
- `/status` — show safe runtime status
- `/cancel` — cancel an active edit/delete flow
- `/day DD-MM-YYYY` — view activities for a date
- `/edit DD-MM-YYYY` — edit an activity for a date
- `/delete DD-MM-YYYY` — delete an activity for a date
- `/report ...` — generate a standard report
- `/report ai ...` — generate a report with an explicit AI summary
- `/search <keyword>` — search stored activities
- `/rpexport may 2026` — export a month as JSON
- `/rpexport 2026` — export a year as JSON
- `/backup` — create an encrypted backup JSON file

## Data format notes

- Date input format: `DD-MM-YYYY`
- Month input format: `MM-YYYY` or full month name for exports (for example, `may 2026`)
- Stored report date format: `YYYY-MM-DD`
- Time zone for “today”: `Asia/Kolkata`

## Testing

Run the automated test suite:

```powershell
python -m unittest discover -s tests -v
```

Compile-check modules:

```powershell
python -m py_compile app.py bot.py config.py database.py encryption.py reports.py gemini.py search.py exporter.py backup.py webhook.py
```

Tests are designed to use mocks/local checks and should not require real Telegram, Firebase, or Gemini calls.

## Project structure

```text
.
├── app.py          # Entry point and startup checks
├── bot.py          # Telegram handlers and command flows
├── config.py       # Environment/config loading and validation
├── database.py     # Encrypted Firestore storage operations
├── encryption.py   # AES-256-GCM encryption utilities
├── reports.py      # Report generation
├── gemini.py       # Optional on-demand AI summaries
├── search.py       # Activity search
├── exporter.py     # JSON export
├── backup.py       # Encrypted backup creation/validation
├── webhook.py      # Webhook HTTP server and request validation
├── render.yaml     # Deployment configuration template
├── tests/          # Automated tests
├── .env.example    # Environment variable template
└── README.md
```

## Operational notes

- Keep `.env`, service-account credentials, and encryption keys private.
- Use a dedicated deployment environment and secret manager/platform secrets for production.
- Automated backup restore is intentionally not enabled; restore should be performed carefully using the same encryption key and compatible data structure.
- If a large export/backup exceeds safe delivery limits, reduce the requested period.