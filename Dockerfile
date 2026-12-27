# 7/24 Etkileşimli WhatsApp + Telegram Kayıt & Bildirim Botu Docker İmajı
# Hugging Face Spaces (Ücretsiz 16 GB RAM Docker), Render ve Koyeb ile tam uyumludur.
FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

WORKDIR /app

COPY requirements.txt requirements-scraper.txt ./
RUN pip install --no-cache-dir -r requirements-scraper.txt

COPY src ./src
COPY main.py ./

RUN mkdir -p /app/.state && chown -R pwuser:pwuser /app

USER pwuser

ENV PYTHONUNBUFFERED=1 \
    HEADLESS=true \
    MASK_LOGS=true \
    PORT=7860 \
    CHECK_INTERVAL_MINUTES=5 \
    VAULT_FILE_PATH=/app/.state/vault.enc \
    STATE_FILE_PATH=/app/.state/grades_state.enc

EXPOSE 7860

CMD ["python", "main.py", "--bot-server"]
