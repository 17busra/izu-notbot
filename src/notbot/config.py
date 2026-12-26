"""Ortam değişkenleri ve çalışma yapılandırması."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv


class ConfigError(ValueError):
    """Eksik veya hatalı yapılandırma durumunda fırlatılır."""


def _parse_bool(value: str | None, default: bool = True) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "evet", "on"}


def normalize_phone_number(raw_phone: str) -> str:
    """Telefon numarasını uluslararası (+905...) formata dönüştürür."""
    cleaned = re.sub(r"[^\d+]", "", raw_phone.strip())
    if not cleaned:
        return ""
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    elif cleaned.startswith("05") and len(cleaned) == 11:
        cleaned = "+9" + cleaned
    elif cleaned.startswith("5") and len(cleaned) == 10:
        cleaned = "+90" + cleaned
    elif cleaned.startswith("905") and len(cleaned) == 12:
        cleaned = "+" + cleaned
    elif not cleaned.startswith("+"):
        cleaned = "+" + cleaned
    return cleaned


def phone_to_green_api_chat_id(raw_phone_or_chat: str) -> str:
    """Telefon numarasını veya grup ID'sini Green-API chatId (905...@c.us) formatına çevirir."""
    val = raw_phone_or_chat.strip()
    if not val:
        return ""
    if val.endswith("@c.us") or val.endswith("@g.us"):
        return val
    normalized = normalize_phone_number(val)
    digits = re.sub(r"\D", "", normalized)
    return f"{digits}@c.us" if digits else ""


