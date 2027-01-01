"""WhatsApp (Meta Cloud API Resmi Botu, GREEN-API, CallMeBot) ve Telegram Bot bildirim servisleri."""

from __future__ import annotations

import html
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from notbot.config import BotConfig, phone_to_digits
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
    """WhatsApp biçimlendirmesini (*kalın*, _eğik_, `kod`) güvenli Telegram HTML formatına çevirir."""
    escaped = html.escape(whatsapp_text)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", escaped)
    return escaped


def resolve_green_api_base_urls(instance_id: str, configured_url: str = "") -> list[str]:
    """GREEN-API örnek ID'sine (örn. 7103..., 7107...) göre küme URL'sini otomatik çözümler."""
    if configured_url:
        return [configured_url.rstrip("/")]

    urls: list[str] = []
    inst = instance_id.strip()
    if len(inst) >= 4 and inst[:4].isdigit() and inst.startswith("71"):
        urls.append(f"https://{inst[:4]}.api.greenapi.com")
    urls.append("https://api.green-api.com")
    return urls


def format_courses_list(snapshot: GradeSnapshot) -> str:
    """Derslerin mevcut sınav ve Harf Notu listesini okunaklı biçimde üretir."""
    if not snapshot.courses:
        return "ℹ️ Şu an Sınav Sonuçları ekranında listelenen ders bulunmuyor."

    lines: list[str] = []
    for course in snapshot.courses:
        badges: list[str] = []
        if course.letter_grade:
            badges.append(f"Harf Notu: *{course.letter_grade}*")
        if course.average:
            badges.append(f"Not: *{course.average}*")
        badge_suffix = f" — {' | '.join(badges)}" if badges else ""

        lines.append(f"📘 *{course.display_title}*{badge_suffix}")
        if course.exams:
            for exam in course.exams:
                if exam.is_announced:
                    avg_note = (
                        f" _(Sınıf Ort: {exam.class_average})_"
                        if exam.class_average
                        else ""
                    )
                    lines.append(f"  • {exam.display_label}: *{exam.score}*{avg_note}")
                else:
                    lines.append(
                        f"  • {exam.display_label}: _Sekme açık (Not girilmedi)_"
                    )
        elif not course.letter_grade and not course.average:
            lines.append("  • _Henüz sınav veya harf notu girilmemiş_")
        lines.append("")

    return "\n".join(lines).strip()


def format_initial_summary(snapshot: GradeSnapshot) -> str:
    """İlk çalıştırmada mevcut tüm ders ve harf notu durumlarını özetleyen mesaj üretir."""
    lines: list[str] = [
        "🎓 *İZÜ NotBot Başarıyla Kuruldu!*",
        "Mevcut ders ve harf notlarınız kaydedildi. Yeni bir sınav notu veya *Harf Notu* açıklandığında anında bildirim alacaksınız.",
        "",
        format_courses_list(snapshot),
        "",
        f"🕒 Kontrol: {_now_tr_str()}",
    ]
    return "\n".join(lines).strip()


def format_compact_template_param(changes_or_text: str) -> str:
    """Meta WhatsApp Şablon (Template) parametresi için tek satırlık temiz özet üretir."""
    cleaned = re.sub(r"[*_`]", "", changes_or_text)
    single_line = " | ".join(
        line.strip() for line in cleaned.splitlines() if line.strip()
    )
    return single_line[:900]


