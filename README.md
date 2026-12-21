# Report Manager

Report Manager is a privacy-focused Telegram bot project for storing daily work activities and generating reports on demand. This repository is being built **phase by phase**.

## Project Overview

- **Project name:** Report Manager
- **Telegram bot username:** `@rpmanbot`
- **Primary purpose:** Store daily work activities and generate reports when requested.
- **Privacy focus:** Designed to minimize data exposure, avoid unnecessary services, and keep secrets out of source code.
- **Current status:** **Phase 8 complete** — security/production-readiness hardening, Telegram webhook mode (with polling preserved for local use), and Render deployment configuration. All Phase 1-7 features remain intact with owner-only access and encrypted Firestore storage enforced.

## Main Purpose

Report Manager is intended to help a single user keep a private record of daily work activities and produce clear summaries/reports on request. It now supports Telegram-based daily activity management, on-demand report generation, optional on-demand Gemini AI summaries, activity search, JSON export, and owner-only encrypted backup.

## Technology Stack

| Component | Planned technology | Status |
|---|---|---|
| Language | Python 3.11+ (tested with Python 3.12) | Used |
| Telegram integration | `python-telegram-bot` | Implemented (Phase 2, local polling) |
| Database | Firebase Firestore (Spark free plan) via `firebase-admin` | Implemented (Phase 3-7, encrypted storage layer) |
| AI (on-demand) | Google Gemini API via `google-genai` | Implemented (Phase 6, explicit AI report requests only) |
| Encryption | `cryptography` (AES-256-GCM) | Implemented (Phase 3, used by Phase 4) |
| Local config | `python-dotenv` + environment variables | Implemented |
| Webhook transport (production) | Standard-library `http.server` behind HTTPS edge | Implemented (Phase 8, webhook only; polling still default locally) |
| Hosting target | Render Free Web Service | Configured (`render.yaml`, Phase 8) |

## Project Structure

```text
Report-Manager/
??? app.py              # Application entry point (foundation check + bot startup)
??? bot.py              # Telegram bot handlers, owner-only access, activity/report/search/export/backup commands
??? config.py           # Environment/config loading and validation
??? database.py         # Firebase/Firestore encrypted storage layer (Phase 3+)
??? encryption.py       # AES-256-GCM encryption/decryption utilities (Phase 3)
??? reports.py          # Report generation (Phase 5) + AI-summary report composition (Phase 6)
??? gemini.py           # Gemini API integration (Phase 6, on-demand summaries only)
??? search.py           # Owner-only activity search over decrypted stored records (Phase 7)
??? exporter.py         # Monthly/yearly JSON export generation/validation (Phase 7)
??? backup.py           # Encrypted backup payload creation/validation (Phase 7)
??? webhook.py          # HTTPS-ready Telegram webhook HTTP server + secret validation (Phase 8)
??? render.yaml         # Render Free Web Service deployment config (Phase 8)
??? tests/              # Local automated tests (mocked; no real credentials)
??? requirements.txt    # Python dependencies
??? .env.example        # Example environment variables (no secrets)
??? .gitignore          # Git ignore rules (secrets, venv, caches, etc.)
??? README.md           # Project documentation
```

## Python Installation Requirements

- **Python:** 3.11 or newer (3.12 recommended)
- **OS:** Works on Windows 11 (development target), and should also work on Linux/macOS
- **Tools:** `pip` and `venv` (included with standard Python installs)

Check your Python version:

```powershell
python --version
```

If `python` is not recognized on Windows, try `py --version` and use `py` in place of `python`.

## Virtual Environment Setup (Windows / PowerShell)

From the project folder (`F:\Report Manager` or your local clone path):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

If PowerShell blocks script activation, run this once in the current PowerShell session and try again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

To deactivate the virtual environment later:

```powershell
deactivate
```

## Dependency Installation

With the virtual environment activated:

```powershell
pip install -r requirements.txt
```

The dependency list is intentionally small and limited to the planned stack.

## Environment Configuration

1. Copy the example file to create a local `.env` file:

   ```powershell
   Copy-Item .env.example .env
   ```

2. Open `.env` and fill in values **only when needed for the phase you are running**.

