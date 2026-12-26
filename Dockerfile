FROM node:22-alpine AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/tsconfig.json frontend/vite.config.ts frontend/index.html ./
COPY frontend/src ./src
RUN npm install --no-audit --no-fund && npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

RUN groupadd --system app && useradd --system --gid app --home-dir /app app

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alembic.ini ./alembic.ini
COPY alembic ./alembic
COPY config/channels.example.json ./config/channels.example.json
COPY src ./src
COPY README.md ./README.md
COPY --from=frontend-build /frontend/dist ./frontend/dist

RUN mkdir -p /app/data /app/reports /app/secrets \
    && chown -R root:app /app \
    && chmod -R u=rwX,g=rX,o= /app \
    && chown -R app:app /app/data /app/reports /app/secrets \
    && chmod 700 /app/secrets
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health').read()" || exit 1

CMD ["sh", "-c", "alembic upgrade head && uvicorn channel_analytics.api:get_default_app --factory --host 0.0.0.0 --port 8000"]
