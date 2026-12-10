#!/usr/bin/env bash
set -euo pipefail

PROJECT="demo"
REPO_URL=""
DEFAULT_BRANCH="main"
SERVER_URL=""
RESET=false

usage() {
  cat <<'EOF'
Usage: setup_demo.sh [OPTIONS]

Idempotently seed a multi-computer AgentVCS demo database with project policies
and tokens for admin, laptop-a, laptop-b, and ci-bot.

Options:
  --project <id>           Project ID (default: demo)
  --repo-url <url>         Git repository URL for read-only mirror
  --default-branch <name>  Default branch name (default: main)
  --server <url>           Public server URL printed in login commands
  --reset                  Wipe existing SQLite DB and mirrors before seeding
  -h, --help               Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --project)
      PROJECT="${2:?missing value for --project}"
      shift 2
      ;;
    --repo-url)
      REPO_URL="${2:?missing value for --repo-url}"
      shift 2
      ;;
    --default-branch)
      DEFAULT_BRANCH="${2:?missing value for --default-branch}"
      shift 2
      ;;
    --server)
      SERVER_URL="${2:?missing value for --server}"
      shift 2
      ;;
    --reset)
      RESET=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

DB_PATH="${AVCS_DB_PATH:-/data/avcs.db}"
MIRROR_DIR="${AVCS_MIRROR_DIR:-/data/mirrors}"

if [ -z "$SERVER_URL" ]; then
  if [ -n "${FLY_APP_NAME:-}" ]; then
    SERVER_URL="https://${FLY_APP_NAME}.fly.dev"
  else
    SERVER_URL="https://agentvcs-demo.fly.dev"
  fi
fi
SERVER_URL="${SERVER_URL%/}"

if [ "$RESET" = true ]; then
  echo "Resetting database ($DB_PATH) and mirrors ($MIRROR_DIR)..."
  rm -f "$DB_PATH" "${DB_PATH}-wal" "${DB_PATH}-shm" "${DB_PATH}-journal"
  if [ -d "$MIRROR_DIR" ]; then
    rm -rf "${MIRROR_DIR:?}"/*
  fi
fi

mkdir -p "$(dirname "$DB_PATH")" "$MIRROR_DIR"

TMP_CFG="$(mktemp)"
trap 'rm -f "$TMP_CFG"' EXIT
cat >"$TMP_CFG" <<EOF
default_branch: ${DEFAULT_BRANCH}
lease_seconds: 1800
require_claim: false
protected:
  - auth/**
  - migrations/**
  - .github/workflows/
EOF

PROJECT_ARGS=("$PROJECT" --default-branch "$DEFAULT_BRANCH" --config "$TMP_CFG")
if [ -n "$REPO_URL" ]; then
  PROJECT_ARGS+=(--repo-url "$REPO_URL")
fi

avcs-admin add-project "${PROJECT_ARGS[@]}"

EXISTING_HUMANS="$(avcs-admin list-humans | awk '{print $1}')"

ensure_human_token() {
  local name="$1"
  local is_admin="${2:-false}"
  local out=""
  if printf '%s\n' "$EXISTING_HUMANS" | grep -Fxq "$name"; then
    out="$(avcs-admin rotate-token "$name")"
  elif [ "$is_admin" = true ]; then
    out="$(avcs-admin add-human "$name" --admin)"
  else
    out="$(avcs-admin add-human "$name")"
  fi
  printf '%s\n' "$out" | sed -nE 's/.*(avcs_[A-Za-z0-9_-]+).*/\1/p' | head -n 1
}

TOKEN_ADMIN="$(ensure_human_token "admin" true)"
TOKEN_LAPTOP_A="$(ensure_human_token "laptop-a" false)"
TOKEN_LAPTOP_B="$(ensure_human_token "laptop-b" false)"
TOKEN_CI="$(ensure_human_token "ci-bot" false)"

cat <<EOF

====================================================================
AgentVCS Demo Ready
Server:         ${SERVER_URL}
Project:        ${PROJECT} (default_branch=${DEFAULT_BRANCH})
Protected:      auth/**, migrations/**, .github/workflows/
====================================================================

1) Dashboard Admin (open ${SERVER_URL} and paste this token):
   Token: ${TOKEN_ADMIN}
   CLI:   avcs login --server ${SERVER_URL} --token ${TOKEN_ADMIN}

2) Laptop A (Agent 1):
   avcs login --server ${SERVER_URL} --token ${TOKEN_LAPTOP_A}

3) Laptop B (Agent 2):
   avcs login --server ${SERVER_URL} --token ${TOKEN_LAPTOP_B}

4) GitHub Actions CI Bot (repo secret AVCS_TOKEN + variable AVCS_SERVER_URL):
   AVCS_SERVER_URL=${SERVER_URL}
   AVCS_TOKEN=${TOKEN_CI}
====================================================================
EOF
