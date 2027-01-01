"""Ders, sınav bileşeni ve not değişikliği veri modelleri."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


UNANNOUNCED_TOKENS = frozenset(
    {
        "",
        "-",
        "--",
        "---",
        "yok",
        "girilmedi",
        "açıklanmadı",
        "aciklanmadi",
        "ilan edilmedi",
        "henüz açıklanmadı",
        "henuz aciklanmadi",
        "null",
        "none",
        "n/a",
        "belirsiz",
    }
)


def normalize_whitespace(text: str | None) -> str:
    """Fazla boşlukları temizler ve tek satıra indirger."""
    if not text:
        return ""
    return " ".join(str(text).split()).strip()


def normalize_score(raw: str | None) -> str:
    """Henüz açıklanmamış yer tutucu ifadeleri boş string'e normalize eder.

    Not: '0', 'GR', 'Girmedi', 'DZ' gibi gerçek sınav durumları korunur.
    """
    cleaned = normalize_whitespace(raw)
    if cleaned.lower() in UNANNOUNCED_TOKENS:
        return ""
    return cleaned


@dataclass
class ExamItem:
    """Tek bir sınav/değerlendirme kalemi ('İncele' penceresinden gelen satır)."""

    name: str  # Örn: "Ara Sınav (Vize)", "Yarıyıl Sonu (Final)", "Ödev 1"
    score: str = ""  # Örn: "85", "90,5", "Girmedi" veya "" (açıklanmadı)
    weight: str = ""  # Örn: "%40", "40"
    announced_at: str = ""  # Örn: "15.01.2026"
    class_average: str = ""  # Örn: "64.2"
    extra_info: str = ""

    def __post_init__(self) -> None:
        self.name = normalize_whitespace(self.name) or "Sınav"
        self.score = normalize_score(self.score)
        self.weight = normalize_whitespace(self.weight)
        self.announced_at = normalize_whitespace(self.announced_at)
        self.class_average = normalize_score(self.class_average)
        self.extra_info = normalize_whitespace(self.extra_info)

    @property
    def is_announced(self) -> bool:
        return bool(self.score)

    @property
    def display_label(self) -> str:
        if self.weight:
            weight_str = self.weight if "%" in self.weight else f"%{self.weight}"
            return f"{self.name} ({weight_str})"
        return self.name

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "score": self.score,
            "weight": self.weight,
            "announced_at": self.announced_at,
            "class_average": self.class_average,
            "extra_info": self.extra_info,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExamItem:
        return cls(
            name=str(data.get("name", "")),
            score=str(data.get("score", "")),
            weight=str(data.get("weight", "")),
            announced_at=str(data.get("announced_at", "")),
            class_average=str(data.get("class_average", "")),
            extra_info=str(data.get("extra_info", "")),
        )


@dataclass
class CourseGrade:
    """Bir dersin genel bilgileri ve 'İncele' içindeki tüm sınav bileşenleri."""

    course_code: str
    course_name: str
    semester: str = ""
    average: str = ""  # Başarı Notu / Ortalama
    letter_grade: str = ""  # Harf Notu (AA, BA, BB, ...)
    status: str = ""  # Geçti, Kaldı, Sonuçlandırılmadı vb.
    exams: list[ExamItem] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.course_code = normalize_whitespace(self.course_code)
        self.course_name = normalize_whitespace(self.course_name)
        self.semester = normalize_whitespace(self.semester)
        self.average = normalize_score(self.average)
        self.letter_grade = normalize_score(self.letter_grade)
        self.status = normalize_whitespace(self.status)

    @property
    def unique_key(self) -> str:
        """Dersi dönemler ve kontroller arasında tekil olarak tanımlar."""
        base = f"{self.course_code}::{self.course_name}".strip(":").lower()
        if self.semester:
            return f"{self.semester.lower()}::{base}"
        return base

    @property
    def display_title(self) -> str:
        if self.course_code and self.course_name:
            if self.course_code.lower() in self.course_name.lower():
                return self.course_name
            return f"{self.course_code} - {self.course_name}"
        return self.course_name or self.course_code or "Ders"

    def to_dict(self) -> dict[str, Any]:
        return {
            "course_code": self.course_code,
            "course_name": self.course_name,
            "semester": self.semester,
            "average": self.average,
            "letter_grade": self.letter_grade,
            "status": self.status,
            "exams": [exam.to_dict() for exam in self.exams],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CourseGrade:
        exams_raw = data.get("exams", []) or []
        return cls(
            course_code=str(data.get("course_code", "")),
            course_name=str(data.get("course_name", "")),
            semester=str(data.get("semester", "")),
            average=str(data.get("average", "")),
            letter_grade=str(data.get("letter_grade", "")),
            status=str(data.get("status", "")),
            exams=[ExamItem.from_dict(item) for item in exams_raw],
        )


@dataclass
class GradeSnapshot:
    """Belirli bir anda çekilen tüm derslerin ve sınavların anlık görüntüsü."""

    courses: list[CourseGrade] = field(default_factory=list)
    captured_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def by_key(self) -> dict[str, CourseGrade]:
        return {course.unique_key: course for course in self.courses}

    def to_dict(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at,
            "courses": [course.to_dict() for course in self.courses],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GradeSnapshot:
        courses_raw = data.get("courses", []) or []
        return cls(
            courses=[CourseGrade.from_dict(item) for item in courses_raw],
            captured_at=str(
                data.get("captured_at") or datetime.now(timezone.utc).isoformat()
            ),
        )


class ChangeKind(str, Enum):
    """Tespit edilen not değişikliği türleri."""

    NEW_EXAM_SLOT = "new_exam_slot"
    NEW_EXAM = "new_exam"
    UPDATED_EXAM = "updated_exam"
    NEW_LETTER_GRADE = "new_letter_grade"
    UPDATED_LETTER_GRADE = "updated_letter_grade"
    NEW_AVERAGE = "new_average"
    UPDATED_AVERAGE = "updated_average"


@dataclass
class GradeChange:
    """Önceki kontrol ile yeni kontrol arasındaki tek bir anlamlı fark."""

    kind: ChangeKind
    course_title: str
    field_label: str  # Örn: "Ara Sınav (%40)" veya "Harf Notu"
    old_value: str
    new_value: str
    class_average: str = ""
    course_letter_grade: str = ""
    course_average: str = ""
