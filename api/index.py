"""Vercel Ücretsiz (0 TL, Kredi Kartsız) Sunucusuz Webhook & 5-Dakika Cron Geçidi."""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from notbot.config import BotConfig  # noqa: E402
from notbot.notifier import MultiChannelNotifier  # noqa: E402
from notbot.server import (  # noqa: E402
    extract_meta_whatsapp_messages,
    verify_meta_webhook_signature,
)
from notbot.serverless import (  # noqa: E402
    handle_serverless_chat_message,
    trigger_github_workflow_dispatch,
)
from notbot.vault import EncryptedUserVault  # noqa: E402


def _build_runtime() -> tuple[BotConfig, EncryptedUserVault, MultiChannelNotifier]:
    cfg = BotConfig.from_env(
        require_credentials=False,
        require_notifier=False,
    )
    # Vercel dosya sisteminde yalnızca /tmp yazılabilirdir
    vault_path = Path("/tmp/izu_notbot_vault.enc")
    vault = EncryptedUserVault(
        vault_path,
        cfg.effective_vault_secret,
        gist_id=cfg.gist_id,
        gist_token=cfg.gist_token,
    )
    notifier = MultiChannelNotifier(cfg)
    return cfg, vault, notifier


class handler(BaseHTTPRequestHandler):  # noqa: N801
    """Vercel Python Runtime giriş sınıfı."""

    def _send_json(self, status_code: int, data: dict[str, object]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        cfg, _, _ = _build_runtime()

        # 1) Meta WhatsApp Cloud API Webhook Doğrulaması
        if parsed.path in {"/api/whatsapp", "/webhook/whatsapp"}:
            mode = (qs.get("hub.mode") or [""])[0]
            token = (qs.get("hub.verify_token") or [""])[0]
            challenge = (qs.get("hub.challenge") or [""])[0]
            if mode == "subscribe" and token == cfg.meta_wa_verify_token:
                raw = challenge.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_response(403)
                self.end_headers()
            return

        # 2) 5 Dakikalık Harici Cron Tetikleyicisi (cron-job.org -> GitHub Actions workflow_dispatch)
        if parsed.path in {"/api/cron", "/cron"}:
            expected_key = os.getenv("CRON_SECRET", "").strip()
            provided_key = (qs.get("key") or [""])[0] or self.headers.get(
                "X-Cron-Secret", ""
            )
            if expected_key and provided_key != expected_key:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return

            dispatched = trigger_github_workflow_dispatch()
            self._send_json(200, {"ok": True, "dispatched": dispatched})
            return

        # 3) Sağlık Kontrolü (/health veya /)
        self._send_json(
            200,
            {
                "service": "izu-notbot-gateway",
                "status": "healthy",
                "whatsapp_bot_ready": cfg.meta_wa_bot_enabled,
                "telegram_bot_ready": cfg.telegram_bot_enabled,
                "cloud_vault_ready": bool(cfg.gist_id and cfg.gist_token),
            },
        )

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw_body = self.rfile.read(min(length, 1_048_576))
        cfg, vault, notifier = _build_runtime()

        # 1) Meta Resmi WhatsApp Botu Gelen Mesaj Webhook'u
        if parsed.path in {"/api/whatsapp", "/webhook/whatsapp"}:
            sig = self.headers.get("X-Hub-Signature-256")
            if not verify_meta_webhook_signature(
                raw_body, sig, cfg.meta_wa_app_secret
            ):
                self._send_json(401, {"ok": False})
                return

            try:
                payload = json.loads(raw_body.decode("utf-8"))
                incoming = extract_meta_whatsapp_messages(payload)
                for sender_phone, text in incoming:
                    handle_serverless_chat_message(
                        config=cfg,
                        vault=vault,
                        notifier=notifier,
                        platform="whatsapp",
                        recipient_id=sender_phone,
                        text=text,
                    )
            except Exception:
                pass

            self._send_json(200, {"ok": True})
            return

        # 2) Telegram Etkileşimli Kayıt Botu Gelen Mesaj Webhook'u
        if parsed.path in {"/api/telegram", "/webhook/telegram"}:
            expected_tg_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
            got_tg_secret = self.headers.get(
                "X-Telegram-Bot-Api-Secret-Token", ""
            ).strip()
            if expected_tg_secret and got_tg_secret != expected_tg_secret:
                self._send_json(401, {"ok": False})
                return

            try:
                upd = json.loads(raw_body.decode("utf-8"))
                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
                text = str(msg.get("text", "")).strip()
                message_id = msg.get("message_id")
                if chat_id and text:
                    handle_serverless_chat_message(
                        config=cfg,
                        vault=vault,
                        notifier=notifier,
                        platform="telegram",
                        recipient_id=chat_id,
                        text=text,
                        message_id=message_id,
                    )
            except Exception:
                pass

            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def log_message(self, fmt: str, *args: object) -> None:
        return