`.env.example` includes placeholders for:

- `BOT_MODE` - `polling` (local default) or `webhook` (production). Exactly one transport is started.
- `TELEGRAM_BOT_TOKEN` - Telegram bot token from BotFather
- `OWNER_TELEGRAM_ID` - Telegram numeric user ID allowed to use the bot
- `WEBHOOK_URL` - public HTTPS webhook URL (required only in `webhook` mode)
- `WEBHOOK_PATH` - local webhook route; must match the path in `WEBHOOK_URL`
- `HEALTH_PATH` - public health-check route (default `/healthz`)
- `WEBHOOK_LISTEN` / `PORT` - internal HTTP bind address/port (TLS is terminated by the platform)
- `TELEGRAM_WEBHOOK_SECRET` - secret token Telegram sends on every webhook request; required in `webhook` mode
- `FIREBASE_SERVICE_ACCOUNT` - full single-line service-account JSON (production secret) or a local file path
- `ENCRYPTION_KEY` - base64-encoded 32-byte key for AES-256-GCM
- `GEMINI_API_KEY` - Google Gemini API key (Phase 6, only for AI report commands)
- `GEMINI_MODEL` - Gemini model name (Phase 6, configurable; e.g. a Gemini text model available to your key)

### Phase 2 required configuration (local bot run)

To run the Telegram bot locally, set these in `.env`:

- `TELEGRAM_BOT_TOKEN=` your BotFather token
- `OWNER_TELEGRAM_ID=` your numeric Telegram user ID

**How to get your numeric Telegram ID (manual, safe):**
1. Open Telegram and start a private chat with a trusted ID lookup bot (for example, `@userinfobot`).
2. Copy your numeric user ID.
3. Put that number in `OWNER_TELEGRAM_ID` in your local `.env`.
4. Save `.env` and restart the app.

The application does **not** auto-register the first user as owner. If `OWNER_TELEGRAM_ID` is missing/invalid, bot startup is refused.

### Phase 3 required configuration (Firebase + encryption)

Phase 3 database/encryption code is available as a secure backend module. It is not wired into Telegram commands yet. When you use Phase 3 database functions, these values are required:

- `OWNER_TELEGRAM_ID=` numeric Telegram owner ID
- `FIREBASE_SERVICE_ACCOUNT=` local path to service-account JSON (recommended) or JSON object string
- `ENCRYPTION_KEY=` base64-encoded 32-byte AES-256 key

**Important:**
- Never commit `.env` or real credentials.
- Never commit Firebase service-account JSON files.
- Do not paste secrets into source files, screenshots, or logs.
- The local foundation check (`python app.py --check`) does not require real credentials.

## Firebase Setup (Phase 3)

### 1) Create a Firebase project (Spark/free plan)
1. Go to the Firebase Console and create a project.
2. Keep the project on the **Spark (free)** plan.
3. Do not enable billing-dependent features for this project.

### 2) Enable Firestore
1. In Firebase Console, open **Build > Firestore Database**.
2. Create a Firestore database.
3. Choose a location/region appropriate for your use.
4. Start in a restricted mode (do not make data public).

### 3) Create a service account key (securely)
1. Open **Project settings > Service accounts**.
2. Generate a new private key for the Firebase Admin SDK service account.
3. Download the JSON file and store it locally in a secure location.
4. Do **not** place it inside the repository. The project `.gitignore` already ignores common credential/key patterns, but you should still keep it outside the repo.

### 4) Configure `FIREBASE_SERVICE_ACCOUNT`
Recommended (local file path):

```env
FIREBASE_SERVICE_ACCOUNT=C:\secure\report-manager-firebase-adminsdk.json
```

Alternative (JSON string): set the full service-account JSON object as a single-line value. Prefer the file path to reduce accidental exposure.

The app validates the JSON structure before initializing Firebase and does not print credential contents.

## Encryption Key Setup (AES-256-GCM)

Phase 3 encrypts report content before storing it in Firestore.

### Generate a secure 32-byte key (base64)

With the project virtual environment activated, run:

```powershell
python -c "from encryption import generate_encryption_key_b64; print(generate_encryption_key_b64())"
```

