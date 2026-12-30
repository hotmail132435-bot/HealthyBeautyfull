FROM node:22-alpine AS frontend-build
WORKDIR /workspace
COPY frontend ./frontend
COPY scripts/build.mjs ./scripts/build.mjs
RUN node scripts/build.mjs

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    HEALTHBEAUTY_DB_PATH=/state/status.sqlite3
WORKDIR /app
COPY backend ./backend
COPY frontend/src/modules.json ./frontend/src/modules.json
COPY --from=frontend-build /workspace/frontend/dist ./frontend/dist
RUN useradd --system --uid 10001 --create-home app \
    && mkdir -p /state \
    && chown app:app /state
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)"
CMD ["python", "-m", "backend.server"]