@dataclass(frozen=True)
class BotConfig:
    """Botun tüm çalışma, güvenlik ve bildirim ayarlarını tutar."""

    izu_email: str
    izu_password: str
    kampus_login_url: str = "https://kampus.izu.edu.tr/login"

    # 1. WhatsApp Yöntemi: GREEN-API (Kalıcı Ücretsiz Developer Planı - Kredi Kartsız)
    green_api_instance_id: str = ""
    green_api_token: str = ""
    green_api_chat_id: str = ""
    green_api_url: str = ""

    # 2. WhatsApp Yöntemi: CallMeBot (Yedek - Yeni kayıt açık olduğunda)
    callmebot_phone: str = ""
    callmebot_apikey: str = ""

    # 3. Bildirim Kanalı: Telegram Bot (Resmi & Sınırsız Ücretsiz)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Çalışma döngüsü
    check_interval_minutes: int = 5
    send_initial_summary: bool = True
    headless: bool = True
    mask_logs: bool = False

    # Durum saklama (AES-256-GCM)
    state_file_path: Path = Path(".state/grades_state.enc")
    state_secret: str = ""
    cache_refresh_hours: int = 72

    # 7/24 Bulut konteyner /health portu
    health_port: int = 7860

    @property
    def green_api_enabled(self) -> bool:
        return bool(
            self.green_api_instance_id
            and self.green_api_token
            and self.green_api_chat_id
        )

    @property
    def callmebot_enabled(self) -> bool:
        return bool(self.callmebot_phone and self.callmebot_apikey)

    @property
    def whatsapp_enabled(self) -> bool:
        return self.green_api_enabled or self.callmebot_enabled

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def any_notifier_enabled(self) -> bool:
        return self.whatsapp_enabled or self.telegram_enabled

    @property
    def effective_state_secret(self) -> str:
        if self.state_secret:
            return self.state_secret
        return f"notbot-aes256::{self.izu_email.lower()}::{self.izu_password}"

    @classmethod
    def from_env(
        cls,
        *,
        env_file: str | Path | None = None,
        headless_override: bool | None = None,
        require_credentials: bool = True,
        require_notifier: bool = False,
    ) -> BotConfig:
        """Ortam değişkenlerinden (.env veya GitHub Secrets) yapılandırmayı yükler."""
        if env_file:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        izu_email = os.getenv("IZU_EMAIL", "").strip()
        izu_password = os.getenv("IZU_PASSWORD", "").strip()

        if require_credentials:
            if not izu_email:
                raise ConfigError(
                    "IZU_EMAIL tanımlanmamış! Lütfen .env dosyasına veya GitHub Secrets kısmına ekleyin."
                )
            if not izu_password:
                raise ConfigError(
                    "IZU_PASSWORD tanımlanmamış! Lütfen .env dosyasına veya GitHub Secrets kısmına ekleyin."
                )

        shared_wp_phone = (
            os.getenv("WHATSAPP_PHONE", "").strip()
            or os.getenv("GREEN_API_PHONE", "").strip()
            or os.getenv("CALLMEBOT_PHONE", "").strip()
        )

        green_instance = os.getenv("GREEN_API_INSTANCE_ID", "").strip()
        green_token = os.getenv("GREEN_API_TOKEN", "").strip()
        green_chat_raw = os.getenv("GREEN_API_CHAT_ID", "").strip() or shared_wp_phone
        green_chat_id = (
            phone_to_green_api_chat_id(green_chat_raw) if green_chat_raw else ""
        )
        green_url = os.getenv("GREEN_API_URL", "").strip().rstrip("/")

        raw_cmb_phone = os.getenv("CALLMEBOT_PHONE", "").strip() or shared_wp_phone
        callmebot_phone = normalize_phone_number(raw_cmb_phone) if raw_cmb_phone else ""
        callmebot_apikey = os.getenv("CALLMEBOT_APIKEY", "").strip()

        telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

        interval_raw = os.getenv("CHECK_INTERVAL_MINUTES", "5").strip() or "5"
        try:
            check_interval = max(1, int(interval_raw))
        except ValueError as exc:
            raise ConfigError(
                f"CHECK_INTERVAL_MINUTES geçersiz bir sayı: {interval_raw!r}"
            ) from exc

        port_raw = os.getenv("PORT", "7860").strip() or "7860"
        try:
            health_port = int(port_raw)
        except ValueError:
            health_port = 7860

        is_ci = _parse_bool(os.getenv("GITHUB_ACTIONS"), default=False)
        mask_logs = _parse_bool(os.getenv("MASK_LOGS"), default=is_ci)

        headless = (
            headless_override
            if headless_override is not None
            else _parse_bool(os.getenv("HEADLESS"), default=True)
        )

        state_file = Path(
            os.getenv("STATE_FILE_PATH", ".state/grades_state.enc").strip()
        )

        cfg = cls(
            izu_email=izu_email,
            izu_password=izu_password,
            kampus_login_url=os.getenv(
                "KAMPUS_LOGIN_URL", "https://kampus.izu.edu.tr/login"
            ).strip(),
            green_api_instance_id=green_instance,
            green_api_token=green_token,
            green_api_chat_id=green_chat_id,
            green_api_url=green_url,
            callmebot_phone=callmebot_phone,
            callmebot_apikey=callmebot_apikey,
            telegram_bot_token=telegram_bot_token,
            telegram_chat_id=telegram_chat_id,
            check_interval_minutes=check_interval,
            send_initial_summary=_parse_bool(
                os.getenv("SEND_INITIAL_SUMMARY"), default=True
            ),
            headless=headless,
            mask_logs=mask_logs,
            state_file_path=state_file,
            state_secret=os.getenv("STATE_SECRET", "").strip(),
            health_port=health_port,
        )

        if require_notifier and not cfg.any_notifier_enabled:
            raise ConfigError(
                "Hiçbir bildirim kanalı ayarlanmamış! Aşağıdakilerden en az birini tanımlayın:\n"
                "  - WhatsApp (GREEN-API - Ücretsiz): GREEN_API_INSTANCE_ID, GREEN_API_TOKEN ve WHATSAPP_PHONE\n"
                "  - Telegram Bot (Ücretsiz): TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID\n"
                "  - WhatsApp (CallMeBot): WHATSAPP_PHONE ve CALLMEBOT_APIKEY"
            )

        return cfg
