"""WhatsApp (GREEN-API & CallMeBot) ve Telegram Bot API bildirim servisleri."""

from __future__ import annotations

import html
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from notbot.config import BotConfig
from notbot.models import ChangeKind, GradeChange, GradeSnapshot

logger = logging.getLogger("notbot.notifier")

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")


class NotificationError(RuntimeError):
    """Bildirim gönderimi başarısız olduğunda fırlatılır."""


def _now_tr_str() -> str:
    return datetime.now(ISTANBUL_TZ).strftime("%d.%m.%Y %H:%M")


def split_message_chunks(message: str, max_length: int = 1100) -> list[str]:
    """Uzun mesajları satır bütünlüğünü bozmadan parçalara ayırır."""
    text = message.strip()
    if not text:
        return []
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    for line in text.splitlines():
        addition = len(line) + (1 if current_lines else 0)
        if current_lines and current_len + addition > max_length:
            chunks.append("\n".join(current_lines).strip())
            current_lines = [line]
            current_len = len(line)
        elif len(line) > max_length:
            if current_lines:
                chunks.append("\n".join(current_lines).strip())
                current_lines = []
                current_len = 0
            for i in range(0, len(line), max_length):
                chunks.append(line[i : i + max_length])
        else:
            current_lines.append(line)
            current_len += addition

    if current_lines:
        chunks.append("\n".join(current_lines).strip())

    return [c for c in chunks if c]


def whatsapp_to_telegram_html(whatsapp_text: str) -> str:
    """WhatsApp biçimlendirmesini (*kalın*, _eğik_) güvenli Telegram HTML formatına çevirir."""
    escaped = html.escape(whatsapp_text)
    escaped = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", escaped)
    return escaped


def resolve_green_api_base_urls(instance_id: str, configured_url: str = "") -> list[str]:
    """GREEN-API örnek ID'sine (örn. 7103..., 7105...) göre küme URL'sini otomatik çözümler."""
    if configured_url:
        return [configured_url.rstrip("/")]

    urls: list[str] = []
    inst = instance_id.strip()
    if len(inst) >= 4 and inst[:4].isdigit() and inst.startswith("71"):
        urls.append(f"https://{inst[:4]}.api.greenapi.com")
    urls.append("https://api.green-api.com")
    return urls


def format_initial_summary(snapshot: GradeSnapshot) -> str:
    """İlk çalıştırmada mevcut tüm ders ve sınav durumlarını özetleyen mesaj üretir."""
    lines: list[str] = [
        "🎓 *İZÜ NotBot Başarıyla Kuruldu!*",
        "Mevcut sınav sonuçlarınız kaydedildi. Bundan sonra yeni bir not açıklandığında veya güncellendiğinde anında bildirim alacaksınız.",
        "",
    ]

    if not snapshot.courses:
        lines.append("ℹ️ Şu an Sınav Sonuçları ekranında listelenen ders bulunmuyor.")
        lines.append(f"\n🕒 Kontrol: {_now_tr_str()}")
        return "\n".join(lines)

    for course in snapshot.courses:
        badges: list[str] = []
        if course.letter_grade:
            badges.append(f"Harf: *{course.letter_grade}*")
        if course.average:
            badges.append(f"Ort: *{course.average}*")
        badge_suffix = f" ({' | '.join(badges)})" if badges else ""

        lines.append(f"📘 *{course.display_title}*{badge_suffix}")
        announced_exams = [e for e in course.exams if e.is_announced]
        if announced_exams:
            for exam in announced_exams:
                avg_note = (
                    f" _(Sınıf Ort: {exam.class_average})_"
                    if exam.class_average
                    else ""
                )
                lines.append(f"  • {exam.display_label}: *{exam.score}*{avg_note}")
        elif course.exams:
            lines.append("  • _Henüz açıklanan sınav notu yok_")
        else:
            lines.append("  • _Sınav detayı girilmemiş_")
        lines.append("")

    lines.append(f"🕒 Kontrol: {_now_tr_str()}")
    return "\n".join(lines).strip()


