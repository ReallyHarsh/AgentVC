#!/usr/bin/env bash
set -euo pipefail

# Ensure persistent data directories exist
mkdir -p "$(dirname "${AVCS_DB_PATH:-/data/avcs.db}")"
mkdir -p "${AVCS_MIRROR_DIR:-/data/mirrors}"

# Optional: configure read-only GitHub PAT for private repo mirrors
# Keeps credentials out of SQLite projects.repo_url
if [ -n "${GITHUB_TOKEN:-}" ]; then
  git config --global url."https://x-access-token:${GITHUB_TOKEN}@github.com/".insteadOf "https://github.com/"
fi

exec "$@"
