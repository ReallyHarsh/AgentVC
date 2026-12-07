"""Run the demo workload with and without AgentVCS and record what happened.

The workload is the scripted scenario in demo/scripted_agents.py: three deterministic
agents with the same three tasks in both modes. Because the agents are scripted, the
outcome is largely determined by the script; this benchmark checks that the mechanisms
work end to end and repeatably. It is NOT evidence about real LLM agents.

    python bench/run_benchmark.py --runs 3

Starts its own AgentVCS server in-process on a free localhost port with a throwaway
database, so it needs nothing running. Results go to bench/results/.
"""

from __future__ import annotations

import argparse
import json
import platform
import socket
import statistics
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import uvicorn  # noqa: E402

from demo import scripted_agents  # noqa: E402
from server.config import Settings  # noqa: E402
from server.main import create_app  # noqa: E402

SECRET = "bench-secret"
METRICS = ["merge_conflicts", "work_at_risk_files", "tests_green", "collisions_prevented", "notices_delivered",
           "verify_blocks", "fixups_needed", "seconds"]
LIMITATIONS = [
    "Agents are scripted, not LLMs: the same tasks and edits run in both modes, so the outcome follows "
    "from the script. This checks that the mechanisms work, not how much real agents gain.",
    "Small, author-chosen scenario: 3 agents, 3 tasks, 1 interface change, 1 rule-breaker.",
    "With AgentVCS, the scripted agents always obey notices and contested results; real agents may not.",
    "'Time to green build' is not reported: scripted runs take seconds and the baseline never gets green "
    "without a human fix-up, so there is no comparable number. 'fixups_needed' counts the manual "
    "interventions (merge conflicts plus a red build) left at integration instead.",
    "Both modes run on one machine against a local bare repository standing in for GitHub; webhooks "
    "are simulated with correctly signed requests.",
]


class InProcessServer:
    def __init__(self, workdir: Path):
        settings = Settings(db_path=workdir / "avcs.db", mirror_dir=workdir / "mirrors", webhook_secret=SECRET,
                            mirror_refresh_seconds=0, start_worker=True, log_level="WARNING")
        self.app = create_app(settings)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 20
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("benchmark server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)


def run_once(index: int, base: Path) -> tuple[dict, dict]:
    quiet = lambda _msg: None  # noqa: E731
    start = time.perf_counter()
    without = scripted_agents.scenario_without_avcs(base / f"without-{index}", narrate=quiet)
    without["seconds"] = round(time.perf_counter() - start, 2)

    workdir = base / f"with-{index}"
    workdir.mkdir(parents=True)
    tokens = scripted_agents.bootstrap(workdir / "avcs.db", "bench", str(workdir / "repo" / "origin.git"))
    with InProcessServer(workdir) as server:
        start = time.perf_counter()
        with_avcs = scripted_agents.scenario_with_avcs(workdir / "repo", server.url, tokens, "bench", SECRET,
                                                       narrate=quiet)
        with_avcs["seconds"] = round(time.perf_counter() - start, 2)
    return without, with_avcs


def summarize(runs: list[dict]) -> dict:
    out = {}
    for metric in METRICS:
        values = [r[metric] for r in runs]
        if isinstance(values[0], bool):
            out[metric] = f"{sum(values)}/{len(values)}"
        else:
            out[metric] = {"mean": round(statistics.mean(values), 2), "min": min(values), "max": max(values)}
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "bench" / "results")
    args = parser.parse_args()

    base = Path(tempfile.mkdtemp(prefix="avcs-bench-"))
    without_runs, with_runs = [], []
    for i in range(args.runs):
        w, a = run_once(i, base)
        without_runs.append(w)
        with_runs.append(a)
        print(f"run {i + 1}/{args.runs}: without conflicts={w['merge_conflicts']} green={w['tests_green']} | "
              f"with conflicts={a['merge_conflicts']} green={a['tests_green']} "
              f"prevented={a['collisions_prevented']} notices={a['notices_delivered']}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    result = {
        "generated_at": stamp,
        "runs": args.runs,
        "environment": {"python": platform.python_version(), "platform": platform.platform()},
        "workload": "demo/scripted_agents.py (3 scripted agents, same tasks in both modes)",
        "without_avcs": {"summary": summarize(without_runs), "runs": without_runs},
        "with_avcs": {"summary": summarize(with_runs),
                      "runs": [{k: v for k, v in r.items() if k != "forecast"} for r in with_runs]},
        "limitations": LIMITATIONS,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    json_path = args.out / f"benchmark-{stamp}.json"
    json_path.write_text(json.dumps(result, indent=2), encoding="utf-8")

    lines = [f"# AgentVCS benchmark ({stamp}, {args.runs} runs)", "",
             "| metric | without AgentVCS | with AgentVCS |", "|---|---|---|"]
    for metric in METRICS:
        a, b = result["without_avcs"]["summary"][metric], result["with_avcs"]["summary"][metric]
        fmt = lambda v: v if isinstance(v, str) else f"{v['mean']} (min {v['min']}, max {v['max']})"  # noqa: E731
        lines.append(f"| {metric} | {fmt(a)} | {fmt(b)} |")
    lines += ["", "## Limitations", *[f"- {item}" for item in LIMITATIONS]]
    md_path = args.out / f"benchmark-{stamp}.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWrote {json_path} and {md_path}")


if __name__ == "__main__":
    main()
