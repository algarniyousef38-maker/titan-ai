# TITAN CAPITAL AI — cloud image (PAPER mode only). See docs/CLOUD.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TITAN_CLOUD=1 PORT=8766

WORKDIR /app
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/titan backend/titan
COPY dashboard dashboard
# Editable install keeps the repo layout (the API serves ../dashboard relative to the package).
RUN pip install --no-cache-dir -e "./backend[api,pg]" \
 && useradd --create-home --uid 10001 titan \
 && mkdir -p /data && chown titan:titan /data

USER titan
WORKDIR /app/backend
VOLUME ["/data"]
EXPOSE 8766
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8766\")}/api/health',timeout=4)" || exit 1
CMD ["python", "-m", "titan", "--cloud", "--data", "/data"]
