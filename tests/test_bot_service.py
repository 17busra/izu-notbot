"""Etkileşimli çoklu kullanıcı kayıt botu, şifreli kasa (Vault) ve Meta Webhook testleri."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from notbot.bot_service import (
    InteractiveNotBotService,
    mask_email,
    parse_registration_input,
)
from notbot.config import BotConfig
from notbot.models import CourseGrade, ExamItem, GradeSnapshot
from notbot.scraper import AuthenticationError
from notbot.server import extract_meta_whatsapp_messages, verify_meta_webhook_signature
from notbot.serverless import handle_serverless_chat_message, run_vault_check_cycle
from notbot.vault import EncryptedUserVault


class InteractiveBotAndVaultTests(unittest.TestCase):
    def test_parse_registration_input_variants(self) -> None:
        self.assertEqual(
            parse_registration_input("busra@std.izu.edu.tr GizliSifre123!"),
            ("busra@std.izu.edu.tr", "GizliSifre123!"),
        )
        self.assertEqual(
            parse_registration_input("/kayit busra@std.izu.edu.tr Sifre 456"),
            ("busra@std.izu.edu.tr", "Sifre 456"),
        )
        self.assertEqual(
            parse_registration_input("busra@std.izu.edu.tr\nAltSatirSifresi"),
            ("busra@std.izu.edu.tr", "AltSatirSifresi"),
        )
        self.assertEqual(
            parse_registration_input("busra@std.izu.edu.tr"),
            ("busra@std.izu.edu.tr", None),
        )
        self.assertIsNone(parse_registration_input("merhaba nasılsın"))
        self.assertEqual(mask_email("busra@std.izu.edu.tr"), "bu***@std.izu.edu.tr")

    def test_vault_encrypts_multiple_users_without_plaintext_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault_path = Path(tmp_dir) / "vault.enc"
            vault = EncryptedUserVault(vault_path, "cok-gizli-kasa-anahtari-2026")
            cfg = BotConfig(
                meta_wa_token="meta_tok",
                meta_wa_phone_number_id="12345",
                telegram_bot_token="tg_tok",
            )
            notifier = MagicMock()

            initial_snap = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="BIM 319",
                        course_name="Yapay Zeka ve Uygulamaları",
                    )
                ]
            )
            fetcher = MagicMock(return_value=initial_snap)
            service = InteractiveNotBotService(
                cfg, vault, notifier, grade_fetcher=fetcher
            )

            # 1) Kullanıcı WhatsApp botuna e-posta ve şifresini yazar
            service.handle_incoming_message(
                platform="whatsapp",
                recipient_id="905326275012",
                text="ogrenci1@std.izu.edu.tr SuperGizliParola99",
            )

            self.assertEqual(vault.total_users_count(), 1)
            raw_vault = vault_path.read_text(encoding="utf-8")
            self.assertNotIn("ogrenci1@std.izu.edu.tr", raw_vault)
            self.assertNotIn("SuperGizliParola99", raw_vault)
            self.assertNotIn("BIM 319", raw_vault)

            # Botun "Tamam, kaydınız oluşturuldu!" yanıtını gönderdiğini doğrula
            sent_texts = [
                call.args[1] for call in notifier.send_meta_whatsapp_to.call_args_list
            ]
            self.assertTrue(
                any("Tamam, kaydınız oluşturuldu!" in msg for msg in sent_texts)
            )

            # 2) İkinci kullanıcı Telegram üzerinden 2 adımda (önce e-posta, sonra şifre) kaydolur
            service.handle_incoming_message(
                platform="telegram",
                recipient_id="777888",
                text="arkadas@std.izu.edu.tr",
                message_id=41,
            )
            service.handle_incoming_message(
                platform="telegram",
                recipient_id="777888",
                text="ArkadasSifresi!",
                message_id=42,
            )
            # Şifre mesajı güvenlik için otomatik silinmiş olmalı
            notifier.delete_telegram_message.assert_called_once_with("777888", 42)
            self.assertEqual(vault.total_users_count(), 2)

            # 3) 5 dakika sonra Harf Notu açıklandığında her iki kullanıcıya da gerçek bildirim gider!
            new_letter_snap = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="BIM 319",
                        course_name="Yapay Zeka ve Uygulamaları",
                        average="90",
                        letter_grade="AA",
                        exams=[ExamItem(name="Final", score="92", weight="%60")],
                    )
                ]
            )
            fetcher.return_value = new_letter_snap
            notified_count = service.check_all_registered_users()
            self.assertEqual(notified_count, 2)

            latest_wa_alert = notifier.send_meta_whatsapp_to.call_args.args[1]
            self.assertIn("HARF NOTU", latest_wa_alert)
            self.assertIn("AA", latest_wa_alert)

            # 4) 'iptal' komutu kaydı siler
            service.handle_incoming_message(
                platform="telegram",
                recipient_id="777888",
                text="iptal",
            )
            self.assertEqual(vault.total_users_count(), 1)

    def test_invalid_kampus_password_is_rejected_and_not_saved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault = EncryptedUserVault(Path(tmp_dir) / "vault.enc", "guclu-anahtar-1234")
            cfg = BotConfig(telegram_bot_token="tg_tok")
            notifier = MagicMock()
            fetcher = MagicMock(side_effect=AuthenticationError("Hatalı şifre"))
            service = InteractiveNotBotService(
                cfg, vault, notifier, grade_fetcher=fetcher
            )

            service.handle_incoming_message(
                platform="telegram",
                recipient_id="111",
                text="yanlis@std.izu.edu.tr hatali123",
            )
            self.assertEqual(vault.total_users_count(), 0)
            last_reply = notifier.send_telegram_to.call_args.args[1]
            self.assertIn("Kampüs girişi başarısız", last_reply)

    def test_meta_whatsapp_webhook_parser_and_hmac(self) -> None:
        webhook_payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "905326275012",
                                        "type": "text",
                                        "text": {
                                            "body": "busra@std.izu.edu.tr Sifrem123"
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ],
        }
        msgs = extract_meta_whatsapp_messages(webhook_payload)
        self.assertEqual(msgs, [("905326275012", "busra@std.izu.edu.tr Sifrem123")])
        self.assertTrue(verify_meta_webhook_signature(b"{}", None, ""))
        self.assertFalse(verify_meta_webhook_signature(b"{}", "sha256=deadbeef", "secret"))

    def test_serverless_gateway_and_vault_check_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault_path = Path(tmp_dir) / "vault.enc"
            cfg = BotConfig(
                telegram_bot_token="tg_tok",
                vault_file_path=vault_path,
                vault_secret="serverless-vault-secret-2026",
            )
            vault = EncryptedUserVault(vault_path, cfg.effective_vault_secret)
            notifier = MagicMock()
            dispatched = MagicMock(return_value=True)

            # 1) Kullanıcı Vercel webhook üzerinden kayıt mesajı atar
            handle_serverless_chat_message(
                config=cfg,
                vault=vault,
                notifier=notifier,
                platform="telegram",
                recipient_id="999000",
                text="yeni@std.izu.edu.tr Sifre789!",
                message_id=55,
                dispatch_fn=dispatched,
            )
            dispatched.assert_called_once()
            notifier.delete_telegram_message.assert_called_once_with("999000", 55)

            # 2) GitHub Actions --check-vault çalışır, hesabı doğrular ve "Tamam, kaydınız oluşturuldu!" yollar
            snap = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="YAM 309",
                        course_name="Yazılım Kalite Güvencesi",
                        letter_grade="BA",
                        average="84",
                    )
                ]
            )
            sent = run_vault_check_cycle(
                cfg,
                notifier=notifier,
                grade_fetcher=lambda _c, _e, _p: snap,
            )
            self.assertEqual(sent, 1)
            final_msg = notifier.send_telegram_to.call_args.args[1]
            self.assertIn("Tamam, kaydınız oluşturuldu!", final_msg)
            self.assertIn("BA", final_msg)


if __name__ == "__main__":
    unittest.main()
