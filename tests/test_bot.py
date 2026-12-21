import asyncio
import dataclasses
import json
import logging
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bot import (
    NO_ACTIVE_INTERACTION_MESSAGE,
    UNAUTHORIZED_MESSAGE,
    build_application,
    cancel_command,
    day_command,
    day_text_command,
    delete_command,
    edit_command,
    handle_error,
    handle_text_message,
    backup_command,
    export_command,
    help_command,
    report_command,
    run_bot,
    run_webhook,
    search_command,
    start_command,
    status_command,
)
from config import get_settings
from database import DatabaseConfigError, DatabaseOperationError
from gemini import GeminiAuthenticationError, GeminiConfigError
from backup import BACKUP_FORMAT, BACKUP_VERSION, BackupIntegrityError


class DummyMessage:
    def __init__(self):
        self.replies = []
        self.documents = []
        self.document_paths = []
        self.reply_text = AsyncMock(side_effect=self._reply)
        self.reply_document = AsyncMock(side_effect=self._reply_document)

    async def _reply(self, text, **kwargs):
        self.replies.append(text)

    async def _reply_document(self, document=None, filename=None, **kwargs):
        content = document.read() if hasattr(document, "read") else document
        self.documents.append((filename, bytes(content)))
        self.document_paths.append(getattr(document, "name", None))


def make_update(*, user_id=111, chat_type="private", chat_id=111, text=None, message=True, user_present=True, chat_present=True):
    user = SimpleNamespace(id=user_id) if user_present else None
    chat = SimpleNamespace(type=chat_type, id=chat_id) if chat_present else None
    msg = DummyMessage() if message else None
    if msg is not None:
        msg.text = text
    return SimpleNamespace(effective_user=user, effective_chat=chat, effective_message=msg)


def make_context(owner_id=111, user_data=None, args=None):
    settings = get_settings({"TELEGRAM_BOT_TOKEN": "test-token", "OWNER_TELEGRAM_ID": str(owner_id)})
    app = SimpleNamespace(bot_data={"settings": settings})
    return SimpleNamespace(application=app, user_data={} if user_data is None else user_data, args=[] if args is None else args)


class BotAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_authorized_owner_private_chat(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        await start_command(update, context)
        self.assertEqual(len(update.effective_message.replies), 1)
        self.assertIn("Welcome to Report Manager.", update.effective_message.replies[0])
        self.assertIn("/status", update.effective_message.replies[0])
        self.assertIn("/day-DD-MM-YYYY", update.effective_message.replies[0])
        self.assertIn("/report", update.effective_message.replies[0])

    async def test_help_status_cancel_authorized_owner(self):
        for handler, expected in [
            (help_command, "Report Manager commands:"),
            (status_command, "Bot status: Online."),
            (cancel_command, NO_ACTIVE_INTERACTION_MESSAGE),
        ]:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            await handler(update, context)
            self.assertIn(expected, update.effective_message.replies[0])

    async def test_unauthorized_private_user_is_rejected_for_all_commands(self):
        handlers = [
            start_command,
            help_command,
            status_command,
            cancel_command,
            search_command,
            export_command,
            backup_command,
        ]
        for handler in handlers:
            update = make_update(user_id=999, chat_type="private")
            context = make_context(owner_id=111)
            await handler(update, context)
            self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])

    async def test_group_message_is_ignored_even_from_owner(self):
        update = make_update(user_id=111, chat_type="group")
        context = make_context(owner_id=111)
        await start_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_supergroup_message_is_ignored(self):
        update = make_update(user_id=999, chat_type="supergroup")
        context = make_context(owner_id=111)
        await help_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_channel_update_is_ignored(self):
        update = make_update(user_id=999, chat_type="channel")
        context = make_context(owner_id=111)
        await status_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_missing_user_info_is_rejected_safely(self):
        update = make_update(user_present=False, chat_type="private")
        context = make_context(owner_id=111)
        await start_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_missing_chat_info_is_rejected_safely(self):
        update = make_update(chat_present=False)
        context = make_context(owner_id=111)
        await start_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_missing_settings_is_rejected_safely(self):
        update = make_update(user_id=111, chat_type="private")
        context = SimpleNamespace(application=SimpleNamespace(bot_data={}))
        await start_command(update, context)
        self.assertEqual(update.effective_message.replies, [])

    async def test_error_handler_does_not_leak_details_and_replies_in_private_chat(self):
        update = make_update(user_id=111, chat_type="private")
        context = SimpleNamespace(error=RuntimeError("sensitive-token-value"))
        with self.assertLogs("bot", level="ERROR") as logs:
            await handle_error(update, context)
        self.assertEqual(update.effective_message.replies, ["An error occurred. Please try again later."])
        joined = "\n".join(logs.output)
        self.assertNotIn("sensitive-token-value", joined)
        self.assertIn("RuntimeError", joined)

    async def test_error_handler_ignores_non_private_chat(self):
        update = make_update(user_id=111, chat_type="group")
        context = SimpleNamespace(error=RuntimeError("boom"))
        await handle_error(update, context)
        self.assertEqual(update.effective_message.replies, [])


