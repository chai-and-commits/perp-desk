FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential && rm -rf /var/lib/apt/lists/*
COPY backend/pyproject.toml ./backend/
COPY backend/desk ./backend/desk
RUN pip install --no-cache-dir ./backend
COPY config ./config
COPY backend ./backend
ENV DESK_CONFIG_DIR=/app/config PYTHONUNBUFFERED=1
WORKDIR /app/backend
# --proxy-headers: trust X-Forwarded-For/Proto from the Next.js proxy (client IP for the login limiter).
# Safe only because docker-compose publishes :8000 on 127.0.0.1; do not expose the API port publicly.
CMD ["sh", "-c", "python -m desk.db && uvicorn desk.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
