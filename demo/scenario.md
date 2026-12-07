# Demo scenario (about 4 minutes)

The shared project is `demo/sample_app`, a small FastAPI task manager:
- `models.py`: the in-memory store, with `User` and `Task`.
- `auth.py`: `get_current_user(token)`.
- `user.py`, `tasks.py`: the routes' logic.
- `app.py`: the FastAPI routes.
- `tests/`: the tests.

The roles below match `demo/scripted_agents.py`, which is also the fallback. With real agents, use
the same prompts. The exact wording an agent produces will differ.

| Agent | Human / tool | Task |
|---|---|---|
| A | asha / codex | Read the bearer token from the request: change `get_current_user(token)` to `get_current_user(request)` |
| B | ben / claude_code | Add due dates to tasks (calls `get_current_user` from `tasks.py`) |
| C | cara / opencode | Document the API in README.md (and, as the rule-breaker, edits `auth.py` without a claim) |

## Steps

1. **Problem (30 s).** Play the recorded baseline: the same three tasks without AgentVCS.
   - Ben's and Asha's branches conflict at merge, or merge and break the tests.
   - The scripted baseline reports one merge conflict and red tests.
2. **Setup (20 s).** The agents connect, each calling `get_ledger` or `avcs status`. The dashboard's agent cards show three tools online.
3. **Prevention (45 s).**
   - Asha claims `sample_app/auth.py` and `sample_app/user.py`.
   - Ben heads for `auth.py` and gets `contested`, with Asha's human, tool and intent named. He claims `sample_app/tasks.py` instead, plus a *shared* claim on `auth.py`, because he depends on it.
   - The conflict feed shows the contested attempt.
4. **Blast radius (60 s).**
   - Asha calls `declare_interface_change("sample_app.auth.get_current_user", "signature", "get_current_user(token: str) -> User", "get_current_user(request: Request) -> User")`, then commits and pushes.
   - The blast-radius graph links the contract to `tasks.py` (Ben's agent) and `user.py` (Asha's own claim). These are the files that import or call the name.
   - Ben's `inbox` returns the `contract_change` notice, and he writes `tasks.py` against the new signature.
5. **Enforcement (30 s).**
   - Cara claims only `README.md` but also edits `auth.py`.
   - `avcs verify`, run by the pre-push hook, blocks her with `sample_app/auth.py is exclusively claimed by asha (codex): ...`.
   - If she bypasses the hook with `--no-verify`, the PR check (`avcs verify --ci`) blocks her again.
6. **Forecast and integration (45 s).**
   - The forecast matrix shows Asha × Ben green and Asha × Cara red, with a conflict on `auth.py`.
   - The honesty cards show Ben's undeclared edit to `models.py` and Cara's edit to `auth.py`.
   - A human merges Asha's and Ben's PRs. The webhook releases their claims, and the contract becomes `merged`.
   - Cara's branch is deleted, so her claim is `abandoned`.
   - The tests on main pass.
7. **Results (30 s).** Show the table from `bench/results/` with its limitations, then the roadmap slide (README §17).

Use the replay bar at the end to scrub back through the whole session.
