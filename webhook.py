"""Minimal HTTPS-ready Telegram webhook transport for Report Manager (Phase 8).

The HTTP server is kept dependency-free (Python standard library only). TLS is
terminated by the production reverse proxy (for example, Render's HTTPS edge),
so this module listens for plain HTTP on the configured internal port while
requiring a public HTTPS ``WEBHOOK_URL``.

Security properties:
- only the configured webhook route accepts updates;
- Telegram's secret-token header is required and compared in constant time;
- only JSON POST requests with a bounded body are accepted;
- health checks expose no configuration or secret values;
- request logs never include bodies, headers, query strings, or secrets.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from telegram import Update

logger = logging.getLogger(__name__)

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_WEBHOOK_BODY_BYTES = 1024 * 1024


class WebhookConfigError(RuntimeError):
    """Raised when the local webhook server cannot be configured."""


class TelegramWebhookServer(ThreadingHTTPServer):
    """Threaded HTTP server that safely hands Telegram updates to the app."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        application: Any,
        *,
        webhook_path: str,
        health_path: str,
        secret_token: str,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self.application = application
        self.webhook_path = webhook_path
        self.health_path = health_path
        self.secret_token = secret_token
        self._loop = loop
        super().__init__(server_address, TelegramWebhookRequestHandler)

    def submit_update(self, update: Update) -> bool:
        """Queue a parsed update for PTB's application update worker."""
        queue = getattr(self.application, "update_queue", None)
        if queue is None:
            logger.error("Webhook application update queue is unavailable.")
            return False

        if self._loop is None:
            queue.put_nowait(update)
            return True

        if self._loop.is_closed():
            logger.error("Webhook event loop is closed; update was not queued.")
            return False

        try:
            # asyncio.Queue is not thread-safe; schedule the put on its loop.
            self._loop.call_soon_threadsafe(queue.put_nowait, update)
        except RuntimeError:
            logger.error("Webhook event loop is unavailable; update was not queued.")
            return False
        return True


class TelegramWebhookRequestHandler(BaseHTTPRequestHandler):
    """Request handler with strict route, method, content and secret checks."""

    # HTTP/1.0 closes each connection after a response. Rejected requests may
    # leave their bodies unread, so keep-alive would corrupt follow-up requests.
    protocol_version = "HTTP/1.0"
    server_version = ""
    sys_version = ""
    server: TelegramWebhookServer

    def log_message(self, format: str, *args: Any) -> None:
        # Never log request lines: they may contain query strings or tokens.
        logger.debug("Handled webhook HTTP request.")

    def version_string(self) -> str:
        return ""

    def do_GET(self) -> None:
        path = self._request_path()
        if path != self.server.health_path:
            self._send_json(404, {"status": "not_found"})
            return
        self._send_json(200, {"status": "ok"})

    def do_POST(self) -> None:
        path = self._request_path()
        if path != self.server.webhook_path:
            self._send_json(404, {"status": "not_found"})
            return

        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._send_json(415, {"status": "unsupported_media_type"})
            return

        provided_secret = self.headers.get(SECRET_HEADER)
        if not provided_secret or not hmac.compare_digest(provided_secret, self.server.secret_token):
            # Do not log the provided value; it may be an attacker-controlled secret.
            self._send_json(403, {"status": "forbidden"})
            return

        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self._send_json(411, {"status": "length_required"})
            return
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self._send_json(400, {"status": "bad_request"})
            return
        if length <= 0 or length > MAX_WEBHOOK_BODY_BYTES:
            self._send_json(413, {"status": "payload_too_large"})
            return

        try:
            body = self.rfile.read(length)
            payload = json.loads(body.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            # Never include request content in logs or responses.
            self._send_json(400, {"status": "bad_request"})
            return

        try:
            update = Update.de_json(payload, self.server.application.bot)
        except Exception:
            logger.warning("Rejected malformed Telegram update (safe_type=%s).", type(payload).__name__)
            self._send_json(400, {"status": "bad_request"})
            return

        if update is None:
            self._send_json(400, {"status": "bad_request"})
            return

        if not self.server.submit_update(update):
            self._send_json(503, {"status": "unavailable"})
            return

        self._send_json(200, {"status": "ok"})

    def do_PUT(self) -> None:
        self._send_json(405, {"status": "method_not_allowed"})

    def do_DELETE(self) -> None:
        self._send_json(405, {"status": "method_not_allowed"})

    def do_PATCH(self) -> None:
        self._send_json(405, {"status": "method_not_allowed"})

    def do_HEAD(self) -> None:
        self._send_json(405, {"status": "method_not_allowed"})

    def _request_path(self) -> str:
        # Ignore query strings entirely; no secrets should be placed in URLs.
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _send_json(self, status: int, payload: dict[str, str]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


async def serve_webhook(
    application: Any,
    *,
    listen: str,
    port: int,
    webhook_url: str,
    webhook_path: str,
    health_path: str,
    secret_token: str,
    allowed_updates: tuple[str, ...],
) -> None:
    """Run the webhook application until a stop signal is received.

    Startup order is: initialize PTB -> start local HTTP server -> start PTB
    update worker -> register the webhook with Telegram. Shutdown always stops
    accepting new HTTP requests before draining queued updates.
    """

    loop = asyncio.get_running_loop()
    server = TelegramWebhookServer(
        (listen, port),
        application,
        webhook_path=webhook_path,
        health_path=health_path,
        secret_token=secret_token,
        loop=loop,
    )

    stop_event = asyncio.Event()
    installed_signals: list[signal.Signals] = []

    def _request_stop() -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
            installed_signals.append(sig)
        except (NotImplementedError, RuntimeError, ValueError):
            # Windows event loops may not support signal handlers; Ctrl+C still
            # raises KeyboardInterrupt and triggers the same cleanup path.
            continue

    initialized = False
    started = False
    server_thread: threading.Thread | None = None

    try:
        await application.initialize()
        initialized = True

        server_thread = threading.Thread(
            target=server.serve_forever,
            name="report-manager-webhook",
            daemon=True,
        )
        server_thread.start()

        await application.start()
        started = True

        await application.bot.set_webhook(
            url=webhook_url,
            secret_token=secret_token,
            allowed_updates=allowed_updates,
            drop_pending_updates=True,
        )

        logger.info("Webhook server is running (transport=webhook only).")
        await stop_event.wait()
    finally:
        # Stop new incoming updates first, then drain PTB's update queue.
        await asyncio.to_thread(server.shutdown)
        await asyncio.to_thread(server.server_close)
        if server_thread is not None:
            server_thread.join(timeout=5)

        if started:
            await application.stop()
        if initialized:
            await application.shutdown()

        for sig in installed_signals:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
