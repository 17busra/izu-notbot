"""Sunucusuz (Vercel 0 TL) Webhook İşleyici + GitHub Actions Çoklu Kullanıcı Kasa Tarayıcısı.

Mimari:
1. Vercel (Kredi kartsız, 0 TL, asla uyumaz): WhatsApp ve Telegram'dan gelen mesajları
   0.2 saniyede karşılar, şifreli GitHub Gist kasasını günceller ve anında GitHub Actions
   `workflow_dispatch` tetikler.
2. `cron-job.org` (Kredi kartsız, 0 TL): Her 5 dakikada bir `/api/cron` adresini çağırarak
   GitHub'ın geciken dahili zamanlayıcısı yerine dakikası dakikasına 5 dakikalık tarama başlatır.
3. GitHub Actions (`python main.py --check-vault`): Şifreli kasadaki yeni kayıt doğrulamalarını,
   anlık `notlarım` isteklerini ve tüm kullanıcıların 5 dakikalık sınav + Harf Notu kontrollerini
   7 GB RAM'li ücretsiz bulut sunucusunda çalıştırıp bildirimleri gönderir.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from notbot.bot_service import (
    WELCOME_MESSAGE,
    mask_email,
    parse_registration_input,
)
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

logger = logging.getLogger("notbot.serverless")
ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")


def trigger_github_workflow_dispatch(
    *,
    force_reply_user: str = "",
    github_repo: str = "17busra/izu-notbot",
    workflow_file: str = "grade_checker.yml",
    ref: str = "main",
    github_token: str = "",
    http_session: requests.Session | None = None,
) -> bool:
    """GitHub Actions iş akışını API üzerinden anında tetikler."""
    token = (
        github_token
        or os.getenv("GITHUB_DISPATCH_TOKEN", "").strip()
        or os.getenv("GIST_TOKEN", "").strip()
    )
    repo = os.getenv("GITHUB_REPO", github_repo).strip() or github_repo
    if not token or not repo:
        logger.warning("GITHUB_DISPATCH_TOKEN tanımlı değil; iş akışı tetiklenemedi.")
        return False

    sess = http_session or requests.Session()
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_file}/dispatches"
    body: dict[str, object] = {"ref": ref}
    if force_reply_user:
        body["inputs"] = {"force_reply_user": force_reply_user}
    try:
        resp = sess.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            json=body,
            timeout=12,
        )
        # Eğer iş akışı henüz inputs kabul etmiyorsa inputs olmadan yedek çağrı yap
        if resp.status_code == 422 and force_reply_user:
            resp = sess.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"ref": ref},
                timeout=12,
            )
        return resp.status_code in {200, 201, 204}
    except Exception as exc:
        logger.warning("GitHub workflow_dispatch hatası: %s", exc)
        return False


def handle_serverless_chat_message(
    *,
    config: BotConfig,
    vault: EncryptedUserVault,
    notifier: MultiChannelNotifier,
    platform: str,
    recipient_id: str,
    text: str,
    message_id: int | None = None,
    dispatch_fn: Callable[..., bool] = trigger_github_workflow_dispatch,
) -> None:
    """Vercel sunucusuz fonksiyonunda WhatsApp veya Telegram mesajını milisaniyeler içinde işler."""
    # Her istekte bulut Gist'ten güncel şifreli kasayı çek
    vault.load()

    def _reply(msg: str) -> None:
        if platform == "whatsapp":
            notifier.send_meta_whatsapp_to(recipient_id, msg, within_24h_window=True)
        else:
            notifier.send_telegram_to(recipient_id, msg)

    user_id = f"{platform}:{recipient_id}"
    vault.touch_user_message_time(user_id)

    raw_text = (text or "").strip()
    if not raw_text:
        return

    folded = tr_ascii_fold(raw_text)

    # 1) İptal / Sil
    if folded in {"/iptal", "iptal", "/sil", "sil", "cikis", "/cikis", "durdur"}:
        vault.pop_pending_email(user_id)
        if vault.remove_user(user_id):
            _reply(
                "🗑️ *Kaydınız silindi.*\nKampüs e-posta ve şifre bilgileriniz şifreli kasadan tamamen kaldırıldı."
            )
        else:
            _reply("ℹ️ Sistemde aktif bir kaydınız bulunmuyor.")
        return

    # 2) Karşılama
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
        vault.pop_pending_email(user_id)
        _reply(WELCOME_MESSAGE)
        return

    # 3) Durum
    if folded in {"/durum", "durum", "status", "/status"}:
        existing = vault.get_user(user_id)
        if existing is None:
            _reply("ℹ️ Henüz kayıtlı bir Kampüs hesabınız yok.\n\n" + WELCOME_MESSAGE)
            return

        last_chk = "Doğrulanıyor..."
        if existing.last_checked_at:
            try:
                dt = datetime.fromisoformat(existing.last_checked_at).astimezone(
                    ISTANBUL_TZ
                )
                last_chk = dt.strftime("%d.%m.%Y %H:%M")
            except ValueError:
                last_chk = existing.last_checked_at

        status_label = (
            "⚠️ Duraklatıldı (Şifre hatası - yeniden e-posta ve şifrenizi gönderin)"
            if existing.paused_due_to_auth
            else "✅ Aktif (Her 5 dakikada bir kontrol ediliyor)"
        )
        _reply(
            f"📊 *İZÜ NotBot Kayıt Durumunuz*\n\n"
            f"• Hesap: `{mask_email(existing.izu_email)}`\n"
            f"• Durum: {status_label}\n"
            f"• Son Kontrol: {last_chk}"
        )
        return

    # 4A) Anında Kayıtlı Tabloyu Göster ("Notlarım" / "Tüm" -> 0.3 saniyede cevap!)
    if folded in {
        "/notlar",
        "/notlarim",
        "notlar",
        "notlarim",
        "not",
        "harf notu",
        "tum",
        "tumu",
        "/tum",
    }:
        existing = vault.get_user(user_id)
        if existing is None:
            _reply(
                "ℹ️ Önce Kampüs hesabınızı kaydetmeniz gerekiyor.\n\n"
                "Lütfen e-posta ve şifrenizi gönderin:\n`ad.soyad@std.izu.edu.tr Sifreniz`"
            )
            return

        if existing.snapshot is not None and existing.snapshot.courses:
            last_chk = "Az önce"
            if existing.last_checked_at:
                try:
                    dt = datetime.fromisoformat(existing.last_checked_at).astimezone(
                        ISTANBUL_TZ
                    )
                    last_chk = dt.strftime("%d.%m.%Y %H:%M")
                except ValueError:
                    last_chk = existing.last_checked_at
            _reply(
                f"📋 *Güncel Sınav ve Harf Notlarınız*\n\n"
                f"{format_courses_list(existing.snapshot)}\n\n"
                f"🕒 Son Kontrol: {last_chk}\n"
                f"💡 _Şu saniye canlı tarama başlatmak isterseniz `yenile` yazabilirsiniz._"
            )
            return

        # Henüz hiç snapshot çekilmediyse canlı kontrol tetikle
        existing.pending_action = "refresh"
        existing.paused_due_to_auth = False
        vault.upsert_user(existing)
        try:
            dispatch_fn(force_reply_user=user_id)
        except TypeError:
            dispatch_fn()
        _reply(
            "🔎 Kampüs İZÜ'ye bağlanılıp güncel sınav ve *Harf Notlarınız* çekiliyor (yaklaşık 20-30 sn)..."
        )
        return

    # 4B) Canlı Anlık Yenileme İsteği ("yenile" / "kontrol")
    if folded in {"kontrol", "/kontrol", "yenile", "/yenile"}:
        existing = vault.get_user(user_id)
        if existing is None:
            _reply(
                "ℹ️ Önce Kampüs hesabınızı kaydetmeniz gerekiyor.\n\n"
                "Lütfen e-posta ve şifrenizi gönderin:\n`ad.soyad@std.izu.edu.tr Sifreniz`"
            )
            return

        existing.pending_action = "refresh"
        existing.paused_due_to_auth = False
        vault.upsert_user(existing)
        try:
            dispatch_fn(force_reply_user=user_id)
        except TypeError:
            dispatch_fn()
        _reply(
            "🔄 Kampüs İZÜ'ye canlı bağlanılıp tablonuz yenileniyor (yaklaşık 25-30 sn içinde gelecek)..."
        )
        return

    # 5) Kayıt Adımları (İki adımlı veya Tek mesajda E-posta + Şifre)
    parsed = parse_registration_input(raw_text)
    pending_email = vault.pop_pending_email(user_id)

    email_to_save: str | None = None
    password_to_save: str | None = None

    if pending_email and parsed is None:
        email_to_save = pending_email
        password_to_save = raw_text
    elif parsed is not None:
        em, pw = parsed
        if pw is None:
            vault.set_pending_email(user_id, em)
            _reply(
                f"📧 E-posta adresiniz alındı (`{em}`).\n"
                "🔑 Şimdi lütfen *Kampüs şifrenizi* yazıp gönderin:"
            )
            return
        email_to_save = em
        password_to_save = pw

    if email_to_save and password_to_save:
        if platform == "telegram" and message_id is not None:
            notifier.delete_telegram_message(recipient_id, message_id)

        now_iso = datetime.now(timezone.utc).isoformat()
        user = RegisteredUser(
            user_id=user_id,
            platform=platform,
            recipient_id=recipient_id,
            izu_email=email_to_save,
            izu_password=password_to_save,
            registered_at=now_iso,
            last_user_message_at=now_iso,
            pending_action="verify",
        )
        vault.upsert_user(user)
        dispatch_fn()
        _reply(
            "⏳ Bilgileriniz şifrelenerek alındı! Kampüs İZÜ hesabınıza bağlanılıp doğrulanıyor "
            "(yaklaşık 30 saniye içinde onay mesajınız ve mevcut notlarınız gelecek)..."
        )
        return

    if folded in {"/kayit", "kayit"}:
        _reply("📧 Lütfen Kampüs e-posta adresinizi yazın (örn. `ad.soyad@std.izu.edu.tr`):")
        return

    existing = vault.get_user(user_id)
    if existing is None:
        _reply(WELCOME_MESSAGE)
    else:
        _reply(
            "💡 Kaydınız aktif! Güncel notlarınızı görmek için `notlarım`, "
            "durum için `durum`, kaydı silmek için `iptal` yazabilirsiniz."
        )


def _default_fetcher(cfg: BotConfig, email: str, password: str) -> GradeSnapshot:
    user_cfg = cfg.for_user_credentials(email, password)
    with KampusSession(user_cfg) as session:
        return session.fetch_grades()


def run_vault_check_cycle(
    config: BotConfig,
    *,
    notifier: MultiChannelNotifier | None = None,
    grade_fetcher: Callable[[BotConfig, str, str], GradeSnapshot] | None = None,
) -> int:
    """GitHub Actions üzerinde şifreli kasadaki tüm kullanıcıları kontrol eder ve bildirim gönderir."""
    fetcher = grade_fetcher or _default_fetcher
    vault = EncryptedUserVault(
        config.vault_file_path,
        config.effective_vault_secret,
        gist_id=config.gist_id,
        gist_token=config.gist_token,
    )
    vault.load()
    active_notifier = notifier or MultiChannelNotifier(config)

    users = vault.list_active_users()
    if not users:
        logger.info("ℹ️ Şifreli kasada henüz kayıtlı aktif kullanıcı bulunmuyor.")
        return 0

    logger.info("🔄 Kasadaki %d aktif kullanıcı için Kampüs kontrolü başlatıldı...", len(users))
    notifications_sent = 0

    def _send_to_user(u: RegisteredUser, msg: str) -> None:
        if u.platform == "whatsapp":
            active_notifier.send_meta_whatsapp_to(
                u.recipient_id, msg, within_24h_window=u.is_within_24h_window()
            )
        else:
            active_notifier.send_telegram_to(u.recipient_id, msg)

    force_reply_user = os.getenv("FORCE_REPLY_USER", "").strip()

    for user in users:
        action = user.pending_action
        if not action and force_reply_user and user.user_id == force_reply_user:
            action = "refresh"
        try:
            current = fetcher(config, user.izu_email, user.izu_password)
            now_iso = datetime.now(timezone.utc).isoformat()
            now_tr = datetime.now(ISTANBUL_TZ).strftime("%d.%m.%Y %H:%M")

            if action == "verify":
                _send_to_user(
                    user,
                    "✅ *Tamam, kaydınız oluşturuldu!*\n"
                    "Yeni bir sınav notunuz veya *Harf Notunuz* girildiğinde ya da güncellendiğinde "
                    "size anında bildirim olarak atacağım.\n\n"
                    "📚 *Şu Anki Ders ve Harf Notlarınız:*\n"
                    f"{format_courses_list(current)}\n\n"
                    "💡 _İstediğiniz an `notlarım` yazarak anlık kontrol yapabilir, `iptal` yazarak kaydınızı silebilirsiniz._",
                )
                user.pending_action = ""
                user.snapshot = current
                user.last_checked_at = now_iso
                user.consecutive_auth_failures = 0
                vault.upsert_user(user)
                notifications_sent += 1
            elif action == "refresh":
                merged = merge_snapshots(user.snapshot, current)
                _send_to_user(
                    user,
                    f"📋 *Güncel Sınav ve Harf Notlarınız*\n\n"
                    f"{format_courses_list(merged)}\n\n"
                    f"🕒 Kontrol: {now_tr}",
                )
                user.pending_action = ""
                user.snapshot = merged
                user.last_checked_at = now_iso
                user.consecutive_auth_failures = 0
                vault.upsert_user(user)
                notifications_sent += 1
            else:
                if user.snapshot is not None and user.snapshot.courses and not current.courses:
                    continue
                if user.snapshot is None:
                    user.snapshot = current
                    user.last_checked_at = now_iso
                    vault.upsert_user(user)
                    continue

                changes = diff_snapshots(user.snapshot, current)
                merged = merge_snapshots(user.snapshot, current)
                user.last_checked_at = now_iso
                user.consecutive_auth_failures = 0
                if changes:
                    _send_to_user(user, format_changes_message(changes))
                    notifications_sent += 1
                user.snapshot = merged
                vault.upsert_user(user)

        except AuthenticationError:
            if action == "verify":
                # İlk kayıtta şifre hatalıysa kasadan temizle ve kullanıcıya hemen bildir
                vault.remove_user(user.user_id)
                try:
                    _send_to_user(
                        user,
                        "❌ *Kampüs girişi başarısız oldu!*\n\n"
                        "E-posta adresiniz veya şifreniz hatalı görünüyor. Lütfen kontrol edip tekrar gönderin.",
                    )
                except Exception:
                    pass
            else:
                user.pending_action = ""
                user.consecutive_auth_failures += 1
                if user.consecutive_auth_failures >= 2:
                    user.paused_due_to_auth = True
                    try:
                        _send_to_user(
                            user,
                            "⚠️ *Kampüs Giriş Uyarısı*\n\n"
                            "Kampüs şifreniz değiştiği için otomatik kontrol duraklatıldı. "
                            "Lütfen güncel e-posta ve şifrenizi bota tekrar gönderin.",
                        )
                    except Exception:
                        pass
                vault.upsert_user(user)
        except Exception as exc:
            logger.warning("Kullanıcı (%s) kontrolünde geçici hata: %s", user.platform, exc)

        time.sleep(1.5)

    return notifications_sent