def format_changes_message(changes: list[GradeChange]) -> str:
    """Yeni açıklanan veya güncellenen notlar için WhatsApp/Telegram bildirim metni oluşturur."""
    has_new = any(
        c.kind
        in {ChangeKind.NEW_EXAM, ChangeKind.NEW_LETTER_GRADE, ChangeKind.NEW_AVERAGE}
        for c in changes
    )
    header = (
        "🚨 *YENİ SINAV SONUCU AÇIKLANDI!*"
        if has_new
        else "🔄 *SINAV SONUCU GÜNCELLENDİ!*"
    )

    grouped: OrderedDict[str, list[GradeChange]] = OrderedDict()
    for change in changes:
        grouped.setdefault(change.course_title, []).append(change)

    lines: list[str] = [header, ""]

    for course_title, course_changes in grouped.items():
        lines.append(f"📘 *{course_title}*")
        latest_letter = ""
        latest_avg = ""

        for ch in course_changes:
            if ch.course_letter_grade:
                latest_letter = ch.course_letter_grade
            if ch.course_average:
                latest_avg = ch.course_average

            if ch.kind == ChangeKind.NEW_EXAM:
                lines.append(f"  ✅ {ch.field_label}: *{ch.new_value}*")
                if ch.class_average:
                    lines.append(f"  📊 Sınıf Ortalaması: {ch.class_average}")
            elif ch.kind == ChangeKind.UPDATED_EXAM:
                lines.append(
                    f"  ✏️ {ch.field_label}: {ch.old_value} ➡️ *{ch.new_value}*"
                )
                if ch.class_average:
                    lines.append(f"  📊 Sınıf Ortalaması: {ch.class_average}")
            elif ch.kind == ChangeKind.NEW_LETTER_GRADE:
                lines.append(f"  🏅 Harf Notu Açıklandı: *{ch.new_value}*")
            elif ch.kind == ChangeKind.UPDATED_LETTER_GRADE:
                lines.append(
                    f"  🏅 Harf Notu Değişti: {ch.old_value} ➡️ *{ch.new_value}*"
                )
            elif ch.kind == ChangeKind.NEW_AVERAGE:
                lines.append(f"  📈 Başarı Ortalaması: *{ch.new_value}*")
            elif ch.kind == ChangeKind.UPDATED_AVERAGE:
                lines.append(
                    f"  📈 Başarı Ortalaması: {ch.old_value} ➡️ *{ch.new_value}*"
                )

        printed_letter = any(
            c.kind in {ChangeKind.NEW_LETTER_GRADE, ChangeKind.UPDATED_LETTER_GRADE}
            for c in course_changes
        )
        if not printed_letter and (latest_letter or latest_avg):
            summary_bits = []
            if latest_letter:
                summary_bits.append(f"Harf: *{latest_letter}*")
            if latest_avg:
                summary_bits.append(f"Ort: *{latest_avg}*")
            lines.append(f"  ℹ️ {' | '.join(summary_bits)}")

        lines.append("")

    lines.append(f"🕒 {_now_tr_str()}")
    return "\n".join(lines).strip()


