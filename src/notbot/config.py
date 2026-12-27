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


def phone_to_digits(raw_phone: str) -> str:
    """Meta WhatsApp Cloud API için yalnızca rakamlardan oluşan uluslararası numara (905...) üretir."""
    normalized = normalize_phone_number(raw_phone)
    return re.sub(r"\D", "", normalized)


def phone_to_green_api_chat_id(raw_phone_or_chat: str) -> str:
    """Telefon numarasını veya grup ID'sini Green-API chatId (905...@c.us) formatına çevirir."""
    val = raw_phone_or_chat.strip()
    if not val:
        return ""
    if val.endswith("@c.us") or val.endswith("@g.us"):
        return val
    digits = phone_to_digits(val)
    return f"{digits}@c.us" if digits else ""


@dataclass(frozen=True)
class BotConfig:
    """Botun tüm çalışma, güvenlik ve bildirim ayarlarını tutar."""

    izu_email: str = ""
    izu_password: str = ""
    kampus_login_url: str = "https://kampus.izu.edu.tr/login"

    # 1. Resmi Meta WhatsApp Cloud API Botu (Ayrı Bot Numarasından Gerçek Sesli Bildirim!)
    meta_wa_token: str = ""
    meta_wa_phone_number_id: str = ""
    meta_wa_verify_token: str = "izu_notbot_verify"
    meta_wa_app_secret: str = ""
    meta_wa_template_name: str = ""
    meta_wa_template_lang: str = "tr"
    meta_wa_recipient_phone: str = ""

    # 2. Resmi Telegram Botu (Sınırsız Arkadaş Kaydı & Gerçek Sesli Bildirim!)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # 3. Yedek Tekil WhatsApp Kanalları (GREEN-API / CallMeBot)
    green_api_instance_id: str = ""
    green_api_token: str = ""
    green_api_chat_id: str = ""
    green_api_url: str = ""
    callmebot_phone: str = ""
    callmebot_apikey: str = ""

    # Çalışma döngüsü
    check_interval_minutes: int = 5
    send_initial_summary: bool = True
    headless: bool = True
    mask_logs: bool = False

    # Tekil durum saklama + Çoklu kullanıcı kasası (AES-256-GCM)
    state_file_path: Path = Path(".state/grades_state.enc")
    state_secret: str = ""
    vault_file_path: Path = Path(".state/vault.enc")
    vault_secret: str = ""
    gist_id: str = ""
    gist_token: str = ""
    cache_refresh_hours: int = 72

    # 7/24 Bulut konteyner HTTP & Webhook portu
    health_port: int = 7860

    @property
    def meta_wa_bot_enabled(self) -> bool:
        """Meta WhatsApp Cloud API bot göndericisi aktif mi?"""
        return bool(self.meta_wa_token and self.meta_wa_phone_number_id)

    @property
    def meta_wa_single_enabled(self) -> bool:
        """Tekil modda (--once) Meta WhatsApp bildirimi aktif mi?"""
        return bool(self.meta_wa_bot_enabled and self.meta_wa_recipient_phone)

    @property
    def telegram_bot_enabled(self) -> bool:
        """Etkileşimli çoklu kullanıcı Telegram botu aktif mi?"""
        return bool(self.telegram_bot_token)

    @property
    def telegram_enabled(self) -> bool:
        """Tekil modda (--once) belirli bir chat_id'ye Telegram bildirimi aktif mi?"""
        return bool(self.telegram_bot_token and self.telegram_chat_id)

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
        return (
            self.meta_wa_single_enabled
            or self.green_api_enabled
            or self.callmebot_enabled
        )

    @property
    def any_notifier_enabled(self) -> bool:
        return self.whatsapp_enabled or self.telegram_enabled

    @property
    def any_interactive_bot_enabled(self) -> bool:
        return self.meta_wa_bot_enabled or self.telegram_bot_enabled

    @property
    def effective_state_secret(self) -> str:
        if self.state_secret:
            return self.state_secret
        return f"notbot-aes256::{self.izu_email.lower()}::{self.izu_password}"

    @property
    def effective_vault_secret(self) -> str:
        if self.vault_secret:
            return self.vault_secret
        if self.state_secret:
            return self.state_secret
        fallback_material = (
            self.telegram_bot_token
            or self.meta_wa_token
            or self.izu_password
            or "default-dev-vault-key"
        )
        return f"notbot-vault-aes256::{fallback_material}"

    def for_user_credentials(self, email: str, password: str) -> BotConfig:
        """Belirli bir kayıtlı kullanıcının Kampüs giriş bilgileriyle klon yapılandırma döndürür."""
        return BotConfig(
            izu_email=email,
            izu_password=password,
            kampus_login_url=self.kampus_login_url,
            headless=self.headless,
            mask_logs=self.mask_logs,
        )

    @classmethod
    def from_env(
        cls,
        *,
        env_file: str | Path | None = None,
        headless_override: bool | None = None,
        require_credentials: bool = True,
        require_notifier: bool = False,
    ) -> BotConfig:
        """Ortam değişkenlerinden (.env veya Bulut Secrets) yapılandırmayı yükler."""
        if env_file:
            load_dotenv(dotenv_path=env_file, override=False)
        else:
            load_dotenv(override=False)

        izu_email = os.getenv("IZU_EMAIL", "").strip()
        izu_password = os.getenv("IZU_PASSWORD", "").strip()

        if require_credentials:
            if not izu_email:
                raise ConfigError(
                    "IZU_EMAIL tanımlanmamış! Lütfen .env dosyasına veya Secrets kısmına ekleyin."
                )
            if not izu_password:
                raise ConfigError(
                    "IZU_PASSWORD tanımlanmamış! Lütfen .env dosyasına veya Secrets kısmına ekleyin."
                )

        shared_wp_phone = (
            os.getenv("WHATSAPP_PHONE", "").strip()
            or os.getenv("META_WA_RECIPIENT_PHONE", "").strip()
            or os.getenv("GREEN_API_PHONE", "").strip()
            or os.getenv("CALLMEBOT_PHONE", "").strip()
        )

        meta_wa_token = os.getenv("META_WA_TOKEN", "").strip()
        meta_wa_phone_id = os.getenv("META_WA_PHONE_NUMBER_ID", "").strip()
        meta_wa_verify = (
            os.getenv("META_WA_VERIFY_TOKEN", "izu_notbot_verify").strip()
            or "izu_notbot_verify"
        )
        meta_wa_app_secret = os.getenv("META_WA_APP_SECRET", "").strip()
        meta_wa_tpl = os.getenv("META_WA_TEMPLATE_NAME", "").strip()
        meta_wa_tpl_lang = os.getenv("META_WA_TEMPLATE_LANG", "tr").strip() or "tr"
        meta_wa_recipient = phone_to_digits(shared_wp_phone) if shared_wp_phone else ""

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
        vault_file = Path(os.getenv("VAULT_FILE_PATH", ".state/vault.enc").strip())

        cfg = cls(
            izu_email=izu_email,
            izu_password=izu_password,
            kampus_login_url=os.getenv(
                "KAMPUS_LOGIN_URL", "https://kampus.izu.edu.tr/login"
            ).strip(),
            meta_wa_token=meta_wa_token,
            meta_wa_phone_number_id=meta_wa_phone_id,
            meta_wa_verify_token=meta_wa_verify,
            meta_wa_app_secret=meta_wa_app_secret,
            meta_wa_template_name=meta_wa_tpl,
            meta_wa_template_lang=meta_wa_tpl_lang,
            meta_wa_recipient_phone=meta_wa_recipient,
            telegram_bot_token=telegram_bot_token,
            telegram_chat_id=telegram_chat_id,
            green_api_instance_id=green_instance,
            green_api_token=green_token,
            green_api_chat_id=green_chat_id,
            green_api_url=green_url,
            callmebot_phone=callmebot_phone,
            callmebot_apikey=callmebot_apikey,
            check_interval_minutes=check_interval,
            send_initial_summary=_parse_bool(
                os.getenv("SEND_INITIAL_SUMMARY"), default=True
            ),
            headless=headless,
            mask_logs=mask_logs,
            state_file_path=state_file,
            state_secret=os.getenv("STATE_SECRET", "").strip(),
            vault_file_path=vault_file,
            vault_secret=os.getenv("VAULT_SECRET", "").strip(),
            gist_id=os.getenv("GIST_ID", "").strip(),
            gist_token=os.getenv("GIST_TOKEN", "").strip(),
            health_port=health_port,
        )

        if require_notifier and not cfg.any_notifier_enabled:
            raise ConfigError(
                "Hiçbir bildirim kanalı ayarlanmamış! Aşağıdakilerden en az birini tanımlayın:\n"
                "  - Resmi Meta WhatsApp Botu: META_WA_TOKEN, META_WA_PHONE_NUMBER_ID ve WHATSAPP_PHONE\n"
                "  - Telegram Bot: TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID\n"
                "  - WhatsApp (GREEN-API): GREEN_API_INSTANCE_ID, GREEN_API_TOKEN ve WHATSAPP_PHONE"
            )

        return cfg
