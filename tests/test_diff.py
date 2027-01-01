"""Not farkı (diff) ve anti-spam birleştirme (merge) motoru birim testleri."""

from __future__ import annotations

import unittest

from notbot.diff import diff_snapshots, merge_snapshots
from notbot.models import ChangeKind, CourseGrade, ExamItem, GradeSnapshot


class DiffEngineTests(unittest.TestCase):
    def test_detects_newly_announced_exam_grade(self) -> None:
        prev = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="BLM201",
                    course_name="Veri Yapıları",
                    exams=[
                        ExamItem(name="Ara Sınav", score="80", weight="%40"),
                        ExamItem(name="Yarıyıl Sonu", score="-", weight="%60"),
                    ],
                )
            ]
        )
        curr = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="BLM201",
                    course_name="Veri Yapıları",
                    letter_grade="AA",
                    average="86",
                    exams=[
                        ExamItem(name="Ara Sınav", score="80", weight="%40"),
                        ExamItem(
                            name="Yarıyıl Sonu",
                            score="90",
                            weight="%60",
                            class_average="65.4",
                        ),
                    ],
                )
            ]
        )

        changes = diff_snapshots(prev, curr)
        kinds = [c.kind for c in changes]
        self.assertIn(ChangeKind.NEW_EXAM, kinds)
        self.assertIn(ChangeKind.NEW_LETTER_GRADE, kinds)

        exam_change = next(c for c in changes if c.kind == ChangeKind.NEW_EXAM)
        self.assertEqual(exam_change.new_value, "90")
        self.assertEqual(exam_change.class_average, "65.4")
        self.assertIn("Yarıyıl Sonu", exam_change.field_label)

    def test_detects_updated_exam_grade_and_ignores_unchanged(self) -> None:
        prev = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="MAT101",
                    course_name="Matematik I",
                    exams=[ExamItem(name="Vize", score="70", weight="40")],
                )
            ]
        )
        self.assertEqual(diff_snapshots(prev, prev), [])

        updated = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="MAT101",
                    course_name="Matematik I",
                    exams=[ExamItem(name="Vize", score="75", weight="40")],
                )
            ]
        )
        changes = diff_snapshots(prev, updated)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].kind, ChangeKind.UPDATED_EXAM)
        self.assertEqual(changes[0].old_value, "70")
        self.assertEqual(changes[0].new_value, "75")

    def test_zero_and_girmedi_are_treated_as_real_announced_scores(self) -> None:
        prev = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="FIZ101",
                    course_name="Fizik I",
                    exams=[
                        ExamItem(name="Quiz 1", score="Açıklanmadı"),
                        ExamItem(name="Vize", score=""),
                    ],
                )
            ]
        )
        curr = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="FIZ101",
                    course_name="Fizik I",
                    exams=[
                        ExamItem(name="Quiz 1", score="0"),
                        ExamItem(name="Vize", score="Girmedi"),
                    ],
                )
            ]
        )
        changes = diff_snapshots(prev, curr)
        self.assertEqual(len(changes), 2)
        self.assertEqual({c.new_value for c in changes}, {"0", "Girmedi"})

    def test_detects_new_unannounced_exam_slot_opened(self) -> None:
        prev = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="YAM 331",
                    course_name="Linux Sistem Yönetimi",
                    exams=[ExamItem(name="Vize 1", score="76", weight="40.00 %")],
                )
            ]
        )
        curr = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="YAM 331",
                    course_name="Linux Sistem Yönetimi",
                    exams=[
                        ExamItem(name="Vize 1", score="76", weight="40.00 %"),
                        ExamItem(name="Final 1", score="", weight="60.00 %"),
                    ],
                )
            ]
        )
        changes = diff_snapshots(prev, curr)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].kind, ChangeKind.NEW_EXAM_SLOT)
        self.assertIn("Final 1", changes[0].field_label)

    def test_merge_snapshots_protects_against_temporary_empty_response(self) -> None:
        prev = GradeSnapshot(
            courses=[
                CourseGrade(
                    course_code="SE301",
                    course_name="Yazılım Mühendisliği",
                    letter_grade="BA",
                    exams=[ExamItem(name="Vize", score="88")],
                )
            ]
        )
        empty_glitch = GradeSnapshot(courses=[])
        merged = merge_snapshots(prev, empty_glitch)
        self.assertEqual(len(merged.courses), 1)
        self.assertEqual(merged.courses[0].exams[0].score, "88")


if __name__ == "__main__":
    unittest.main()