class MultiChannelNotifier:
    """WhatsApp (GREEN-API / CallMeBot) ve Telegram üzerinden eşzamanlı bildirim gönderir."""

    CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"
    TELEGRAM_API_BASE = "https://api.telegram.org"

    def __init__(
        self, config: BotConfig, session: requests.Session | None = None
    ) -> None:
        self.config = config
        self._http = session or requests.Session()

    def send(self, whatsapp_formatted_message: str) -> None:
        """Aktif olan tüm kanallara mesajı iletir."""
        if not self.config.any_notifier_enabled:
            logger.warning(
                "🔕 Bildirim kanalı yapılandırılmamış; mesaj yalnızca yerel olarak işlendi."
            )
            return

        errors: list[str] = []
        active_count = 0

        if self.config.green_api_enabled:
            active_count += 1
            try:
                self.send_green_api_whatsapp(whatsapp_formatted_message)
                logger.info("📲 WhatsApp (GREEN-API) bildirimi başarıyla gönderildi.")
            except Exception as exc:
                logger.error("❌ WhatsApp (GREEN-API) gönderim hatası: %s", exc)
                errors.append(f"WhatsApp(GREEN-API): {exc}")

        if self.config.callmebot_enabled:
            active_count += 1
            try:
                self.send_callmebot_whatsapp(whatsapp_formatted_message)
                logger.info("📲 WhatsApp (CallMeBot) bildirimi başarıyla gönderildi.")
            except Exception as exc:
                logger.error("❌ WhatsApp (CallMeBot) gönderim hatası: %s", exc)
                errors.append(f"WhatsApp(CallMeBot): {exc}")

        if self.config.telegram_enabled:
            active_count += 1
            try:
                self.send_telegram(whatsapp_formatted_message)
                logger.info("✈️ Telegram bildirimi başarıyla gönderildi.")
            except Exception as exc:
                logger.error("❌ Telegram gönderim hatası: %s", exc)
                errors.append(f"Telegram: {exc}")

        if len(errors) == active_count and errors:
            raise NotificationError(
                "Hiçbir bildirim kanalına ulaşılamadı: " + " | ".join(errors)
            )

    def send_green_api_whatsapp(self, message: str) -> None:
        """GREEN-API ücretsiz Developer planı üzerinden WhatsApp mesajı gönderir."""
        base_urls = resolve_green_api_base_urls(
            self.config.green_api_instance_id,
            self.config.green_api_url,
        )
        chunks = split_message_chunks(message, max_length=3500)

        for idx, chunk in enumerate(chunks):
            if idx > 0:
                time.sleep(0.6)

            last_exc: Exception | None = None
            sent = False
            for base_url in base_urls:
                endpoint = (
                    f"{base_url}/waInstance{self.config.green_api_instance_id}"
                    f"/sendMessage/{self.config.green_api_token}"
                )
                try:
                    resp = self._http.post(
                        endpoint,
                        json={
                            "chatId": self.config.green_api_chat_id,
                            "message": chunk,
                        },
                        timeout=20,
                    )
                    if resp.status_code < 400:
                        sent = True
                        break
                    last_exc = NotificationError(
                        f"GREEN-API HTTP {resp.status_code}. Lütfen GREEN_API_INSTANCE_ID, "
                        "GREEN_API_TOKEN ve QR kod bağlantınızı kontrol edin."
                    )
                except requests.RequestException as exc:
                    last_exc = exc

            if not sent:
                raise NotificationError(
                    f"GREEN-API mesaj gönderimi başarısız: {last_exc}"
                )

    def send_callmebot_whatsapp(self, message: str) -> None:
        """CallMeBot ücretsiz WhatsApp API üzerinden mesaj gönderir."""
        chunks = split_message_chunks(message, max_length=1100)
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                time.sleep(1.8)

            resp = self._http.get(
                self.CALLMEBOT_URL,
                params={
                    "phone": self.config.callmebot_phone,
                    "text": chunk,
                    "apikey": self.config.callmebot_apikey,
                },
                timeout=20,
            )

            body_lower = (resp.text or "").lower()
            if resp.status_code >= 400 or "apikey is invalid" in body_lower:
                raise NotificationError(
                    f"CallMeBot API yanıt hatası (HTTP {resp.status_code}). "
                    "Lütfen WHATSAPP_PHONE (+905...) ve CALLMEBOT_APIKEY bilgilerinizi kontrol edin."
                )

    def send_telegram(self, whatsapp_formatted_message: str) -> None:
        """Resmi Telegram Bot API üzerinden mesaj gönderir."""
        url = f"{self.TELEGRAM_API_BASE}/bot{self.config.telegram_bot_token}/sendMessage"
        chunks = split_message_chunks(whatsapp_formatted_message, max_length=3500)
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                time.sleep(0.5)

            html_text = whatsapp_to_telegram_html(chunk)
            resp = self._http.post(
                url,
                json={
                    "chat_id": self.config.telegram_chat_id,
                    "text": html_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if resp.status_code >= 400:
                raise NotificationError(
                    f"Telegram API yanıt hatası (HTTP {resp.status_code}). "
                    "TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID değerlerini kontrol edin."
                )