class BotBuildTests(unittest.TestCase):
    def test_build_application_registers_command_handlers(self):
        settings = get_settings({"TELEGRAM_BOT_TOKEN": "123456:TEST", "OWNER_TELEGRAM_ID": "111"})

        class DummyApp:
            def __init__(self):
                self.bot_data = {}
                self.handlers = []
                self.error_handlers = []

            def add_handler(self, handler, group=0):
                self.handlers.append(handler)

            def add_error_handler(self, handler, group=0):
                self.error_handlers.append(handler)

        class DummyBuilder:
            def token(self, token):
                self._token = token
                return self

            def build(self):
                return DummyApp()

        with patch("bot.ApplicationBuilder", return_value=DummyBuilder()):
            app = build_application(settings)

        command_handlers = [h for h in app.handlers if hasattr(h, 'commands')]
        commands = {next(iter(h.commands)) for h in command_handlers}
        self.assertEqual(
            commands,
            {
                "start", "help", "status", "cancel", "edit", "delete", "day", "report",
                "search", "rpexport", "backup",
            },
        )
        # Also includes text handlers for day-hyphen command and generic text/unknown commands.
        self.assertGreaterEqual(len(app.handlers), len(command_handlers) + 2)
        self.assertEqual(app.bot_data["settings"].owner_telegram_id, 111)
        self.assertEqual(len(app.error_handlers), 1)

    def test_build_application_can_disable_updater_for_webhook(self):
        settings = get_settings({"TELEGRAM_BOT_TOKEN": "123456:TEST", "OWNER_TELEGRAM_ID": "111"})

        class DummyApp:
            def __init__(self):
                self.bot_data = {}

            def add_handler(self, handler):
                pass

            def add_error_handler(self, handler):
                pass

        class DummyBuilder:
            def __init__(self):
                self.updater_value = "not-called"

            def token(self, token):
                return self

            def updater(self, value):
                self.updater_value = value
                return self

            def build(self):
                return DummyApp()

        builder = DummyBuilder()
        with patch("bot.ApplicationBuilder", return_value=builder):
            app = build_application(settings, enable_updater=False)
        self.assertIsNone(builder.updater_value)
        self.assertEqual(app.bot_data["settings"].owner_telegram_id, 111)


class BotTransportTests(unittest.TestCase):
    def _polling_env(self):
        return {"TELEGRAM_BOT_TOKEN": "test-token", "OWNER_TELEGRAM_ID": "111"}

    def _webhook_env(self):
        return {
            "TELEGRAM_BOT_TOKEN": "test-token",
            "OWNER_TELEGRAM_ID": "111",
            "BOT_MODE": "webhook",
            "WEBHOOK_URL": "https://example.onrender.com/telegram/webhook",
            "TELEGRAM_WEBHOOK_SECRET": "webhook-secret-123",
        }

    def test_run_bot_defaults_to_polling_and_never_starts_webhook(self):
        settings = get_settings(self._polling_env())
        app = MagicMock()
        with patch("bot.load_environment"), \
             patch("bot.build_application", return_value=app) as build_mock, \
             patch("bot.run_webhook") as webhook_mock:
            run_bot(settings)
        build_mock.assert_called_once()
        app.run_polling.assert_called_once()
        webhook_mock.assert_not_called()

    def test_run_bot_webhook_never_starts_polling(self):
        settings = get_settings(self._webhook_env())
        app = MagicMock()
        with patch("bot.load_environment"), \
             patch("bot.run_webhook") as webhook_mock, \
             patch("bot.build_application", return_value=app):
            run_bot(settings)
        webhook_mock.assert_called_once()
        app.run_polling.assert_not_called()

    def test_run_webhook_uses_async_run_without_polling(self):
        settings = get_settings(self._webhook_env())

        def _close_coroutine(coro):
            coro.close()

        with patch("bot.load_environment"), \
             patch("bot.asyncio.run", side_effect=_close_coroutine) as run_mock, \
             patch("bot.build_application") as build_mock:
            run_webhook(settings)
        run_mock.assert_called_once()
        build_mock.assert_not_called()

    def test_run_webhook_rejects_invalid_config_before_network(self):
        settings = get_settings(self._webhook_env())
        invalid = dataclasses.replace(settings, webhook_url="http://example.com/telegram/webhook")
        with patch("bot.load_environment"), patch("bot.asyncio.run") as run_mock:
            with self.assertRaises(Exception):
                run_webhook(invalid)
        run_mock.assert_not_called()

    def test_run_webhook_passes_secret_and_https_url_to_server(self):
        settings = get_settings(self._webhook_env())
        app = MagicMock()
        with patch("bot.load_environment"), \
             patch("bot.build_application", return_value=app) as build_mock, \
             patch("bot.serve_webhook", new_callable=AsyncMock) as serve_mock:
            run_webhook(settings)
        build_mock.assert_called_once()
        self.assertIs(build_mock.call_args.kwargs.get("enable_updater"), False)
        kwargs = serve_mock.await_args.kwargs
        self.assertEqual(kwargs["secret_token"], "webhook-secret-123")
        self.assertEqual(kwargs["webhook_url"], "https://example.onrender.com/telegram/webhook")
        self.assertEqual(kwargs["webhook_path"], "/telegram/webhook")
        self.assertEqual(kwargs["health_path"], "/healthz")
        self.assertIn("message", kwargs["allowed_updates"])


