"""Application entry point for Report Manager.

Phase 1 foundation checks are preserved.
Phase 2 starts the Telegram bot (polling, local development) after validating
configuration and enforcing owner-only startup requirements.
"""

from __future__ import annotations

import argparse
import dataclasses

from config import (
    APP_TIMEZONE_NAME,
    ConfigError,
    get_settings,
    load_environment,
    validate_webhook_config,
)


def run_startup_check() -> int:
    """Run a safe local startup/foundation check.

    Returns:
        Process exit code (0 for success, 1 for configuration error).
    """

    load_environment()

    try:
        settings = get_settings()
    except ConfigError as exc:
        # The error message is intentionally safe and does not include secrets.
        print(f"Configuration error: {exc}")
        return 1

    # Confirm the settings object is available without exposing any values.
    configured_count = sum(
        1
        for value in (
            settings.telegram_bot_token,
            settings.owner_telegram_id,
            settings.telegram_webhook_secret,
            settings.firebase_service_account,
            settings.encryption_key,
            settings.gemini_api_key,
            settings.gemini_model,
            settings.webhook_url,
        )
        if value not in (None, "")
    )

    print("Report Manager - foundation check")
    print("Status: OK")
    print(f"Timezone: {APP_TIMEZONE_NAME}")
    print(f"Configuration values detected: {configured_count} (values not shown)")
    print("No external services were contacted.")
    print("Use --check-webhook to validate production webhook configuration safely.")
    return 0


def run_webhook_check() -> int:
    """Validate webhook production config locally without contacting services."""

    load_environment()

    try:
        settings = dataclasses.replace(get_settings(), bot_mode="webhook")
        validate_webhook_config(settings)
    except ConfigError as exc:
        # Config errors are deliberately safe and never contain secret values.
        print(f"Webhook configuration error: {exc}")
        return 1

    print("Report Manager - webhook production check")
    print("Status: OK")
    print("Transport: webhook only (polling disabled)")
    print("Webhook URL: HTTPS configured (value not shown)")
    print("Secret token: configured (value not shown)")
    print("No Telegram, Firebase, or Gemini services were contacted.")
    return 0


def _print_owner_id_setup_instructions() -> None:
    print("")
    print("OWNER_TELEGRAM_ID is not configured.")
    print("The bot will not start until the owner's numeric Telegram ID is set manually.")
    print("Automatic owner registration is disabled for security.")
    print("")
    print("How to set it up:")
    print("1. Open Telegram and use a trusted Telegram ID lookup bot (for example, @userinfobot).")
    print("2. Start a private chat with that bot and copy your numeric user ID.")
    print("3. Open your local .env file (create it from .env.example if needed).")
    print("4. Set OWNER_TELEGRAM_ID to your numeric Telegram ID (numbers only).")
    print("5. Set TELEGRAM_BOT_TOKEN to your BotFather token if it is not set yet.")
    print("6. Save .env and restart the application.")
    print("")
    print("Never share your bot token or .env file.")


def _print_bot_config_help(settings_missing_owner: bool, *, mode: str = "polling") -> None:
    if settings_missing_owner:
        _print_owner_id_setup_instructions()
        return
    print("")
    print("Bot startup requires a valid local configuration.")
    print("Check your local .env file (see .env.example) and restart the application.")
    if mode == "webhook":
        print("Webhook mode requires: TELEGRAM_BOT_TOKEN, OWNER_TELEGRAM_ID, TELEGRAM_WEBHOOK_SECRET,")
        print("WEBHOOK_URL (HTTPS), BOT_MODE=webhook, and a matching WEBHOOK_PATH.")
        return
    print("Required for polling mode: TELEGRAM_BOT_TOKEN and OWNER_TELEGRAM_ID.")


def main(argv: list[str] | None = None) -> int:
    """Run the Report Manager application."""

    parser = argparse.ArgumentParser(description="Report Manager")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="Run a local foundation/config check without starting the Telegram bot.",
    )
    mode.add_argument(
        "--check-webhook",
        action="store_true",
        help="Validate webhook production configuration locally without external calls.",
    )
    args = parser.parse_args(argv)

    if args.check:
        return run_startup_check()
    if args.check_webhook:
        return run_webhook_check()

    load_environment()

    try:
        settings = get_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        print("Fix the local .env configuration and restart the application.")
        return 1

    if settings.owner_telegram_id is None:
        _print_owner_id_setup_instructions()
        return 1

    configured_mode = (settings.bot_mode or "polling").strip().lower()
    try:
        settings = validate_webhook_config(settings)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        _print_bot_config_help(
            settings_missing_owner=settings.owner_telegram_id is None,
            mode=configured_mode,
        )
        return 1

    # Import bot startup only after configuration is validated.
    from bot import run_bot
    from telegram.error import InvalidToken, TelegramError

    try:
        run_bot(settings)
    except ConfigError as exc:
        print(f"Configuration error: {exc}")
        return 1
    except InvalidToken:
        print("Configuration error: TELEGRAM_BOT_TOKEN is invalid. Check your local .env file.")
        return 1
    except TelegramError:
        print("Bot could not be started due to a Telegram network/API error. Check your connection and try again.")
        return 1
    except KeyboardInterrupt:
        print("\nBot stopped.")
        return 0
    except RuntimeError:
        # Catches startup conflicts (e.g., port in use or another instance running).
        # Do not print the raw exception; it may contain environment details.
        print("Bot could not be started. Check configuration, port availability, and network access.")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
