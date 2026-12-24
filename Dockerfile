FROM python:3.12-slim

# ติดตั้ง curl/unzip และ Deno (JS runtime สำหรับ yt-dlp)
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip ca-certificates \
    && curl -fsSL https://deno.land/install.sh | sh \
    && mv /root/.deno/bin/deno /usr/local/bin/deno \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY yt_bridge.py .

ENV PORT=8088
EXPOSE 8088

CMD ["python", "yt_bridge.py"]