Copy the output into your local `.env` as:

```env
ENCRYPTION_KEY=<paste-generated-base64-key-here>
```

### Key handling rules (important)

- Never hardcode the key.
- Never store the key in Firestore.
- Never commit the key to Git.
- Never print or log the key in application code.
- Keep the Firebase service-account credential and the encryption key separate.

### Key recovery warning

- **If you lose `ENCRYPTION_KEY`, encrypted report data cannot be recovered.**
- Store a secure offline backup copy (for example, a password manager or encrypted offline vault).
- Do not store the backup in the repository or in plaintext notes.

## How Encryption and Storage Work (Phase 3)

- **Algorithm:** AES-256-GCM (authenticated encryption)
- **Key:** 32-byte key loaded from `ENCRYPTION_KEY` (base64-encoded)
- **Nonce:** a new random 12-byte nonce is generated for every encryption operation (never reused intentionally)
- **Authentication:** AES-GCM verifies data integrity/authenticity during decryption; modified ciphertext/nonce/AAD fails decryption
- **AAD (associated data):** report encryption binds ciphertext to owner/report identity metadata (defense-in-depth)
- **Storage:** Firestore stores encrypted content + nonce + metadata; plaintext report content is not stored

### Firestore schema (Phase 3)

```text
users/{owner_telegram_id}/reports/{report_document_id}
```

Each report document contains:

- `report_id` (string)
- `owner_id` (numeric Telegram owner ID)
- `report_date` (`YYYY-MM-DD`, used for date queries)
- `encrypted_content` (base64 ciphertext)
- `encryption_nonce` (base64 nonce)
- `encryption_version` (e.g. `v1`)
- `created_at` (UTC timestamp)
- `updated_at` (UTC timestamp)

The database layer uses a deterministic report document ID (default: `report_date`) to prevent accidental duplicate records on retries.

### Important security note (honest scope)

- Encryption protects stored report content in Firestore.
- It does **not** provide end-to-end encryption for Telegram messages.
- It does **not** protect plaintext while it is being processed in application memory.
- Firebase Admin SDK access bypasses Firestore Security Rules, so the app enforces owner authorization in code before database operations.

## How to Run the Project

### 1) Foundation/config check (safe, no external services)

This checks local config loading without starting the bot and without contacting Telegram/Firebase/Gemini.

```powershell
python app.py --check
```

### 2) Run the Telegram bot locally (polling)

After setting `TELEGRAM_BOT_TOKEN` and `OWNER_TELEGRAM_ID` in your local `.env`:

```powershell
python app.py
```

For activity storage/report retrieval (Phase 4/5), also configure:

- `FIREBASE_SERVICE_ACCOUNT`
- `ENCRYPTION_KEY`

For AI report summaries (Phase 6, optional unless you use `/report ai ...`), also configure:

- `GEMINI_API_KEY`
- `GEMINI_MODEL`

Notes:
- The bot uses **polling** for local development (no webhook).
- Only the configured owner can use bot commands, and only in a private chat.
- The bot will refuse to start if bot auth config is missing or invalid.
- If database config is missing, the bot can start but database/report actions will return a safe configuration message.
- Stop the bot with `Ctrl+C`.

### 3) Daily activity commands / input formats (Phase 4)

- Send a normal text message to save an activity for **today** (date assigned using `Asia/Kolkata`).
- Send a manual multi-activity message:
  - `DD-MM-YYYY`
  - one activity per line (bullets/numbers are accepted)
- `/day DD-MM-YYYY` or `/day-DD-MM-YYYY` shows activities for that date (date, numbered activities, total).
- `/edit DD-MM-YYYY` starts a safe edit flow (choose activity number, then send replacement text).
- `/delete DD-MM-YYYY` starts a safe delete flow (choose activity number, then confirm with `YES`).
- `/cancel` cancels the current edit/delete flow.

### 4) Report commands (Phase 5)

All report commands are owner-only (private chat) and read from encrypted Firestore records via the existing database layer.

- `/report daily DD-MM-YYYY`
  - Example: `/report daily 18-12-2026`
