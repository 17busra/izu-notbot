"""Playwright tabanlı İZÜ Kampüs (https://kampus.izu.edu.tr) otomasyon motoru.

Kritik Kampüs İZÜ Mimari Detayları:
1. Giriş formu (#LoginForm): E-posta (#user_name), Şifre (#user_pas) ve 'Giriş Yap' submit butonu.
2. Sayfa kabuğu (<div id="body_load" onabort="$$.cikis();">): Tarayıcı yenilemesi (F5 / page.reload)
   oturumu anında düşürür! Bu nedenle giriş yapıldıktan sonra ASLA page.reload() çağrılmaz.
3. Yenileme işlemi yalnızca 'Sınav Sonuçları' ekranındaki 'Görüntüle' butonuna basılarak AJAX
   üzerinden yapılır.
4. Oturum zaman aşımına uğramışsa veya sistemden çıkılmışsa bot bunu algılar, otomatik olarak
   yeniden giriş yapar ve kaldığı yerden devam eder.
5. Her ders satırındaki 'İncele' butonları tek tek açılır, jQuery UI (#dialog) / Bootstrap Modal /
   SweetAlert2 veya satır içi detay tablosu okunup kapatılarak tüm sınav notları toplanır.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Playwright

from notbot.config import BotConfig
from notbot.models import CourseGrade, GradeSnapshot
from notbot.parsers import (
    build_course_from_row_cells,
    parse_exam_modal_html,
    tr_ascii_fold,
)

logger = logging.getLogger("notbot.scraper")


class ScraperError(RuntimeError):
    """Genel Kampüs otomasyon hatası."""


class AuthenticationError(ScraperError):
    """E-posta/şifre hatası veya giriş engeli."""


class TwoFactorRequiredError(AuthenticationError):
    """SMS veya ek doğrulama gerektiğinde fırlatılır."""


class SessionExpiredError(ScraperError):
    """Kampüs oturumu düştüğünde yeniden giriş tetiklemek için fırlatılır."""


def _load_playwright_api() -> tuple[Any, type[Exception], type[Exception]]:
    """Playwright modülünü yalnızca tarayıcı oturumu başlatıldığında yükler."""
    try:
        from playwright.sync_api import (
            Error as PwError,
            TimeoutError as PwTimeoutError,
            sync_playwright as pw_factory,
        )

        return pw_factory, PwError, PwTimeoutError
    except ModuleNotFoundError as exc:
        raise ScraperError(
            "Playwright kurulu değil! Lütfen şu komutları çalıştırın:\n"
            "  pip install -r requirements.txt && playwright install chromium"
        ) from exc


class KampusSession:
    """Kampüs İZÜ tarayıcı oturumunu yönetir (hem tek seferlik hem 7/24 açık sekme modu için)."""

    def __init__(self, config: BotConfig) -> None:
        self.config = config
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def __enter__(self) -> KampusSession:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def start(self) -> None:
        """Playwright Chromium oturumunu başlatır."""
        if self._page is not None and not self._page.is_closed():
            return

        sync_playwright, _, _ = _load_playwright_api()
        self.close()
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self.config.headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        self._context = self._browser.new_context(
            locale="tr-TR",
            timezone_id="Europe/Istanbul",
            viewport={"width": 1440, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        self._page = self._context.new_page()
        self._page.set_default_timeout(20_000)

    def close(self) -> None:
        """Tarayıcı kaynaklarını güvenli biçimde serbest bırakır."""
        for resource in (self._page, self._context, self._browser):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None

    @property
    def page(self) -> Page:
        if self._page is None or self._page.is_closed():
            self.start()
        assert self._page is not None
        return self._page

    # -------------------------------------------------------------------------
    # Oturum & AJAX yardımcıları
    # -------------------------------------------------------------------------

    def _pw_errors(self) -> tuple[type[Exception], type[Exception]]:
        _, pw_err, pw_timeout = _load_playwright_api()
        return pw_err, pw_timeout

    def _wait_for_ajax_idle(self, timeout_ms: int = 12_000) -> None:
        """jQuery AJAX isteklerinin ve yükleniyor katmanlarının tamamlanmasını bekler."""
        _, pw_timeout = self._pw_errors()
        page = self.page
        try:
            page.wait_for_function(
                """() => {
                    const jqIdle = !window.jQuery || window.jQuery.active === 0;
                    const blockers = document.querySelectorAll(
                        '.blockUI, .blockOverlay, #loading, .preloader, .jqx-grid-load'
                    );
                    let blockerVisible = false;
                    for (const el of blockers) {
                        const style = window.getComputedStyle(el);
                        if (style.display !== 'none' && style.visibility !== 'hidden' && el.offsetWidth > 0) {
                            blockerVisible = true;
                            break;
                        }
                    }
                    return jqIdle && !blockerVisible;
                }""",
                timeout=timeout_ms,
            )
        except pw_timeout:
            # Uzun açık bağlantı (long-polling) varsa akışı bloklamadan devam et
            pass

    def _is_logged_out(self) -> bool:
        """Sayfanın giriş ekranına düşüp düşmediğini kontrol eder."""
        page = self.page
        url_lower = (page.url or "").lower()
        if url_lower in {"", "about:blank"} or "/login" in url_lower:
            return True

        try:
            login_visible = page.evaluate(
                """() => {
                    const form = document.querySelector('#LoginForm, input#user_name');
                    if (!form) return false;
                    const style = window.getComputedStyle(form);
                    return style.display !== 'none' && style.visibility !== 'hidden' && form.offsetWidth > 0;
                }"""
            )
            if login_visible:
                return True

            # Oturum sonlandı uyarısı (SweetAlert2 / Dialog) kontrolü
            alert_text = page.evaluate(
                """() => {
                    const selectors = ['.swal2-popup', '.noty_bar', '.ui-dialog'];
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el && el.offsetWidth > 0) {
                            return el.innerText || '';
                        }
                    }
                    return '';
                }"""
            )
            folded_alert = tr_ascii_fold(alert_text)
            if any(
                kw in folded_alert
                for kw in (
                    "oturum suresi doldu",
                    "oturumunuz sonlandirildi",
                    "tekrar giris yapiniz",
                    "giris yapmaniz gerekmektedir",
                )
            ):
                return True
        except Exception:
            return True

        return False

    def _read_visible_error_popup(self) -> str:
        """Giriş ekranında SweetAlert2, Noty veya jQuery Dialog hata mesajını okur."""
        try:
            msg = self.page.evaluate(
                """() => {
                    const candidates = [
                        '.swal2-popup .swal2-html-container',
                        '.swal2-popup .swal2-content',
                        '.swal2-popup .swal2-title',
                        '.noty_text',
                        '#dialog',
                        '.ui-dialog-content',
                        '.alert-danger'
                    ];
                    for (const sel of candidates) {
                        const el = document.querySelector(sel);
                        if (el && el.offsetWidth > 0 && (el.innerText || '').trim()) {
                            return el.innerText.trim();
                        }
                    }
                    return '';
                }"""
            )
            return " ".join(str(msg).split())
        except Exception:
            return ""

    # -------------------------------------------------------------------------
    # 1. Giriş (Login) İşlemi
    # -------------------------------------------------------------------------

    def login(self) -> None:
        """kampus.izu.edu.tr/login üzerinden e-posta ve şifre ile oturum açar."""
        page = self.page
        logger.info("🔐 Kampüs İZÜ giriş sayfasına bağlanılıyor...")

        page.goto(self.config.kampus_login_url, wait_until="domcontentloaded", timeout=30_000)
        self._wait_for_ajax_idle(timeout_ms=8_000)

        # Zaten aktif bir oturum açıksa tekrar form doldurma
        if not self._is_logged_out():
            logger.info("✅ Kampüs oturumu zaten açık.")
            return

        email_input = page.locator("input#user_name, input[name='username']").first
        password_input = page.locator("input#user_pas, input[name='password']").first
        submit_btn = page.locator(
            "#LoginForm button[type='submit'], button:has-text('Giriş Yap')"
        ).first

        _, pw_timeout = self._pw_errors()
        try:
            email_input.wait_for(state="visible", timeout=15_000)
            password_input.wait_for(state="visible", timeout=15_000)
        except pw_timeout as exc:
            raise ScraperError(
                "Kampüs giriş formu yüklenemedi (#user_name / #user_pas bulunamadı)."
            ) from exc

        email_input.fill(self.config.izu_email)
        password_input.fill(self.config.izu_password)
        submit_btn.click()

        # Giriş sonrası yönlendirme veya hata penceresini bekle
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            self._wait_for_ajax_idle(timeout_ms=5_000)

            # SMS / 2FA doğrulaması kontrolü
            sms_prompt = page.evaluate(
                """() => {
                    const smsEl = document.querySelector(
                        'input[name*="sms" i], input[id*="sms" i], .sms-dogrulama, #smsDogrulama'
                    );
                    return Boolean(smsEl && smsEl.offsetWidth > 0);
                }"""
            )
            if sms_prompt:
                raise TwoFactorRequiredError(
                    "Kampüs hesabınızda SMS doğrulaması (2FA) istendi. Otomatik kontrol için "
                    "hesap ayarlarından SMS doğrulamasını kontrol edin."
                )

            if not self._is_logged_out():
                logger.info("✅ Kampüs İZÜ oturumu başarıyla açıldı.")
                return

            popup_error = self._read_visible_error_popup()
            if popup_error:
                raise AuthenticationError(f"Kampüs girişi başarısız: {popup_error}")

        raise AuthenticationError(
            "Kampüs girişi zaman aşımına uğradı. Lütfen IZU_EMAIL ve IZU_PASSWORD bilgilerinizi kontrol edin."
        )

    # -------------------------------------------------------------------------
    # 2. Sol Menüden "Sınav Sonuçları" Ekranına Geçiş & "Görüntüle"
    # -------------------------------------------------------------------------

    def _is_on_exam_results_view(self) -> bool:
        """Şu anda aktif ekranın 'Sınav Sonuçları' (/Ogr/OgrDersSinav) olup olmadığını kontrol eder."""
        try:
            if "/ogr/ogrderssinav" in (self.page.url or "").lower():
                has_btn = self.page.evaluate(
                    "() => Boolean(document.querySelector('#OgrDersDonemSecBtn, #DersDonemParcaView'))"
                )
                if has_btn:
                    return True

            return bool(
                self.page.evaluate(
                    """() => {
                        if (document.querySelector('#OgrDersDonemSecBtn, #DersDonemParcaView')) {
                            return true;
                        }
                        const fold = (s) => (s || '')
                            .replace(/İ/g, 'i').replace(/I/g, 'i').replace(/ı/g, 'i')
                            .replace(/Ğ/g, 'g').replace(/ğ/g, 'g')
                            .replace(/Ü/g, 'u').replace(/ü/g, 'u')
                            .replace(/Ş/g, 's').replace(/ş/g, 's')
                            .replace(/Ö/g, 'o').replace(/ö/g, 'o')
                            .replace(/Ç/g, 'c').replace(/ç/g, 'c')
                            .replace(/\\u0307/g, '')
                            .toLowerCase();

                        const headers = document.querySelectorAll(
                            'h1, h2, h3, h4, .page-title, .breadcrumb, .widget-header, .panel-heading, .crumbs'
                        );
                        for (const h of headers) {
                            if (h.offsetWidth > 0 && fold(h.innerText).includes('sinav sonuc')) {
                                return true;
                            }
                        }
                        return false;
                    }"""
                )
            )
        except Exception:
            return False

    def navigate_to_exam_results(self) -> None:
        """Sol menüde bulunan 'Sınav Sonuçları' bağlantısını bulur (kapalı alt menüyse açar) ve tıklar."""
        if self._is_logged_out():
            raise SessionExpiredError("Sol menüye geçilirken oturumun kapalı olduğu algılandı.")

        self._close_any_open_modals()

        # 7/24 açık sekme modunda zaten Sınav Sonuçları ekranındaysak menüye tekrar basmaya gerek yok
        if self._is_on_exam_results_view():
            logger.debug("Zaten Sınav Sonuçları ekranındayız; sayfa yenilenmeden devam ediliyor.")
            return

        logger.info("📂 Sol menüden 'Sınav Sonuçları' ekranı açılıyor...")
        page = self.page

        clicked = page.evaluate(
            """() => {
                // 1) Öncelikle gerçek Kampüs İZÜ menü seçicisini (#sidebar a[menuilsemno="2055"]) dene
                let target = document.querySelector('#sidebar a[menuilsemno="2055"], a[menuilsemno="2055"]');

                const fold = (s) => (s || '')
                    .replace(/İ/g, 'i').replace(/I/g, 'i').replace(/ı/g, 'i')
                    .replace(/Ğ/g, 'g').replace(/ğ/g, 'g')
                    .replace(/Ü/g, 'u').replace(/ü/g, 'u')
                    .replace(/Ş/g, 's').replace(/ş/g, 's')
                    .replace(/Ö/g, 'o').replace(/ö/g, 'o')
                    .replace(/Ç/g, 'c').replace(/ç/g, 'c')
                    .replace(/\\u0307/g, '')
                    .toLowerCase()
                    .replace(/\\s+/g, ' ')
                    .trim();

                if (!target) {
                    const links = Array.from(document.querySelectorAll('#sidebar a, a, li.menu-item, span.title'));
                    target = links.find(el => {
                        const txt = fold(el.textContent);
                        return txt === 'sinav sonuclari' || txt === 'sinav sonucu';
                    });
                    if (!target) {
                        target = links.find(el => fold(el.textContent).includes('sinav sonuc'));
                    }
                }
                if (!target) return false;

                const anchor = target.tagName.toLowerCase() === 'a' ? target : (target.closest('a') || target);

                // Kapalı akordeon / alt menü içindeyse önce üst menüleri aç
                const parentMenus = [];
                let curr = anchor.parentElement;
                while (curr && curr !== document.body) {
                    if (curr.tagName.toLowerCase() === 'li') {
                        const toggle = curr.querySelector(':scope > a');
                        if (toggle && toggle !== anchor) {
                            parentMenus.unshift(toggle);
                        }
                    }
                    curr = curr.parentElement;
                }

                if (anchor.offsetParent === null) {
                    for (const parentToggle of parentMenus) {
                        try { parentToggle.click(); } catch (_) {}
                    }
                }

                anchor.click();
                return true;
            }"""
        )

        if not clicked:
            raise ScraperError(
                "Sol menüde 'Sınav Sonuçları' bağlantısı bulunamadı. Kampüs arayüzü değişmiş veya "
                "oturum tam yüklenmemiş olabilir."
            )

        time.sleep(0.6)
        self._wait_for_ajax_idle(timeout_ms=15_000)

        if self._is_logged_out():
            raise SessionExpiredError("Sınav Sonuçları açılırken oturum düştü.")

    def click_goruntule(self) -> bool:
        """Sayfayı yenilemeden (F5 yapmadan) yalnızca notları tazeleyen 'Görüntüle' düğmesine basar."""
        if self._is_logged_out():
            raise SessionExpiredError("Görüntüle butonuna basılmadan önce oturum düştü.")

        self._close_any_open_modals()
        page = self.page

        clicked = page.evaluate(
            """() => {
                // 1) Öncelikle gerçek Kampüs İZÜ 'Görüntüle' butonu (#OgrDersDonemSecBtn)
                const exactBtn = document.querySelector('#OgrDersDonemSecBtn');
                if (exactBtn && (exactBtn.offsetWidth > 0 || exactBtn.offsetHeight > 0)) {
                    exactBtn.scrollIntoView({ block: 'center' });
                    exactBtn.click();
                    return true;
                }

                const fold = (s) => (s || '')
                    .replace(/İ/g, 'i').replace(/I/g, 'i').replace(/ı/g, 'i')
                    .replace(/Ğ/g, 'g').replace(/ğ/g, 'g')
                    .replace(/Ü/g, 'u').replace(/ü/g, 'u')
                    .replace(/Ş/g, 's').replace(/ş/g, 's')
                    .replace(/Ö/g, 'o').replace(/ö/g, 'o')
                    .replace(/Ç/g, 'c').replace(/ç/g, 'c')
                    .replace(/\\u0307/g, '')
                    .toLowerCase()
                    .replace(/\\s+/g, ' ')
                    .trim();

                const candidates = Array.from(
                    document.querySelectorAll('button, a, input[type="button"], input[type="submit"], span.btn')
                );
                for (const el of candidates) {
                    if (el.offsetWidth === 0 && el.offsetHeight === 0) continue;
                    const label = fold(el.innerText || el.value || el.getAttribute('title') || '');
                    if (label === 'goruntule' || label.includes('goruntule')) {
                        el.scrollIntoView({ block: 'center' });
                        el.click();
                        return true;
                    }
                }
                return false;
            }"""
        )

        if clicked:
            logger.info("🔄 'Görüntüle' düğmesine basıldı, not tablosu yenileniyor...")
            time.sleep(0.5)
            self._wait_for_ajax_idle(timeout_ms=15_000)
        else:
            logger.debug("'Görüntüle' düğmesi görünür değil, mevcut tablo üzerinden devam ediliyor.")

        if self._is_logged_out():
            raise SessionExpiredError("'Görüntüle' sonrası oturum süresi doldu.")

        return bool(clicked)

    # -------------------------------------------------------------------------
    # 3. Ders Tablosunu ve Tek Tek Tüm "İncele" Butonlarını Okuma
    # -------------------------------------------------------------------------

    def _close_any_open_modals(self) -> None:
        """Açık kalmış jQuery UI (#dialog), Bootstrap Modal veya SweetAlert2 pencerelerini kapatır."""
        page = self.page
        try:
            closed_any = page.evaluate(
                """() => {
                    let acted = false;
                    // 1. jQuery UI Dialog (#dialog)
                    if (window.jQuery) {
                        try {
                            const $dlg = window.jQuery('.ui-dialog-content:visible');
                            if ($dlg.length && typeof $dlg.dialog === 'function') {
                                $dlg.dialog('close');
                                acted = true;
                            }
                        } catch (_) {}
                        try {
                            const $mdl = window.jQuery('.modal:visible');
                            if ($mdl.length && typeof $mdl.modal === 'function') {
                                $mdl.modal('hide');
                                acted = true;
                            }
                        } catch (_) {}
                    }

                    // 2. Görünür kapatma butonları
                    const closeSelectors = [
                        '.ui-dialog:visible .ui-dialog-titlebar-close',
                        '.modal.in .close, .modal.show .close, .modal.in .btn-close, .modal.show .btn-close',
                        '.modal.in [data-dismiss="modal"], .modal.show [data-bs-dismiss="modal"]',
                        '.swal2-container .swal2-close',
                        '.swal2-container .swal2-confirm'
                    ];
                    for (const sel of closeSelectors) {
                        const btns = document.querySelectorAll(sel);
                        for (const btn of btns) {
                            if (btn.offsetWidth > 0 || btn.offsetHeight > 0) {
                                btn.click();
                                acted = true;
                            }
                        }
                    }

                    // 3. 'Kapat' / 'Tamam' yazılı modal içi butonlar
                    const modals = document.querySelectorAll('.ui-dialog, .modal, .swal2-popup');
                    for (const m of modals) {
                        if (m.offsetWidth === 0) continue;
                        const buttons = m.querySelectorAll('button, a.btn');
                        for (const b of buttons) {
                            const t = (b.innerText || '').trim().toLowerCase();
                            if (t === 'kapat' || t === 'tamam' || t === '×' || t === 'x') {
                                b.click();
                                acted = true;
                            }
                        }
                    }
                    return acted;
                }"""
            )
            if closed_any:
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                time.sleep(0.25)
        except Exception:
            pass

    def _collect_courses_and_incele_targets(self) -> list[dict[str, Any]]:
        """Ana Sınav Sonuçları tablosundaki tüm ders satırlarını ve 'İncele' buton indekslerini toplar."""
        raw_rows: list[dict[str, Any]] = self.page.evaluate(
            """() => {
                const fold = (s) => (s || '')
                    .replace(/İ/g, 'i').replace(/I/g, 'i').replace(/ı/g, 'i')
                    .replace(/Ğ/g, 'g').replace(/ğ/g, 'g')
                    .replace(/Ü/g, 'u').replace(/ü/g, 'u')
                    .replace(/Ş/g, 's').replace(/ş/g, 's')
                    .replace(/Ö/g, 'o').replace(/ö/g, 'o')
                    .replace(/Ç/g, 'c').replace(/ç/g, 'c')
                    .replace(/\\u0307/g, '')
                    .toLowerCase()
                    .replace(/\\s+/g, ' ')
                    .trim();

                const isVisible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    return style.display !== 'none' && style.visibility !== 'hidden' && el.offsetWidth > 0;
                };

                const isInModal = (el) => Boolean(el.closest('.ui-dialog, .modal, .swal2-popup'));

                const isInceleControl = (el) => {
                    if (!isVisible(el) || isInModal(el)) return false;
                    const txt = fold(
                        el.innerText || el.value || el.getAttribute('title') || el.getAttribute('data-original-title') || ''
                    );
                    return txt === 'incele' || txt.includes('incele');
                };

                // Tüm görünür 'İncele' kontrollerini indeksle ve data-notbot-incele-idx işareti koy
                document.querySelectorAll('[data-notbot-incele-idx]').forEach(el => {
                    el.removeAttribute('data-notbot-incele-idx');
                });

                const clickableControls = Array.from(
                    document.querySelectorAll('button, a, input[type="button"], span.btn, i[onclick], div.btn')
                ).filter(isInceleControl);

                // İç içe geçmiş (örn. <button><span>İncele</span></button>) çift eşleşmeleri temizle
                const uniqueButtons = clickableControls.filter(
                    el => !clickableControls.some(other => other !== el && other.contains(el))
                );

                uniqueButtons.forEach((btn, idx) => {
                    btn.setAttribute('data-notbot-incele-idx', String(idx));
                });

                const results = [];
                const seenRowElements = new Set();

                const isDetailRow = (rowEl) => {
                    if (!rowEl) return false;
                    const rid = (rowEl.getAttribute('id') || '').toLowerCase();
                    return rid.startsWith('tr_nt_id') || rid.startsWith('tr_detay');
                };

                // 1) Önce İncele butonlarının (a.acbuton vb.) bulunduğu ders satırlarını yakala
                uniqueButtons.forEach((btn, idx) => {
                    const onclickRaw = btn.getAttribute('onclick') || '';
                    const toggleMatch = onclickRaw.match(/toggle\\(\\s*['"]([^'"]+)['"]\\s*\\)/i);
                    const targetRowId = toggleMatch ? toggleMatch[1] : '';

                    const row = btn.closest('tr, [role="row"]');
                    if (row) {
                        seenRowElements.add(row);
                        const table = row.closest('table, [role="grid"]');
                        let headers = [];
                        if (table && table.tagName.toLowerCase() === 'table') {
                            headers = Array.from(table.querySelectorAll(':scope > thead th, :scope > thead td, :scope > tr:first-child th'))
                                .map(th => (th.innerText || th.textContent || '').trim());
                        } else if (table) {
                            headers = Array.from(table.querySelectorAll('[role="columnheader"]'))
                                .map(th => (th.innerText || th.textContent || '').trim());
                        }
                        const cells = Array.from(row.querySelectorAll(':scope > td, :scope > [role="gridcell"]'))
                            .map(c => (c.innerText || c.textContent || '').trim());
                        results.push({
                            inceleIndex: idx,
                            targetRowId,
                            headers,
                            cells
                        });
                    } else {
                        results.push({
                            inceleIndex: idx,
                            targetRowId,
                            headers: [],
                            cells: [btn.parentElement ? (btn.parentElement.innerText || '').trim() : '']
                        });
                    }
                });

                // 2) Aynı tabloda olup henüz 'İncele' butonu olmayan diğer ders satırlarını da ekle (detay #tr_nt_idN satırlarını hariç tut!)
                const fallbackTable = document.querySelector('#DersDonemParcaView table');
                const mainTable = uniqueButtons.length > 0
                    ? (uniqueButtons[0].closest('table, [role="grid"]') || fallbackTable)
                    : fallbackTable;

                if (mainTable) {
                    let headers = [];
                    let allRows = [];
                    if (mainTable.tagName.toLowerCase() === 'table') {
                        headers = Array.from(mainTable.querySelectorAll(':scope > thead th, :scope > thead td, :scope > tr:first-child th'))
                            .map(th => (th.innerText || th.textContent || '').trim());
                        allRows = Array.from(mainTable.querySelectorAll(':scope > tbody > tr'));
                    } else {
                        headers = Array.from(mainTable.querySelectorAll('[role="columnheader"]'))
                            .map(th => (th.innerText || th.textContent || '').trim());
                        allRows = Array.from(mainTable.querySelectorAll('[role="row"]'));
                    }
                    for (const r of allRows) {
                        if (seenRowElements.has(r) || isDetailRow(r) || !isVisible(r)) continue;
                        const cells = Array.from(r.querySelectorAll(':scope > td, :scope > [role="gridcell"]'))
                            .map(c => (c.innerText || c.textContent || '').trim());
                        if (cells.some(Boolean)) {
                            results.push({
                                inceleIndex: null,
                                targetRowId: '',
                                headers,
                                cells
                            });
                        }
                    }
                }

                return results;
            }"""
        )
        return raw_rows

    def _open_incele_and_get_html(self, incele_idx: int, target_row_id: str = "") -> str:
        """Belirtilen indeksteki 'İncele' (a.acbuton) butonuna tıklar, açılan #tr_nt_idN satırını veya modalı okur."""
        page = self.page

        before_table_count: int = page.evaluate(
            "() => document.querySelectorAll('#body_load table').length"
        )

        btn = page.locator(f"[data-notbot-incele-idx='{incele_idx}']").first
        btn.scroll_into_view_if_needed(timeout=5_000)
        btn.click(timeout=8_000)

        self._wait_for_ajax_idle(timeout_ms=8_000)

        # Kampüs İZÜ'de İncele butonu $$.NotGoruntule.toggle('tr_nt_idN') çağırır.
        # Eğer sınav detayı henüz sisteme girilmemişse #tr_nt_idN DOM'da hiç bulunmaz (anında boş döner, 8 sn beklemez!).
        detail_html: str = page.evaluate(
            """({ targetRowId, prevTableCount }) => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const s = window.getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden' && el.offsetWidth > 0;
                };

                // 1) Kampüs İZÜ satır içi detay satırı (#tr_nt_id0, #tr_nt_id1, ...)
                if (targetRowId) {
                    const targetRow = document.getElementById(targetRowId);
                    if (targetRow && (targetRow.innerHTML || '').trim()) {
                        return targetRow.innerHTML;
                    }
                }

                // 2) jQuery UI Dialog (#dialog / .ui-dialog)
                const dialogs = Array.from(document.querySelectorAll('.ui-dialog'));
                for (const dlg of dialogs) {
                    if (isVisible(dlg)) {
                        const content = dlg.querySelector('.ui-dialog-content') || dlg;
                        if ((content.innerHTML || '').trim()) return content.innerHTML;
                    }
                }

                // 3) Bootstrap Modal
                const modals = Array.from(document.querySelectorAll('.modal.in, .modal.show, .modal'));
                for (const mdl of modals) {
                    if (isVisible(mdl)) {
                        const body = mdl.querySelector('.modal-body, .modal-content') || mdl;
                        if ((body.innerHTML || '').trim()) return body.innerHTML;
                    }
                }

                // 4) SweetAlert2 Popup
                const swal = document.querySelector('.swal2-popup');
                if (isVisible(swal)) {
                    const container = swal.querySelector('.swal2-html-container') || swal;
                    if ((container.innerHTML || '').trim()) return container.innerHTML;
                }

                // 5) Dinamik eklenen yeni detay tablosu
                const currentTables = Array.from(document.querySelectorAll('#body_load table'));
                if (currentTables.length > prevTableCount) {
                    const newest = currentTables[currentTables.length - 1];
                    if (isVisible(newest)) {
                        return newest.outerHTML;
                    }
                }

                return '';
            }""",
            {"targetRowId": target_row_id, "prevTableCount": before_table_count},
        )

        # Eğer #tr_nt_idN satırı açıldıysa düzenli kalması için tekrar kapat
        if target_row_id and detail_html:
            try:
                page.evaluate(
                    """(rid) => {
                        const r = document.getElementById(rid);
                        if (r && r.offsetWidth > 0 && window.$$ && window.$$.NotGoruntule && typeof window.$$.NotGoruntule.toggle === 'function') {
                            window.$$.NotGoruntule.toggle(rid);
                        }
                    }""",
                    target_row_id,
                )
            except Exception:
                pass

        self._close_any_open_modals()
        time.sleep(0.15)
        return detail_html

    def _scrape_exam_results_once(self) -> GradeSnapshot:
        """Tek bir kontrol adımı: Oturumu doğrular, Sınav Sonuçları -> Görüntüle -> tüm İncele'leri okur."""
        if self._is_logged_out():
            self.login()

        self.navigate_to_exam_results()
        self.click_goruntule()

        raw_rows = self._collect_courses_and_incele_targets()
        incele_total = sum(1 for r in raw_rows if r.get("inceleIndex") is not None)

        if self.config.mask_logs:
            logger.info(
                "📋 Sınav Sonuçları yüklendi: %d ders satırı, %d 'İncele' butonu bulundu.",
                len(raw_rows),
                incele_total,
            )
        else:
            logger.info(
                "📋 %d ders satırı bulundu (%d adet 'İncele' detayı tek tek açılıyor)...",
                len(raw_rows),
                incele_total,
            )

        courses: list[CourseGrade] = []
        for idx, row_info in enumerate(raw_rows, start=1):
            course = build_course_from_row_cells(
                cells=row_info.get("cells", []),
                headers=row_info.get("headers", []),
                fallback_index=idx,
            )
            if course is None:
                continue

            incele_idx = row_info.get("inceleIndex")
            target_row_id = str(row_info.get("targetRowId") or "")
            if incele_idx is not None:
                if self._is_logged_out():
                    raise SessionExpiredError("'İncele' adımı sırasında oturum düştü.")

                detail_html = self._open_incele_and_get_html(
                    int(incele_idx), target_row_id=target_row_id
                )
                if detail_html:
                    exams, meta = parse_exam_modal_html(detail_html)
                    course.exams = exams
                    if not course.letter_grade and meta.get("letter_grade"):
                        course.letter_grade = meta["letter_grade"]
                    if not course.average and meta.get("average"):
                        course.average = meta["average"]

                if not self.config.mask_logs:
                    announced_count = sum(1 for e in course.exams if e.is_announced)
                    logger.info(
                        "  🔎 [%d/%d] %s -> %d sınav kalemi (%d açıklanmış)",
                        idx,
                        len(raw_rows),
                        course.display_title,
                        len(course.exams),
                        announced_count,
                    )

            courses.append(course)

        return GradeSnapshot(courses=courses)

    def fetch_grades(self, max_attempts: int = 2) -> GradeSnapshot:
        """Oturum düşmelerine ve geçici tarayıcı hatalarına karşı otomatik kurtarmalı not çekme."""
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                return self._scrape_exam_results_once()
            except AuthenticationError:
                # Yanlış şifre veya 2FA durumunda tekrar denemek hesabı kilitleyebileceği için anında dur
                raise
            except SessionExpiredError as exc:
                last_error = exc
                logger.warning(
                    "⚠️ Kampüs oturumu kapanmış (%s). Otomatik yeniden giriş yapılıyor (Deneme %d/%d)...",
                    exc,
                    attempt,
                    max_attempts,
                )
                try:
                    self.login()
                except AuthenticationError:
                    raise
                except Exception as login_exc:
                    last_error = login_exc
                    self.close()
                    self.start()
            except Exception as exc:
                pw_err, _ = self._pw_errors()
                if not isinstance(exc, (pw_err, ScraperError)):
                    raise
                last_error = exc
                logger.warning(
                    "⚠️ Tarayıcı/ağ hatası oluştu (%s). Oturum tazeleniyor (Deneme %d/%d)...",
                    exc,
                    attempt,
                    max_attempts,
                )
                self.close()
                if attempt < max_attempts:
                    time.sleep(2.0)
                    self.start()

        raise ScraperError(f"Notlar çekilemedi: {last_error}") from last_error
