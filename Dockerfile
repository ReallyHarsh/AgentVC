# AgentVCS server: one FastAPI process plus its analysis thread.
FROM python:3.12-slim

# git is required for the repo mirror, merge forecasts (needs >= 2.38) and blast radius.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 avcs

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY server ./server
COPY cli ./cli
COPY mcp ./mcp
COPY templates ./templates
COPY web ./web
RUN pip install --no-cache-dir . && mkdir -p /data && chown avcs:avcs /data

ENV AVCS_DB_PATH=/data/avcs.db \
    AVCS_MIRROR_DIR=/data/mirrors \
    AVCS_HOST=0.0.0.0 \
    AVCS_PORT=8000
USER avcs
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4); sys.exit(0)"
CMD ["avcs-server"]