- `/report weekly DD-MM-YYYY` (week is **Monday-Sunday** containing the selected date, `Asia/Kolkata` date convention)
  - Example: `/report weekly 18-12-2026`
- `/report monthly MM-YYYY`
  - Example: `/report monthly 12-2026`
- `/report range DD-MM-YYYY DD-MM-YYYY` (start date must be on or before end date)
  - Example: `/report range 01-12-2026 20-12-2026`
- `/report` (no args) shows usage.

Date formats:
- Daily/weekly/range dates: `DD-MM-YYYY` (must be a real calendar date)
- Monthly period: `MM-YYYY`

Report behavior:
- Uses only stored activity records (no invented/fake activities)
- Preserves stored activity text and per-day activity order
- Groups weekly/monthly/range reports by date in chronological order
- Omits dates with no activities (no empty dates shown as completed workdays)
- Shows totals: `Total Days` and `Total Activities`
- Empty period/day returns a clear "No activities recorded..." message with zero totals
- Generated reports are sent to Telegram and are **not** stored as plaintext in Firestore

Example daily report:

```text
DAILY WORK REPORT
Date: 18-12-2026

Activities:
1. Completed assigned content coordination tasks.
2. Reviewed reel references.
3. Prepared thumbnail requirements.

Total Days: 1
Total Activities: 3
```

### 5) AI report commands (Phase 6, on-demand only)

AI summaries are generated **only** when you explicitly use an `/report ai ...` command. Normal activity saving and normal `/report ...` commands do **not** call Gemini.

- `/report ai daily DD-MM-YYYY`
  - Example: `/report ai daily 18-12-2026`
- `/report ai weekly DD-MM-YYYY` (Monday-Sunday containing the selected date)
  - Example: `/report ai weekly 18-12-2026`
- `/report ai monthly MM-YYYY`
  - Example: `/report ai monthly 12-2026`
- `/report ai range DD-MM-YYYY DD-MM-YYYY`
  - Example: `/report ai range 01-12-2026 20-12-2026`

AI report output includes:
- The original stored-activity report (source of truth)
- A clearly labeled `AI SUMMARY (GENERATED FROM STORED ACTIVITIES)` section
- A note that the original activities remain the source of truth

If Gemini is not configured/unavailable/rate-limited, the bot returns a safe error message. Normal (non-AI) report commands remain available.

### Gemini setup (Phase 6)

1. Create a Gemini API key in Google AI Studio / your Google Gemini API setup.
2. Add these to your local `.env` (never commit them):
   - `GEMINI_API_KEY=...`
   - `GEMINI_MODEL=...` (model name available to your key/project)
3. Restart the bot.

Privacy note (important): when you request an `/report ai ...` report, the selected report's stored activity text (and dates/period label) is sent to Google's Gemini API to generate the summary. Do not use AI reports for content you do not want sent to that service. The bot does **not** send your Telegram token, Firebase credentials, or encryption key to Gemini.

Limits/cost note: Gemini API usage may be subject to quotas, rate limits, or billing depending on your Google account/project setup. This project does **not** claim Gemini usage is permanently free.

### 6) Search, JSON export, and backup commands (Phase 7)

All Phase 7 commands are owner-only, private-chat only, and use the existing encrypted Firestore/database layer.

#### Search

- `/search keyword`
  - Example: `/search meeting`
  - Example: `/search reel`
  - Example: `/search client`

Search behavior:
- Searches actual stored (decrypted) activity text only through the existing secure database layer
- Case-insensitive matching
- Returns complete matching activity text with dates
- Shows results in chronological order (date, then stored activity order)
- Handles multiple matches and no-result cases gracefully
- Rejects empty or excessively long keywords
- Never exposes encryption/internal database fields

#### JSON export

- Monthly export: `/rpexport may 2026`
- Yearly export: `/rpexport 2026`

Export behavior:
- Accepts full English month names (case-insensitive) and 4-digit years
- Validates invalid month names/years safely
- Exports only the configured owner's records for the requested period
- Decrypts records through the existing AES-256-GCM layer
- Preserves original activity text, dates, and IDs/timestamps when available
- Groups activities by date (chronological) and preserves stored activity order within each date
- Generates valid UTF-8 JSON and sends it as a `.json` document to the owner's private chat
- If no records exist for the selected period, returns a clear message (no file is sent)
- Temporary export files are created in a controlled temp directory and cleaned up after sending