def format_changes_message(changes: list[GradeChange]) -> str:
    """Yeni açıklanan veya güncellenen sınav ve Harf Notları için bildirim metni oluşturur."""
    has_letter = any(
        c.kind in {ChangeKind.NEW_LETTER_GRADE, ChangeKind.UPDATED_LETTER_GRADE}
        for c in changes
    )
    has_exam_or_avg = any(
        c.kind
        in {
            ChangeKind.NEW_EXAM,
            ChangeKind.UPDATED_EXAM,
            ChangeKind.NEW_AVERAGE,
            ChangeKind.UPDATED_AVERAGE,
        }
        for c in changes
    )
    has_new = any(
        c.kind
        in {ChangeKind.NEW_EXAM, ChangeKind.NEW_LETTER_GRADE, ChangeKind.NEW_AVERAGE}
        for c in changes
    )

    has_only_slots = all(c.kind == ChangeKind.NEW_EXAM_SLOT for c in changes)

    if has_only_slots:
        header = "🆕 *YENİ SINAV SEKMESİ AÇILDI!*"
    elif has_letter and has_exam_or_avg:
        header = "🚨 *YENİ NOT VE HARF NOTU AÇIKLANDI!*"
    elif has_letter:
        header = (
            "🏅 *HARF NOTU AÇIKLANDI!*"
            if any(c.kind == ChangeKind.NEW_LETTER_GRADE for c in changes)
            else "🏅 *HARF NOTU GÜNCELLENDİ!*"
        )
    elif has_new:
        header = "🚨 *YENİ SINAV SONUCU AÇIKLANDI!*"
    else:
        header = "🔄 *SINAV SONUCU GÜNCELLENDİ!*"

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

            if ch.kind == ChangeKind.NEW_EXAM_SLOT:
                lines.append(
                    f"  🆕 {ch.field_label}: _Sekme açıldı (Not henüz girilmedi)_"
                )
            elif ch.kind == ChangeKind.NEW_EXAM:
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
                lines.append(f"  📈 Başarı Notu: *{ch.new_value}*")
            elif ch.kind == ChangeKind.UPDATED_AVERAGE:
                lines.append(
                    f"  📈 Başarı Notu: {ch.old_value} ➡️ *{ch.new_value}*"
                )

        printed_letter = any(
            c.kind in {ChangeKind.NEW_LETTER_GRADE, ChangeKind.UPDATED_LETTER_GRADE}
            for c in course_changes
        )
        printed_avg = any(
            c.kind in {ChangeKind.NEW_AVERAGE, ChangeKind.UPDATED_AVERAGE}
            for c in course_changes
        )
        summary_bits: list[str] = []
        if latest_letter and not printed_letter:
            summary_bits.append(f"Harf Notu: *{latest_letter}*")
        if latest_avg and not printed_avg:
            summary_bits.append(f"Not: *{latest_avg}*")
        if summary_bits:
            lines.append(f"  ℹ️ {' | '.join(summary_bits)}")

        lines.append("")

    lines.append(f"🕒 {_now_tr_str()}")
    return "\n".join(lines).strip()


