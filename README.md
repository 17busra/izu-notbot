# 🎓 İZÜ NotBot — Kampüs Sınav Sonucu Takip & Bildirim Otomasyonu

[![CI Unit Tests](https://github.com/17busra/izu-notbot/actions/workflows/ci.yml/badge.svg)](https://github.com/17busra/izu-notbot/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![Playwright](https://img.shields.io/badge/automation-Playwright-2EAD33)](https://playwright.dev/python/)
[![Security: AES-256-GCM](https://img.shields.io/badge/security-AES--256--GCM-6f42c1)](#güvenlik-gizlilik-ve-etik-tasarım)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

**İZÜ NotBot**, sınav dönemlerinde sürekli sisteme girip sayfa kontrol etme zahmetini ortadan kaldırmak için geliştirilmiş, **%100 ücretsiz bulut tabanlı**, **etkileşimli kayıt destekli** ve **gizlilik öncelikli (AES-256-GCM şifreli)** bir sınav ve **Harf Notu** bildirim botudur.

Öğrenciler doğrudan **Resmi WhatsApp Botuna** veya **Telegram Botuna** mesaj atarak kendi Kampüs e-posta ve şifreleriyle saniyeler içinde kayıt olur; bot her **5 dakikada bir** `https://kampus.izu.edu.tr` üzerindeki **Sınav Sonuçları**, **Harf Notları** ve **İncele** detaylarını kontrol ederek yeni bir not veya harf notu açıklandığında **bizzat bot hesabından gerçek sesli bildirim** gönderir!

---

## 💬 Etkileşimli Bot Nasıl Çalışır?

1. Kullanıcı WhatsApp veya Telegram üzerinden bota Kampüs e-postasını ve şifresini yazar:
   ```text
   ad.soyad@std.izu.edu.tr KampusSifrem123
   ```
2. Bot şifre mesajını (Telegram'da) sohbet ekranından anında siler, Kampüs'e giriş yaparak hesabı doğrular, mevcut dersleri şifreli kasaya (`AES-256-GCM`) kaydeder ve yanıt verir:
   > **✅ Tamam, kaydınız oluşturuldu! Yeni bir sınav notunuz veya Harf Notunuz girildiğinde size anında bildirim olarak atacağım.**
3. Kullanıcı istediği an bota **`notlarım`** yazarak anlık tablosunu çekebilir, **`durum`** yazarak son kontrol saatini görebilir veya **`iptal`** yazarak kaydını ve şifresini sistemden tamamen silebilir.

---

## ✨ Öne Çıkan Mühendislik Özellikleri

- 🔄 **Oturum Koruma (`Görüntüle` AJAX Yenilemesi & Otomatik Yeniden Giriş):** Kampüs arayüzünde tarayıcı yenilemesi (`F5`) oturumu sonlandırdığı için (`onabort="$$.cikis()"`), 7/24 açık sekme modunda sayfa yenilenmez; yalnızca **Görüntüle** düğmesi tetiklenir. Oturum zaman aşımına uğrarsa bot bunu algılar ve otomatik olarak tekrar giriş yapar.
- 🔎 **Derin `İncele` Modal Okuyucu:** Ana tablodaki özet bilginin ötesine geçerek her ders satırındaki **İncele** butonlarını tek tek açar, sınav ağırlıklarını, puanları ve sınıf ortalamasını ayrıştırır.
- 🔒 **Sıfır Veri Sızıntısı (AES-256-GCM + Maskelenmiş CI Logları):** Public (herkese açık) GitHub depolarında bile sınav notlarınız düz metin olarak saklanmaz; `PBKDF2-HMAC-SHA256` + `AES-256-GCM` ile şifrelenir ve GitHub Actions konsol loglarında hiçbir kişisel bilgi/not basılmaz.
- 📲 **Çoklu Bildirim Kanalı:** Kalıcı ücretsiz **GREEN-API WhatsApp (Developer Plan)**, resmi **Telegram Bot API** ve yedek **CallMeBot** kanallarını aynı anda veya ayrı ayrı destekler.
- 🛡️ **Anti-Spam Koruması:** Sadece gerçek bir değişiklik (yeni sınav notu, güncellenen puan veya harf notu) olduğunda mesaj atar. Üniversite sunucusu yoğunluktan geçici boş tablo döndürürse eski hafızayı korur, tekrar bildirim spamlamaz.
- ☁️ **0 TL Maliyetle Bilgisayar Kapalıyken Çalışma:** Hem **GitHub Actions** (kredi kartsız, tek tıkla Fork) hem de **7/24 Açık Konteyner (Docker / Hugging Face Spaces)** mimarisini kutudan çıktığı gibi destekler.

---

## 🏗️ Sistem Mimarisi

```mermaid
flowchart LR
    subgraph Cloud["☁️ Ücretsiz Bulut (GitHub Actions / 7-24 Docker)"]
        R["Runner (5 dk Döngü)"] --> S["Playwright Kampüs Oturumu"]
        S -->|"Oturum düştüyse"| L["Otomatik Giriş (#LoginForm)"]
        S -->|"Oturum açıksa"| G["Sınav Sonuçları -> Görüntüle"]
        G --> I["Tüm 'İncele' Pencerelerini Tek Tek Aç"]
        I --> D["Diff Motoru"]
        E[("🔒 AES-256-GCM\nŞifreli Durum")] <--> D
    end

    D -->|"Yeni / Güncel Not Varsa"| N["Bildirim Servisi"]
    N --> W["📲 WhatsApp (GREEN-API / CallMeBot)"]
    N --> T["✈️ Telegram Bot"]
```

---

## 🚀 3 Dakikada Ücretsiz Kurulum (Bilgisayar Kapalıyken Çalışır)

Bu yöntemi hem kendiniz hem de **arkadaşlarınız** kredi kartı veya sunucu gerekmeden 3 dakikada kurabilir:

### Adım 1: Ücretsiz Bildirim Kanalınızı Seçin (WhatsApp ve/veya Telegram)

#### Seçenek A — Ücretsiz WhatsApp (`GREEN-API Developer Plan` - Kredi Kartsız, Kontenjan Sınırı Yok)
*(CallMeBot gibi ortak numaralarda sıkça yaşanan `"This Bot is full"` kontenjan sorununa takılmaz!)*
1. [green-api.com](https://green-api.com/) adresinden ücretsiz kayıt olun (kredi kartı istemez).
2. Konsolda **Create an instance** ➡️ **Developer (`Free`)** planını seçin.
3. Açılan ekrandaki **QR Kodu** telefonunuzdaki WhatsApp (**Bağlı Cihazlar ➡️ Cihaz Bağla**) ile bir kez okutun. *(GREEN-API oturumu kendi bulutunda 7/24 açık tutar; telefon ekranınız kapansa da çalışır.)*
4. Ekrandaki **`idInstance`** ve **`apiTokenInstance`** değerlerini kopyalayın.

#### Seçenek B — Resmi & Sınırsız Telegram Botu (1 Dakikada Kurulum, WhatsApp ile Birlikte veya Tek Başına)
1. Telegram'da **`@BotFather`** hesabına `/newbot` yazıp botunuza bir isim verin, size verilen **`TELEGRAM_BOT_TOKEN`** kodunu kopyalayın ve açtığınız bota bir kez **Başlat (`Start`)** deyin.
2. Telegram'da **`@userinfobot`** hesabına herhangi bir mesaj yazıp kendi **`Id`** (`TELEGRAM_CHAT_ID`) numaranızı öğrenin.

---

### Adım 2: Projeyi Kendi GitHub Hesabınıza Fork'layın
1. Bu sayfanın sağ üst köşesindeki **Fork** butonuna tıklayıp kendi hesabınıza kopyalayın. *(Beğendiyseniz ⭐ **Star** bırakmayı unutmayın!)*
2. Kendi reponuzda üst menüden **Settings** ➡️ sol menüden **Secrets and variables** ➡️ **Actions** sayfasına girin.
3. **New repository secret** butonuna tıklayarak aşağıdaki gizli değişkenleri ekleyin *(Bu bilgileri GitHub şifreler; siz dahil kimse dışarıdan göremez)*:

| Secret Adı | Zorunlu mu? | Örnek Değer / Açıklama |
| :--- | :---: | :--- |
| `IZU_EMAIL` | **Evet** | `ad.soyad@std.izu.edu.tr` |
| `IZU_PASSWORD` | **Evet** | Kampüs giriş şifreniz |
| `WHATSAPP_PHONE` | WhatsApp için | `+905551234567` (Mesajın geleceği kendi numaranız) |
| `GREEN_API_INSTANCE_ID` | WhatsApp için | Adım 1-A'da aldığınız `idInstance` (örn. `7103123456`) |
| `GREEN_API_TOKEN` | WhatsApp için | Adım 1-A'da aldığınız `apiTokenInstance` |
| `TELEGRAM_BOT_TOKEN` | Telegram için | Adım 1-B'de BotFather'dan aldığınız token |
| `TELEGRAM_CHAT_ID` | Telegram için | Adım 1-B'de öğrendiğiniz kendi Chat ID'niz |

---

### Adım 3: Otomasyonu Başlatın ve İlk Mesajınızı Alın!
1. Reponuzun üst menüsünden **Actions** sekmesine tıklayın.
2. Fork'lanan repolarda güvenlik gereği iş akışları kapalı gelir; yeşil renkli **"I understand my workflows, go ahead and enable them"** butonuna tıklayın.
3. Sol listeden **🎓 İZÜ NotBot - Sınav Sonucu Kontrolü** akışını seçip sağdaki **Run workflow** butonuna basın.
4. Yaklaşık 40 saniye içinde telefonunuza **"🎓 İZÜ NotBot Başarıyla Kuruldu!"** mesajıyla birlikte mevcut not özetiniz gelecektir! Bundan sonra bilgisayarınız kapalı olsa bile bulutta otomatik çalışmaya devam eder.

---

## ⚡ Seçenek 2: Gerçek 7/24 Açık Sekme Modu (`Görüntüle` Döngüsü - 0 TL)

GitHub Actions yoğun saatlerde zamanlayıcıyı 5 dakika yerine 10–15 dakikada bir tetikleyebilir. Eğer tarayıcı sekmesini **hiç kapatmadan** 7/24 açık tutup tam **5 dakikada bir `Görüntüle` düğmesine basan** modu ücretsiz kullanmak isterseniz:

1. [Hugging Face Spaces](https://huggingface.co/spaces) üzerinde kredi kartsız ücretsiz hesap açıp **Create new Space** deyin.
2. **Space SDK** olarak **Docker** (Blank) seçin ve görünürlüğü **Private** yapın (16 GB RAM ücretsizdir).
3. Bu projedeki dosyaları yükleyin ve Space **Settings ➡️ Variables and secrets** bölümüne yukarıdaki Secret'ları ekleyin.
4. Space uyku moduna girmesin diye ücretsiz [cron-job.org](https://cron-job.org) veya [UptimeRobot](https://uptimerobot.com) üzerinden Space'inizin `/health` adresine 5 dakikada bir ping tanımlayın.

---

## 💻 Kendi Bilgisayarınızda Çalıştırma ve Canlı İzleme

Botun tarayıcıyı açıp Kampüs'e girişini ve **İncele** pencerelerini tek tek gezmesini ekranda canlı izlemek için:

```bash
# 1. Sanal ortam oluşturun ve paketleri yükleyin
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium

# 2. Ayar dosyanızı oluşturup bilgilerinizi girin
cp .env.example .env

# 3. Önce WhatsApp / Telegram bağlantınızı test edin
python main.py --test-notify

# 4. Tarayıcıyı görünür açarak tek seferlik kontrol yapın
python main.py --once --headed

# 5. (İsteğe bağlı) 7/24 açık sekme modunda çalıştırın
python main.py --daemon
```

Birim testlerini çalıştırmak için:
```bash
pytest -v
```

---

## 🔐 Güvenlik, Gizlilik ve Etik Tasarım

1. **Kimlik Bilgisi İzolasyonu:** Proje çoklu kullanıcı için başkalarının şifresini tek bir veritabanında toplamaz. Her öğrenci kendi GitHub hesabında `GitHub Encrypted Secrets` ile kendi örneğini çalıştırır (KVKK ve hesap güvenliği uyumu).
2. **AES-256-GCM Şifreleme:** Not karşılaştırması için tutulan durum dosyası (`grades_state.enc`), `PBKDF2-HMAC-SHA256` (200.000 iterasyon) ile türetilen anahtar kullanılarak `AES-256-GCM` ile şifrelenir.
3. **Sunucu Dostu İstek Yönetimi:** Üniversite sunucularına aşırı yük bindirmemek için ardışık `İncele` pencereleri kontrollü gecikmelerle açılır, eşzamanlı çakışan çalışmalar (`concurrency`) engellenir ve `CHECK_INTERVAL_MINUTES` ile kontrol aralığı esnekçe ayarlanabilir.

> **Yasal Uyarı:** Bu açık kaynaklı yazılım yalnızca eğitim ve kişisel otomasyon amacıyla geliştirilmiştir. İstanbul Sabahattin Zaim Üniversitesi ile resmi bir bağı yoktur. Kullanıcılar kendi hesap güvenliklerinden ve üniversite bilişim sistemleri kullanım kurallarına uygun kontrol aralıkları seçmekten kendileri sorumludur.

---

## 📄 Lisans

Bu proje [MIT Lisansı](LICENSE) altında lisanslanmıştır.
