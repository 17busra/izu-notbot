"""Tek seferlik (GitHub Actions) ve 7/24 açık sekme (--daemon) çalışma yöneticisi."""

from __future__ import annotations

import logging
import os
import signal
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from notbot.config import BotConfig
from notbot.diff import diff_snapshots, merge_snapshots
from notbot.health import HealthStatus, start_health_server
from notbot.notifier import (
    MultiChannelNotifier,
    format_changes_message,
    format_initial_summary,
)
from notbot.scraper import AuthenticationError, KampusSession
from notbot.storage import EncryptedStateStore, StorageError

logger = logging.getLogger("notbot.runner")


@dataclass
class CheckOutcome:
    """Tek bir kontrol döngüsünün sonucu."""

    courses_count: int
    changes_count: int
    state_saved: bool
    is_initial_run: bool


def _write_github_output(name: str, value: str) -> None:
    """GitHub Actions adımları arasında çıktı değişkeni iletir."""
    gh_output = os.getenv("GITHUB_OUTPUT")
    if not gh_output:
        return
    try:
        with open(gh_output, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")
    except OSError as exc:
        logger.warning("GITHUB_OUTPUT yazılamadı: %s", exc)


def run_check_cycle(
    *,
    config: BotConfig,
    session: KampusSession,
    store: EncryptedStateStore,
    notifier: MultiChannelNotifier,
    dry_run: bool = False,
) -> CheckOutcome:
    """Kampüs'ten notları çeker, şifreli geçmişle karşılaştırır ve fark varsa bildirim yollar."""
    try:
        loaded_state = store.load()
    except StorageError as exc:
        logger.warning("⚠️ Önceki durum dosyası okunamadı (%s). Temiz durumla başlanıyor.", exc)
        loaded_state = None

    current_snapshot = session.fetch_grades()

    # Geçici boş tablo koruması: Önceden dersler varken sistem anlık 0 ders döndürdüyse durumu ezme
    if (
        loaded_state is not None
        and loaded_state.snapshot.courses
        and not current_snapshot.courses
    ):
        logger.warning(
            "⚠️ Kampüs tablosu geçici olarak boş döndü; önceki kayıtlı not durumu korunuyor."
        )
        _write_github_output("save_state", "false")
        _write_github_output("changes_count", "0")
        return CheckOutcome(
            courses_count=0,
            changes_count=0,
            state_saved=False,
            is_initial_run=False,
        )

    # 1) İlk kurulum / ilk çalıştırma
    if loaded_state is None:
        logger.info("✨ İlk çalıştırma: Mevcut not durumu şifrelenerek kaydediliyor...")
        if config.send_initial_summary:
            summary_msg = format_initial_summary(current_snapshot)
            if dry_run:
                if not config.mask_logs:
                    logger.info("📝 [DRY-RUN] İlk özet mesajı:\n%s", summary_msg)
            else:
                notifier.send(summary_msg)

        if not dry_run:
            store.save(current_snapshot)
        _write_github_output("save_state", "false" if dry_run else "true")
        _write_github_output("changes_count", "0")
        return CheckOutcome(
            courses_count=len(current_snapshot.courses),
            changes_count=0,
            state_saved=not dry_run,
            is_initial_run=True,
        )

    # 2) Önceki durum ile karşılaştır
    changes = diff_snapshots(loaded_state.snapshot, current_snapshot)
    merged_snapshot = merge_snapshots(loaded_state.snapshot, current_snapshot)

    if changes:
        logger.info(
            "🔔 %d adet yeni/güncel not değişikliği tespit edildi! Bildirim gönderiliyor...",
            len(changes),
        )
        alert_msg = format_changes_message(changes)
        if dry_run:
            if not config.mask_logs:
                logger.info("📝 [DRY-RUN] Değişiklik mesajı:\n%s", alert_msg)
            state_saved = False
        else:
            notifier.send(alert_msg)
            store.save(merged_snapshot)
            state_saved = True
    else:
        # GitHub Actions Cache 7 günde bir temizlenmesin diye 72 saatte bir şifreli dosyayı tazele
        needs_refresh = loaded_state.is_older_than_hours(config.cache_refresh_hours)
        if needs_refresh and not dry_run:
            logger.info("♻️ Önbellek süresini korumak için şifreli durum dosyası tazelendi.")
            store.save(merged_snapshot)
            state_saved = True
        else:
            logger.info("✅ Notlarda yeni bir değişiklik yok.")
            state_saved = False

    _write_github_output("save_state", "true" if state_saved else "false")
    _write_github_output("changes_count", str(len(changes)))

    return CheckOutcome(
        courses_count=len(current_snapshot.courses),
        changes_count=len(changes),
        state_saved=state_saved,
        is_initial_run=False,
    )


def run_once(config: BotConfig, *, dry_run: bool = False) -> CheckOutcome:
    """Tek bir kontrol çalıştırır ve tarayıcıyı kapatır (GitHub Actions ve CLI testi için)."""
    store = EncryptedStateStore(config.state_file_path, config.effective_state_secret)
    notifier = MultiChannelNotifier(config)

    with KampusSession(config) as session:
        return run_check_cycle(
            config=config,
            session=session,
            store=store,
            notifier=notifier,
            dry_run=dry_run,
        )


def run_daemon(
    config: BotConfig,
    *,
    dry_run: bool = False,
    enable_health_server: bool = True,
) -> None:
    """7/24 açık sekme modu: Sayfayı F5 ile yenilemeden her X dakikada bir 'Görüntüle'ye basar."""
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("🛑 Kapanma sinyali alındı (%s), güvenli şekilde çıkılıyor...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    health_status = HealthStatus()
    http_server = None
    if enable_health_server:
        http_server = start_health_server(config.health_port, health_status)

    store = EncryptedStateStore(config.state_file_path, config.effective_state_secret)
    notifier = MultiChannelNotifier(config)
    interval_seconds = config.check_interval_minutes * 60

    logger.info(
        "🚀 İZÜ NotBot 7/24 Açık Sekme Modu başlatıldı (Kontrol sıklığı: %d dakika).",
        config.check_interval_minutes,
    )

    auth_error_notified = False

    with KampusSession(config) as session:
        while not stop_event.is_set():
            try:
                run_check_cycle(
                    config=config,
                    session=session,
                    store=store,
                    notifier=notifier,
                    dry_run=dry_run,
                )
                health_status.last_check_utc = datetime.now(timezone.utc).isoformat()
                health_status.checks_completed += 1
                health_status.consecutive_errors = 0
                auth_error_notified = False
            except AuthenticationError as exc:
                health_status.consecutive_errors += 1
                logger.error("🚫 Giriş hatası: %s", exc)
                if not auth_error_notified and not dry_run and config.any_notifier_enabled:
                    try:
                        notifier.send(
                            "⚠️ *İZÜ NotBot Giriş Uyarısı*\n\n"
                            "Kampüs hesabınıza giriş yapılamadı. Şifrenizi değiştirdiyseniz "
                            "lütfen bot ayarlarınızı (Secrets / .env) güncelleyin."
                        )
                        auth_error_notified = True
                    except Exception:
                        pass
                # Hesap kilitlenmesini önlemek için şifre hatasında daha uzun bekle (30 dk)
                if stop_event.wait(timeout=1800):
                    break
                continue
            except Exception as exc:
                health_status.consecutive_errors += 1
                logger.error("⚠️ Kontrol döngüsü hatası (bir sonraki turda tekrar denenecek): %s", exc)

            logger.info(
                "⏳ Sonraki kontrol için %d dakika bekleniyor (tarayıcı oturumu açık tutuluyor)...",
                config.check_interval_minutes,
            )
            if stop_event.wait(timeout=interval_seconds):
                break

    if http_server is not None:
        http_server.shutdown()