class MultiChannelNotifier:
    """Meta WhatsApp Cloud API Resmi Botu, Telegram Botu ve yedek kanallardan bildirim gönderir."""

    META_GRAPH_BASE = "https://graph.facebook.com/v21.0"
    CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"
    TELEGRAM_API_BASE = "https://api.telegram.org"

    def __init__(
        self, config: BotConfig, session: requests.Session | None = None
    ) -> None:
        self.config = config
        self._http = session or requests.Session()

    def send(self, whatsapp_formatted_message: str) -> None:
        """Tekil çalışma modunda aktif olan tüm kanallara mesajı iletir."""
        if not self.config.any_notifier_enabled:
            logger.warning(
                "🔕 Bildirim kanalı yapılandırılmamış; mesaj yalnızca yerel olarak işlendi."
            )
            return

        errors: list[str] = []
        active_count = 0

        if self.config.meta_wa_single_enabled:
            active_count += 1
            try:
                self.send_meta_whatsapp_to(
                    self.config.meta_wa_recipient_phone,
                    whatsapp_formatted_message,
                )
                logger.info("📲 Resmi Meta WhatsApp Bot bildirimi başarıyla gönderildi.")
            except Exception as exc:
                logger.error("❌ Meta WhatsApp Bot gönderim hatası: %s", exc)
                errors.append(f"MetaWhatsApp: {exc}")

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
                self.send_telegram_to(
                    self.config.telegram_chat_id, whatsapp_formatted_message
                )
                logger.info("✈️ Telegram bildirimi başarıyla gönderildi.")
            except Exception as exc:
                logger.error("❌ Telegram gönderim hatası: %s", exc)
                errors.append(f"Telegram: {exc}")

        if len(errors) == active_count and errors:
            raise NotificationError(
                "Hiçbir bildirim kanalına ulaşılamadı: " + " | ".join(errors)
            )

    # -------------------------------------------------------------------------
    # Hedefli Gönderim Metotları (Çoklu Kullanıcı Botu + Tekil Mod Ortak Kullanır)
    # -------------------------------------------------------------------------

    def send_meta_whatsapp_to(
        self,
        recipient_phone: str,
        message: str,
        *,
        within_24h_window: bool = True,
    ) -> None:
        """Meta Resmi WhatsApp Cloud API üzerinden ayrı bot numarasından bildirim gönderir.

        24 saatlik pencere açıksa zengin serbest metin gönderir; pencere kapalıysa (veya
        Meta 131047 hatası döndürürse) otomatik olarak onaylı şablon (template) mesajına geçer.
        """
        to_digits = phone_to_digits(recipient_phone)
        if not to_digits:
            raise NotificationError("Geçersiz WhatsApp alıcı numarası.")

        url = f"{self.META_GRAPH_BASE}/{self.config.meta_wa_phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self.config.meta_wa_token}",
            "Content-Type": "application/json",
        }

        if not within_24h_window and self.config.meta_wa_template_name:
            self._send_meta_template(url, headers, to_digits, message)
            return

        chunks = split_message_chunks(message, max_length=3500)
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                time.sleep(0.5)

            resp = self._http.post(
                url,
                headers=headers,
                json={
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to_digits,
                    "type": "text",
                    "text": {"preview_url": False, "body": chunk},
                },
                timeout=20,
            )

            if resp.status_code < 400:
                continue

            # 24 saatlik müşteri etkileşim penceresi kapandıysa otomatik şablon (template) ile ilet!
            body_text = resp.text or ""
            if "131047" in body_text or "re-engagement" in body_text.lower():
                logger.info(
                    "ℹ️ WhatsApp 24s penceresi kapalı; şablon (template) mesajı ile bildirim düşürülüyor..."
                )
                self._send_meta_template(url, headers, to_digits, message)
                return

            raise NotificationError(
                f"Meta WhatsApp Cloud API hatası (HTTP {resp.status_code}): {body_text[:250]}"
            )

    def _send_meta_template(
        self,
        url: str,
        headers: dict[str, str],
        to_digits: str,
        full_message: str,
    ) -> None:
        """24 saatlik pencere dışında bildirim düşürmek için WhatsApp şablon mesajı yollar."""
        tpl_name = self.config.meta_wa_template_name or "hello_world"
        tpl_lang = (
            "en_US"
            if tpl_name == "hello_world"
            else (self.config.meta_wa_template_lang or "tr")
        )

        # 1) Özel bildirim şablonu tanımlıysa not özetini {{1}} parametresi olarak gönder
        if tpl_name != "hello_world":
            compact_summary = format_compact_template_param(full_message)
            resp = self._http.post(
                url,
                headers=headers,
                json={
                    "messaging_product": "whatsapp",
                    "to": to_digits,
                    "type": "template",
                    "template": {
                        "name": tpl_name,
                        "language": {"code": tpl_lang},
                        "components": [
                            {
                                "type": "body",
                                "parameters": [
                                    {"type": "text", "text": compact_summary}
                                ],
                            }
                        ],
                    },
                },
                timeout=20,
            )
            if resp.status_code < 400:
                return

        # 2) Yedek: Parametresiz şablon (örn. hello_world veya sabit uyarılı şablon)
        resp_fallback = self._http.post(
            url,
            headers=headers,
            json={
                "messaging_product": "whatsapp",
                "to": to_digits,
                "type": "template",
                "template": {
                    "name": tpl_name,
                    "language": {"code": tpl_lang},
                },
            },
            timeout=20,
        )
        if resp_fallback.status_code >= 400:
            raise NotificationError(
                f"Meta WhatsApp şablon gönderimi başarısız (HTTP {resp_fallback.status_code})."
            )

    def send_telegram_to(self, chat_id: str, whatsapp_formatted_message: str) -> None:
        """Belirtilen Telegram chat_id adresine bildirim gönderir."""
        url = (
            f"{self.TELEGRAM_API_BASE}/bot{self.config.telegram_bot_token}/sendMessage"
        )
        chunks = split_message_chunks(whatsapp_formatted_message, max_length=3500)
        for idx, chunk in enumerate(chunks):
            if idx > 0:
                time.sleep(0.4)

            html_text = whatsapp_to_telegram_html(chunk)
            resp = self._http.post(
                url,
                json={
                    "chat_id": str(chat_id),
                    "text": html_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            if resp.status_code >= 400:
                raise NotificationError(
                    f"Telegram API yanıt hatası (HTTP {resp.status_code})."
                )

    def send_telegram(self, whatsapp_formatted_message: str) -> None:
        self.send_telegram_to(self.config.telegram_chat_id, whatsapp_formatted_message)

    def delete_telegram_message(self, chat_id: str, message_id: int) -> None:
        """Kullanıcının şifre yazdığı mesajı güvenlik için sohbet ekranından otomatik siler."""
        if not self.config.telegram_bot_token:
            return
        url = f"{self.TELEGRAM_API_BASE}/bot{self.config.telegram_bot_token}/deleteMessage"
        try:
            self._http.post(
                url,
                json={"chat_id": str(chat_id), "message_id": int(message_id)},
                timeout=10,
            )
        except Exception:
            pass

    def send_green_api_whatsapp(self, message: str) -> None:
        """GREEN-API üzerinden WhatsApp mesajı gönderir."""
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
                        f"GREEN-API HTTP {resp.status_code}."
                    )
                except requests.RequestException as exc:
                    last_exc = exc

            if not sent:
                raise NotificationError(
                    f"GREEN-API mesaj gönderimi başarısız: {last_exc}"
                )

    def send_callmebot_whatsapp(self, message: str) -> None:
        """CallMeBot üzerinden WhatsApp mesajı gönderir."""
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
                    f"CallMeBot API yanıt hatası (HTTP {resp.status_code})."
                )
