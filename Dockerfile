# syntax=docker/dockerfile:1
# TalkBridge (talkbridge-mcp) v0.1.0 — 원격 MCP 서버(streamable-http) + 주기 워커 공용 이미지
#   빌드: docker build -t talkbridge-mcp:0.1.0 .
#   실행: docker compose up -d --build
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TALKBRIDGE_DB_PATH=/app/data/talkbridge.db \
    TALKBRIDGE_ICS_DIR=/app/data/calendar \
    TALKBRIDGE_REPORTS_DIR=/app/reports \
    TALKBRIDGE_TRANSPORT=streamable-http \
    TALKBRIDGE_HOST=0.0.0.0 \
    TALKBRIDGE_PORT=8000 \
    TALKBRIDGE_ENABLE_LIVE=0

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir "." \
    && groupadd --system --gid 10001 talkbridge \
    && useradd --system --uid 10001 --gid talkbridge --home-dir /app --shell /usr/sbin/nologin talkbridge \
    && mkdir -p /app/data /app/reports \
    && chown -R talkbridge:talkbridge /app

# non-root(uid 10001)로 실행
USER talkbridge

# SQLite DB · STOP 파일(/app/data) · .ics(/app/data/calendar) · 보고서(/app/reports)가 저장되는 영구 볼륨
VOLUME ["/app/data", "/app/reports"]
EXPOSE 8000

# /healthz 는 인증 없이 열려 있어 컨테이너 HEALTHCHECK로 쓸 수 있다
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, sys, urllib.request; port=os.environ.get('TALKBRIDGE_PORT','8000'); resp=urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4); sys.exit(0 if resp.status == 200 else 1)"

CMD ["python", "-m", "talkbridge_mcp.server", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
