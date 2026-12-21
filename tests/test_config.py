import unittest

from config import (
    BOT_REQUIRED_ENV_VARS,
    DATABASE_REQUIRED_ENV_VARS,
    GEMINI_REQUIRED_ENV_VARS,
    ConfigError,
    DEFAULT_HEALTH_PATH,
    DEFAULT_WEBHOOK_PATH,
    get_settings,
    validate_bot_startup_config,
    validate_database_config,
    validate_gemini_config,
    validate_required,
    validate_webhook_config,
)


class ConfigTests(unittest.TestCase):
    def test_validate_required_reports_missing_names_only(self):
        with self.assertRaises(ConfigError) as ctx:
            validate_required(["TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID"], settings=get_settings({}))
        self.assertEqual(
            str(ctx.exception),
            "Missing required configuration: TELEGRAM_BOT_TOKEN, OWNER_TELEGRAM_ID",
        )

    def test_invalid_owner_id_raises_safe_error(self):
        with self.assertRaises(ConfigError) as ctx:
            get_settings({"OWNER_TELEGRAM_ID": "not-a-number"})
        self.assertEqual(str(ctx.exception), "OWNER_TELEGRAM_ID must be a valid integer.")
        self.assertNotIn("not-a-number", str(ctx.exception))

    def test_bot_startup_requires_owner_and_token(self):
        self.assertEqual(BOT_REQUIRED_ENV_VARS, ("TELEGRAM_BOT_TOKEN", "OWNER_TELEGRAM_ID"))
        with self.assertRaises(ConfigError):
            validate_bot_startup_config(get_settings({"TELEGRAM_BOT_TOKEN": "token-only"}))

    def test_bot_startup_rejects_non_positive_owner_id(self):
        with self.assertRaises(ConfigError) as ctx:
            validate_bot_startup_config(
                get_settings({"TELEGRAM_BOT_TOKEN": "token", "OWNER_TELEGRAM_ID": "0"})
            )
        self.assertEqual(str(ctx.exception), "OWNER_TELEGRAM_ID must be a positive integer.")

    def test_valid_bot_startup_config_passes(self):
        settings = validate_bot_startup_config(
            get_settings({"TELEGRAM_BOT_TOKEN": "token", "OWNER_TELEGRAM_ID": "123456"})
        )
        self.assertEqual(settings.owner_telegram_id, 123456)
        self.assertEqual(settings.telegram_bot_token, "token")

    def test_database_config_requires_owner_firebase_and_key(self):
        self.assertEqual(
            DATABASE_REQUIRED_ENV_VARS,
            ("OWNER_TELEGRAM_ID", "FIREBASE_SERVICE_ACCOUNT", "ENCRYPTION_KEY"),
        )
        with self.assertRaises(ConfigError):
            validate_database_config(get_settings({"OWNER_TELEGRAM_ID": "12345"}))

    def test_database_config_rejects_non_positive_owner(self):
        with self.assertRaises(ConfigError):
            validate_database_config(
                get_settings(
                    {
                        "OWNER_TELEGRAM_ID": "0",
                        "FIREBASE_SERVICE_ACCOUNT": "{}",
                        "ENCRYPTION_KEY": "abc",
                    }
                )
            )

    def test_gemini_config_requires_key_and_model(self):
        self.assertEqual(GEMINI_REQUIRED_ENV_VARS, ("GEMINI_API_KEY", "GEMINI_MODEL"))
        with self.assertRaises(ConfigError) as ctx:
            validate_gemini_config(get_settings({}))
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_gemini_config_rejects_invalid_model(self):
        with self.assertRaises(ConfigError):
            validate_gemini_config(get_settings({"GEMINI_API_KEY": "k", "GEMINI_MODEL": "bad model"}))

    def test_gemini_config_accepts_valid_values(self):
        settings = validate_gemini_config(get_settings({"GEMINI_API_KEY": "k", "GEMINI_MODEL": "gemini-2.0-flash"}))
        self.assertEqual(settings.gemini_model, "gemini-2.0-flash")


class WebhookConfigTests(unittest.TestCase):
    def _env(self, **overrides):
        env = {
            "TELEGRAM_BOT_TOKEN": "test-token",
            "OWNER_TELEGRAM_ID": "111",
            "BOT_MODE": "webhook",
            "WEBHOOK_URL": f"https://example.onrender.com{DEFAULT_WEBHOOK_PATH}",
            "TELEGRAM_WEBHOOK_SECRET": "webhook-secret-123",
        }
        env.update(overrides)
        return env

    def test_default_mode_is_polling_and_does_not_require_webhook_config(self):
        settings = validate_webhook_config(
            get_settings({"TELEGRAM_BOT_TOKEN": "t", "OWNER_TELEGRAM_ID": "111"})
        )
        self.assertEqual(settings.bot_mode, "polling")
        self.assertEqual(settings.webhook_path, DEFAULT_WEBHOOK_PATH)
        self.assertEqual(settings.health_path, DEFAULT_HEALTH_PATH)

    def test_valid_webhook_config_is_normalized(self):
        settings = validate_webhook_config(
            get_settings(self._env(PORT="10000", WEBHOOK_LISTEN="127.0.0.1"))
        )
        self.assertEqual(settings.bot_mode, "webhook")
        self.assertEqual(settings.port, 10000)
        self.assertEqual(settings.webhook_listen, "127.0.0.1")
        self.assertEqual(settings.webhook_path, DEFAULT_WEBHOOK_PATH)

    def test_webhook_mode_requires_https_url_and_secret(self):
        with self.assertRaises(ConfigError) as ctx:
            validate_webhook_config(get_settings(self._env(WEBHOOK_URL="http://example.com/webhook")))
        self.assertIn("HTTPS", str(ctx.exception))

        with self.assertRaises(ConfigError):
            validate_webhook_config(get_settings(self._env(TELEGRAM_WEBHOOK_SECRET="")))

    def test_webhook_url_must_match_configured_path(self):
        with self.assertRaises(ConfigError) as ctx:
            validate_webhook_config(get_settings(self._env(WEBHOOK_URL="https://example.com/other")))
        self.assertIn("WEBHOOK_PATH", str(ctx.exception))

    def test_webhook_secret_must_use_telegram_safe_characters(self):
        with self.assertRaises(ConfigError):
            validate_webhook_config(get_settings(self._env(TELEGRAM_WEBHOOK_SECRET="bad secret value")))

    def test_unsupported_mode_is_rejected(self):
        with self.assertRaises(ConfigError):
            validate_webhook_config(get_settings(self._env(BOT_MODE="both")))

    def test_health_path_and_webhook_path_must_differ(self):
        with self.assertRaises(ConfigError):
            validate_webhook_config(get_settings(self._env(HEALTH_PATH=DEFAULT_WEBHOOK_PATH)))

    def test_invalid_port_is_rejected(self):
        with self.assertRaises(ConfigError):
            validate_webhook_config(get_settings(self._env(PORT="not-a-port")))


if __name__ == "__main__":
    unittest.main()
