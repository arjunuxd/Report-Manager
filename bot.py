"""Telegram bot module for Report Manager (Phase 4).

Implements a local-development polling bot with strict owner-only access and
daily work activity management (save/view/edit/delete) backed by encrypted
Firestore storage.
"""

from __future__ import annotations

import asyncio
import logging
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeAlias

from telegram import Update
from telegram.constants import ChatType
from telegram.error import InvalidToken, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import (
    APP_TIMEZONE_NAME,
    ConfigError,
    Settings,
    get_app_timezone,
    get_settings,
    load_environment,
    validate_database_config,
    validate_webhook_config,
)
from database import (
    DatabaseAuthorizationError,
    DatabaseConfigError,
    DatabaseError,
    DatabaseNotFoundError,
    DatabaseOperationError,
    delete_daily_activity,
    get_all_report_documents_for_backup,
    get_report_activities,
    get_report_activities_by_date_range,
    save_daily_activities,
    update_daily_activity,
)
from reports import (
    ReportRequestError,
    generate_daily_ai_report_text,
    generate_daily_report_text,
    generate_monthly_ai_report_text,
    generate_monthly_report_text,
    generate_range_ai_report_text,
    generate_range_report_text,
    generate_weekly_ai_report_text,
    generate_weekly_report_text,
)
from gemini import GeminiError, get_user_safe_error_message, safe_debug_diagnostics
from search import (
    MAX_SEARCH_RESULTS,
    SearchRequestError,
    format_search_results,
    search_activities,
    validate_query,
)
from exporter import (
    ExportEmptyError,
    ExportRequestError,
    build_export_payload,
    parse_export_request,
    safe_filename,
    serialize_export,
)
from backup import (
    BackupEmptyError,
    BackupError,
    backup_filename,
    build_backup_payload,
    serialize_backup,
)
from webhook import serve_webhook

logger = logging.getLogger(__name__)

# Restrict updates to those needed for Phase 4.
ALLOWED_UPDATES = ("message",)

UNAUTHORIZED_MESSAGE = "Access denied. This bot is private."
NO_ACTIVE_INTERACTION_MESSAGE = "There is no active interaction to cancel."
DB_NOT_CONFIGURED_MESSAGE = (
    "Database is not configured. Please set OWNER_TELEGRAM_ID, "
    "FIREBASE_SERVICE_ACCOUNT, and ENCRYPTION_KEY in your local .env file."
)
GENERIC_DB_ERROR_MESSAGE = "I couldn't complete that database request right now. Please try again."
GENERIC_FILE_ERROR_MESSAGE = "The file could not be sent safely. Please try again."

MAX_MESSAGE_LENGTH = 4000
MAX_ACTIVITIES_PER_SUBMISSION = 50
MAX_ACTIVITY_LENGTH = 1000
TELEGRAM_MAX_MESSAGE_LENGTH = 4096

STATE_KEY = "dm_state"
DATE_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
# Matches a valid-format DD-MM-YYYY at the start of a message line. The
# remainder (e.g. a time range) may follow on the same line; it must be
# separated by whitespace or be the whole line.
LEADING_DATE_RE = re.compile(r"^(\d{2}-\d{2}-\d{4})(?=\s|$)")
DAY_COMMAND_RE = re.compile(r"^/day-(\d{2}-\d{2}-\d{4})(?:@\w+)?\s*$", re.IGNORECASE)

HandlerFunc: TypeAlias = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]


@dataclass(frozen=True)
class PendingAction:
    kind: str
    report_date: str
    activity_index: int | None = None


def _is_private_chat(update: Update) -> bool:
    chat = update.effective_chat
    return chat is not None and chat.type == ChatType.PRIVATE


def _is_owner(update: Update, settings: Settings) -> bool:
    user = update.effective_user
    return (
        user is not None
        and settings.owner_telegram_id is not None
        and user.id == settings.owner_telegram_id
    )


def _has_required_identity(update: Update) -> bool:
    return update.effective_user is not None and update.effective_chat is not None


async def _reply(update: Update, text: str) -> None:
    message = update.effective_message
    if message is None:
        return
    try:
        await message.reply_text(text)
    except TelegramError:
        logger.warning("Failed to send message reply.")


