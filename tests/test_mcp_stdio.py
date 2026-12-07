"""Verify `avcs-mcp` emits pure JSON-RPC on stdout with zero stray log bytes (Addendum §2.5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys


def test_mcp_stdio_stdout_has_zero_non_jsonrpc_bytes(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AVCS_")}
    env["AVCS_HOME"] = str(tmp_path)
    proc = subprocess.Popen(
        [sys.executable, "-m", "avcs_mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=str(tmp_path),
    )
    init_msg = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    }) + "\n"
    stdout_bytes, _ = proc.communicate(init_msg.encode("utf-8"), timeout=15)
    lines = [line for line in stdout_bytes.decode("utf-8").splitlines() if line.strip()]
    assert len(lines) >= 1
    for line in lines:
        msg = json.loads(line)
        assert msg.get("jsonrpc") == "2.0"
    assert any(json.loads(line).get("id") == 1 for line in lines)
