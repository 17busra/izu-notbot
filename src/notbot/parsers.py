"""Kampüs İZÜ HTML tablolarını, jqxGrid satırlarını ve 'İncele' pencerelerini ayrıştırıcılar."""

from __future__ import annotations

import re
from html.parser import HTMLParser

from notbot.models import CourseGrade, ExamItem, normalize_score, normalize_whitespace


_TR_ASCII_MAP = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ğ": "g",
        "ğ": "g",
        "Ü": "u",
        "ü": "u",
        "Ş": "s",
        "ş": "s",
        "Ö": "o",
        "ö": "o",
        "Ç": "c",
        "ç": "c",
    }
)


def tr_ascii_fold(text: str | None) -> str:
    """Türkçe karakterleri (İ/I/ı dahil) güvenli karşılaştırma için ASCII küçük harfe indirger."""
    if not text:
        return ""
    folded = text.translate(_TR_ASCII_MAP).replace("\u0307", "").lower()
    return " ".join(folded.split()).strip()


class _SimpleTableHTMLParser(HTMLParser):
    """HTML içerisindeki tüm tabloları (satır/hücre listesi olarak) çıkarır."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[tuple[list[str], list[bool]]]] = []
        self._table_stack: list[list[tuple[list[str], list[bool]]]] = []
        self._row_stack: list[tuple[list[str], list[bool]]] = []
        self._in_cell = False
        self._cell_is_header = False
        self._cell_chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in {"script", "style"}:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if t == "table":
            self._table_stack.append([])
        elif t == "tr" and self._table_stack:
            self._row_stack.append(([], []))
        elif t in {"td", "th"} and self._row_stack:
            self._in_cell = True
            self._cell_is_header = t == "th"
            self._cell_chunks = []
        elif t == "br" and self._in_cell:
            self._cell_chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"script", "style"}:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if t in {"td", "th"} and self._in_cell and self._row_stack:
            cell_text = normalize_whitespace("".join(self._cell_chunks))
            cells, header_flags = self._row_stack[-1]
            cells.append(cell_text)
            header_flags.append(self._cell_is_header)
            self._in_cell = False
            self._cell_chunks = []
        elif t == "tr" and self._row_stack and self._table_stack:
            cells, header_flags = self._row_stack.pop()
            if any(cells):
                self._table_stack[-1].append((cells, header_flags))
        elif t == "table" and self._table_stack:
            finished = self._table_stack.pop()
            if finished:
                self.tables.append(finished)

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and self._in_cell:
            self._cell_chunks.append(data)


def extract_html_tables(html: str) -> list[list[tuple[list[str], list[bool]]]]:
    """Verilen HTML parçasındaki tüm tabloları (hücre metinleri, th_bayrakları) döndürür."""
    parser = _SimpleTableHTMLParser()
    parser.feed(html or "")
    return parser.tables


def _looks_like_exam_header_row(folded_cells: list[str], is_th: list[bool]) -> bool:
    if all(is_th) and any(folded_cells):
        return True
    header_keywords = {
        "sinav",
        "degerlendirme",
        "calisma",
        "oran",
        "agirlik",
        "etki",
        "not",
        "notu",
        "puan",
        "sonuc",
        "tarih",
        "ilan",
        "ortalama",
        "aciklama",
    }
    matches = 0
    for cell in folded_cells:
        if any(kw in cell for kw in header_keywords) and not re.search(r"^\d+([.,]\d+)?$", cell):
            matches += 1
    return matches >= 2


def _classify_exam_columns(headers: list[str]) -> dict[str, int]:
    """'İncele' tablosundaki sütun başlıklarını anlamlandırır."""
    col_map: dict[str, int] = {}
    for idx, raw_header in enumerate(headers):
        h = tr_ascii_fold(raw_header)
        if not h:
            continue
        if "ortalama" in h or "sinif ort" in h:
            col_map.setdefault("class_average", idx)
        elif any(k in h for k in ("oran", "agirlik", "yuzde", "etki", "%")):
            col_map.setdefault("weight", idx)
        elif any(k in h for k in ("tarih", "ilan", "zaman")):
            col_map.setdefault("announced_at", idx)
        elif (
            any(
                k in h
                for k in (
                    "sinav adi",
                    "sinav tipi",
                    "sinav turu",
                    "degerlendirme",
                    "calisma",
                    "bilesen",
                    "ad",
                    "tip",
                    "tur",
                )
            )
            and "not" not in h
        ):
            col_map.setdefault("name", idx)
        elif any(k in h for k in ("notu", "not", "puan", "sonuc", "deger")):
            col_map.setdefault("score", idx)
        elif "sinav" in h and "name" not in col_map:
            col_map.setdefault("name", idx)
        elif any(k in h for k in ("aciklama", "durum")):
            col_map.setdefault("extra_info", idx)
    return col_map


_BUTTON_NOISE_WORDS = frozenset({"incele", "detay", "kapat", "goruntule", "yazdir", "itiraz"})


def parse_exam_modal_html(html: str) -> tuple[list[ExamItem], dict[str, str]]:
    """'İncele' modal/dialog penceresinin HTML'inden sınav satırlarını ve ek özet bilgileri çıkarır."""
    exams: list[ExamItem] = []
    meta: dict[str, str] = {}

    tables = extract_html_tables(html)
    for rows in tables:
        if not rows:
            continue

        first_cells, first_th = rows[0]
        first_folded = [tr_ascii_fold(c) for c in first_cells]

        if len(rows) >= 2 and _looks_like_exam_header_row(first_folded, first_th):
            col_map = _classify_exam_columns(first_cells)
            data_rows = rows[1:]

            for cells, _ in data_rows:
                if not any(cells):
                    continue
                joined_fold = tr_ascii_fold(" ".join(cells))
                if any(
                    empty_msg in joined_fold
                    for empty_msg in (
                        "kayit bulunamadi",
                        "veri bulunamadi",
                        "sonuc bulunamadi",
                        "no data available",
                        "tabloda herhangi bir veri mevcut degil",
                    )
                ):
                    continue

                name_idx = col_map.get("name", 0)
                score_idx = col_map.get("score")
                if score_idx is None:
                    candidates = [
                        i
                        for i in range(len(cells))
                        if i
                        not in {
                            name_idx,
                            col_map.get("weight", -1),
                            col_map.get("announced_at", -1),
                            col_map.get("class_average", -1),
                        }
                    ]
                    score_idx = candidates[0] if candidates else (1 if len(cells) > 1 else -1)

                exam_name = cells[name_idx] if 0 <= name_idx < len(cells) else ""
                if not exam_name or tr_ascii_fold(exam_name) in _BUTTON_NOISE_WORDS:
                    continue

                folded_name = tr_ascii_fold(exam_name)
                raw_score = (
                    cells[score_idx]
                    if (score_idx is not None and 0 <= score_idx < len(cells))
                    else ""
                )
                if folded_name in {"harf notu", "harf", "basari harf notu"}:
                    if normalize_score(raw_score):
                        meta["letter_grade"] = normalize_score(raw_score)
                    continue
                if folded_name in {"basari notu", "genel ortalama", "ortalama", "yil sonu notu"}:
                    if normalize_score(raw_score):
                        meta["average"] = normalize_score(raw_score)
                    continue

                weight = (
                    cells[col_map["weight"]]
                    if "weight" in col_map and col_map["weight"] < len(cells)
                    else ""
                )
                announced_at = (
                    cells[col_map["announced_at"]]
                    if "announced_at" in col_map and col_map["announced_at"] < len(cells)
                    else ""
                )
                class_avg = (
                    cells[col_map["class_average"]]
                    if "class_average" in col_map and col_map["class_average"] < len(cells)
                    else ""
                )
                extra = (
                    cells[col_map["extra_info"]]
                    if "extra_info" in col_map and col_map["extra_info"] < len(cells)
                    else ""
                )

                exams.append(
                    ExamItem(
                        name=exam_name,
                        score=raw_score,
                        weight=weight,
                        announced_at=announced_at,
                        class_average=class_avg,
                        extra_info=extra,
                    )
                )
        else:
            # Başlıksız (key-value) tablo: Örn. <tr><td>Ara Sınav (%40)</td><td>85</td></tr>
            for cells, _ in rows:
                non_empty = [c for c in cells if c]
                if len(non_empty) < 2:
                    continue
                label, val = non_empty[0], non_empty[1]
                folded_label = tr_ascii_fold(label)
                if any(
                    msg in folded_label
                    for msg in (
                        "kayit bulunamadi",
                        "veri bulunamadi",
                        "tabloda herhangi bir veri",
                    )
                ):
                    continue
                if folded_label in {"harf notu", "harf", "basari harf notu"}:
                    if normalize_score(val):
                        meta["letter_grade"] = normalize_score(val)
                    continue
                if folded_label in {"basari notu", "ortalama", "genel ortalama"}:
                    if normalize_score(val):
                        meta["average"] = normalize_score(val)
                    continue
                if folded_label in {
                    "ders kodu",
                    "ders adi",
                    "ogretim uyesi",
                    "donem",
                    "kredi",
                    "akts",
                }:
                    continue

                weight = ""
                weight_match = re.search(r"\((%\s*\d+|\d+\s*%)\)", label)
                if weight_match:
                    weight = weight_match.group(1).replace(" ", "")
                    label = normalize_whitespace(label.replace(weight_match.group(0), ""))

                exams.append(ExamItem(name=label, score=val, weight=weight))

    plain_text = re.sub(r"<[^>]+>", " ", html or "")
    plain_text = normalize_whitespace(plain_text)
    if "letter_grade" not in meta:
        m_letter = re.search(
            r"Harf\s*Notu\s*[:\-]\s*([A-Z]{2}|[A-Z][0-9]|[FDG][ZMR]?)\b", plain_text
        )
        if m_letter:
            meta["letter_grade"] = m_letter.group(1)
    if "average" not in meta:
        m_avg = re.search(
            r"(?:Başarı\s*Notu|Ortalama)\s*[:\-]\s*(\d{1,3}(?:[.,]\d{1,2})?)\b",
            plain_text,
            flags=re.IGNORECASE,
        )
        if m_avg:
            meta["average"] = m_avg.group(1)

    return exams, meta