async def _reply_long(update: Update, text: str, *, chunk_size: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> None:
    message = update.effective_message
    if message is None:
        return
    remaining = text or ""
    if len(remaining) <= chunk_size:
        await _reply(update, remaining)
        return

    while remaining:
        if len(remaining) <= chunk_size:
            chunk = remaining
            remaining = ""
        else:
            split_at = remaining.rfind("\n", 0, chunk_size + 1)
            if split_at < max(1, chunk_size // 2):
                split_at = chunk_size
            chunk = remaining[:split_at]
            remaining = remaining[split_at:].lstrip("\n")
        try:
            await message.reply_text(chunk)
        except TelegramError:
            logger.warning("Failed to send message reply.")
            return


async def _send_document(update: Update, content: bytes, filename: str) -> bool:
    """Send a generated file to the owner's private chat from a temp directory.

    The temporary directory is removed automatically after delivery, so no
    generated files remain on disk. Never log file contents.
    """
    message = update.effective_message
    if message is None:
        return False
    safe_name = safe_filename(filename)
    try:
        with tempfile.TemporaryDirectory(prefix="rpman-doc-") as temp_dir:
            path = Path(temp_dir) / safe_name
            path.write_bytes(content)
            with path.open("rb") as handle:
                try:
                    await message.reply_document(document=handle, filename=safe_name)
                except TelegramError:
                    logger.warning("Failed to send generated document.")
                    return False
    except OSError:
        logger.warning("Failed to prepare generated document.")
        return False
    return True


async def _reject_unauthorized(update: Update) -> None:
    if not _is_private_chat(update):
        return
    await _reply(update, UNAUTHORIZED_MESSAGE)


def owner_only_private(handler: HandlerFunc) -> HandlerFunc:
    """Guard a handler with strict owner-only, private-chat checks."""

    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        settings = context.application.bot_data.get("settings")
        if not isinstance(settings, Settings):
            logger.error("Bot settings are unavailable; refusing to process update.")
            return

        if not _has_required_identity(update):
            logger.warning("Rejected update with missing user/chat information.")
            return

        if not _is_private_chat(update):
            logger.info(
                "Ignored non-private update (chat_type=%s).",
                getattr(update.effective_chat, "type", "unknown"),
            )
            return

        if not _is_owner(update, settings):
            logger.info("Rejected unauthorized private-chat update.")
            await _reject_unauthorized(update)
            return

        await handler(update, context)

    return wrapped


def _today_iso_kolkata() -> str:
    return datetime.now(get_app_timezone()).date().isoformat()


def _iso_to_ddmmyyyy(value: str) -> str:
    dt = datetime.strptime(value, "%Y-%m-%d")
    return dt.strftime("%d-%m-%Y")


def _parse_ddmmyyyy(value: str) -> str | None:
    raw = value.strip()
    if not DATE_RE.fullmatch(raw):
        return None
    try:
        parsed = datetime.strptime(raw, "%d-%m-%Y")
    except ValueError:
        return None
    # Round-trip validation rejects impossible dates like 31-02-2026.
    if parsed.strftime("%d-%m-%Y") != raw:
        return None
    return parsed.date().isoformat()


def _clean_activity_line(line: str) -> str:
    text = line.strip()
    if not text:
        return ""
    # Common bullet/number prefixes for manual multi-line submissions.
    text = re.sub(r"^[-*?]+\s*", "", text)
    text = re.sub(r"^\d+[.)]\s*", "", text)
    return text.strip()


def _parse_manual_date_submission(message_text: str) -> tuple[str, list[str]] | None:
    """Parse a manual DD-MM-YYYY submission.

    Accepts either:
    - a date-only first line: ``DD-MM-YYYY``
    - a date-prefixed first line: ``DD-MM-YYYY (9:30 AM - 6:00 PM)`` (any
      trailing text after the date is preserved as part of the activity)

    Returns (iso_date, activities) when the first line begins with a valid
    calendar date. Returns None when the message does not begin with a date.
    """
    lines = [line.rstrip() for line in (message_text or "").replace("\r\n", "\n").split("\n")]
    if not lines:
        return None
    first = lines[0].strip()
    match = LEADING_DATE_RE.match(first)
    if not match:
        return None

    iso_date = _parse_ddmmyyyy(match.group(1))
    if iso_date is None:
        # Recognized as a date-like prefix but invalid calendar date.
        raise ValueError("invalid_date")

    remainder = first[match.end():].lstrip(" \t-:")
    activities: list[str] = []
    if remainder:
        activities.append(remainder)
    for raw in lines[1:]:
        cleaned = _clean_activity_line(raw)
        if cleaned:
            activities.append(cleaned)
    return iso_date, activities


def _validate_activities(activities: list[str]) -> list[str]:
    cleaned = [_clean_activity_line(a) for a in activities]
    cleaned = [a for a in cleaned if a]
    if not cleaned:
        raise ValueError("empty")
    if len(cleaned) > MAX_ACTIVITIES_PER_SUBMISSION:
        raise ValueError("too_many")
    for item in cleaned:
        if len(item) > MAX_ACTIVITY_LENGTH:
            raise ValueError("too_long")
    return cleaned


def _get_db_settings(context: ContextTypes.DEFAULT_TYPE) -> Settings:
    settings = context.application.bot_data.get("settings")
    if not isinstance(settings, Settings):
        raise ConfigError("Configuration is unavailable.")
    return validate_database_config(settings)


def _db_error_message(exc: Exception) -> str:
    if isinstance(exc, DatabaseAuthorizationError):
        return "Access denied."
    if isinstance(exc, (DatabaseConfigError, ConfigError)):
        # Missing config is actionable, but never echo raw config/error details.
        return "Database is not configured. Please check your local .env settings."
    if isinstance(exc, DatabaseNotFoundError):
        return "No report was found for that date."
    if isinstance(exc, DatabaseOperationError):
        return GENERIC_DB_ERROR_MESSAGE
    if isinstance(exc, DatabaseError):
        msg = str(exc)
        safe_messages = {
            "report_date must be in YYYY-MM-DD format.",
            "report_date must be a valid calendar date.",
            "Activity text must not be empty.",
            "Activity text is too long.",
            "At least one activity is required.",
            "Too many activities were provided.",
            "Daily activity limit would be exceeded.",
            "Activity number must be a positive integer.",
            "Activity number is out of range.",
            "No report was found for the selected date.",
            "start_date must be on or before end_date.",
        }
        if msg in safe_messages:
            return msg
        return "The request could not be completed. Please check your input and try again."
    return GENERIC_DB_ERROR_MESSAGE


def _format_report(report: dict[str, Any]) -> str:
    report_date = str(report.get("report_date", ""))
    try:
        display_date = _iso_to_ddmmyyyy(report_date)
    except Exception:
        display_date = report_date or "Unknown date"

    activities = report.get("activities") or []
    lines = [f"Date: {display_date}", "", "Activities:"]
    for idx, item in enumerate(activities, start=1):
        text = str(item.get("text", "")).strip()
        lines.append(f"{idx}. {text}")
    lines.append("")
    lines.append(f"Total activities: {len(activities)}")
    return "\n".join(lines)


def _set_state(context: ContextTypes.DEFAULT_TYPE, action: PendingAction | None) -> None:
    user_data = context.user_data
    if user_data is None:
        return
    if action is None:
        user_data.pop(STATE_KEY, None)
    else:
        user_data[STATE_KEY] = action


def _get_state(context: ContextTypes.DEFAULT_TYPE) -> PendingAction | None:
    user_data = context.user_data
    if user_data is None:
        return None
    value = user_data.get(STATE_KEY)
    return value if isinstance(value, PendingAction) else None


async def _send_db_config_help(update: Update) -> None:
    await _reply(update, DB_NOT_CONFIGURED_MESSAGE)


@owner_only_private
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _set_state(context, None)
    await _reply(
        update,
        "Welcome to Report Manager.\n\n"
        "This bot is private and restricted to the authorized owner only.\n"
        "It can store your daily work activities securely and show them when you ask.\n\n"
        "You can send:\n"
        "- A normal message to save today's activity\n"
        "- A date (DD-MM-YYYY) followed by activity lines to save for that date\n\n"
        "Available commands:\n"
        "/start - Start the bot\n"
        "/help - View available commands\n"
        "/status - Check bot status\n"
        "/day-DD-MM-YYYY - View activities for a date\n"
        "/edit DD-MM-YYYY - Edit an activity for a date\n"
        "/delete DD-MM-YYYY - Delete an activity for a date\n"
        "/report ... - Generate work reports\n"
        "/search keyword - Search your stored activities\n"
        "/rpexport may 2026 - Export a month to JSON\n"
        "/backup - Download an encrypted backup\n"
        "/cancel - Cancel the current action",
    )


@owner_only_private
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _set_state(context, None)
    await _reply(
        update,
        "Report Manager commands:\n\n"
        "/start - Start the bot.\n"
        "/help - View available commands.\n"
        "/status - Check bot status.\n"
        "/day-DD-MM-YYYY - View activities for a date (example: /day-20-12-2026).\n"
        "/edit DD-MM-YYYY - Edit an activity for a date.\n"
        "/delete DD-MM-YYYY - Delete an activity for a date.\n"
        "/report daily DD-MM-YYYY - Generate a daily report.\n"
        "/report weekly DD-MM-YYYY - Generate a weekly report (Mon-Sun containing date).\n"
        "/report monthly MM-YYYY - Generate a monthly report.\n"
        "/report range DD-MM-YYYY DD-MM-YYYY - Generate a custom range report.\n"
        "/report ai daily DD-MM-YYYY - Generate a daily report with AI summary.\n"
        "/report ai weekly DD-MM-YYYY - Generate a weekly report with AI summary.\n"
        "/report ai monthly MM-YYYY - Generate a monthly report with AI summary.\n"
        "/report ai range DD-MM-YYYY DD-MM-YYYY - Generate a range report with AI summary.\n"
        "/search keyword - Search stored activity text (case-insensitive).\n"
        "/rpexport may 2026 - Export May 2026 as JSON.\n"
        "/rpexport 2026 - Export all of 2026 as JSON.\n"
        "/backup - Download an encrypted backup of your records.\n"
        "/cancel - Cancel the current action.\n\n"
        "To save activities:\n"
        "- Send a normal text message to save it for today.\n"
        "- Send a date and activities, for example:\n"
        "20-12-2026\n"
        "- Christmas reel editing\n"
        "- Thumbnail design",
    )


@owner_only_private
async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = context.application.bot_data.get("settings")
    mode_label = (
        "Webhook production"
        if isinstance(settings, Settings) and settings.bot_mode == "webhook"
        else "Local development (polling)"
    )
    await _reply(
        update,
        "Report Manager status:\n"
        "- Bot status: Online.\n"
        "- Authentication: Owner verified.\n"
        f"- Environment: {mode_label}.\n"
        "- Database: Firestore integration enabled (encrypted storage).\n"
        "- AI: On-demand summaries available.\n"
        "- Search, JSON export, and encrypted backup: Available.",
    )


@owner_only_private
async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state = _get_state(context)
    _set_state(context, None)
    if state is None:
        await _reply(update, NO_ACTIVE_INTERACTION_MESSAGE)
        return
    await _reply(update, "Current action cancelled.")


async def _handle_view_day(update: Update, context: ContextTypes.DEFAULT_TYPE, iso_date: str) -> None:
    try:
        settings = _get_db_settings(context)
        report = get_report_activities(settings.owner_telegram_id, iso_date, settings=settings)
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to retrieve daily report (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while retrieving daily report.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    if report is None or not report.get("activities"):
        await _reply(update, f"No activities found for {_iso_to_ddmmyyyy(iso_date)}.")
        return

    await _reply(update, _format_report(report))


@owner_only_private
async def day_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Supports: /day 20-12-2026
    _set_state(context, None)
    args = context.args or []
    if len(args) != 1:
        await _reply(update, "Usage: /day DD-MM-YYYY (example: /day 20-12-2026)")
        return
    iso_date = _parse_ddmmyyyy(args[0])
    if iso_date is None:
        await _reply(update, "Invalid date. Please use DD-MM-YYYY with a real calendar date.")
        return
    await _handle_view_day(update, context, iso_date)


@owner_only_private
async def day_text_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Supports: /day-20-12-2026 (hyphenated form requested by spec)
    message = update.effective_message
    text = (message.text if message and message.text else "").strip()
    match = DAY_COMMAND_RE.match(text)
    if not match:
        return
    _set_state(context, None)
    iso_date = _parse_ddmmyyyy(match.group(1))
    if iso_date is None:
        await _reply(update, "Invalid date. Please use DD-MM-YYYY with a real calendar date.")
        return
    await _handle_view_day(update, context, iso_date)


async def _load_report_for_management(update: Update, context: ContextTypes.DEFAULT_TYPE, iso_date: str) -> dict[str, Any] | None:
    try:
        settings = _get_db_settings(context)
        report = get_report_activities(settings.owner_telegram_id, iso_date, settings=settings)
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to load daily report for management (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return None
    except Exception:
        logger.exception("Unexpected error while loading daily report for management.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return None

    if report is None or not report.get("activities"):
        await _reply(update, f"No activities found for {_iso_to_ddmmyyyy(iso_date)}.")
        return None
    return report


@owner_only_private
async def edit_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _set_state(context, None)
    args = context.args or []
    if len(args) != 1:
        await _reply(update, "Usage: /edit DD-MM-YYYY (example: /edit 20-12-2026)")
        return
    iso_date = _parse_ddmmyyyy(args[0])
    if iso_date is None:
        await _reply(update, "Invalid date. Please use DD-MM-YYYY with a real calendar date.")
        return

    report = await _load_report_for_management(update, context, iso_date)
    if report is None:
        return

    _set_state(context, PendingAction(kind="edit_select", report_date=iso_date))
    await _reply(
        update,
        _format_report(report)
        + "\n\nReply with the activity number you want to edit, or /cancel.",
    )


@owner_only_private
async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _set_state(context, None)
    args = context.args or []
    if len(args) != 1:
        await _reply(update, "Usage: /delete DD-MM-YYYY (example: /delete 20-12-2026)")
        return
    iso_date = _parse_ddmmyyyy(args[0])
    if iso_date is None:
        await _reply(update, "Invalid date. Please use DD-MM-YYYY with a real calendar date.")
        return

    report = await _load_report_for_management(update, context, iso_date)
    if report is None:
        return

    _set_state(context, PendingAction(kind="delete_select", report_date=iso_date))
    await _reply(
        update,
        _format_report(report)
        + "\n\nReply with the activity number you want to delete, or /cancel.",
    )


async def _handle_edit_select(update: Update, context: ContextTypes.DEFAULT_TYPE, state: PendingAction, text: str) -> None:
    if not text.isdigit():
        await _reply(update, "Please reply with a valid activity number, or /cancel.")
        return
    index = int(text)
    report = await _load_report_for_management(update, context, state.report_date)
    if report is None:
        _set_state(context, None)
        return
    activities = report.get("activities", [])
    if index < 1 or index > len(activities):
        await _reply(update, "Activity number is out of range. Please send a valid number, or /cancel.")
        return
    selected = str(activities[index - 1].get("text", ""))
    _set_state(context, PendingAction(kind="edit_text", report_date=state.report_date, activity_index=index))
    await _reply(
        update,
        f"Selected activity {index} for {_iso_to_ddmmyyyy(state.report_date)}:\n{selected}\n\n"
        "Send the new activity text, or /cancel.",
    )


async def _handle_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE, state: PendingAction, text: str) -> None:
    if state.activity_index is None:
        _set_state(context, None)
        await _reply(update, "The edit session is invalid. Please start again with /edit DD-MM-YYYY.")
        return
    new_text = text.strip()
    if not new_text:
        await _reply(update, "Activity text cannot be empty. Please send the new text, or /cancel.")
        return
    if len(new_text) > MAX_ACTIVITY_LENGTH:
        await _reply(update, "Activity text is too long. Please send a shorter message.")
        return
    try:
        settings = _get_db_settings(context)
        result = update_daily_activity(
            settings.owner_telegram_id,
            state.report_date,
            state.activity_index,
            new_text,
            settings=settings,
        )
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to update daily activity (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while updating daily activity.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    _set_state(context, None)
    await _reply(
        update,
        f"Activity {result['activity_index']} updated for {_iso_to_ddmmyyyy(state.report_date)}.",
    )


async def _handle_delete_select(update: Update, context: ContextTypes.DEFAULT_TYPE, state: PendingAction, text: str) -> None:
    if not text.isdigit():
        await _reply(update, "Please reply with a valid activity number, or /cancel.")
        return
    index = int(text)
    report = await _load_report_for_management(update, context, state.report_date)
    if report is None:
        _set_state(context, None)
        return
    activities = report.get("activities", [])
    if index < 1 or index > len(activities):
        await _reply(update, "Activity number is out of range. Please send a valid number, or /cancel.")
        return
    selected = str(activities[index - 1].get("text", ""))
    _set_state(context, PendingAction(kind="delete_confirm", report_date=state.report_date, activity_index=index))
    await _reply(
        update,
        f"Delete activity {index} for {_iso_to_ddmmyyyy(state.report_date)}?\n{selected}\n\n"
        "Reply YES to confirm, or /cancel to keep it.",
    )


async def _handle_delete_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, state: PendingAction, text: str) -> None:
    answer = text.strip().lower()
    if answer not in {"yes", "no"}:
        await _reply(update, "Please reply with YES to confirm deletion, or /cancel to keep it.")
        return
    if answer == "no":
        _set_state(context, None)
        await _reply(update, "Deletion cancelled.")
        return
    if state.activity_index is None:
        _set_state(context, None)
        await _reply(update, "The delete session is invalid. Please start again with /delete DD-MM-YYYY.")
        return
    try:
        settings = _get_db_settings(context)
        result = delete_daily_activity(
            settings.owner_telegram_id,
            state.report_date,
            state.activity_index,
            settings=settings,
        )
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to delete daily activity (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while deleting daily activity.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    _set_state(context, None)
    await _reply(
        update,
        f"Activity {result['activity_index']} deleted for {_iso_to_ddmmyyyy(state.report_date)}."
        + ("" if result.get("total_activities", 0) > 0 else " No activities remain for that date."),
    )


def _report_usage_text() -> str:
    return (
        "Report commands:\n"
        "/report daily DD-MM-YYYY\n"
        "/report weekly DD-MM-YYYY\n"
        "/report monthly MM-YYYY\n"
        "/report range DD-MM-YYYY DD-MM-YYYY\n"
        "/report ai daily DD-MM-YYYY\n"
        "/report ai weekly DD-MM-YYYY\n"
        "/report ai monthly MM-YYYY\n"
        "/report ai range DD-MM-YYYY DD-MM-YYYY\n\n"
        "Examples:\n"
        "/report daily 20-12-2026\n"
        "/report weekly 20-12-2026\n"
        "/report monthly 12-2026\n"
        "/report range 01-12-2026 20-12-2026\n"
        "/report ai daily 20-12-2026\n"
        "/report ai monthly 12-2026"
    )


@owner_only_private
async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _set_state(context, None)
    args = [a.strip() for a in (context.args or []) if isinstance(a, str) and a.strip()]
    if not args:
        await _reply(update, _report_usage_text())
        return

    use_ai = args[0].lower() == "ai"
    report_args = args[1:] if use_ai else args
    if not report_args:
        await _reply(update, _report_usage_text())
        return

    report_type = report_args[0].lower()
    try:
        settings = _get_db_settings(context)
        owner_id = settings.owner_telegram_id
        if owner_id is None:
            raise ConfigError("OWNER_TELEGRAM_ID is not configured.")

        if report_type == "daily":
            if len(report_args) != 2:
                usage = "/report ai daily DD-MM-YYYY" if use_ai else "/report daily DD-MM-YYYY (example: /report daily 20-12-2026)"
                if use_ai:
                    usage = "Usage: /report ai daily DD-MM-YYYY (example: /report ai daily 20-12-2026)"
                else:
                    usage = "Usage: /report daily DD-MM-YYYY (example: /report daily 20-12-2026)"
                await _reply(update, usage)
                return
            report_text = (
                generate_daily_ai_report_text(owner_id, report_args[1], settings=settings)
                if use_ai
                else generate_daily_report_text(owner_id, report_args[1], settings=settings)
            )
        elif report_type == "weekly":
            if len(report_args) != 2:
                await _reply(
                    update,
                    "Usage: /report ai weekly DD-MM-YYYY (week is Mon-Sun containing the date)" if use_ai
                    else "Usage: /report weekly DD-MM-YYYY (week is Mon-Sun containing the date)",
                )
                return
            report_text = (
                generate_weekly_ai_report_text(owner_id, report_args[1], settings=settings)
                if use_ai
                else generate_weekly_report_text(owner_id, report_args[1], settings=settings)
            )
        elif report_type == "monthly":
            if len(report_args) != 2:
                await _reply(
                    update,
                    "Usage: /report ai monthly MM-YYYY (example: /report ai monthly 12-2026)" if use_ai
                    else "Usage: /report monthly MM-YYYY (example: /report monthly 12-2026)",
                )
                return
            report_text = (
                generate_monthly_ai_report_text(owner_id, report_args[1], settings=settings)
                if use_ai
                else generate_monthly_report_text(owner_id, report_args[1], settings=settings)
            )
        elif report_type == "range":
            if len(report_args) != 3:
                await _reply(
                    update,
                    "Usage: /report ai range DD-MM-YYYY DD-MM-YYYY" if use_ai
                    else "Usage: /report range DD-MM-YYYY DD-MM-YYYY",
                )
                return
            report_text = (
                generate_range_ai_report_text(owner_id, report_args[1], report_args[2], settings=settings)
                if use_ai
                else generate_range_report_text(owner_id, report_args[1], report_args[2], settings=settings)
            )
        else:
            await _reply(update, _report_usage_text())
            return
    except ReportRequestError as exc:
        await _reply(update, str(exc))
        return
    except GeminiError as exc:
        diagnostics = safe_debug_diagnostics(exc)
        logger.warning(
            "Failed to generate AI report summary "
            "(safe_type=%s, category=%s, exc_class=%s, http_status=%s, "
            "api_status=%s, retry_after=%s, timeout=%s).",
            type(exc).__name__,
            diagnostics["category"],
            diagnostics["exception_class"],
            diagnostics["http_status"],
            diagnostics["api_status"],
            diagnostics["retry_after"],
            diagnostics["is_timeout"],
        )
        await _reply(update, get_user_safe_error_message(exc))
        return
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to generate report (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while generating report.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    # Do not log report content; it may contain decrypted user activity data.
    await _reply_long(update, report_text)


@owner_only_private
async def search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Search the owner's decrypted activities by keyword."""
    _set_state(context, None)
    args = [str(a).strip() for a in (context.args or []) if str(a).strip()]
    if len(args) != 1:
        await _reply(update, "Usage: /search keyword (example: /search meeting)")
        return
    try:
        keyword = validate_query(args[0])
        settings = _get_db_settings(context)
        matches = search_activities(
            settings.owner_telegram_id,
            keyword,
            settings=settings,
        )
    except SearchRequestError as exc:
        await _reply(update, str(exc))
        return
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to search activities (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while searching activities.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    # Do not log matched activity text; it is private decrypted content.
    await _reply_long(
        update,
        format_search_results(keyword, matches, truncated=len(matches) >= MAX_SEARCH_RESULTS),
    )


@owner_only_private
async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Export monthly or yearly activities as a JSON document."""
    _set_state(context, None)
    try:
        request = parse_export_request(context.args or [])
        settings = _get_db_settings(context)
        records = get_report_activities_by_date_range(
            settings.owner_telegram_id,
            request.start_date,
            request.end_date,
            settings=settings,
        )
        payload = build_export_payload(settings.owner_telegram_id, request, records)
        json_text = serialize_export(payload)
    except ExportEmptyError as exc:
        await _reply(update, str(exc))
        return
    except ExportRequestError as exc:
        await _reply(update, str(exc))
        return
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to prepare JSON export (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while preparing JSON export.")
        await _reply(update, GENERIC_FILE_ERROR_MESSAGE)
        return

    sent = await _send_document(update, json_text.encode("utf-8"), request.filename)
    if not sent:
        await _reply(update, GENERIC_FILE_ERROR_MESSAGE)
        return
    # Do not log exported content.
    await _reply(
        update,
        f"Export ready: {request.filename} "
        f"({payload['total_days']} days, {payload['total_activities']} activities).",
    )


@owner_only_private
async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create and send an encrypted backup of the owner's stored records."""
    _set_state(context, None)
    try:
        settings = _get_db_settings(context)
        documents = get_all_report_documents_for_backup(
            settings.owner_telegram_id,
            settings=settings,
        )
        payload = build_backup_payload(settings.owner_telegram_id, documents)
        json_text = serialize_backup(payload)
        filename = backup_filename(_today_iso_kolkata())
    except BackupEmptyError as exc:
        await _reply(update, str(exc))
        return
    except BackupError as exc:
        logger.warning("Backup validation failed (safe_type=%s).", type(exc).__name__)
        await _reply(update, "Backup could not be validated. Please try again later.")
        return
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to prepare backup (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while preparing backup.")
        await _reply(update, GENERIC_FILE_ERROR_MESSAGE)
        return

    sent = await _send_document(update, json_text.encode("utf-8"), filename)
    if not sent:
        await _reply(update, GENERIC_FILE_ERROR_MESSAGE)
        return
    # Do not log backup content; it contains encrypted activity data.
    await _reply(
        update,
        f"Backup ready: {filename} ({payload['record_count']} encrypted records). "
        "Keep it private and store your ENCRYPTION_KEY separately.",
    )


async def _save_activities(update: Update, context: ContextTypes.DEFAULT_TYPE, iso_date: str, activities: list[str]) -> None:
    try:
        settings = _get_db_settings(context)
        result = save_daily_activities(settings.owner_telegram_id, iso_date, activities, settings=settings)
    except (ConfigError, DatabaseError, DatabaseOperationError) as exc:
        logger.warning("Failed to save daily activities (safe_type=%s).", type(exc).__name__)
        await _reply(update, _db_error_message(exc))
        return
    except Exception:
        logger.exception("Unexpected error while saving daily activities.")
        await _reply(update, GENERIC_DB_ERROR_MESSAGE)
        return

    added = int(result.get("activities_added", len(activities)))
    total = int(result.get("total_activities", added))
    label = "activity" if added == 1 else "activities"
    await _reply(
        update,
        f"Saved {added} {label} for {_iso_to_ddmmyyyy(iso_date)}. Total for the day: {total}.",
    )


@owner_only_private
async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or message.text is None:
        return

    text = message.text
    if len(text) > MAX_MESSAGE_LENGTH:
        await _reply(update, "Message is too long. Please send a shorter activity message.")
        return

    # Handle pending interactive workflows first.
    state = _get_state(context)
    if state is not None:
        if state.kind == "edit_select":
            await _handle_edit_select(update, context, state, text.strip())
            return
        if state.kind == "edit_text":
            await _handle_edit_text(update, context, state, text)
            return
        if state.kind == "delete_select":
            await _handle_delete_select(update, context, state, text.strip())
            return
        if state.kind == "delete_confirm":
            await _handle_delete_confirm(update, context, state, text)
            return
        _set_state(context, None)

    # Ignore commands here (CommandHandlers / command regex handler own them).
    stripped = text.strip()
    if not stripped:
        await _reply(update, "Please send a non-empty activity message.")
        return
    if stripped.startswith("/"):
        # Unknown command or unsupported format.
        await _reply(update, "Unknown command. Use /help to see available commands.")
        return

    # Manual date submission (DD-MM-YYYY at the start of the first line)
    if LEADING_DATE_RE.match(stripped.splitlines()[0].strip()):
        try:
            parsed = _parse_manual_date_submission(text)
        except ValueError:
            await _reply(update, "Invalid date. Please use DD-MM-YYYY with a real calendar date.")
            return
        if parsed is None:
            await _reply(update, "Could not understand the date format. Use DD-MM-YYYY.")
            return
        iso_date, activities = parsed
        try:
            activities = _validate_activities(activities)
        except ValueError as exc:
            if str(exc) == "empty":
                await _reply(update, "Please include at least one activity after the date.")
            elif str(exc) == "too_many":
                await _reply(update, f"Too many activities in one message. Maximum is {MAX_ACTIVITIES_PER_SUBMISSION}.")
            elif str(exc) == "too_long":
                await _reply(update, f"An activity is too long. Maximum is {MAX_ACTIVITY_LENGTH} characters.")
            else:
                await _reply(update, "The activity message is invalid. Please check and try again.")
            return
        await _save_activities(update, context, iso_date, activities)
        return

    # Default: treat as today's activity (Asia/Kolkata).
    try:
        raw_lines = text.replace("\r\n", "\n").split("\n")
        activities = _validate_activities(raw_lines)
    except ValueError as exc:
        if str(exc) == "too_many":
            await _reply(
                update,
                f"Too many activities in one message. Maximum is {MAX_ACTIVITIES_PER_SUBMISSION}.",
            )
        elif str(exc) == "too_long":
            await _reply(update, f"An activity is too long. Maximum is {MAX_ACTIVITY_LENGTH} characters.")
        else:
            await _reply(update, "Please send a valid activity message.")
        return
    iso_date = _today_iso_kolkata()
    await _save_activities(update, context, iso_date, activities)


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle unexpected errors without leaking sensitive information."""

    error_name = type(context.error).__name__ if context.error is not None else "UnknownError"
    logger.error("An unexpected error occurred while processing an update (%s).", error_name)

    effective_message = getattr(update, "effective_message", None)
    effective_chat = getattr(update, "effective_chat", None)
    if (
        effective_message is not None
        and effective_chat is not None
        and getattr(effective_chat, "type", None) == ChatType.PRIVATE
    ):
        try:
            await effective_message.reply_text("An error occurred. Please try again later.")
        except TelegramError:
            logger.warning("Failed to send generic error response.")


def build_application(settings: Settings, *, enable_updater: bool = True) -> Application:
    """Build the Telegram application with authorized handlers.

    Polling needs PTB's updater. Webhook mode disables it so the two transports
    can never run in the same process.
    """

    if not settings.telegram_bot_token:
        raise ConfigError("Missing required configuration: TELEGRAM_BOT_TOKEN")
    if settings.owner_telegram_id is None:
        raise ConfigError("Missing required configuration: OWNER_TELEGRAM_ID")

    builder = ApplicationBuilder().token(settings.telegram_bot_token)
    if not enable_updater:
        builder = builder.updater(None)
    application = builder.build()
    application.bot_data["settings"] = settings

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CommandHandler("edit", edit_command))
    application.add_handler(CommandHandler("delete", delete_command))
    application.add_handler(CommandHandler("day", day_command))
    application.add_handler(CommandHandler("report", report_command))
    application.add_handler(CommandHandler("search", search_command))
    application.add_handler(CommandHandler("rpexport", export_command))
    application.add_handler(CommandHandler("backup", backup_command))
    # Supports the requested /day-DD-MM-YYYY form (hyphenated), which PTB command parsing
    # does not treat as a standard /day command.
    application.add_handler(MessageHandler(filters.TEXT & filters.Regex(DAY_COMMAND_RE), day_text_command))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))

    # Handle unknown commands safely (owner-only, private chat).
    application.add_handler(MessageHandler(filters.COMMAND, unknown_command))
    application.add_error_handler(handle_error)

    return application


@owner_only_private
async def unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    text = (message.text if message and message.text else "").strip()
    # Avoid double replies if another handler in the same group already matched.
    if re.match(
        r"^/(start|help|status|cancel|edit|delete|day|report|search|rpexport|backup)(?:@\w+)?(?:\s|$)",
        text,
        re.IGNORECASE,
    ):
        return
    if DAY_COMMAND_RE.match(text):
        return
    _set_state(context, None)
    await _reply(update, "Unknown command. Use /help to see available commands.")


def _configure_runtime_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.INFO)


def run_webhook(settings: Settings | None = None) -> None:
    """Validate config and run the Telegram bot in webhook-only mode."""

    load_environment()
    resolved_settings = validate_webhook_config(settings)
    _configure_runtime_logging()

    logger.info("Starting Report Manager bot (webhook mode, production).")

    async def _run() -> None:
        try:
            application = build_application(resolved_settings, enable_updater=False)
        except InvalidToken as exc:
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN is invalid. Check the token in your local .env file."
            ) from exc

        await serve_webhook(
            application,
            listen=resolved_settings.webhook_listen or "0.0.0.0",
            port=resolved_settings.port or 10000,
            webhook_url=resolved_settings.webhook_url or "",
            webhook_path=resolved_settings.webhook_path or "/telegram/webhook",
            health_path=resolved_settings.health_path or "/healthz",
            secret_token=resolved_settings.telegram_webhook_secret or "",
            allowed_updates=ALLOWED_UPDATES,
        )

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        logger.info("Webhook server stopped.")


def run_bot(settings: Settings | None = None) -> None:
    """Validate config and run exactly one Telegram transport.

    ``BOT_MODE=polling`` (default) is for local development.
    ``BOT_MODE=webhook`` is for HTTPS production deployments. Both modes are
    mutually exclusive; this function never starts both transports.
    """

    load_environment()
    resolved_settings = validate_webhook_config(settings)
    _configure_runtime_logging()

    if resolved_settings.bot_mode == "webhook":
        run_webhook(resolved_settings)
        return

    logger.info("Starting Report Manager bot (polling mode, local development).")

    try:
        application = build_application(resolved_settings)
    except InvalidToken as exc:
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN is invalid. Check the token in your local .env file."
        ) from exc

    application.run_polling(
        allowed_updates=ALLOWED_UPDATES,
        drop_pending_updates=True,
        close_loop=False,
    )