Suggested filenames:
- `report-manager-may-2026.json`
- `report-manager-2026.json`

JSON structure (example):

```json
{
  "application": "Report Manager",
  "export_type": "monthly",
  "period": {
    "month": "May",
    "year": 2026
  },
  "owner_id": "123456789",
  "total_days": 2,
  "total_activities": 3,
  "records": [
    {
      "date": "2026-05-01",
      "activities": [
        {
          "id": "activity_id",
          "text": "Actual stored activity",
          "created_at": "2026-05-01T09:00:00+00:00",
          "updated_at": "2026-05-01T09:10:00+00:00"
        }
      ]
    }
  ]
}
```

For yearly exports, `period` is year-only (for example: `{"year": 2026}`) and `export_type` is `"yearly"`. Fields not present in stored records are omitted rather than invented.

#### Encrypted backup

- `/backup`

Backup behavior:
- Owner-triggered only (no automatic/scheduled backups)
- Backs up only the configured owner's Firestore report documents
- Preserves encrypted content and required metadata for restoration (`report_id`, `owner_id`, `report_date`, `encrypted_content`, `encryption_nonce`, `encryption_version`, plus timestamps when present)
- Does **not** export plaintext activities
- Never includes Firebase service-account credentials, Telegram token, Gemini API key, encryption key, or `.env` contents
- Generates a downloadable JSON backup file and validates format/integrity before sending
- Temporary backup files are created in a controlled temp directory and cleaned up after sending
- If no records exist, returns a clear message (no file is sent)

