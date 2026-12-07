FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Git 2.38+ is required for `git merge-tree --write-tree` (Debian Bookworm ships 2.39+)
RUN apt-get update && \
    apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY server/ ./server/
COPY cli/ ./cli/
COPY mcp/ ./mcp/
COPY templates/ ./templates/
COPY web/ ./web/

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

# Persistent storage for SQLite (WAL) and bare Git mirror
RUN mkdir -p /data/mirror

EXPOSE 8000

# Single process by design (FastAPI + background analysis thread + SQLite)
CMD ["uvicorn", "server.main:app", "--host", "0.0.0.0", "--port", "8000"]