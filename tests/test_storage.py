"""Şifreli durum kaydı (EncryptedStateStore) birim testleri."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from notbot.models import CourseGrade, ExamItem, GradeSnapshot
from notbot.storage import EncryptedStateStore, LoadedState, StorageError


class EncryptedStateStoreTests(unittest.TestCase):
    def test_encrypted_store_roundtrip_and_zero_plaintext_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / ".state" / "grades_state.enc"
            secret = "ogrenci@std.izu.edu.tr::GizliSifre123!"
            store = EncryptedStateStore(state_path, secret)

            snapshot = GradeSnapshot(
                courses=[
                    CourseGrade(
                        course_code="BLM305",
                        course_name="İşletim Sistemleri ve Güvenlik",
                        letter_grade="AA",
                        average="94.5",
                        exams=[ExamItem(name="Ara Sınav", score="92", weight="%40")],
                    )
                ]
            )

            store.save(snapshot)
            self.assertTrue(store.exists())

            # Diskteki dosyada ders adı veya not düz metin (plaintext) olarak yer almamalı
            raw_disk_content = state_path.read_text(encoding="utf-8")
            self.assertNotIn("İşletim Sistemleri", raw_disk_content)
            self.assertNotIn("BLM305", raw_disk_content)
            self.assertNotIn("94.5", raw_disk_content)

            loaded = store.load()
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(len(loaded.snapshot.courses), 1)
            restored_course = loaded.snapshot.courses[0]
            self.assertEqual(restored_course.course_code, "BLM305")
            self.assertEqual(
                restored_course.course_name, "İşletim Sistemleri ve Güvenlik"
            )
            self.assertEqual(restored_course.letter_grade, "AA")
            self.assertEqual(restored_course.exams[0].score, "92")

    def test_encrypted_store_rejects_wrong_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "state.enc"
            writer = EncryptedStateStore(state_path, "dogru-anahtar")
            writer.save(
                GradeSnapshot(
                    courses=[
                        CourseGrade(course_code="BLM101", course_name="Programlama")
                    ]
                )
            )

            wrong_reader = EncryptedStateStore(state_path, "yanlis-anahtar")
            with self.assertRaises(StorageError):
                wrong_reader.load()

    def test_cache_age_detection(self) -> None:
        old_time = datetime.now(timezone.utc) - timedelta(hours=80)
        state = LoadedState(snapshot=GradeSnapshot(), saved_at=old_time)
        self.assertTrue(state.is_older_than_hours(72))
        self.assertFalse(state.is_older_than_hours(96))


if __name__ == "__main__":
    unittest.main()
