"""Configuration management for Report Manager.

Loads environment variables from a local .env file (when present) and exposes
helpers for accessing configuration values safely.

This module must not print or log secret values.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

# Application timezone (used by later phases for scheduling and reporting).
APP_TIMEZONE_NAME = "Asia/Kolkata"

# India Standard Time is UTC+05:30 and does not observe daylight saving time.
_IST_FALLBACK = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")


def get_app_timezone() -> tzinfo:
    """Return the configured application timezone.

    Uses the IANA timezone database when available. Falls back to a fixed
    UTC+05:30 offset for Asia/Kolkata on systems without tzdata.
    """

    try:
        return ZoneInfo(APP_TIMEZONE_NAME)
    except ZoneInfoNotFoundError:
        return _IST_FALLBACK

# Environment variables expected by later phases. They are not all required
# during every phase.
KNOWN_ENV_VARS = (
    "TELEGRAM_BOT_TOKEN",
    "OWNER_TELEGRAM_ID",
    "TELEGRAM_WEBHOOK_SECRET",
    "FIREBASE_SERVICE_ACCOUNT",
    "ENCRYPTION_KEY",
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
    "WEBHOOK_URL",
    "BOT_MODE",
    "WEBHOOK_PATH",
    "WEBHOOK_LISTEN",
    "HEALTH_PATH",
    "PORT",
)

# Minimum configuration required before the Telegram bot can start (Phase 2).
BOT_REQUIRED_ENV_VARS = (
    "TELEGRAM_BOT_TOKEN",
    "OWNER_TELEGRAM_ID",
)

# Minimum configuration required for Firebase/encrypted storage operations (Phase 3).
DATABASE_REQUIRED_ENV_VARS = (
    "OWNER_TELEGRAM_ID",
    "FIREBASE_SERVICE_ACCOUNT",
    "ENCRYPTION_KEY",
)

# Minimum configuration required for Gemini AI summarization (Phase 6, on-demand only).
GEMINI_REQUIRED_ENV_VARS = (
    "GEMINI_API_KEY",
    "GEMINI_MODEL",
)

# Minimum configuration required for webhook mode (Phase 8).
WEBHOOK_REQUIRED_ENV_VARS = (
    "TELEGRAM_BOT_TOKEN",
    "OWNER_TELEGRAM_ID",
    "TELEGRAM_WEBHOOK_SECRET",
    "WEBHOOK_URL",
)

DEFAULT_BOT_MODE = "polling"
SUPPORTED_BOT_MODES = ("polling", "webhook")
DEFAULT_WEBHOOK_LISTEN = "0.0.0.0"
DEFAULT_WEBHOOK_PORT = 10000
DEFAULT_WEBHOOK_PATH = "/telegram/webhook"
DEFAULT_HEALTH_PATH = "/healthz"


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    """Typed view of application configuration.

    Values are optional in Phase 1 so the foundation can be validated without
    connecting to external services. Later phases should request required
    values explicitly via ``require``/``validate_required``.
    """

    telegram_bot_token: str | None = None
    owner_telegram_id: int | None = None
    telegram_webhook_secret: str | None = None
    firebase_service_account: str | None = None
    encryption_key: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    webhook_url: str | None = None
    bot_mode: str | None = None
    webhook_path: str | None = None
    webhook_listen: str | None = None
    health_path: str | None = None
    port: int | None = None
    timezone_name: str = APP_TIMEZONE_NAME

    @property
    def timezone(self) -> tzinfo:
        """Return the configured application timezone."""
        return get_app_timezone()


def load_environment() -> None:
    """Load variables from a local .env file if it exists.

    Existing process environment variables take precedence over values in .env.
    """

    load_dotenv(override=False)


def _get_clean(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def get_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Read settings from the environment without exposing secret values."""

    env = os.environ if environ is None else environ
    owner_raw = _get_clean(env, "OWNER_TELEGRAM_ID")
    owner_telegram_id: int | None = None
    if owner_raw is not None:
        try:
            owner_telegram_id = int(owner_raw)
        except ValueError as exc:
            # Do not include the actual value in the error message.
            raise ConfigError(
                "OWNER_TELEGRAM_ID must be a valid integer."
            ) from exc

    port_raw = _get_clean(env, "PORT")
    port: int | None = None
    if port_raw is not None:
        try:
            port = int(port_raw)
        except ValueError as exc:
            # Do not include the actual value in the error message.
            raise ConfigError("PORT must be a valid integer.") from exc

    return Settings(
        telegram_bot_token=_get_clean(env, "TELEGRAM_BOT_TOKEN"),
        owner_telegram_id=owner_telegram_id,
        telegram_webhook_secret=_get_clean(env, "TELEGRAM_WEBHOOK_SECRET"),
        firebase_service_account=_get_clean(env, "FIREBASE_SERVICE_ACCOUNT"),
        encryption_key=_get_clean(env, "ENCRYPTION_KEY"),
        gemini_api_key=_get_clean(env, "GEMINI_API_KEY"),
        gemini_model=_get_clean(env, "GEMINI_MODEL"),
        webhook_url=_get_clean(env, "WEBHOOK_URL"),
        bot_mode=(_get_clean(env, "BOT_MODE") or DEFAULT_BOT_MODE).lower(),
        webhook_path=_get_clean(env, "WEBHOOK_PATH") or DEFAULT_WEBHOOK_PATH,
        webhook_listen=_get_clean(env, "WEBHOOK_LISTEN") or DEFAULT_WEBHOOK_LISTEN,
        health_path=_get_clean(env, "HEALTH_PATH") or DEFAULT_HEALTH_PATH,
        port=port,
        timezone_name=APP_TIMEZONE_NAME,
    )


