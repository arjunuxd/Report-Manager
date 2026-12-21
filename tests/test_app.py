import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from app import main, run_startup_check, run_webhook_check


class AppTests(unittest.TestCase):
    def test_startup_check_does_not_expose_secret_values(self):
        env = {
            "TELEGRAM_BOT_TOKEN": "SECRET_TOKEN_VALUE",
            "OWNER_TELEGRAM_ID": "12345",
        }
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, env, clear=True):
                with redirect_stdout(buf):
                    code = run_startup_check()
        output = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("foundation check", output.lower())
        self.assertIn("Configuration values detected: 2 (values not shown)", output)
        self.assertNotIn("SECRET_TOKEN_VALUE", output)
        self.assertNotIn("12345", output)

    def test_main_check_mode_runs_foundation_check(self):
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, {}, clear=True):
                with redirect_stdout(buf):
                    code = main(["--check"])
        output = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("foundation check", output.lower())

    def test_missing_owner_id_prevents_bot_start_and_shows_setup(self):
        buf = io.StringIO()
        secret_token = "SECRET_TOKEN_SHOULD_NOT_PRINT"
        with patch("app.load_environment"):
            with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": secret_token}, clear=True):
                with redirect_stdout(buf):
                    code = main([])
        output = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("OWNER_TELEGRAM_ID is not configured", output)
        self.assertIn("Automatic owner registration is disabled", output)
        self.assertIn("@userinfobot", output)
        self.assertNotIn(secret_token, output)

    def test_missing_token_prevents_bot_start(self):
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, {"OWNER_TELEGRAM_ID": "12345"}, clear=True):
                with redirect_stdout(buf):
                    code = main([])
        output = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("Missing required configuration: TELEGRAM_BOT_TOKEN", output)

    def test_invalid_owner_id_prevents_bot_start_with_safe_message(self):
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, {"OWNER_TELEGRAM_ID": "abc", "TELEGRAM_BOT_TOKEN": "token"}, clear=True):
                with redirect_stdout(buf):
                    code = main([])
        output = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("OWNER_TELEGRAM_ID must be a valid integer.", output)
        self.assertNotIn("abc", output)
        self.assertNotIn("token", output)

    def test_valid_config_starts_bot_runner(self):
        buf = io.StringIO()
        env = {"OWNER_TELEGRAM_ID": "12345", "TELEGRAM_BOT_TOKEN": "SECRET_TOKEN_VALUE"}
        with patch("app.load_environment"):
            with patch.dict(os.environ, env, clear=True):
                with patch("bot.run_bot") as run_bot_mock:
                    with redirect_stdout(buf):
                        code = main([])
        output = buf.getvalue()
        self.assertEqual(code, 0)
        run_bot_mock.assert_called_once()
        passed_settings = run_bot_mock.call_args.args[0]
        self.assertEqual(passed_settings.owner_telegram_id, 12345)
        self.assertNotIn("SECRET_TOKEN_VALUE", output)

    def test_webhook_check_validates_config_without_exposing_secrets(self):
        buf = io.StringIO()
        env = {
            "TELEGRAM_BOT_TOKEN": "SECRET_TOKEN_VALUE",
            "OWNER_TELEGRAM_ID": "12345",
            "BOT_MODE": "webhook",
            "WEBHOOK_URL": "https://example.onrender.com/telegram/webhook",
            "TELEGRAM_WEBHOOK_SECRET": "SECRET_WEBHOOK_VALUE",
        }
        with patch("app.load_environment"):
            with patch.dict(os.environ, env, clear=True):
                with redirect_stdout(buf):
                    code = run_webhook_check()
        output = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("webhook production check", output.lower())
        self.assertIn("webhook only", output.lower())
        self.assertNotIn("SECRET_TOKEN_VALUE", output)
        self.assertNotIn("SECRET_WEBHOOK_VALUE", output)

    def test_webhook_check_reports_missing_config_safely(self):
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, {}, clear=True):
                with redirect_stdout(buf):
                    code = run_webhook_check()
        output = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("webhook configuration error", output.lower())

    def test_main_check_webhook_mode_runs_webhook_check(self):
        buf = io.StringIO()
        with patch("app.load_environment"):
            with patch.dict(os.environ, {}, clear=True):
                with redirect_stdout(buf):
                    code = main(["--check-webhook"])
        self.assertEqual(code, 1)
        self.assertIn("webhook configuration error", buf.getvalue().lower())

    def test_keyboard_interrupt_shuts_down_cleanly(self):
        buf = io.StringIO()
        env = {"OWNER_TELEGRAM_ID": "12345", "TELEGRAM_BOT_TOKEN": "token"}
        with patch("app.load_environment"):
            with patch.dict(os.environ, env, clear=True):
                with patch("bot.run_bot", side_effect=KeyboardInterrupt):
                    with redirect_stdout(buf):
                        code = main([])
        output = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Bot stopped.", output)


if __name__ == "__main__":
    unittest.main()
