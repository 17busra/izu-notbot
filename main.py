#!/usr/bin/env python3
"""İZÜ NotBot Komut Satırı Giriş Noktası."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from notbot.config import BotConfig, ConfigError  # noqa: E402
from notbot.notifier import MultiChannelNotifier  # noqa: E402
from notbot.runner import run_daemon, run_once  # noqa: E402
from notbot.server import run_bot_server  # noqa: E402
from notbot.serverless import run_vault_check_cycle  # noqa: E402


def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="notbot",
        description="İZÜ Kampüs Sınav Sonuçları & Harf Notu Etkileşimli Bildirim Botu",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--bot-server",
        action="store_true",
        help="7/24 etkileşimli WhatsApp + Telegram kayıt botu sunucusunu çalıştır (kullanıcılar bota e-posta/şifre yazarak kaydolur).",
    )
    mode_group.add_argument(
        "--check-vault",
        action="store_true",
        help="Şifreli bulut kasasındaki (Vault) tüm kayıtlı kullanıcıların Kampüs sınav ve Harf Notlarını kontrol et.",
    )
    mode_group.add_argument(
        "--once",
        action="store_true",
        help="Tekil kullanıcı için tek seferlik kontrol yap ve çık (GitHub Actions ve yerel test).",
    )
    mode_group.add_argument(
        "--daemon",
        action="store_true",
        help="Tekil kullanıcı için 7/24 açık sekme modunda çalıştır.",
    )
    mode_group.add_argument(
        "--test-notify",
        action="store_true",
        help="Kampüs'e girmeden bildirim bağlantısını test et.",
    )

    parser.add_argument(
        "--headed",
        action="store_true",
        help="Tarayıcıyı görünür pencerede aç.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Mesaj göndermeden ve durum kaydetmeden kontrol et.",
    )
    parser.add_argument(
        "--no-health-server",
        action="store_true",
        help="--daemon modunda /health HTTP sunucusunu başlatma.",
    )
    parser.add_argument(
        "--env-file",
        type=str,
        default=None,
        help="Özel .env dosyası yolu.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Ayrıntılı logları göster.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    setup_logging(verbose=args.verbose)

    headless_override = False if args.headed else None

    try:
        if args.bot_server:
            config = BotConfig.from_env(
                env_file=args.env_file,
                headless_override=headless_override,
                require_credentials=False,
                require_notifier=False,
            )
            if not config.any_interactive_bot_enabled:
                raise ConfigError(
                    "Etkileşimli bot sunucusu için en az bir bot kanalı tanımlanmalıdır:\n"
                    "  - Resmi Meta WhatsApp Botu: META_WA_TOKEN ve META_WA_PHONE_NUMBER_ID\n"
                    "  - Telegram Botu: TELEGRAM_BOT_TOKEN"
                )
            run_bot_server(config)
            return 0

        if args.check_vault:
            config = BotConfig.from_env(
                env_file=args.env_file,
                headless_override=headless_override,
                require_credentials=False,
                require_notifier=False,
            )
            from notbot.vault import EncryptedUserVault

            vault_probe = EncryptedUserVault(
                config.vault_file_path,
                config.effective_vault_secret,
                gist_id=config.gist_id,
                gist_token=config.gist_token,
            )
            vault_probe.load()
            if vault_probe.total_users_count() > 0:
                run_vault_check_cycle(config)
            elif config.izu_email and config.izu_password and config.any_notifier_enabled:
                run_once(config, dry_run=args.dry_run)
            return 0

        if args.test_notify:
            config = BotConfig.from_env(
                env_file=args.env_file,
                headless_override=headless_override,
                require_credentials=False,
                require_notifier=True,
            )
            notifier = MultiChannelNotifier(config)
            notifier.send(
                "✅ *İZÜ NotBot Bildirim Testi Başarılı!*\n\n"
                "Bot bağlantınız aktif. Yeni sınav notu veya *Harf Notu* açıklandığında "
                "bildirimler bu kanaldan gerçek zamanlı iletilecektir."
            )
            return 0

        config = BotConfig.from_env(
            env_file=args.env_file,
            headless_override=headless_override,
            require_credentials=True,
            require_notifier=not args.dry_run,
        )

        if args.daemon:
            run_daemon(
                config,
                dry_run=args.dry_run,
                enable_health_server=not args.no_health_server,
            )
        else:
            run_once(config, dry_run=args.dry_run)

        return 0
    except ConfigError as exc:
        logging.error("❌ Yapılandırma Hatası: %s", exc)
        return 2
    except Exception as exc:
        logging.error("❌ Çalışma Hatası: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
