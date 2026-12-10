"""Server settings, read from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    db_path: Path = field(default_factory=lambda: Path("data/avcs.db"))
    mirror_dir: Path = field(default_factory=lambda: Path("data/mirrors"))
    webhook_secret: str = ""
    redis_url: str = ""
    # Seconds between timer-driven mirror refreshes; 0 disables the timer.
    mirror_refresh_seconds: int = 60
    # Minimum seconds between two forecast computations for the same branch pair.
    forecast_throttle_seconds: float = 3.0
    start_worker: bool = True
    cookie_secure: bool = False
    dev_no_auth: bool = False
    forwarded_allow_ips: str = "*"
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_path=Path(os.environ.get("AVCS_DB_PATH", "data/avcs.db")),
            mirror_dir=Path(os.environ.get("AVCS_MIRROR_DIR", "data/mirrors")),
            webhook_secret=os.environ.get("AVCS_WEBHOOK_SECRET", ""),
            redis_url=os.environ.get("AVCS_REDIS_URL", ""),
            mirror_refresh_seconds=int(os.environ.get("AVCS_MIRROR_REFRESH_SECONDS", "60")),
            forecast_throttle_seconds=float(os.environ.get("AVCS_FORECAST_THROTTLE_SECONDS", "3")),
            start_worker=_env_bool("AVCS_START_WORKER", True),
            cookie_secure=_env_bool("AVCS_COOKIE_SECURE", False),
            dev_no_auth=_env_bool("AVCS_DEV_NO_AUTH", False),
            forwarded_allow_ips=os.environ.get("AVCS_FORWARDED_ALLOW_IPS", "*"),
            log_level=os.environ.get("AVCS_LOG_LEVEL", "INFO"),
        )