def validate_required(
    names: Iterable[str],
    settings: Settings | None = None,
) -> Settings:
    """Validate that selected configuration values are present.

    Only the requested names are checked. This allows later phases to require
    only the variables they need.

    Raises:
        ConfigError: If any requested value is missing or unsupported.
    """

    resolved = get_settings() if settings is None else settings
    field_map = {
        "TELEGRAM_BOT_TOKEN": resolved.telegram_bot_token,
        "OWNER_TELEGRAM_ID": resolved.owner_telegram_id,
        "TELEGRAM_WEBHOOK_SECRET": resolved.telegram_webhook_secret,
        "FIREBASE_SERVICE_ACCOUNT": resolved.firebase_service_account,
        "ENCRYPTION_KEY": resolved.encryption_key,
        "GEMINI_API_KEY": resolved.gemini_api_key,
        "GEMINI_MODEL": resolved.gemini_model,
        "WEBHOOK_URL": resolved.webhook_url,
        "BOT_MODE": resolved.bot_mode,
        "WEBHOOK_PATH": resolved.webhook_path,
        "WEBHOOK_LISTEN": resolved.webhook_listen,
        "HEALTH_PATH": resolved.health_path,
        "PORT": resolved.port,
    }

    unknown = [name for name in names if name not in field_map]
    if unknown:
        raise ConfigError(
            "Unknown configuration key(s): " + ", ".join(sorted(unknown))
        )

    missing = [name for name in names if field_map[name] in (None, "")]
    if missing:
        raise ConfigError(
            "Missing required configuration: " + ", ".join(missing)
        )

    return resolved


def require(name: str, settings: Settings | None = None) -> str | int:
    """Return a required configuration value or raise a safe error."""

    resolved = validate_required([name], settings=settings)
    field_map = {
        "TELEGRAM_BOT_TOKEN": resolved.telegram_bot_token,
        "OWNER_TELEGRAM_ID": resolved.owner_telegram_id,
        "TELEGRAM_WEBHOOK_SECRET": resolved.telegram_webhook_secret,
        "FIREBASE_SERVICE_ACCOUNT": resolved.firebase_service_account,
        "ENCRYPTION_KEY": resolved.encryption_key,
        "GEMINI_API_KEY": resolved.gemini_api_key,
        "GEMINI_MODEL": resolved.gemini_model,
        "WEBHOOK_URL": resolved.webhook_url,
        "BOT_MODE": resolved.bot_mode,
        "WEBHOOK_PATH": resolved.webhook_path,
        "WEBHOOK_LISTEN": resolved.webhook_listen,
        "HEALTH_PATH": resolved.health_path,
        "PORT": resolved.port,
    }
    value = field_map[name]
    # validate_required guarantees presence, but keep a defensive check.
    if value is None or value == "":
        raise ConfigError(f"Missing required configuration: {name}")
    return value


def validate_bot_startup_config(settings: Settings | None = None) -> Settings:
    """Validate the minimum configuration required to start the bot.

    The bot refuses to start when required values are missing or invalid.
    This prevents unsafe fallback behavior such as auto-registering an owner.
    """

    resolved = get_settings() if settings is None else settings
    validate_required(BOT_REQUIRED_ENV_VARS, settings=resolved)

    if resolved.owner_telegram_id is not None and resolved.owner_telegram_id <= 0:
        raise ConfigError("OWNER_TELEGRAM_ID must be a positive integer.")

    return resolved


def validate_database_config(settings: Settings | None = None) -> Settings:
    """Validate configuration required for Firebase/encryption operations.

    This is used by Phase 3+ database workflows and should be called only when
    those features are needed.
    """

    resolved = get_settings() if settings is None else settings
    validate_required(DATABASE_REQUIRED_ENV_VARS, settings=resolved)

    if resolved.owner_telegram_id is not None and resolved.owner_telegram_id <= 0:
        raise ConfigError("OWNER_TELEGRAM_ID must be a positive integer.")

    return resolved


