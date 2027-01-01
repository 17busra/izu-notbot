"""Önceki ve yeni not görüntüleri arasındaki farkları (diff) hesaplayan motor."""

from __future__ import annotations

from copy import deepcopy

from notbot.models import (
    ChangeKind,
    CourseGrade,
    ExamItem,
    GradeChange,
    GradeSnapshot,
)


def _exam_lookup_keys(exams: list[ExamItem]) -> dict[str, ExamItem]:
    """Aynı isimli birden fazla sınav varsa (örn. iki kez 'Quiz') sıra numarasıyla ayırır."""
    mapping: dict[str, ExamItem] = {}
    counts: dict[str, int] = {}
    for exam in exams:
        base_key = exam.name.strip().lower()
        counts[base_key] = counts.get(base_key, 0) + 1
        occurrence = counts[base_key]
        unique_exam_key = base_key if occurrence == 1 else f"{base_key}#{occurrence}"
        mapping[unique_exam_key] = exam
    return mapping


def diff_snapshots(
    previous: GradeSnapshot,
    current: GradeSnapshot,
) -> list[GradeChange]:
    """İki kontrol arasındaki yeni açıklanan veya güncellenen tüm notları bulur."""
    changes: list[GradeChange] = []
    prev_courses = previous.by_key()

    for course in current.courses:
        prev_course = prev_courses.get(course.unique_key)
        prev_exams = _exam_lookup_keys(prev_course.exams) if prev_course else {}
        curr_exams = _exam_lookup_keys(course.exams)

        # 1) Sınav kalemlerindeki (İncele detayı) yeni açılan sekmeler, yeni notlar ve güncellemeler
        for exam_key, curr_exam in curr_exams.items():
            prev_exam = prev_exams.get(exam_key)

            # Yeni bir sınav sekmesi/satırı açıldıysa (not henüz girilmemiş olsa bile) haber ver
            if not curr_exam.is_announced:
                if prev_course is not None and prev_exam is None:
                    changes.append(
                        GradeChange(
                            kind=ChangeKind.NEW_EXAM_SLOT,
                            course_title=course.display_title,
                            field_label=curr_exam.display_label,
                            old_value="",
                            new_value="Sekme açıldı (Not henüz girilmedi)",
                            course_letter_grade=course.letter_grade,
                            course_average=course.average,
                        )
                    )
                continue

            old_score = prev_exam.score if prev_exam else ""

            if not old_score:
                changes.append(
                    GradeChange(
                        kind=ChangeKind.NEW_EXAM,
                        course_title=course.display_title,
                        field_label=curr_exam.display_label,
                        old_value="",
                        new_value=curr_exam.score,
                        class_average=curr_exam.class_average,
                        course_letter_grade=course.letter_grade,
                        course_average=course.average,
                    )
                )
            elif old_score != curr_exam.score:
                changes.append(
                    GradeChange(
                        kind=ChangeKind.UPDATED_EXAM,
                        course_title=course.display_title,
                        field_label=curr_exam.display_label,
                        old_value=old_score,
                        new_value=curr_exam.score,
                        class_average=curr_exam.class_average,
                        course_letter_grade=course.letter_grade,
                        course_average=course.average,
                    )
                )

        # 2) Harf notu yeni açıklandıysa veya değiştiyse
        old_letter = prev_course.letter_grade if prev_course else ""
        if course.letter_grade and course.letter_grade != old_letter:
            changes.append(
                GradeChange(
                    kind=(
                        ChangeKind.NEW_LETTER_GRADE
                        if not old_letter
                        else ChangeKind.UPDATED_LETTER_GRADE
                    ),
                    course_title=course.display_title,
                    field_label="Harf Notu",
                    old_value=old_letter,
                    new_value=course.letter_grade,
                    course_letter_grade=course.letter_grade,
                    course_average=course.average,
                )
            )

        # 3) Başarı notu / ortalama ('Not' sütunu) değiştiyse bildir
        old_avg = prev_course.average if prev_course else ""
        has_exam_change_for_course = any(
            c.course_title == course.display_title
            and c.kind in {ChangeKind.NEW_EXAM, ChangeKind.UPDATED_EXAM}
            for c in changes
        )
        if (
            course.average
            and course.average != old_avg
            and not has_exam_change_for_course
        ):
            changes.append(
                GradeChange(
                    kind=(
                        ChangeKind.NEW_AVERAGE
                        if not old_avg
                        else ChangeKind.UPDATED_AVERAGE
                    ),
                    course_title=course.display_title,
                    field_label="Başarı Notu",
                    old_value=old_avg,
                    new_value=course.average,
                    course_letter_grade=course.letter_grade,
                    course_average=course.average,
                )
            )

    return changes


def merge_snapshots(
    previous: GradeSnapshot | None,
    current: GradeSnapshot,
) -> GradeSnapshot:
    """Geçici eksik tablo yanıtlarına karşı önceki ders hafızasını koruyarak birleştirir.

    Üniversite sistemlerinde yoğunluk anında bir ders satırı veya modal geçici olarak boş
    dönerse, bir sonraki kontrolde eski notların 'yeni açıklandı' diye tekrar spamlenmesini önler.
    """
    if previous is None or not previous.courses:
        return current
    if not current.courses:
        # Tablo tamamen boş döndüyse önceki durumu koru
        return previous

    merged_by_key: dict[str, CourseGrade] = {
        k: deepcopy(v) for k, v in previous.by_key().items()
    }

    for curr_course in current.courses:
        prev_course = merged_by_key.get(curr_course.unique_key)
        if prev_course is None:
            merged_by_key[curr_course.unique_key] = deepcopy(curr_course)
            continue

        new_course = deepcopy(curr_course)
        # Eğer yeni kontrolde 'İncele' penceresi geçici bir ağ hatasıyla boş döndüyse eski sınavları koru
        if not new_course.exams and prev_course.exams:
            new_course.exams = deepcopy(prev_course.exams)
        else:
            prev_exam_map = _exam_lookup_keys(prev_course.exams)
            curr_exam_map = _exam_lookup_keys(new_course.exams)
            for key, curr_exam in curr_exam_map.items():
                if not curr_exam.score and key in prev_exam_map and prev_exam_map[key].score:
                    curr_exam.score = prev_exam_map[key].score

        if not new_course.letter_grade and prev_course.letter_grade:
            new_course.letter_grade = prev_course.letter_grade
        if not new_course.average and prev_course.average:
            new_course.average = prev_course.average

        merged_by_key[curr_course.unique_key] = new_course

    return GradeSnapshot(
        courses=list(merged_by_key.values()),
        captured_at=current.captured_at,
    )
