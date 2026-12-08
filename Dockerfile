# Job Search AI bot. Build: docker compose build   Run: docker compose up -d
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install dependencies first so code changes don't reinstall them. Test tools are left out.
COPY requirements.txt .
RUN grep -vE '^(pytest|pytest-asyncio)\b' requirements.txt > /tmp/requirements.txt \
    && pip install -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

COPY app ./app
COPY prompts ./prompts

# Run as a normal user; data/ (resume) and logs/ are volumes in docker-compose.yml.
RUN useradd --create-home --uid 10001 bot \
    && mkdir -p data logs \
    && chown bot:bot data logs
USER bot

# .env is not copied into the image: docker compose passes it in with env_file.
ENV HEALTH_HOST=0.0.0.0 \
    HEALTH_PORT=8765 \
    LOG_FORMAT=json
EXPOSE 8765

HEALTHCHECK --interval=60s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/health', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "app.main"]
