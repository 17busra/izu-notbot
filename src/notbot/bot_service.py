"""Etkileşimli Kayıt & Bildirim Botu (Meta Resmi WhatsApp Botu + Telegram Botu).

Kullanıcı deneyimi:
1. Öğrenci bota (WhatsApp veya Telegram üzerinden) Kampüs e-postasını ve şifresini yazar
   (tek mesajda `ad.soyad@std.izu.edu.tr Sifre123` veya adım adım önce e-posta sonra şifre).
2. Bot şifreyi doğrular, mevcut ders ve Harf Notlarını çeker, şifreyi AES-256-GCM kasasına kaydeder:
   "✅ Tamam, kaydınız oluşturuldu! Sınav notunuz veya Harf Notunuz girildiğinde size anında atacağım."
3. Arka planda her 5 dakikada bir tüm kayıtlı öğrencilerin notlarını ve Harf Notlarını kontrol eder;
   yeni not veya harf notu girildiğinde bizzat Bot hesabından gerçek sesli bildirim gönderir.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from notbot.config import BotConfig
from notbot.diff import diff_snapshots, merge_snapshots
from notbot.models import GradeSnapshot
from notbot.notifier import (
    MultiChannelNotifier,
    format_changes_message,
    format_courses_list,
)
from notbot.parsers import tr_ascii_fold
from notbot.scraper import AuthenticationError, KampusSession
from notbot.vault import EncryptedUserVault, RegisteredUser

logger = logging.getLogger("notbot.bot_service")

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

WELCOME_MESSAGE = (
    "🎓 *İZÜ NotBot'a Hoş Geldiniz!*\n\n"
    "Kampüs sınav sonuçlarınız ve *Harf Notlarınız* girildiği anda size otomatik bildirim "
    "göndermem için hesabınızı hemen bağlayabilirsiniz.\n\n"
    "📝 *Kayıt Olmak İçin:*\n"
    "Kampüs e-posta adresinizi ve şifrenizi aralarında boşluk bırakarak gönderin:\n"
    "`ad.soyad@std.izu.edu.tr KampusSifreniz`\n"
    "_(Veya önce sadece e-posta adresinizi yazın, ardından şifrenizi soracağım.)_\n\n"
    "📌 *Komutlar:*\n"
    "• `notlarım` — Mevcut sınav ve harf notlarınızı anında getirir\n"
    "• `durum` — Kayıt ve son kontrol durumunuzu gösterir\n"
    "• `iptal` — Kaydınızı ve şifrenizi sistemden tamamen siler"
)


def mask_email(email: str) -> str:
    """E-posta adresini gizlilik için maskeler (örn. bu***@std.izu.edu.tr)."""
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


def parse_registration_input(text: str) -> tuple[str, str] | tuple[str, None] | None:
    """Kullanıcı mesajından (e-posta, şifre) veya tek başına (e-posta, None) bilgisini ayıklar."""
    cleaned = text.strip()
    if not cleaned:
        return None

    # Baştaki /kayit veya kayit komutunu temizle
    for prefix in ("/kayit", "/kayıt", "kayit ", "kayıt "):
        if cleaned.lower().startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
            break

    if not cleaned:
        return None

    # Satır veya boşlukla ayrılmış parçaları incele
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    if len(lines) == 2 and EMAIL_REGEX.match(lines[0]):
        return lines[0], lines[1]

    parts = cleaned.split(maxsplit=1)
    first_token = parts[0].strip()
    if EMAIL_REGEX.match(first_token):
        if len(parts) == 2 and parts[1].strip():
            return first_token, parts[1].strip()
        return first_token, None

    return None


def _default_grade_fetcher(
    base_config: BotConfig, email: str, password: str
) -> GradeSnapshot:
    user_cfg = base_config.for_user_credentials(email, password)
    with KampusSession(user_cfg) as session:
        return session.fetch_grades()


class InteractiveNotBotService:
    """Hem sohbet komutlarını hem de 5 dakikalık çoklu kullanıcı taramasını yönetir."""

    PENDING_EMAIL_TTL_SECONDS = 600.0

    def __init__(
        self,
        config: BotConfig,
        vault: EncryptedUserVault,
        notifier: MultiChannelNotifier,
        *,
        grade_fetcher: Callable[[BotConfig, str, str], GradeSnapshot] | None = None,
    ) -> None:
        self.config = config
        self.vault = vault
        self.notifier = notifier
        self._fetch_grades = grade_fetcher or _default_grade_fetcher
        # Tek seferde 1 Chromium çalıştırarak RAM'i korur ve okul sunucusunu yormaz
        self._scraper_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        # user_id -> (email, timestamp)
        self._pending_emails: dict[str, tuple[str, float]] = {}

    def _reply(
        self,
        platform: str,
        recipient_id: str,
        message: str,
        *,
        within_24h_window: bool = True,
    ) -> None:
        if platform == "whatsapp":
            self.notifier.send_meta_whatsapp_to(
                recipient_id,
                message,
                within_24h_window=within_24h_window,
            )
        elif platform == "telegram":
            self.notifier.send_telegram_to(recipient_id, message)
        else:
            raise ValueError(f"Bilinmeyen platform: {platform}")

    def _set_pending_email(self, user_id: str, email: str) -> None:
        with self._pending_lock:
            self._pending_emails[user_id] = (email, time.monotonic())

    def _pop_pending_email(self, user_id: str) -> str | None:
        with self._pending_lock:
            entry = self._pending_emails.pop(user_id, None)
            if entry is None:
                return None
            email, ts = entry
            if (time.monotonic() - ts) > self.PENDING_EMAIL_TTL_SECONDS:
                return None
            return email

    def handle_incoming_message(
        self,
        *,
        platform: str,
        recipient_id: str,
        text: str,
        message_id: int | None = None,
    ) -> None:
        """WhatsApp veya Telegram'dan kullanıcı mesajı geldiğinde çalıştırılır."""
        user_id = f"{platform}:{recipient_id}"
        self.vault.touch_user_message_time(user_id)

        raw_text = (text or "").strip()
        if not raw_text:
            return

        folded = tr_ascii_fold(raw_text)

        # 1) İptal / Kayıt Silme Komutu
        if folded in {"/iptal", "iptal", "/sil", "sil", "cikis", "/cikis", "durdur"}:
            self._pop_pending_email(user_id)
            removed = self.vault.remove_user(user_id)
            if removed:
                self._reply(
                    platform,
                    recipient_id,
                    "🗑️ *Kaydınız silindi.*\nKampüs e-posta ve şifre bilgileriniz şifreli kasadan tamamen kaldırıldı.",
                )
            else:
                self._reply(
                    platform,
                    recipient_id,
                    "ℹ️ Sistemde aktif bir kaydınız bulunmuyor.",
                )
            return

        # 2) Karşılama / Yardım Komutu
        if folded in {
            "/start",
            "start",
            "merhaba",
            "selam",
            "yardim",
            "/yardim",
            "/help",
            "help",
        }:
            self._pop_pending_email(user_id)
            self._reply(platform, recipient_id, WELCOME_MESSAGE)
            return

        # 3) Durum Sorgulama Komutu
        if folded in {"/durum", "durum", "status", "/status"}:
            existing = self.vault.get_user(user_id)
            if existing is None:
                self._reply(
                    platform,
                    recipient_id,
                    "ℹ️ Henüz kayıtlı bir Kampüs hesabınız yok.\n\n" + WELCOME_MESSAGE,
                )
                return

            last_chk = "Henüz yapılmadı"
            if existing.last_checked_at:
                try:
                    dt = datetime.fromisoformat(existing.last_checked_at).astimezone(
                        ISTANBUL_TZ
                    )
                    last_chk = dt.strftime("%d.%m.%Y %H:%M")
                except ValueError:
                    last_chk = existing.last_checked_at

            status_label = (
                "⚠️ Duraklatıldı (Şifre hatası - yeniden kayıt olun)"
                if existing.paused_due_to_auth
                else "✅ Aktif (Her 5 dakikada bir kontrol ediliyor)"
            )
            self._reply(
                platform,
                recipient_id,
                f"📊 *İZÜ NotBot Kayıt Durumunuz*\n\n"
                f"• Hesap: `{mask_email(existing.izu_email)}`\n"
                f"• Durum: {status_label}\n"
                f"• Son Kontrol: {last_chk}",
            )
            return

        # 4) Anlık "Notlarım" / "Tüm" Sorgulama Komutu
        if folded in {
            "/notlar",
            "/notlarim",
            "notlar",
            "notlarim",
            "not",
            "harf notu",
            "kontrol",
            "/kontrol",
            "tum",
            "tumu",
            "/tum",
        }:
            existing = self.vault.get_user(user_id)
            if existing is None:
                self._reply(
                    platform,
                    recipient_id,
                    "ℹ️ Önce Kampüs hesabınızı kaydetmeniz gerekiyor.\n\n"
                    "Lütfen e-posta ve şifrenizi gönderin:\n`ad.soyad@std.izu.edu.tr Sifreniz`",
                )
                return

            self._reply(
                platform,
                recipient_id,
                "🔎 Kampüs'e bağlanılıp güncel sınav ve *Harf Notlarınız* kontrol ediliyor...",
            )
            self._refresh_and_reply_current_grades(existing)
            return

        # 5) İki adımlı kayıtta şifre bekleniyorsa (ve kullanıcı yeni bir e-posta yazmadıysa)
        parsed = parse_registration_input(raw_text)
        pending_email = self._pop_pending_email(user_id)

        if pending_email and parsed is None:
            # Kullanıcı beklenen şifreyi gönderdi!
            if platform == "telegram" and message_id is not None:
                self.notifier.delete_telegram_message(recipient_id, message_id)
            self._register_user(
                platform=platform,
                recipient_id=recipient_id,
                email=pending_email,
                password=raw_text,
            )
            return

        # 6) Tek mesajda E-posta + Şifre VEYA 1. Adım Sadece E-posta
        if parsed is not None:
            email, password = parsed
            if password is None:
                self._set_pending_email(user_id, email)
                self._reply(
                    platform,
                    recipient_id,
                    f"📧 E-posta adresiniz alındı (`{email}`).\n"
                    "🔑 Şimdi lütfen *Kampüs şifrenizi* yazıp gönderin:",
                )
                return

            if platform == "telegram" and message_id is not None:
                self.notifier.delete_telegram_message(recipient_id, message_id)

            self._register_user(
                platform=platform,
                recipient_id=recipient_id,
                email=email,
                password=password,
            )
            return

        # 7) "/kayit" tek başına yazıldıysa rehber göster
        if folded in {"/kayit", "kayit"}:
            self._reply(
                platform,
                recipient_id,
                "📧 Lütfen Kampüs e-posta adresinizi yazın (örn. `ad.soyad@std.izu.edu.tr`):",
            )
            return

        # Anlaşılamayan mesajlarda nazik yönlendirme
        existing = self.vault.get_user(user_id)
        if existing is None:
            self._reply(platform, recipient_id, WELCOME_MESSAGE)
        else:
            self._reply(
                platform,
                recipient_id,
                "💡 Kaydınız aktif! Güncel notlarınızı görmek için `notlarım`, "
                "durum için `durum`, kaydı silmek için `iptal` yazabilirsiniz.",
            )

    def _register_user(
        self,
        *,
        platform: str,
        recipient_id: str,
        email: str,
        password: str,
    ) -> None:
        user_id = f"{platform}:{recipient_id}"
        self._reply(
            platform,
            recipient_id,
            "⏳ Bilgileriniz alındı, Kampüs İZÜ hesabınıza bağlanılıp doğrulanıyor (yaklaşık 10-15 sn)...",
        )

        try:
            with self._scraper_lock:
                snapshot = self._fetch_grades(self.config, email, password)
        except AuthenticationError:
            self._reply(
                platform,
                recipient_id,
                "❌ *Kampüs girişi başarısız oldu!*\n\n"
                "E-posta adresiniz veya şifreniz hatalı görünüyor. Lütfen bilgilerinizi kontrol edip tekrar gönderin.",
            )
            return
        except Exception as exc:
            logger.warning("Kayıt sırasında geçici Kampüs hatası: %s", exc)
            self._reply(
                platform,
                recipient_id,
                "⚠️ Şu an Kampüs İZÜ sunucusuna bağlanırken geçici bir yoğunluk oluştu. "
                "Lütfen 1-2 dakika sonra tekrar deneyin.",
            )
            return

        now_iso = datetime.now(timezone.utc).isoformat()
        user = RegisteredUser(
            user_id=user_id,
            platform=platform,
            recipient_id=recipient_id,
            izu_email=email,
            izu_password=password,
            registered_at=now_iso,
            last_checked_at=now_iso,
            last_user_message_at=now_iso,
            consecutive_auth_failures=0,
            paused_due_to_auth=False,
            snapshot=snapshot,
        )
        self.vault.upsert_user(user)

        courses_block = format_courses_list(snapshot)
        confirmation = (
            "✅ *Tamam, kaydınız oluşturuldu!*\n"
            "Yeni bir sınav notunuz veya *Harf Notunuz* girildiğinde ya da güncellendiğinde "
            "size anında bildirim olarak atacağım.\n\n"
            "📚 *Şu Anki Ders ve Harf Notlarınız:*\n"
            f"{courses_block}\n\n"
            "💡 _İstediğiniz an `notlarım` yazarak anlık kontrol yapabilir, `iptal` yazarak kaydınızı silebilirsiniz._"
        )
        self._reply(platform, recipient_id, confirmation)
        logger.info(
            "🎉 Yeni kullanıcı başarıyla kaydoldu (%s, %d ders takibe alındı).",
            platform,
            len(snapshot.courses),
        )

    def _refresh_and_reply_current_grades(self, user: RegisteredUser) -> None:
        try:
            with self._scraper_lock:
                current = self._fetch_grades(
                    self.config, user.izu_email, user.izu_password
                )
        except AuthenticationError:
            self._reply(
                user.platform,
                user.recipient_id,
                "❌ Kampüs girişiniz başarısız oldu (şifreniz değişmiş olabilir). "
                "Lütfen güncel e-posta ve şifrenizi tekrar gönderin.",
            )
            return
        except Exception:
            self._reply(
                user.platform,
                user.recipient_id,
                "⚠️ Kampüs sunucusu şu an yanıt vermedi, birazdan arka planda otomatik tekrar denenecek.",
            )
            return

        merged = merge_snapshots(user.snapshot, current)
        user.snapshot = merged
        user.last_checked_at = datetime.now(timezone.utc).isoformat()
        user.consecutive_auth_failures = 0
        user.paused_due_to_auth = False
        self.vault.upsert_user(user)

        now_str = datetime.now(ISTANBUL_TZ).strftime("%d.%m.%Y %H:%M")
        self._reply(
            user.platform,
            user.recipient_id,
            f"📋 *Güncel Sınav ve Harf Notlarınız*\n\n"
            f"{format_courses_list(merged)}\n\n"
            f"🕒 Kontrol: {now_str}",
        )

    def check_all_registered_users(self) -> int:
        """Kayıtlı tüm aktif kullanıcıları sırayla kontrol eder ve değişiklik varsa bildirim yollar."""
        users = self.vault.list_active_users()
        if not users:
            return 0

        logger.info("🔄 %d kayıtlı kullanıcının Kampüs notları kontrol ediliyor...", len(users))
        total_notifications = 0

        for user in users:
            try:
                with self._scraper_lock:
                    current = self._fetch_grades(
                        self.config, user.izu_email, user.izu_password
                    )

                now_iso = datetime.now(timezone.utc).isoformat()
                if user.snapshot is not None and user.snapshot.courses and not current.courses:
                    # Geçici boş tablo döndüyse eski hafızayı ezme
                    continue

                if user.snapshot is None:
                    user.snapshot = current
                    user.last_checked_at = now_iso
                    self.vault.upsert_user(user)
                    continue

                changes = diff_snapshots(user.snapshot, current)
                merged = merge_snapshots(user.snapshot, current)
                user.last_checked_at = now_iso
                user.consecutive_auth_failures = 0

                if changes:
                    alert_msg = format_changes_message(changes)
                    self._reply(
                        user.platform,
                        user.recipient_id,
                        alert_msg,
                        within_24h_window=user.is_within_24h_window(),
                    )
                    total_notifications += 1
                    logger.info(
                        "🔔 Kullanıcıya (%s) %d yeni not/harf notu bildirimi iletildi!",
                        user.platform,
                        len(changes),
                    )

                user.snapshot = merged
                self.vault.upsert_user(user)

            except AuthenticationError:
                user.consecutive_auth_failures += 1
                if user.consecutive_auth_failures >= 2:
                    user.paused_due_to_auth = True
                    try:
                        self._reply(
                            user.platform,
                            user.recipient_id,
                            "⚠️ *Kampüs Giriş Uyarısı*\n\n"
                            "Kampüs şifreniz değiştiği veya hatalı olduğu için otomatik kontrolünüz "
                            "hesabınızın kilitlenmemesi adına duraklatıldı. Devam etmek için lütfen "
                            "güncel e-posta ve şifrenizi bota tekrar gönderin.",
                            within_24h_window=user.is_within_24h_window(),
                        )
                    except Exception:
                        pass
                self.vault.upsert_user(user)
            except Exception as exc:
                logger.warning("Kullanıcı kontrolünde geçici hata: %s", exc)

            # Okul sunucusunu yormamak için kullanıcılar arası kısa bekleme
            time.sleep(1.5)

        return total_notifications
