"""7/24 Çoklu Kullanıcı Bot Sunucusu (Meta WhatsApp Webhook + Telegram Poller + 5 Dk Tarayıcı Döngüsü)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

from notbot.bot_service import InteractiveNotBotService
from notbot.config import BotConfig
from notbot.notifier import MultiChannelNotifier
from notbot.vault import EncryptedUserVault

logger = logging.getLogger("notbot.server")


def extract_meta_whatsapp_messages(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """Meta WhatsApp Cloud API webhook JSON gövdesinden (gönderen_numara, metin) çiftlerini çıkarır."""
    extracted: list[tuple[str, str]] = []
    for entry in payload.get("entry", []) or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes", []) or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value", {}) or {}
            if not isinstance(value, dict):
                continue
            for msg in value.get("messages", []) or []:
                if not isinstance(msg, dict):
                    continue
                sender = str(msg.get("from", "")).strip()
                msg_type = msg.get("type")
                text_body = ""
                if msg_type == "text":
                    text_body = str((msg.get("text") or {}).get("body", "")).strip()
                elif msg_type == "button":
                    text_body = str((msg.get("button") or {}).get("text", "")).strip()
                elif msg_type == "interactive":
                    inter = msg.get("interactive") or {}
                    btn_reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    text_body = str(btn_reply.get("title", "")).strip()

                if sender and text_body:
                    extracted.append((sender, text_body))
    return extracted


def verify_meta_webhook_signature(
    raw_body: bytes, signature_header: str | None, app_secret: str
) -> bool:
    """Meta X-Hub-Signature-256 HMAC doğrulaması yapar (app_secret tanımlıysa)."""
    if not app_secret:
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = (
        "sha256="
        + hmac.new(
            app_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
    )
    return hmac.compare_digest(expected, signature_header.strip())


class TelegramLongPoller(threading.Thread):
    """Webhook gerektirmeden Telegram mesajlarını gerçek zamanlı dinler."""

    def __init__(
        self,
        config: BotConfig,
        bot_service: InteractiveNotBotService,
        stop_event: threading.Event,
    ) -> None:
        super().__init__(name="telegram-poller", daemon=True)
        self.config = config
        self.bot_service = bot_service
        self.stop_event = stop_event
        self._http = requests.Session()
        self._offset = 0

    def _clear_existing_webhook(self) -> None:
        url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/deleteWebhook"
        try:
            self._http.post(url, json={"drop_pending_updates": False}, timeout=10)
        except Exception:
            pass

    def run(self) -> None:
        logger.info("✈️ Telegram etkileşimli kayıt botu dinlemede...")
        self._clear_existing_webhook()
        base_url = f"https://api.telegram.org/bot{self.config.telegram_bot_token}/getUpdates"

        while not self.stop_event.is_set():
            try:
                resp = self._http.get(
                    base_url,
                    params={"offset": self._offset, "timeout": 20},
                    timeout=28,
                )
                if resp.status_code != 200:
                    time.sleep(3.0)
                    continue

                data = resp.json()
                for upd in data.get("result", []) or []:
                    upd_id = int(upd["update_id"])
                    self._offset = max(self._offset, upd_id + 1)

                    msg = upd.get("message")
                    if not isinstance(msg, dict):
                        continue
                    chat = msg.get("chat") or {}
                    chat_id = str(chat.get("id", "")).strip()
                    text = str(msg.get("text", "")).strip()
                    message_id = msg.get("message_id")
                    if not chat_id or not text:
                        continue

                    threading.Thread(
                        target=self._safe_dispatch,
                        args=(chat_id, text, message_id),
                        daemon=True,
                    ).start()
            except Exception as exc:
                if not self.stop_event.is_set():
                    logger.debug("Telegram polling yenileniyor: %s", exc)
                    time.sleep(3.0)

    def _safe_dispatch(
        self, chat_id: str, text: str, message_id: int | None
    ) -> None:
        try:
            self.bot_service.handle_incoming_message(
                platform="telegram",
                recipient_id=chat_id,
                text=text,
                message_id=message_id,
            )
        except Exception as exc:
            logger.error("Telegram mesaj işleme hatası: %s", exc)


def run_bot_server(config: BotConfig) -> None:
    """7/24 etkileşimli WhatsApp + Telegram kayıt botunu ve 5 dakikalık kontrol döngüsünü çalıştırır."""
    stop_event = threading.Event()

    def _on_signal(signum: int, _frame: object) -> None:
        logger.info("🛑 Kapanma sinyali (%s) alındı, bot sunucusu kapatılıyor...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    vault = EncryptedUserVault(
        config.vault_file_path,
        config.effective_vault_secret,
        gist_id=config.gist_id,
        gist_token=config.gist_token,
    )
    vault.load()

    notifier = MultiChannelNotifier(config)
    bot_service = InteractiveNotBotService(config, vault, notifier)

    started_at_utc = datetime.now(timezone.utc).isoformat()
    metrics: dict[str, Any] = {
        "sweeps_completed": 0,
        "last_sweep_utc": None,
    }

    # 1) Telegram Etkileşimli Dinleyici
    if config.telegram_bot_enabled:
        tg_poller = TelegramLongPoller(config, bot_service, stop_event)
        tg_poller.start()

    # 2) HTTP Sunucusu (/health + Meta WhatsApp Cloud API /webhook/whatsapp)
    class _BotHTTPHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/health", "/healthz"}:
                payload = json.dumps(
                    {
                        "service": "izu-notbot",
                        "mode": "interactive-multiuser-bot",
                        "status": "healthy",
                        "whatsapp_bot_enabled": config.meta_wa_bot_enabled,
                        "telegram_bot_enabled": config.telegram_bot_enabled,
                        "registered_users": vault.total_users_count(),
                        "started_at_utc": started_at_utc,
                        "last_sweep_utc": metrics["last_sweep_utc"],
                        "sweeps_completed": metrics["sweeps_completed"],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if parsed.path == "/webhook/whatsapp":
                qs = parse_qs(parsed.query)
                mode = (qs.get("hub.mode") or [""])[0]
                token = (qs.get("hub.verify_token") or [""])[0]
                challenge = (qs.get("hub.challenge") or [""])[0]
                if mode == "subscribe" and token == config.meta_wa_verify_token:
                    body = challenge.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    logger.info("✅ Meta WhatsApp Webhook doğrulaması başarılı!")
                else:
                    self.send_response(403)
                    self.end_headers()
                return

            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/webhook/whatsapp":
                self.send_response(404)
                self.end_headers()
                return

            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(min(length, 1_048_576))
            sig = self.headers.get("X-Hub-Signature-256")
            if not verify_meta_webhook_signature(
                raw_body, sig, config.meta_wa_app_secret
            ):
                self.send_response(401)
                self.end_headers()
                return

            self.send_response(200)
            self.end_headers()

            try:
                payload = json.loads(raw_body.decode("utf-8"))
                incoming = extract_meta_whatsapp_messages(payload)
            except Exception:
                incoming = []

            for sender_phone, text in incoming:
                threading.Thread(
                    target=self._dispatch_wa,
                    args=(sender_phone, text),
                    daemon=True,
                ).start()

        @staticmethod
        def _dispatch_wa(sender_phone: str, text: str) -> None:
            try:
                bot_service.handle_incoming_message(
                    platform="whatsapp",
                    recipient_id=sender_phone,
                    text=text,
                )
            except Exception as exc:
                logger.error("WhatsApp webhook mesaj işleme hatası: %s", exc)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    http_server = ThreadingHTTPServer(("0.0.0.0", config.health_port), _BotHTTPHandler)
    http_thread = threading.Thread(
        target=http_server.serve_forever, name="bot-http-server", daemon=True
    )
    http_thread.start()

    logger.info(
        "🚀 İZÜ NotBot 7/24 Etkileşimli Bot Sunucusu aktif! (Port: %d | Kontrol aralığı: %d dk | Kayıtlı kullanıcı: %d)",
        config.health_port,
        config.check_interval_minutes,
        vault.total_users_count(),
    )

    # 3) Her 5 Dakikada Bir Kesintisiz Not & Harf Notu Kontrol Döngüsü
    interval_seconds = config.check_interval_minutes * 60
    while not stop_event.is_set():
        try:
            bot_service.check_all_registered_users()
            metrics["last_sweep_utc"] = datetime.now(timezone.utc).isoformat()
            metrics["sweeps_completed"] += 1
        except Exception as exc:
            logger.error("Periyodik kontrol döngüsü hatası: %s", exc)

        if stop_event.wait(timeout=interval_seconds):
            break

    http_server.shutdown()