class BotPhase4WorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_message_saves_for_today_using_asia_kolkata(self):
        update = make_update(user_id=111, chat_type="private", text="Worked on report manager bot")
        context = make_context(owner_id=111)

        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 1, "total_activities": 3}) as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-20"), \
             patch("bot.generate_daily_ai_report_text") as ai_mock:
            await handle_text_message(update, context)

        save_mock.assert_called_once()
        args = save_mock.call_args.args
        self.assertEqual(args[0], 111)
        self.assertEqual(args[1], "2026-12-20")
        self.assertEqual(args[2], ["Worked on report manager bot"])
        self.assertIn("Saved 1 activity for 20-12-2026", update.effective_message.replies[-1])
        self.assertIn("Total for the day: 3", update.effective_message.replies[-1])
        ai_mock.assert_not_called()

    async def test_manual_date_submission_saves_multiple_activities(self):
        update = make_update(
            user_id=111,
            chat_type="private",
            text="20-12-2026\n- Christmas reel editing\n- Thumbnail design",
        )
        context = make_context(owner_id=111)

        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 2, "total_activities": 2}) as save_mock:
            await handle_text_message(update, context)

        args = save_mock.call_args.args
        self.assertEqual(args[1], "2026-12-20")
        self.assertEqual(args[2], ["Christmas reel editing", "Thumbnail design"])
        self.assertIn("Saved 2 activities for 20-12-2026", update.effective_message.replies[-1])

    async def test_invalid_manual_date_is_rejected(self):
        update = make_update(user_id=111, chat_type="private", text="31-02-2026\nDid something")
        context = make_context(owner_id=111)
        with patch("bot.save_daily_activities") as save_mock:
            await handle_text_message(update, context)
        save_mock.assert_not_called()
        self.assertIn("Invalid date", update.effective_message.replies[-1])

    async def test_date_prefixed_message_with_time_range_saves_under_specified_date(self):
        # Reported case: date + time range on first line, activities on following lines.
        update = make_update(
            user_id=111,
            chat_type="private",
            text="16-12-2026 (9:30 AM - 6:00 PM)\n- Joining Day\n- Introduction Sessions",
        )
        context = make_context(owner_id=111)

        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 3, "total_activities": 3}) as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)

        args = save_mock.call_args.args
        self.assertEqual(args[1], "2026-12-16")
        self.assertEqual(
            args[2],
            ["(9:30 AM - 6:00 PM)", "Joining Day", "Introduction Sessions"],
        )
        self.assertIn("Saved 3 activities for 16-12-2026", update.effective_message.replies[-1])

    async def test_different_valid_dates_are_saved_to_their_own_dates(self):
        settings = get_settings({"TELEGRAM_BOT_TOKEN": "t", "OWNER_TELEGRAM_ID": "111"})
        context = make_context(owner_id=111)
        cases = [
            ("01-01-2025\nDid planning", "2025-01-01", ["Did planning"], "01-01-2025"),
            ("29-02-2024\nLeap day work", "2024-02-29", ["Leap day work"], "29-02-2024"),
        ]
        for text, expected_iso, expected_activities, expected_label in cases:
            update = make_update(user_id=111, chat_type="private", text=text)
            with patch("bot._get_db_settings", return_value=settings), \
                 patch("bot.save_daily_activities", return_value={"activities_added": 1, "total_activities": 1}) as save_mock, \
                 patch("bot._today_iso_kolkata", return_value="2026-12-21"):
                await handle_text_message(update, context)
            self.assertEqual(save_mock.call_args.args[1], expected_iso)
            self.assertEqual(save_mock.call_args.args[2], expected_activities)
            self.assertIn(expected_label, update.effective_message.replies[-1])

    async def test_message_without_date_still_saves_to_today(self):
        update = make_update(user_id=111, chat_type="private", text="Worked on bugfix")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 1, "total_activities": 1}) as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)
        self.assertEqual(save_mock.call_args.args[1], "2026-12-21")
        self.assertEqual(save_mock.call_args.args[2], ["Worked on bugfix"])

    async def test_undated_multiline_bullet_message_saves_each_line_to_today(self):
        update = make_update(
            user_id=111,
            chat_type="private",
            text=(
                "- Reel videos shared to Emily to verify and share to publish\n"
                "- Reviewed and said some videos need to reedit, and I shared that with media team for update\n"
                "- Made conversation with Anjali and collected the details of two media teams\n"
                "- Analysed the Google reviews\n"
                "- Analysed the Facebook comments"
            ),
        )
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 5, "total_activities": 5}) as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)
        self.assertEqual(save_mock.call_args.args[1], "2026-12-21")
        self.assertEqual(
            save_mock.call_args.args[2],
            [
                "Reel videos shared to Emily to verify and share to publish",
                "Reviewed and said some videos need to reedit, and I shared that with media team for update",
                "Made conversation with Anjali and collected the details of two media teams",
                "Analysed the Google reviews",
                "Analysed the Facebook comments",
            ],
        )
        self.assertIn("Saved 5 activities for 21-12-2026", update.effective_message.replies[-1])

    async def test_undated_numbered_multiline_message_saves_each_line(self):
        update = make_update(user_id=111, chat_type="private", text="1. First task\n2) Second task\n3. Third task")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities", return_value={"activities_added": 3, "total_activities": 3}) as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)
        self.assertEqual(save_mock.call_args.args[2], ["First task", "Second task", "Third task"])

    async def test_undated_empty_bullet_message_is_rejected_safely(self):
        update = make_update(user_id=111, chat_type="private", text="-\n* \n  ")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities") as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)
        save_mock.assert_not_called()
        self.assertIn("valid activity message", update.effective_message.replies[-1].lower())

    async def test_invalid_date_prefix_does_not_fall_back_to_today(self):
        update = make_update(
            user_id=111,
            chat_type="private",
            text="32-12-2026 (9:30 AM - 6:00 PM)\n- Joining Day",
        )
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.save_daily_activities") as save_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-21"):
            await handle_text_message(update, context)
        save_mock.assert_not_called()
        self.assertIn("Invalid date", update.effective_message.replies[-1])

    async def test_empty_manual_submission_is_rejected(self):
        update = make_update(user_id=111, chat_type="private", text="20-12-2026\n-\n  ")
        context = make_context(owner_id=111)
        with patch("bot.save_daily_activities") as save_mock:
            await handle_text_message(update, context)
        save_mock.assert_not_called()
        self.assertIn("include at least one activity", update.effective_message.replies[-1].lower())

    async def test_day_command_views_report(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["20-12-2026"]
        report = {
            "report_date": "2026-12-20",
            "activities": [{"text": "A"}, {"text": "B"}],
        }
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities", return_value=report):
            await day_command(update, context)
        reply = update.effective_message.replies[-1]
        self.assertIn("Date: 20-12-2026", reply)
        self.assertIn("1. A", reply)
        self.assertIn("2. B", reply)
        self.assertIn("Total activities: 2", reply)

    async def test_day_hyphen_command_views_report(self):
        update = make_update(user_id=111, chat_type="private", text="/day-20-12-2026")
        context = make_context(owner_id=111)
        report = {"report_date": "2026-12-20", "activities": [{"text": "A"}]}
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities", return_value=report):
            await day_text_command(update, context)
        self.assertIn("Date: 20-12-2026", update.effective_message.replies[-1])

    async def test_edit_flow_updates_selected_activity(self):
        context = make_context(owner_id=111)
        report = {"report_date": "2026-12-20", "activities": [{"text": "Old 1"}, {"text": "Old 2"}]}
        settings = context.application.bot_data["settings"]

        # Step 1: /edit DD-MM-YYYY
        update1 = make_update(user_id=111, chat_type="private")
        context.args = ["20-12-2026"]
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await edit_command(update1, context)
        self.assertIn("Reply with the activity number", update1.effective_message.replies[-1])

        # Step 2: choose activity
        update2 = make_update(user_id=111, chat_type="private", text="2")
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await handle_text_message(update2, context)
        self.assertIn("Send the new activity text", update2.effective_message.replies[-1])

        # Step 3: send replacement
        update3 = make_update(user_id=111, chat_type="private", text="New 2")
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.update_daily_activity", return_value={"activity_index": 2}) as upd_mock:
            await handle_text_message(update3, context)
        upd_mock.assert_called_once()
        self.assertEqual(upd_mock.call_args.args[:4], (111, "2026-12-20", 2, "New 2"))
        self.assertIn("Activity 2 updated for 20-12-2026", update3.effective_message.replies[-1])

    async def test_delete_flow_requires_confirmation(self):
        context = make_context(owner_id=111)
        report = {"report_date": "2026-12-20", "activities": [{"text": "Old 1"}, {"text": "Old 2"}]}
        settings = context.application.bot_data["settings"]

        update1 = make_update(user_id=111, chat_type="private")
        context.args = ["20-12-2026"]
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await delete_command(update1, context)
        self.assertIn("Reply with the activity number", update1.effective_message.replies[-1])

        update2 = make_update(user_id=111, chat_type="private", text="1")
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await handle_text_message(update2, context)
        self.assertIn("reply yes to confirm", update2.effective_message.replies[-1].lower())

        update3 = make_update(user_id=111, chat_type="private", text="YES")
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.delete_daily_activity", return_value={"activity_index": 1, "total_activities": 1}) as del_mock:
            await handle_text_message(update3, context)
        del_mock.assert_called_once()
        self.assertIn("Activity 1 deleted for 20-12-2026", update3.effective_message.replies[-1])

    async def test_delete_cancelled_on_no(self):
        context = make_context(owner_id=111)
        report = {"report_date": "2026-12-20", "activities": [{"text": "Old 1"}]}
        settings = context.application.bot_data["settings"]
        context.args = ["20-12-2026"]
        await delete_command.__wrapped__(make_update(user_id=111, chat_type="private"), context) if False else None
        # run flow quickly
        update1 = make_update(user_id=111, chat_type="private")
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await delete_command(update1, context)
        update2 = make_update(user_id=111, chat_type="private", text="1")
        with patch("bot._get_db_settings", return_value=settings), patch("bot.get_report_activities", return_value=report):
            await handle_text_message(update2, context)
        update3 = make_update(user_id=111, chat_type="private", text="no")
        with patch("bot.delete_daily_activity") as del_mock:
            await handle_text_message(update3, context)
        del_mock.assert_not_called()
        self.assertIn("Deletion cancelled", update3.effective_message.replies[-1])

    async def test_db_config_error_is_safe_and_actionable(self):
        update = make_update(user_id=111, chat_type="private", text="today work")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", side_effect=DatabaseConfigError("Missing required configuration: ENCRYPTION_KEY")), \
             patch("bot._today_iso_kolkata", return_value="2026-12-20"):
            await handle_text_message(update, context)
        msg = update.effective_message.replies[-1]
        self.assertIn("Database is not configured", msg)
        self.assertNotIn("ENCRYPTION_KEY", msg)
        self.assertNotIn("Missing required configuration", msg)

    async def test_db_operation_error_does_not_leak_details(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["20-12-2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities", side_effect=DatabaseOperationError("boom secret")):
            await day_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertNotIn("boom secret", msg)
        self.assertIn("couldn't complete that database request", msg.lower())

    async def test_unauthorized_user_cannot_save_text(self):
        update = make_update(user_id=999, chat_type="private", text="steal")
        context = make_context(owner_id=111)
        with patch("bot.save_daily_activities") as save_mock:
            await handle_text_message(update, context)
        save_mock.assert_not_called()
        self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])




class BotReportCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_command_usage_when_missing_args(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = []
        await report_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertIn("/report daily DD-MM-YYYY", msg)
        self.assertIn("/report range DD-MM-YYYY DD-MM-YYYY", msg)
        self.assertIn("/report ai daily DD-MM-YYYY", msg)

    async def test_report_daily_success(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["daily", "20-12-2026"]
        settings = context.application.bot_data["settings"]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.generate_daily_report_text", return_value="DAILY WORK REPORT\nDate: 20-12-2026") as gen:
            await report_command(update, context)
        gen.assert_called_once_with(111, "20-12-2026", settings=settings)
        self.assertIn("DAILY WORK REPORT", update.effective_message.replies[-1])

    async def test_report_weekly_monthly_range_success(self):
        settings_obj = make_context(owner_id=111).application.bot_data["settings"]
        cases = [
            (["weekly", "18-12-2026"], "bot.generate_weekly_report_text", "WEEKLY WORK REPORT"),
            (["monthly", "12-2026"], "bot.generate_monthly_report_text", "MONTHLY WORK REPORT"),
            (["range", "01-12-2026", "20-12-2026"], "bot.generate_range_report_text", "CUSTOM RANGE WORK REPORT"),
        ]
        for args, patch_target, expected in cases:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            context.args = args
            with patch("bot._get_db_settings", return_value=settings_obj), \
                 patch(patch_target, return_value=expected + "\n...") as gen, \
                 patch("bot.generate_daily_ai_report_text") as ai_daily, \
                 patch("bot.generate_weekly_ai_report_text") as ai_weekly, \
                 patch("bot.generate_monthly_ai_report_text") as ai_monthly, \
                 patch("bot.generate_range_ai_report_text") as ai_range:
                await report_command(update, context)
            self.assertTrue(gen.called)
            self.assertIn(expected, update.effective_message.replies[-1])
            ai_daily.assert_not_called()
            ai_weekly.assert_not_called()
            ai_monthly.assert_not_called()
            ai_range.assert_not_called()

    async def test_report_invalid_input_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["daily", "31-02-2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.generate_daily_report_text", side_effect=__import__("reports").ReportRequestError("Invalid date. Please use DD-MM-YYYY with a real calendar date.")):
            await report_command(update, context)
        self.assertIn("Invalid date", update.effective_message.replies[-1])

    async def test_report_db_error_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["monthly", "12-2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.generate_monthly_report_text", side_effect=DatabaseOperationError("secret db detail")):
            await report_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertNotIn("secret db detail", msg)
        self.assertIn("couldn't complete that database request", msg.lower())

    async def test_report_unauthorized_user_rejected(self):
        update = make_update(user_id=999, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["daily", "20-12-2026"]
        with patch("bot.generate_daily_report_text") as gen:
            await report_command(update, context)
        gen.assert_not_called()
        self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])

    async def test_report_ai_daily_success(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["ai", "daily", "20-12-2026"]
        settings = context.application.bot_data["settings"]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.generate_daily_ai_report_text", return_value="DAILY WORK REPORT\n...\nAI SUMMARY (GENERATED FROM STORED ACTIVITIES)\nOVERVIEW") as gen, \
             patch("bot.generate_daily_report_text") as normal:
            await report_command(update, context)
        gen.assert_called_once_with(111, "20-12-2026", settings=settings)
        normal.assert_not_called()
        self.assertIn("AI SUMMARY (GENERATED FROM STORED ACTIVITIES)", update.effective_message.replies[-1])

    async def test_report_ai_weekly_monthly_range_success(self):
        settings_obj = make_context(owner_id=111).application.bot_data["settings"]
        cases = [
            (["ai", "weekly", "18-12-2026"], "bot.generate_weekly_ai_report_text"),
            (["ai", "monthly", "12-2026"], "bot.generate_monthly_ai_report_text"),
            (["ai", "range", "01-12-2026", "20-12-2026"], "bot.generate_range_ai_report_text"),
        ]
        for args, patch_target in cases:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            context.args = args
            with patch("bot._get_db_settings", return_value=settings_obj), \
                 patch(patch_target, return_value="REPORT\n\nAI SUMMARY (GENERATED FROM STORED ACTIVITIES)\nOVERVIEW") as gen:
                await report_command(update, context)
            self.assertTrue(gen.called)
            self.assertIn("AI SUMMARY", update.effective_message.replies[-1])

    async def test_report_ai_missing_gemini_config_returns_safe_message(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["ai", "daily", "20-12-2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.generate_daily_ai_report_text", side_effect=GeminiConfigError("Missing required configuration: GEMINI_API_KEY")):
            await report_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertIn("Gemini is not configured", msg)
        self.assertNotIn("GEMINI_API_KEY", msg)

    async def test_report_ai_invalid_response_error_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["ai", "monthly", "12-2026"]
        from gemini import GeminiResponseError
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.generate_monthly_ai_report_text", side_effect=GeminiResponseError("bad")):
            await report_command(update, context)
        self.assertIn("invalid response", update.effective_message.replies[-1].lower())

    async def test_report_ai_logs_safe_diagnostics_without_sensitive_text(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["ai", "daily", "20-12-2026"]
        error = GeminiAuthenticationError(
            "raw-sensitive-api-text",
            diagnostics={
                "category": "google_api_client",
                "exception_class": "ClientError",
                "http_status": 401,
                "api_status": "UNAUTHENTICATED",
                "retry_after": None,
                "is_timeout": False,
            },
        )
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.generate_daily_ai_report_text", side_effect=error), \
             patch("bot.logger.warning") as warning_mock:
            await report_command(update, context)

        warning_mock.assert_called_once()
        warning_text = str(warning_mock.call_args)
        self.assertIn("401", warning_text)
        self.assertIn("UNAUTHENTICATED", warning_text)
        self.assertIn("ClientError", warning_text)
        self.assertNotIn("raw-sensitive-api-text", warning_text)
        reply = update.effective_message.replies[-1]
        self.assertIn("authentication", reply.lower())
        self.assertNotIn("raw-sensitive-api-text", reply)

    async def test_normal_report_command_does_not_call_ai_generators(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["daily", "20-12-2026"]
        settings = context.application.bot_data["settings"]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.generate_daily_report_text", return_value="DAILY WORK REPORT") as normal, \
             patch("bot.generate_daily_ai_report_text") as ai:
            await report_command(update, context)
        normal.assert_called_once()
        ai.assert_not_called()

class BotPhase7SearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_command_returns_complete_matching_activities(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["reel"]
        settings = context.application.bot_data["settings"]
        matches = [
            {"report_date": "2026-05-01", "activity_index": 1, "text": "Edited reel with client notes"},
            {"report_date": "2026-05-20", "activity_index": 2, "text": "Reviewed REEL references"},
        ]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.search_activities", return_value=matches) as search_mock:
            await search_command(update, context)
        search_mock.assert_called_once_with(111, "reel", settings=settings)
        reply = update.effective_message.replies[-1]
        self.assertIn("Found 2 matching activities", reply)
        self.assertIn("Date: 01-05-2026", reply)
        self.assertIn("1. Edited reel with client notes", reply)
        self.assertIn("2. Reviewed REEL references", reply)
        self.assertLess(reply.find("01-05-2026"), reply.find("20-05-2026"))

    async def test_search_command_no_results_is_graceful(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["missing"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.search_activities", return_value=[]):
            await search_command(update, context)
        self.assertIn('No activities found matching "missing"', update.effective_message.replies[-1])

    async def test_search_command_validates_empty_and_long_queries(self):
        for args, expected in [([], "Usage: /search"), (["x" * 101], "too long")]:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            context.args = args
            with patch("bot.search_activities") as search_mock:
                await search_command(update, context)
            search_mock.assert_not_called()
            self.assertIn(expected, update.effective_message.replies[-1])

    async def test_search_command_db_error_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["reel"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.search_activities", side_effect=DatabaseOperationError("secret db detail")):
            await search_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertNotIn("secret db detail", msg)
        self.assertIn("couldn't complete that database request", msg.lower())

    async def test_search_command_unauthorized_user_rejected(self):
        update = make_update(user_id=999, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["reel"]
        with patch("bot.search_activities") as search_mock:
            await search_command(update, context)
        search_mock.assert_not_called()
        self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])


class BotPhase7ExportTests(unittest.IsolatedAsyncioTestCase):
    def _records(self):
        return [
            {
                "report_date": "2026-05-20",
                "activities": [
                    {
                        "id": "act-2",
                        "text": "Second activity with exact text",
                        "created_at": "2026-05-20T10:00:00+00:00",
                        "updated_at": "2026-05-20T10:05:00+00:00",
                    },
                    {"id": "act-1", "text": "First activity", "created_at": "2026-05-20T09:00:00+00:00"},
                ],
            },
            {
                "report_date": "2026-05-01",
                "activities": [{"id": "act-0", "text": "Reel meeting with client"}],
            },
        ]

    async def test_export_monthly_sends_valid_json_file(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["may", "2026"]
        settings = context.application.bot_data["settings"]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.get_report_activities_by_date_range", return_value=self._records()) as db_mock:
            await export_command(update, context)
        db_mock.assert_called_once_with(111, "2026-05-01", "2026-05-31", settings=settings)
        self.assertEqual(len(update.effective_message.documents), 1)
        filename, content = update.effective_message.documents[0]
        self.assertEqual(filename, "report-manager-may-2026.json")
        data = json.loads(content.decode("utf-8"))
        self.assertEqual(data["application"], "Report Manager")
        self.assertEqual(data["export_type"], "monthly")
        self.assertEqual(data["period"], {"month": "May", "year": 2026})
        self.assertEqual(data["owner_id"], "111")
        self.assertEqual(data["total_days"], 2)
        self.assertEqual(data["total_activities"], 3)
        self.assertEqual(data["records"][0]["date"], "2026-05-01")
        self.assertEqual(data["records"][1]["date"], "2026-05-20")
        self.assertEqual(data["records"][1]["activities"][0]["id"], "act-2")
        self.assertEqual(data["records"][1]["activities"][0]["text"], "Second activity with exact text")
        self.assertTrue(all(path is None or not os.path.exists(path) for path in update.effective_message.document_paths))

    async def test_export_yearly_and_case_insensitive_month(self):
        for args, expected_start, expected_end, expected_filename in [
            (["2026"], "2026-01-01", "2026-12-31", "report-manager-2026.json"),
            (["MAY", "2026"], "2026-05-01", "2026-05-31", "report-manager-may-2026.json"),
        ]:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            context.args = args
            settings = context.application.bot_data["settings"]
            with patch("bot._get_db_settings", return_value=settings), \
                 patch("bot.get_report_activities_by_date_range", return_value=self._records()) as db_mock:
                await export_command(update, context)
            db_mock.assert_called_once_with(111, expected_start, expected_end, settings=settings)
            self.assertEqual(update.effective_message.documents[0][0], expected_filename)

    async def test_export_invalid_requests_are_safe(self):
        for args, expected in [
            ([], "Usage: /rpexport"),
            (["banana", "2026"], "Invalid month"),
            (["may", "20x6"], "Invalid year"),
            (["may", "1899"], "Invalid year"),
        ]:
            update = make_update(user_id=111, chat_type="private")
            context = make_context(owner_id=111)
            context.args = args
            with patch("bot.get_report_activities_by_date_range") as db_mock:
                await export_command(update, context)
            db_mock.assert_not_called()
            self.assertEqual(update.effective_message.documents, [])
            self.assertIn(expected, update.effective_message.replies[-1])

    async def test_export_empty_period_does_not_send_file(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["may", "2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities_by_date_range", return_value=[]):
            await export_command(update, context)
        self.assertEqual(update.effective_message.documents, [])
        self.assertIn("No activities recorded", update.effective_message.replies[-1])

    async def test_export_db_error_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities_by_date_range", side_effect=DatabaseOperationError("secret db detail")):
            await export_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertNotIn("secret db detail", msg)
        self.assertIn("couldn't complete that database request", msg.lower())

    async def test_export_unauthorized_user_rejected(self):
        update = make_update(user_id=999, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["2026"]
        with patch("bot.get_report_activities_by_date_range") as db_mock:
            await export_command(update, context)
        db_mock.assert_not_called()
        self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])

    async def test_export_does_not_include_secrets_or_extra_fields(self):
        records = self._records()
        records[0]["activities"][0]["api_key"] = "secret-api-key"
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        context.args = ["2026"]
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_report_activities_by_date_range", return_value=records):
            await export_command(update, context)
        _, content = update.effective_message.documents[0]
        text = content.decode("utf-8")
        self.assertNotIn("secret-api-key", text)
        self.assertNotIn("test-token", text)


class BotPhase7BackupTests(unittest.IsolatedAsyncioTestCase):
    def _documents(self):
        return [
            {
                "report_id": "2026-05-01",
                "owner_id": 111,
                "report_date": "2026-05-01",
                "encrypted_content": "ciphertext-base64-1",
                "encryption_nonce": "nonce-base64-1",
                "encryption_version": "v1",
                "created_at": "2026-05-01T09:00:00+00:00",
                "updated_at": "2026-05-01T09:10:00+00:00",
            },
            {
                "report_id": "2026-05-20",
                "owner_id": 111,
                "report_date": "2026-05-20",
                "encrypted_content": "ciphertext-base64-2",
                "encryption_nonce": "nonce-base64-2",
                "encryption_version": "v1",
            },
        ]

    async def test_backup_sends_encrypted_json_file(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        settings = context.application.bot_data["settings"]
        with patch("bot._get_db_settings", return_value=settings), \
             patch("bot.get_all_report_documents_for_backup", return_value=self._documents()) as db_mock, \
             patch("bot._today_iso_kolkata", return_value="2026-12-20"):
            await backup_command(update, context)
        db_mock.assert_called_once_with(111, settings=settings)
        self.assertEqual(len(update.effective_message.documents), 1)
        filename, content = update.effective_message.documents[0]
        self.assertEqual(filename, "report-manager-backup-2026-12-20.json")
        text = content.decode("utf-8")
        data = json.loads(text)
        self.assertEqual(data["format"], BACKUP_FORMAT)
        self.assertEqual(data["version"], BACKUP_VERSION)
        self.assertEqual(data["owner_id"], "111")
        self.assertEqual(data["record_count"], 2)
        self.assertEqual(data["records"][0]["encrypted_content"], "ciphertext-base64-1")
        self.assertEqual(data["records"][0]["encryption_nonce"], "nonce-base64-1")
        self.assertNotIn("activities", data["records"][0])
        self.assertNotIn("private_key", text)
        self.assertNotIn("ENCRYPTION_KEY", text)
        self.assertNotIn("test-token", text)
        self.assertTrue(all(path is None or not os.path.exists(path) for path in update.effective_message.document_paths))

    async def test_backup_empty_database_is_graceful(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_all_report_documents_for_backup", return_value=[]):
            await backup_command(update, context)
        self.assertEqual(update.effective_message.documents, [])
        self.assertIn("No stored records available for backup", update.effective_message.replies[-1])

    async def test_backup_integrity_error_is_safe(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_all_report_documents_for_backup", return_value=self._documents()), \
             patch("bot.build_backup_payload", side_effect=BackupIntegrityError("secret detail")):
            await backup_command(update, context)
        msg = update.effective_message.replies[-1]
        self.assertNotIn("secret detail", msg)
        self.assertIn("could not be validated", msg.lower())

    async def test_backup_unauthorized_user_rejected(self):
        update = make_update(user_id=999, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot.get_all_report_documents_for_backup") as db_mock:
            await backup_command(update, context)
        db_mock.assert_not_called()
        self.assertEqual(update.effective_message.replies, [UNAUTHORIZED_MESSAGE])

    async def test_backup_does_not_modify_stored_records(self):
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_all_report_documents_for_backup", return_value=self._documents()), \
             patch("bot.save_daily_activities") as save_mock, \
             patch("bot.update_daily_activity") as update_mock, \
             patch("bot.delete_daily_activity") as delete_mock:
            await backup_command(update, context)
        save_mock.assert_not_called()
        update_mock.assert_not_called()
        delete_mock.assert_not_called()

    async def test_backup_rejects_records_with_credential_fields(self):
        documents = self._documents()
        documents[0]["api_key"] = "secret-api-key"
        documents[0]["private_key"] = "secret-private-key"
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_all_report_documents_for_backup", return_value=documents):
            await backup_command(update, context)
        self.assertEqual(update.effective_message.documents, [])
        joined = "\n".join(update.effective_message.replies)
        self.assertNotIn("secret-api-key", joined)
        self.assertNotIn("secret-private-key", joined)
        self.assertIn("could not be validated", joined.lower())

    async def test_backup_filters_unrelated_benign_fields(self):
        documents = self._documents()
        documents[0]["internal_marker"] = "do-not-include"
        update = make_update(user_id=111, chat_type="private")
        context = make_context(owner_id=111)
        with patch("bot._get_db_settings", return_value=context.application.bot_data["settings"]), \
             patch("bot.get_all_report_documents_for_backup", return_value=documents):
            await backup_command(update, context)
        _, content = update.effective_message.documents[0]
        self.assertNotIn("do-not-include", content.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
