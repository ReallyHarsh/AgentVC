# AgentVCS server: one FastAPI process plus its analysis thread.
FROM python:3.12-slim

# git (>= 2.38) is required for the repo mirror, merge forecasts and blast radius.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && git --version \
 && python -c "import subprocess, re, sys; out = subprocess.check_output(['git', '--version'], text=True); m = re.search(r'(\d+)\.(\d+)', out); ver = (int(m.group(1)), int(m.group(2))); assert ver >= (2, 38), f'git >= 2.38 required, got {out}'; print('Verified git', ver)" \
 && useradd --create-home --uid 10001 avcs

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY server ./server
COPY cli ./cli
COPY mcp ./mcp
COPY templates ./templates
COPY web ./web
COPY scripts ./scripts
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN pip install --no-cache-dir . \
 && sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh /app/scripts/*.sh \
 && chmod +x /usr/local/bin/docker-entrypoint.sh /app/scripts/*.sh \
 && mkdir -p /data && chown avcs:avcs /data

ENV AVCS_DB_PATH=/data/avcs.db \
    AVCS_MIRROR_DIR=/data/mirrors \
    AVCS_HOST=0.0.0.0 \
    AVCS_PORT=8000 \
    AVCS_DEV_NO_AUTH=false \
    AVCS_START_WORKER=true

USER avcs
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["avcs-server"]
