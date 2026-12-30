# Build stage: record which commit this is (the app image has no git or .git).
FROM python:3.12-slim AS version
RUN apt-get update && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*
COPY . /src
RUN python /src/version.py /src > /version.json && cat /version.json

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY templates ./templates
COPY static ./static
COPY --from=version /version.json ./version.json
# Runs as 1000:1001 with a read-only root fs (set in compose); only /tmp and /data/mixes are writable.
ENV MIXMASTER_DATA=/data/mixes PORT=8095 HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8095
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8095/healthz', timeout=4)"
# One worker: jobs are held in memory. 16 threads: podcast apps download whole mixes. Logs go to stdout.
CMD ["gunicorn", "-w", "1", "--threads", "16", "-b", "0.0.0.0:8095", "--timeout", "900", \
     "--worker-tmp-dir", "/tmp", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
