# 7/24 Açık Sekme Modu ("Görüntüle" döngüsü) için resmi Playwright Python imajı
# Hugging Face Spaces (Ücretsiz 16 GB RAM Docker), Render, Koyeb ve yerel Docker ile tam uyumludur.
FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

# Güvenlik ve Hugging Face Spaces uyumluluğu için root olmayan kullanıcı (UID 1000)
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY main.py ./

RUN mkdir -p /app/.state && chown -R pwuser:pwuser /app

USER pwuser

ENV PYTHONUNBUFFERED=1 \
    HEADLESS=true \
    PORT=7860 \
    CHECK_INTERVAL_MINUTES=5 \
    STATE_FILE_PATH=/app/.state/grades_state.enc

EXPOSE 7860

CMD ["python", "main.py", "--daemon"]
