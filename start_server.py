"""Convenience launcher for the AgentVCS server.

Sets default environment variables (respecting any already-set env vars or `.env`),
automatically uses the local `.venv` interpreter if available, and starts uvicorn.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _find_venv_python() -> Path | None:
    candidates = [
        ROOT / ".venv" / "Scripts" / "python.exe",  # Windows
        ROOT / ".venv" / "bin" / "python",           # macOS / Linux
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _ensure_venv() -> None:
    """Re-exec with `.venv` Python if running outside it and `.venv` exists."""
    if os.environ.get("AVCS_NO_VENV_REEXEC") == "1":
        return
    venv_python = _find_venv_python()
    if venv_python is None:
        return
    if Path(sys.executable).resolve() == venv_python.resolve():
        return
    env = os.environ.copy()
    env["AVCS_NO_VENV_REEXEC"] = "1"
    raise SystemExit(subprocess.call([str(venv_python), str(Path(__file__).resolve()), *sys.argv[1:]], env=env))


def _load_dotenv(path: Path) -> None:
    """Load key=value pairs from `.env` without overwriting existing env vars."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start the AgentVCS FastAPI server.")
    parser.add_argument("--host", help="Bind address (default: AVCS_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="HTTP port (default: AVCS_PORT or 8000)")
    parser.add_argument("--db-path", help="SQLite DB path (default: AVCS_DB_PATH or data/avcs.db)")
    parser.add_argument("--mirror-dir", help="Bare Git mirrors dir (default: AVCS_MIRROR_DIR or data/mirrors)")
    parser.add_argument("--webhook-secret", help="GitHub webhook HMAC secret (default: AVCS_WEBHOOK_SECRET)")
    parser.add_argument("--log-level", help="Logging verbosity (default: AVCS_LOG_LEVEL or INFO)")
    parser.add_argument("--no-worker", action="store_true", help="Disable background AnalysisWorker thread")
    parser.add_argument("--require-auth", action="store_true", help="Require personal tokens (disables auto-admin)")
    parser.add_argument("--keep-data", action="store_true", help="Keep existing DB and mirrors instead of resetting on start")
    parser.add_argument("--project", default="demo", help="Default project to register after reset (default: demo)")
    parser.add_argument("--no-seed", action="store_true", help="Do not register a default project on startup")
    parser.add_argument("--reload", action="store_true", help="Enable uvicorn auto-reload for development")
    return parser.parse_args()


def _handle_remove_readonly(func, path, _exc_info) -> None:
    """Clear read-only bits (common in .git objects on Windows) and retry."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _reset_system(db_path: Path, mirror_dir: Path) -> None:
    """Wipe the SQLite database (and WAL/SHM files) and bare Git mirrors."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.is_file():
            candidate.unlink()
    if mirror_dir.exists():
        shutil.rmtree(mirror_dir, onerror=_handle_remove_readonly)


def main() -> None:
    _ensure_venv()
    _load_dotenv(ROOT / ".env")
    args = _parse_args()

    defaults = {
        "AVCS_HOST": "127.0.0.1",
        "AVCS_PORT": "8000",
        "AVCS_DB_PATH": str(ROOT / "data" / "avcs.db"),
        "AVCS_MIRROR_DIR": str(ROOT / "data" / "mirrors"),
        "AVCS_LOG_LEVEL": "INFO",
        "AVCS_DEV_NO_AUTH": "true",
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)

    if args.host:
        os.environ["AVCS_HOST"] = args.host
    if args.port is not None:
        os.environ["AVCS_PORT"] = str(args.port)
    if args.db_path:
        os.environ["AVCS_DB_PATH"] = args.db_path
    if args.mirror_dir:
        os.environ["AVCS_MIRROR_DIR"] = args.mirror_dir
    if args.webhook_secret is not None:
        os.environ["AVCS_WEBHOOK_SECRET"] = args.webhook_secret
    if args.log_level:
        os.environ["AVCS_LOG_LEVEL"] = args.log_level
    if args.no_worker:
        os.environ["AVCS_START_WORKER"] = "false"
    if args.require_auth:
        os.environ["AVCS_DEV_NO_AUTH"] = "false"

    db_path = Path(os.environ["AVCS_DB_PATH"])
    mirror_dir = Path(os.environ["AVCS_MIRROR_DIR"])
    if not args.keep_data:
        _reset_system(db_path, mirror_dir)
        print("Reset AgentVCS state (cleared DB and mirrors).")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    mirror_dir.mkdir(parents=True, exist_ok=True)

    host = os.environ["AVCS_HOST"]
    port = int(os.environ["AVCS_PORT"])
    display_host = "127.0.0.1" if host == "0.0.0.0" else host

    print(f"Starting AgentVCS server on http://{host}:{port}")
    print(f"  Dashboard:   http://{display_host}:{port}")
    print(f"  API Docs:    http://{display_host}:{port}/docs")
    print(f"  Healthcheck: http://{display_host}:{port}/healthz")
    print(f"  DB Path:     {db_path}")
    print(f"  Mirror Dir:  {mirror_dir}")

    # Ensure repo root is on sys.path even when invoked from another working directory.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    if not args.keep_data and not args.no_seed:
        from server.bootstrap import bootstrap_db

        bootstrap_db(db_path, project_id=args.project)
        print(f"Seeded default project '{args.project}' (with admin, asha, ben, cara).")

    if args.reload:
        import uvicorn

        uvicorn.run("server.main:app", host=host, port=port, proxy_headers=True, reload=True)
    else:
        from server.main import run

        run()


if __name__ == "__main__":
    main()

