"""WhatsApp / Telegram bildirim formatlama ve gönderim döngüsü testleri."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from notbot.config import (
    BotConfig,
    normalize_phone_number,
    phone_to_green_api_chat_id,
)
from notbot.models import ChangeKind, CourseGrade, ExamItem, GradeChange, GradeSnapshot
from notbot.notifier import (
    MultiChannelNotifier,
    format_changes_message,
    resolve_green_api_base_urls,
    split_message_chunks,
    whatsapp_to_telegram_html,
)
from notbot.runner import run_check_cycle
from notbot.storage import EncryptedStateStore


class NotifierAndRunnerTests(unittest.TestCase):
    def test_phone_normalization(self) -> None:
        self.assertEqual(normalize_phone_number("0555 123 45 67"), "+905551234567")
        self.assertEqual(normalize_phone_number("5551234567"), "+905551234567")
        self.assertEqual(normalize_phone_number("905551234567"), "+905551234567")
        self.assertEqual(normalize_phone_number("+90 (555) 123-45-67"), "+905551234567")
        self.assertEqual(
            phone_to_green_api_chat_id("0555 123 45 67"), "905551234567@c.us"
        )
        self.assertEqual(
            resolve_green_api_base_urls("7103998877")[0],
            "https://7103.api.greenapi.com",
        )

    def test_green_api_whatsapp_delivery(self) -> None:
        cfg = BotConfig(
            izu_email="test@std.izu.edu.tr",
            izu_password="secret",
            green_api_instance_id="7103123456",
            green_api_token="tok_abc",
            green_api_chat_id="905551112233@c.us",
        )
        mock_http = MagicMock()
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.text = '{"idMessage": "123"}'
        mock_http.post.return_value = ok_resp

        notifier = MultiChannelNotifier(cfg, session=mock_http)
        notifier.send("🎓 *Test Mesajı*")

        mock_http.post.assert_called_once()
        called_url = mock_http.post.call_args[0][0]
        self.assertIn("7103.api.greenapi.com/waInstance7103123456/sendMessage/tok_abc", called_url)

    def test_whatsapp_to_telegram_html_escapes_special_chars(self) -> None:
        raw = "📘 *BLM101 - C++ & <Algoritmalar>*\n  • _Henüz açıklanmadı_"
        converted = whatsapp_to_telegram_html(raw)
        self.assertIn("<b>BLM101 - C++ &amp; &lt;Algoritmalar&gt;</b>", converted)
        self.assertIn("<i>Henüz açıklanmadı</i>", converted)

    def test_split_message_chunks_preserves_lines(self) -> None:
        long_msg = "\n".join(
            [f"Satır {i}: Veri Yapıları Ara Sınav Notu 85" for i in range(40)]
        )
        chunks = split_message_chunks(long_msg, max_length=300)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 300 for c in chunks))

    def test_multi_channel_notifier_calls_whatsapp_and_telegram(self) -> None:
        cfg = BotConfig(
            izu_email="test@std.izu.edu.tr",
            izu_password="secret",
            callmebot_phone="+905551112233",
            callmebot_apikey="987654",
            telegram_bot_token="123:ABC",
            telegram_chat_id="555666",
        )
        mock_http = MagicMock()
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.text = "Message queued"
        mock_http.get.return_value = ok_resp
        mock_http.post.return_value = ok_resp

        notifier = MultiChannelNotifier(cfg, session=mock_http)
        msg = format_changes_message(
            [
                GradeChange(
                    kind=ChangeKind.NEW_EXAM,
                    course_title="BLM201 - Veri Yapıları",
                    field_label="Ara Sınav (%40)",
                    old_value="",
                    new_value="95",
                    class_average="68.2",
                )
            ]
        )
        notifier.send(msg)

        self.assertEqual(mock_http.get.call_count, 1)
        self.assertEqual(mock_http.post.call_count, 1)

    def test_end_to_end_check_cycle_sends_only_on_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = BotConfig(
                izu_email="test@std.izu.edu.tr",
                izu_password="secret",
                callmebot_phone="+905551112233",
                callmebot_apikey="111222",
                send_initial_summary=True,
                state_file_path=Path(tmp_dir) / "state.enc",
            )
            store = EncryptedStateStore(cfg.state_file_path, cfg.effective_state_secret)
            notifier = MagicMock()
            session = MagicMock()

            # 1. Tur: İlk kurulum özeti gönderilmeli
            snap1 = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="BLM101",
                        course_name="Algoritmalar",
                        exams=[
                            ExamItem(name="Vize", score="80", weight="%40"),
                            ExamItem(name="Final", score="", weight="%60"),
                        ],
                    )
                ]
            )
            session.fetch_grades.return_value = snap1
            out1 = run_check_cycle(
                config=cfg, session=session, store=store, notifier=notifier
            )
            self.assertTrue(out1.is_initial_run)
            self.assertEqual(notifier.send.call_count, 1)

            # 2. Tur: Değişiklik yok -> Mesaj GÖNDERİLMEMELİ
            out2 = run_check_cycle(
                config=cfg, session=session, store=store, notifier=notifier
            )
            self.assertEqual(out2.changes_count, 0)
            self.assertEqual(notifier.send.call_count, 1)

            # 3. Tur: Final ve Harf Notu açıklandı -> Mesaj GÖNDERİLMELİ
            snap3 = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="BLM101",
                        course_name="Algoritmalar",
                        letter_grade="AA",
                        exams=[
                            ExamItem(name="Vize", score="80", weight="%40"),
                            ExamItem(name="Final", score="92", weight="%60"),
                        ],
                    )
                ]
            )
            session.fetch_grades.return_value = snap3
            out3 = run_check_cycle(
                config=cfg, session=session, store=store, notifier=notifier
            )
            self.assertEqual(out3.changes_count, 2)
            self.assertEqual(notifier.send.call_count, 2)


if __name__ == "__main__":
    unittest.main()
