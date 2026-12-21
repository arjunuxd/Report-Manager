import asyncio
import json
import threading
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from webhook import MAX_WEBHOOK_BODY_BYTES, TelegramWebhookServer, serve_webhook


class FakeQueue:
    def __init__(self):
        self.items = []

    def put_nowait(self, item):
        self.items.append(item)


class FakeApplication:
    def __init__(self):
        self.bot = SimpleNamespace()
        self.update_queue = FakeQueue()


UPDATE_PAYLOAD = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "date": 1700000000,
        "chat": {"id": 111, "type": "private"},
        "from": {"id": 111, "is_bot": False, "first_name": "Owner"},
        "text": "hello",
    },
}


class WebhookServerTests(unittest.TestCase):
    def setUp(self):
        self.application = FakeApplication()
        self.secret = "webhook-secret-123"
        self.server = TelegramWebhookServer(
            ("127.0.0.1", 0),
            self.application,
            webhook_path="/telegram/webhook",
            health_path="/healthz",
            secret_token=self.secret,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _post(self, path, payload, *, secret=None, content_type="application/json", length=None):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": content_type}
        if secret is not None:
            headers["X-Telegram-Bot-Api-Secret-Token"] = secret
        if length is not None:
            headers["Content-Length"] = str(length)
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method="POST",
        )
        return urllib.request.urlopen(request, timeout=5)

    def test_health_endpoint_is_public_and_minimal(self):
        with urllib.request.urlopen(f"{self.base_url}/healthz", timeout=5) as response:
            self.assertEqual(response.status, 200)
            body = json.loads(response.read().decode("utf-8"))
        self.assertEqual(body, {"status": "ok"})
        self.assertEqual(self.application.update_queue.items, [])

    def test_valid_secret_post_queues_update(self):
        with self._post("/telegram/webhook", UPDATE_PAYLOAD, secret=self.secret) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(len(self.application.update_queue.items), 1)
        self.assertEqual(self.application.update_queue.items[0].effective_message.text, "hello")

    def test_missing_or_wrong_secret_is_rejected(self):
        for secret in (None, "wrong-secret-value"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post("/telegram/webhook", UPDATE_PAYLOAD, secret=secret)
            self.assertEqual(ctx.exception.code, 403)
        self.assertEqual(self.application.update_queue.items, [])

    def test_wrong_path_and_method_are_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/other", UPDATE_PAYLOAD, secret=self.secret)
        self.assertEqual(ctx.exception.code, 404)

        with urllib.request.urlopen(f"{self.base_url}/healthz", timeout=5) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.application.update_queue.items, [])

    def test_wrong_content_type_is_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post(
                "/telegram/webhook",
                UPDATE_PAYLOAD,
                secret=self.secret,
                content_type="text/plain",
            )
        self.assertEqual(ctx.exception.code, 415)
        self.assertEqual(self.application.update_queue.items, [])

    def test_malformed_json_is_rejected_without_leaking_body(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/telegram/webhook", b"{not-json", secret=self.secret)
        self.assertEqual(ctx.exception.code, 400)
        self.assertEqual(self.application.update_queue.items, [])

    def test_oversized_payload_is_rejected_before_processing(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post(
                "/telegram/webhook",
                b"{}",
                secret=self.secret,
                length=MAX_WEBHOOK_BODY_BYTES + 1,
            )
        self.assertEqual(ctx.exception.code, 413)
        self.assertEqual(self.application.update_queue.items, [])


class WebhookLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_registers_webhook_and_shutdown_drains_safely(self):
        calls = []

        app = MagicMock()

        async def initialize():
            calls.append("initialize")

        async def start():
            calls.append("start")

        async def stop():
            calls.append("stop")

        async def shutdown():
            calls.append("shutdown")

        async def set_webhook(**kwargs):
            calls.append("set_webhook")
            self.assertEqual(kwargs["secret_token"], "webhook-secret-123")
            self.assertEqual(kwargs["url"], "https://example.com/telegram/webhook")

        app.initialize.side_effect = initialize
        app.start.side_effect = start
        app.stop.side_effect = stop
        app.shutdown.side_effect = shutdown
        app.bot.set_webhook.side_effect = set_webhook
        app.update_queue = asyncio.Queue()

        real_event_cls = asyncio.Event

        def auto_stop_event():
            event = real_event_cls()
            asyncio.get_running_loop().call_later(0.2, event.set)
            return event

        with patch("webhook.asyncio.Event", side_effect=auto_stop_event):
            await serve_webhook(
                app,
                listen="127.0.0.1",
                port=0,
                webhook_url="https://example.com/telegram/webhook",
                webhook_path="/telegram/webhook",
                health_path="/healthz",
                secret_token="webhook-secret-123",
                allowed_updates=("message",),
            )

        self.assertEqual(
            calls,
            ["initialize", "start", "set_webhook", "stop", "shutdown"],
        )


if __name__ == "__main__":
    unittest.main()