def validate_gemini_config(settings: Settings | None = None) -> Settings:
    """Validate configuration required for on-demand Gemini summaries (Phase 6)."""

    resolved = get_settings() if settings is None else settings
    validate_required(GEMINI_REQUIRED_ENV_VARS, settings=resolved)

    model = (resolved.gemini_model or "").strip()
    if not model:
        raise ConfigError("GEMINI_MODEL must not be empty.")
    # Basic safety/format guard; actual model availability is checked by API.
    if len(model) > 128 or any(ch.isspace() for ch in model):
        raise ConfigError("GEMINI_MODEL is invalid.")

    api_key = (resolved.gemini_api_key or "").strip()
    if not api_key:
        raise ConfigError("GEMINI_API_KEY must not be empty.")

    return resolved


def _validate_route_path(value: str, *, name: str) -> str:
    """Validate an HTTP route path without logging or echoing its value."""

    path = value.strip()
    if not path.startswith("/") or path == "/" or path.endswith("/"):
        raise ConfigError(f"{name} must start with '/' and must not be '/' or end with '/'.")
    if len(path) > 200 or any(ch.isspace() for ch in path):
        raise ConfigError(f"{name} is invalid.")
    if any(not (ch.isalnum() or ch in "/_-.") for ch in path):
        raise ConfigError(f"{name} is invalid.")
    if ".." in path:
        raise ConfigError(f"{name} is invalid.")
    return path


def validate_webhook_config(settings: Settings | None = None) -> Settings:
    """Validate production webhook configuration and mode exclusivity.

    Webhook mode requires the base bot settings plus an HTTPS webhook URL and a
    secret token. Polling remains the default and is never run together with
    webhook mode: ``BOT_MODE`` selects exactly one transport.
    """

    resolved = get_settings() if settings is None else settings
    validate_bot_startup_config(resolved)

    mode = (resolved.bot_mode or DEFAULT_BOT_MODE).strip().lower()
    if mode not in SUPPORTED_BOT_MODES:
        raise ConfigError("BOT_MODE must be either 'polling' or 'webhook'.")

    webhook_path = _validate_route_path(
        resolved.webhook_path or DEFAULT_WEBHOOK_PATH,
        name="WEBHOOK_PATH",
    )
    health_path = _validate_route_path(
        resolved.health_path or DEFAULT_HEALTH_PATH,
        name="HEALTH_PATH",
    )
    if webhook_path == health_path:
        raise ConfigError("HEALTH_PATH must differ from WEBHOOK_PATH.")

    if mode == "polling":
        return dataclasses.replace(
            resolved,
            bot_mode=mode,
            webhook_path=webhook_path,
            health_path=health_path,
        )

    validate_required(WEBHOOK_REQUIRED_ENV_VARS, settings=resolved)

    webhook_url = (resolved.webhook_url or "").strip()
    if not webhook_url.startswith("https://"):
        raise ConfigError("WEBHOOK_URL must use HTTPS.")
    if len(webhook_url) > 500 or any(ch.isspace() for ch in webhook_url):
        raise ConfigError("WEBHOOK_URL is invalid.")

    from urllib.parse import urlparse

    parsed = urlparse(webhook_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ConfigError("WEBHOOK_URL is invalid.")
    if parsed.query or parsed.fragment:
        raise ConfigError("WEBHOOK_URL must not include a query or fragment.")
    url_path = _validate_route_path(parsed.path or "/", name="WEBHOOK_URL path")
    if url_path != webhook_path:
        raise ConfigError("WEBHOOK_URL must match WEBHOOK_PATH.")

    import re

    secret = (resolved.telegram_webhook_secret or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", secret):
        raise ConfigError("TELEGRAM_WEBHOOK_SECRET is invalid.")

    listen = (resolved.webhook_listen or DEFAULT_WEBHOOK_LISTEN).strip()
    if not listen or len(listen) > 253 or any(ch.isspace() for ch in listen):
        raise ConfigError("WEBHOOK_LISTEN is invalid.")
    try:
        import ipaddress

        ipaddress.ip_address(listen)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9.-]+", listen):
            raise ConfigError("WEBHOOK_LISTEN is invalid.") from None

    port = resolved.port if resolved.port is not None else DEFAULT_WEBHOOK_PORT
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConfigError("PORT must be a valid network port.")

    return dataclasses.replace(
        resolved,
        bot_mode=mode,
        webhook_path=webhook_path,
        webhook_listen=listen,
        health_path=health_path,
        port=port,
    )