Backup filename format:
- `report-manager-backup-YYYY-MM-DD.json` (date is the bot's current Asia/Kolkata date)

Backup format (implemented):
- `format`: `report-manager-encrypted-backup`
- `version`: `1`
- Includes `owner_id`, `created_at`, encryption metadata (`AES-256-GCM`, key not included), `record_count`, `records`, and `integrity` (`sha256` digest of canonicalized records)

#### Backup restoration procedure / limitation (Phase 7)

Automated restore is **not** implemented in Phase 7 (to avoid accidental overwrite or data loss).

Manual restoration (documented procedure):
1. Keep the backup JSON file private.
2. Use the same owner/account and the same `ENCRYPTION_KEY` that was used to encrypt the records.
3. Restore into a compatible Firestore structure: `users/{owner_telegram_id}/reports/{report_document_id}`.
4. Write each backed-up record's preserved fields (`report_id`, `owner_id`, `report_date`, `encrypted_content`, `encryption_nonce`, `encryption_version`, and timestamps when present) without adding plaintext `content`/`activities` fields.
5. Restore only after verifying the backup integrity fields and confirming you are not overwriting newer data unintentionally.

If you need an automated `/restore` flow later, it should be added only with explicit confirmation safeguards and conflict handling (future phase/explicit decision).

#### File-size / safety limitations (Phase 7)

- Search results are returned as Telegram messages (chunked when long); very large result sets are capped for safety.
- JSON export and backup files are validated and size-limited before sending to avoid oversized/unsafe uploads.
- If a file is too large for safe Telegram delivery, the bot returns a safe error and does not send a misleading/truncated file.
- Export/backup commands do not expose secrets, internal DB errors, or private content in logs.

Phase 7 did **not** implement webhooks, Render deployment, PDF generation, dashboards, automatic scheduled backups, or external cloud backup integrations. Webhooks and Render deployment configuration are added in Phase 8 below; PDF/dashboards/scheduled cloud backups remain intentionally out of scope.

## Phase 8 - Security Hardening & Production Deployment

Phase 8 adds a production webhook transport, safe startup/shutdown, a health endpoint, and Render deployment configuration without changing Phase 1-7 behavior. Local polling remains the default and the two transports are mutually exclusive.

### Transport modes (mutually exclusive)

- `BOT_MODE=polling` (default): local development. Uses Telegram long polling; no webhook is registered and no HTTP server is started.
- `BOT_MODE=webhook`: production. Registers a Telegram webhook, serves updates over an internal HTTP port behind the platform's HTTPS edge, and disables PTB's updater/polling entirely.

Only one mode runs per process; the application never combines polling and webhook.

### Webhook security properties (Phase 8)

- **HTTPS required:** `WEBHOOK_URL` must be an HTTPS URL and its path must match `WEBHOOK_PATH`. TLS is terminated by the hosting platform (e.g. Render's HTTPS edge); the app listens for plain HTTP internally.
- **Secret-token validation:** every webhook POST must include the correct `X-Telegram-Bot-Api-Secret-Token` header; comparison is constant-time. Set the same value in Telegram (via BotFather `/setwebhook` or the app's startup registration) and in `TELEGRAM_WEBHOOK_SECRET`.
- **Strict request handling:** only JSON POSTs to the configured webhook path are accepted; wrong path/method/content type are rejected. Request bodies are size-limited, and malformed JSON is rejected without echoing content.
- **Minimal health check:** `GET HEALTH_PATH` (default `/healthz`) returns `{"status":"ok"}` with no configuration or secret values. It is distinct from the webhook path.
- **No secret leakage:** request logs never include bodies, headers, query strings, or secrets. Config checks print that secrets are "configured" without showing their values.
- **Safe startup/shutdown:** the app initializes PTB, starts the local HTTP server, then registers the webhook; on shutdown it stops accepting new requests before draining queued updates. Ctrl+C/SIGTERM are handled cleanly.

### Safe local production-mode check (no external services contacted)

Validate webhook configuration without starting the bot, contacting Telegram/Firebase/Gemini, or exposing secret values:

```powershell
python app.py --check-webhook
```

This is safe to run locally with your real `.env` values: it confirms HTTPS URL, matching route, secret-token presence/format, exclusive mode, and port validity, and prints only masked status lines. Fix any reported configuration error before deploying.

### Render Free Web Service deployment (Phase 8)

`render.yaml` provisions a Python web service with `BOT_MODE=webhook`, `WEBHOOK_PATH=/telegram/webhook`, `HEALTH_PATH=/healthz`, `WEBHOOK_LISTEN=0.0.0.0`, and `healthCheckPath: /healthz`. Render injects `PORT` automatically and terminates HTTPS at its edge.

Manual steps for the Render dashboard (owner action; do not paste secrets in chat or source files):

1. Create the Firebase project / Firestore used locally, and keep it on the Spark (free) plan.
2. Add these as **Render Secret Environment Variables** (never as plain env vars and never in Git):
   - `TELEGRAM_BOT_TOKEN`
   - `OWNER_TELEGRAM_ID` (numeric only)
   - `TELEGRAM_WEBHOOK_SECRET` (16-256 chars; A-Z, a-z, 0-9, `_`, `-`)
   - `WEBHOOK_URL` (e.g. `https://your-service.onrender.com/telegram/webhook`)
   - `FIREBASE_SERVICE_ACCOUNT` (the full single-line service-account JSON; recommended for production)
   - `ENCRYPTION_KEY` (the same base64 32-byte key used locally, or a dedicated production key)
   - `GEMINI_API_KEY` and `GEMINI_MODEL` (optional; only if you will use `/report ai ...`)
3. Confirm `WEBHOOK_URL` uses your Render service's public HTTPS host and exactly matches `WEBHOOK_PATH`.
4. Deploy from a repository containing the code and `.env.example` but **not** `.env` or any credentials.
5. Verify the health endpoint returns `{"status":"ok"}`, then send a private `/start` from the configured owner account to the bot.

Production Firebase credential handling: the app accepts either the full service-account JSON in `FIREBASE_SERVICE_ACCOUNT` (preferred for Render secrets) or a local file path (development). Credential contents are never printed or logged, and invalid structures are rejected with safe errors.

Note: free-tier web services may sleep when idle; the first webhook update after sleep can be delayed. This is a platform limitation, not an application change.

## Local Testing (no real credentials required)

Run the automated test suite (uses mocks/local encryption tests):

```powershell
python -m unittest discover -s tests -v
```

Compile-check all application modules:

```powershell
python -m py_compile app.py bot.py config.py database.py encryption.py reports.py gemini.py search.py exporter.py backup.py webhook.py
```

The tests do not require real Telegram, Firebase, or Gemini credentials. Phase 8 webhook tests use a local in-process HTTP server with a mock Telegram application; no real updates or network calls to Telegram are made. No test reads, mutates, or deletes real Firestore user records.

## Development Phase Roadmap

This project is intentionally developed in phases to keep changes reviewable and safe.

- [x] **Phase 1 - Project foundation**
  - Project structure
  - Configuration loading and safe validation helpers
  - Dependency list
  - Environment template
  - Git ignore rules
  - Documentation and local startup check
- [x] **Phase 2 - Telegram bot & owner-only access control**
  - Telegram bot connection (local polling)
  - Strict owner-only authorization by numeric Telegram ID
  - Private-chat-only command handling
  - Basic commands: `/start`, `/help`, `/status`, `/cancel`
  - Safe startup/config validation and tests
- [x] **Phase 3 - Firebase database & encryption**
  - Firebase Admin / Firestore initialization (secure config)
  - AES-256-GCM encryption/decryption utilities
  - Owner-validated encrypted report storage/retrieval/delete functions
  - Mocked/local automated tests
- [x] **Phase 4 - Daily activity management**
  - Telegram workflows for saving/viewing/editing/deleting daily activities
  - Manual `DD-MM-YYYY` submissions and `Asia/Kolkata` auto-date assignment
  - Append-multiple-activities-per-day behavior (no overwrite)
  - Encrypted Firestore storage (no plaintext report content in DB)
- [x] **Phase 5 - Report generation**
  - Daily/weekly/monthly/custom date-range text reports
  - Uses stored encrypted activity records only (no invented data)
  - Chronological grouping and totals (days/activities)
  - Safe validation and owner-only access
- [x] **Phase 6 - Gemini AI integration**
  - Explicit `/report ai ...` commands only (no automatic AI calls)
  - Uses Gemini only on stored report data for the requested period
  - Original activities remain source of truth; AI summary is clearly labeled
  - Safe config/error handling (missing key, quota/rate limit, timeout, invalid response)
- [x] **Phase 7 - Search, JSON export & encrypted backup (current)**
  - `/search` across stored decrypted activities (owner-only, case-insensitive, chronological)
  - `/rpexport` monthly/yearly JSON export with validation and safe temp-file delivery
  - `/backup` encrypted backup (metadata + ciphertext/nonces; no plaintext; integrity-validated)
  - No automatic restore command (manual restoration procedure documented)
- [x] **Phase 8 - Security testing & deployment hardening (current)**
  - Security audit of owner checks, encryption, Gemini untrusted input, temp files, logging, and config/dependencies
  - HTTPS Telegram webhook mode with secret-token validation, configurable route, health endpoint, and safe startup/shutdown (polling preserved, never simultaneous)
  - `render.yaml` deployment config, safe production Firebase credential handling, `.env.example`/README updates
  - Mocked Phase 8 tests; no real Firestore mutation

## Security and Privacy Principles

- **No hardcoded secrets:** credentials/keys are loaded from environment variables.
- **No secret leakage:** configuration/errors/logs avoid printing secret values.
- **Least privilege / minimal scope:** only features needed for the current phase are implemented.
- **No unnecessary network calls:** foundation checks and tests run locally; no telemetry/analytics.
- **Owner-only access:** bot and database operations enforce configured numeric owner ID.
- **Encrypted at rest (app-level):** report content is encrypted with AES-256-GCM before Firestore storage.
- **No plaintext report storage:** Firestore records store ciphertext + nonce + metadata, not plaintext content.
- **Safe version control:** `.gitignore` excludes `.env`, credentials, keys, caches, and local artifacts.

## Notes for Contributors

- Keep changes small and phase-appropriate.
- Do not add features scheduled for later phases.
- Prefer Python standard-library modules when practical.
- Avoid adding frameworks or background services unless a later phase requires them.

## License

No license has been specified yet. Add a license before public distribution.
