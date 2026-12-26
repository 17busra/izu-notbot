"""Kampüs İZÜ HTML tablo, Türkçe karakter ve 'İncele' modal ayrıştırma testleri."""

from __future__ import annotations

import unittest

from notbot.parsers import (
    build_course_from_row_cells,
    parse_exam_modal_html,
    tr_ascii_fold,
)


class ParserTests(unittest.TestCase):
    def test_turkish_uppercase_dotted_i_folding(self) -> None:
        self.assertEqual(tr_ascii_fold("İNCELE"), "incele")
        self.assertEqual(tr_ascii_fold("İncele"), "incele")
        self.assertEqual(tr_ascii_fold("GÖRÜNTÜLE"), "goruntule")
        self.assertEqual(tr_ascii_fold("SINAV SONUÇLARI"), "sinav sonuclari")
        self.assertEqual(tr_ascii_fold("Sınav Sonuçları"), "sinav sonuclari")

    def test_parse_standard_incele_dialog_table(self) -> None:
        modal_html = """
        <div id="dialog" class="ui-dialog-content">
          <div class="course-summary">Başarı Notu: 84,20 | Harf Notu: BA</div>
          <table class="table table-bordered table-striped">
            <thead>
              <tr>
                <th>Sınav Tipi</th>
                <th>Etki Oranı (%)</th>
                <th>Sınav Notu</th>
                <th>Sınıf Ortalaması</th>
                <th>İlan Tarihi</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>Ara Sınav</td>
                <td>%40</td>
                <td>80</td>
                <td>61,5</td>
                <td>18.11.2026</td>
              </tr>
              <tr>
                <td>Yarıyıl Sonu Sınavı</td>
                <td>%60</td>
                <td>87</td>
                <td>64,0</td>
                <td>09.01.2027</td>
              </tr>
            </tbody>
          </table>
        </div>
        """
        exams, meta = parse_exam_modal_html(modal_html)
        self.assertEqual(len(exams), 2)
        self.assertEqual(exams[0].name, "Ara Sınav")
        self.assertEqual(exams[0].weight, "%40")
        self.assertEqual(exams[0].score, "80")
        self.assertEqual(exams[0].class_average, "61,5")
        self.assertEqual(exams[1].name, "Yarıyıl Sonu Sınavı")
        self.assertEqual(exams[1].score, "87")
        self.assertEqual(meta["letter_grade"], "BA")
        self.assertEqual(meta["average"], "84,20")

    def test_parse_headerless_key_value_incele_table_and_unannounced_rows(self) -> None:
        modal_html = """
        <table>
          <tr><td>Ara Sınav (%40)</td><td>90</td></tr>
          <tr><td>Final (%60)</td><td>Açıklanmadı</td></tr>
          <tr><td>Harf Notu</td><td>-</td></tr>
        </table>
        """
        exams, meta = parse_exam_modal_html(modal_html)
        self.assertEqual(len(exams), 2)
        self.assertEqual(exams[0].name, "Ara Sınav")
        self.assertEqual(exams[0].weight, "%40")
        self.assertEqual(exams[0].score, "90")
        self.assertTrue(exams[0].is_announced)
        self.assertEqual(exams[1].name, "Final")
        self.assertEqual(exams[1].score, "")
        self.assertFalse(exams[1].is_announced)
        self.assertNotIn("letter_grade", meta)

    def test_build_course_from_row_cells_with_headers(self) -> None:
        headers = [
            "Ders Kodu",
            "Ders Adı",
            "Kredi",
            "Ortalama",
            "Harf Notu",
            "Durumu",
            "İşlem",
        ]
        cells = [
            "YZM204",
            "Nesneye Yönelik Programlama",
            "4",
            "88",
            "BA",
            "Geçti",
            "İncele",
        ]
        course = build_course_from_row_cells(cells, headers=headers)
        self.assertIsNotNone(course)
        assert course is not None
        self.assertEqual(course.course_code, "YZM204")
        self.assertEqual(course.course_name, "Nesneye Yönelik Programlama")
        self.assertEqual(course.average, "88")
        self.assertEqual(course.letter_grade, "BA")
        self.assertEqual(course.status, "Geçti")

    def test_live_izu_kampus_course_row_headers(self) -> None:
        headers = [
            "Ders Kodu",
            "Ders Adı",
            "Öğretim Üyesi",
            "İlan Tarihi",
            "Not",
            "Harf Notu",
            "İncele",
        ]
        cells = [
            "YAM 397",
            "Staj I",
            "Arş. Gör. Yavuz Mert BOZKURT",
            "17.09.2026",
            "85",
            "DV",
            "İncele",
        ]
        course = build_course_from_row_cells(cells, headers=headers)
        self.assertIsNotNone(course)
        assert course is not None
        self.assertEqual(course.course_code, "YAM 397")
        self.assertEqual(course.course_name, "Staj I")
        self.assertEqual(course.average, "85")
        self.assertEqual(course.letter_grade, "DV")

    def test_empty_datatable_row_returns_none(self) -> None:
        self.assertIsNone(
            build_course_from_row_cells(["Tabloda herhangi bir veri mevcut değil"])
        )


if __name__ == "__main__":
    unittest.main()