def classify_course_table_headers(headers: list[str]) -> dict[str, int]:
    """Ana 'Sınav Sonuçları' ders tablosunun sütun başlıklarını eşleştirir."""
    col_map: dict[str, int] = {}
    for idx, raw in enumerate(headers):
        h = tr_ascii_fold(raw)
        if not h:
            continue
        if any(k in h for k in ("ders kodu", "kod")):
            col_map.setdefault("course_code", idx)
        elif any(k in h for k in ("ders adi", "dersin adi", "ders")):
            col_map.setdefault("course_name", idx)
        elif any(k in h for k in ("donem", "yariyil", "akademik")):
            col_map.setdefault("semester", idx)
        elif any(k in h for k in ("harf", "hbn", "basari harf")):
            col_map.setdefault("letter_grade", idx)
        elif h in {"not", "notu"} or any(
            k in h
            for k in ("ortalama", "basari notu", "yil sonu", "genel not", "puan")
        ):
            col_map.setdefault("average", idx)
        elif any(k in h for k in ("durum", "sonuc")) and "sinav" not in h:
            col_map.setdefault("status", idx)
    return col_map


def build_course_from_row_cells(
    cells: list[str],
    headers: list[str] | None = None,
    fallback_index: int = 1,
) -> CourseGrade | None:
    """Ana tablodaki bir ders satırının hücrelerinden CourseGrade nesnesi üretir."""
    cleaned_cells = [normalize_whitespace(c) for c in cells]
    meaningful = [
        c for c in cleaned_cells if c and tr_ascii_fold(c) not in _BUTTON_NOISE_WORDS
    ]
    if not meaningful:
        return None

    joined_fold = tr_ascii_fold(" ".join(meaningful))
    if any(
        empty_msg in joined_fold
        for empty_msg in (
            "kayit bulunamadi",
            "veri bulunamadi",
            "tabloda herhangi bir veri mevcut degil",
            "no data available",
        )
    ):
        return None

    col_map = classify_course_table_headers(headers or [])

    def _get(field_name: str) -> str:
        idx = col_map.get(field_name)
        if idx is not None and 0 <= idx < len(cleaned_cells):
            val = cleaned_cells[idx]
            if tr_ascii_fold(val) not in _BUTTON_NOISE_WORDS:
                return val
        return ""

    course_code = _get("course_code")
    course_name = _get("course_name")
    semester = _get("semester")
    letter_grade = _get("letter_grade")
    average = _get("average")
    status = _get("status")

    if not course_code and not course_name:
        code_pattern = re.compile(
            r"^[A-ZÇĞİÖŞÜ]{2,6}\s*[-.]?\s*\d{3,4}[A-Z0-9]*$", re.IGNORECASE
        )
        remaining: list[str] = []
        for item in meaningful:
            if not course_code and code_pattern.match(item):
                course_code = item
            elif not letter_grade and re.fullmatch(
                r"(AA|BA|BB|CB|CC|DC|DD|FD|FF|YT|YZ|MU|DZ|GR)", item
            ):
                letter_grade = item
            else:
                remaining.append(item)

        if remaining:
            course_name = max(remaining, key=len)
        else:
            course_name = f"Ders #{fallback_index}"

    return CourseGrade(
        course_code=course_code,
        course_name=course_name or course_code or f"Ders #{fallback_index}",
        semester=semester,
        average=average,
        letter_grade=letter_grade,
        status=status,
    )
