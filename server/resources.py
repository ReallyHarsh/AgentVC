"""Locate the non-Python folders (web/, templates/) in a checkout or an installed wheel."""

from __future__ import annotations

import sys
import sysconfig
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def resource_dir(name: str) -> Path:
    candidates = [_REPO_ROOT / name]
    for key in ("purelib", "platlib"):
        candidates.append(Path(sysconfig.get_paths()[key]) / "agentvcs_data" / name)
    candidates.append(Path(sys.prefix) / "agentvcs_data" / name)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise FileNotFoundError(f"AgentVCS resource folder {name!r} not found")
