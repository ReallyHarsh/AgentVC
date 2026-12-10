// AgentVCS dashboard: loads the event log, then follows /stream (SSE). Rendering is Alpine.js.
/* global Alpine, AVCSReducer, cytoscape */
"use strict";

const LIVE_STATUSES = ["active", "stale", "pending_approval"];

function agentColor(id) {
  let h = 0;
  for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) % 360;
  return `hsl(${h}, 75%, 62%)`;
}

function overlaps(a, b) {
  return a === b || (a.endsWith("/") && b.startsWith(a)) || (b.endsWith("/") && a.startsWith(b));
}

async function api(path, options) {
  const resp = await fetch(path, Object.assign({ credentials: "same-origin" }, options || {}));
  if (resp.status === 401) { window.location = "/login"; throw new Error("unauthorized"); }
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(body.detail || `HTTP ${resp.status}`);
  return body;
}

function dashboard(project, isAdmin) {
  let pol = {};
  try {
    const el = document.getElementById("avcs-policy");
    if (el) pol = JSON.parse(el.textContent || "{}");
  } catch (err) { pol = {}; }
  return {
    project, isAdmin,
    events: [],
    state: AVCSReducer.initialState(),
    live: true,
    replayIndex: 0,
    connected: false,
    now: Date.now(),
    agentStats: {},
    message: "",
    showPolicies: false,
    showDemo: false,
    showConnect: false,
    connecting: false,
    syncing: false,
    session: null,
    sessionForm: { tool: "antigravity", label: "" },
    actionForm: { paths: "", intent: "", mode: "exclusive", branch: "" },
    actionOutput: "",
    noticeOpen: {},
    noticeDrafts: {},
    copiedStep: null,
    policyForm: {
      require_claim: Boolean(pol.require_claim),
      disallow_top_level_dir_exclusive: pol.disallow_top_level_dir_exclusive !== false,
      max_exclusive_paths: Number(pol.max_exclusive_paths || 25),
      protected_text: (pol.protected || []).join("\n"),
    },
    _graph: null,
    _graphKey: null,

    async init() {
      if (!this.project) return;
      this.loadSession();
      setInterval(() => { this.now = Date.now(); }, 1000);
      let since = 0;
      for (;;) {
        const batch = await api(`/events?project=${encodeURIComponent(this.project)}&since=${since}&limit=5000`);
        batch.forEach((e) => { this.events.push(e); AVCSReducer.reduce(this.state, e); });
        if (batch.length < 5000) break;
        since = batch[batch.length - 1].seq;
      }
      this.replayIndex = this.events.length;
      this.refreshStats();
      this.connect();
      this.$watch("state", () => this.$nextTick(() => this.drawGraph()), { deep: false });
      this.$nextTick(() => this.drawGraph());
    },

    connect() {
      const last = this.events.length ? this.events[this.events.length - 1].seq : 0;
      const source = new EventSource(`/stream?project=${encodeURIComponent(this.project)}&since=${last}`);
      source.onopen = () => { this.connected = true; };
      source.onerror = () => { this.connected = false; };  // the browser reconnects with Last-Event-ID
      source.onmessage = () => {};
      const handle = (msg) => {
        const e = JSON.parse(msg.data);
        if (this.events.length && e.seq <= this.events[this.events.length - 1].seq) return;
        this.events.push(e);
        if (this.live) {
          AVCSReducer.reduce(this.state, e);
          this.replayIndex = this.events.length;
          this.state = Object.assign({}, this.state);
        }
        if (["drift.detected", "claim.released", "claim.created", "agent.session"].includes(e.type)) this.refreshStats();
      };
      const types = ["agent.session", "claim.created", "claim.contested", "claim.renewed", "claim.stale",
        "claim.released", "claim.abandoned", "claim.forced", "claim.approval_requested", "claim.approved",
        "contract.declared", "contract.affected", "contract.committed", "contract.merged", "notice.created",
        "notice.read", "verify.passed", "verify.failed", "drift.detected", "forecast.updated",
        "decision.logged", "webhook.push", "webhook.merge"];
      types.forEach((t) => source.addEventListener(t, handle));
    },

    async refreshStats() {
      try {
        const list = await api(`/agents?project=${encodeURIComponent(this.project)}`);
        const stats = {};
        list.forEach((a) => { stats[a.agent_id] = a; });
        this.agentStats = stats;
      } catch (err) { /* stats are decoration */ }
    },

    // ---- replay ----
    scrub(value) {
      this.replayIndex = Number(value);
      this.live = this.replayIndex >= this.events.length;
      this.state = AVCSReducer.replay(this.events, this.replayIndex);
    },
    goLive() { this.scrub(this.events.length); },
    get replayLabel() {
      if (this.live) return "LIVE";
      const e = this.events[this.replayIndex - 1];
      return e ? `#${e.seq} ${e.ts.replace("T", " ").slice(0, 19)}` : "start";
    },

    // ---- views ----
    get claimList() {
      return Object.values(this.state.claims).filter((c) => LIVE_STATUSES.includes(c.status))
        .sort((a, b) => (a.status === b.status ? 0 : a.status === "active" ? -1 : 1));
    },
    get agentList() {
      return Object.values(this.state.agents).map((a) => {
        const stats = this.agentStats[a.id] || {};
        const drift = this.state.drift[a.id];
        const score = this.live ? stats.honesty_score : (drift ? drift.agent_score : null);
        return Object.assign({}, a, {
          color: agentColor(a.id),
          active: this.claimList.filter((c) => c.agent_id === a.id && c.status === "active").length,
          score: score === null || score === undefined ? null : Math.round(score * 100),
          undeclared: drift ? drift.undeclared : (this.live ? (stats.undeclared_recent || []) : []),
          lastSeen: (this.live && stats.last_seen) || a.lastSeen,
          unread: (this.state.notices[a.id] || []).filter((n) => !n.read).length,
        });
      });
    },
    get heatmap() {
      const entries = [];
      this.claimList.forEach((c) => c.paths.forEach((p) => entries.push({ path: p.path, mode: p.mode, claim: c })));
      const rows = {};
      entries.forEach((e) => {
        const row = rows[e.path] = rows[e.path] || { path: e.path, owners: [], collision: false, protected: false };
        row.owners.push({ agent: e.claim.agent_id, human: e.claim.human, tool: e.claim.tool, mode: e.mode,
          color: agentColor(e.claim.agent_id) });
      });
      const list = Object.values(rows);
      list.forEach((r) => {
        const others = entries.filter((e) => overlaps(e.path, r.path) && !r.owners.some((o) => o.agent === e.claim.agent_id));
        r.collision = new Set(r.owners.map((o) => o.agent)).size > 1 || others.length > 0;
        r.depth = r.path.replace(/\/$/, "").split("/").length - 1;
      });
      return list.sort((a, b) => a.path.localeCompare(b.path));
    },
    get forecastBranches() {
      const set = new Set();
      // Same rule as the server: branches with active claims (only pushed ones get forecasts).
      this.claimList.forEach((c) => { if (c.status === "active" && c.branch) set.add(c.branch); });
      return Array.from(set).sort();
    },
    forecastCell(a, b) {
      if (a === b) return { result: "self", files: [] };
      const key = a < b ? `${a}|${b}` : `${b}|${a}`;
      return this.state.forecast[key] || { result: "none", files: [] };
    },
    get contract() {
      return this.state.latestContract ? this.state.contracts[this.state.latestContract] : null;
    },
    get noticeList() {
      const out = [];
      Object.entries(this.state.notices).forEach(([agent, list]) => list.forEach((n) =>
        out.push(Object.assign({ to: (this.state.agents[agent] || {}).human || agent,
          tool: (this.state.agents[agent] || {}).tool }, n))));
      return out.sort((a, b) => b.ts.localeCompare(a.ts)).slice(0, 30);
    },

    lease(c) {
      const ms = Date.parse(c.lease_expires_at) - (this.live ? this.now : Date.parse(this.state.ts || c.lease_expires_at));
      if (c.status !== "active") return c.status.replace("_", " ");
      if (ms <= 0) return "expiring";
      const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
      return `${m}:${String(s).padStart(2, "0")}`;
    },
    ago(ts) {
      if (!ts) return "never";
      const s = Math.max(0, Math.round((this.now - Date.parse(ts)) / 1000));
      return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : `${Math.floor(s / 3600)}h ago`;
    },
    time(ts) { return ts ? ts.slice(11, 19) : ""; },
    color: agentColor,

    // ---- agent session connect ----
    _sessionStorageKey() {
      return `avcs_session:${this.project}`;
    },
    loadSession() {
      try {
        const raw = sessionStorage.getItem(this._sessionStorageKey());
        if (!raw) return;
        const parsed = JSON.parse(raw);
        if (parsed && parsed.agent_id && parsed.project === this.project) {
          this.session = parsed;
          this.sessionForm.tool = parsed.tool || "antigravity";
          this.sessionForm.label = parsed.label || "";
          if (!this.actionForm.branch && parsed.label) this.actionForm.branch = parsed.label;
        }
      } catch (err) { this.session = null; }
    },
    async connectSession() {
      this.connecting = true;
      this.actionOutput = "";
      try {
        const label = (this.sessionForm.label || "").trim() || null;
        const res = await api("/agents/session", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ project: this.project, tool: this.sessionForm.tool || "custom", label }),
        });
        this.session = res;
        sessionStorage.setItem(this._sessionStorageKey(), JSON.stringify(res));
        if (!this.actionForm.branch && res.label) this.actionForm.branch = res.label;
        this.message = `Connected session ${res.agent_id} (${res.human} / ${res.tool})`;
        this.refreshStats();
      } catch (err) {
        this.message = `Session connect failed: ${err.message}`;
      } finally {
        this.connecting = false;
      }
    },
    disconnectSession() {
      this.session = null;
      this.actionOutput = "";
      try { sessionStorage.removeItem(this._sessionStorageKey()); } catch (err) {}
      this.message = "Disconnected browser agent session";
    },
    _parsedPaths() {
      return (this.actionForm.paths || "").split(",").map((s) => s.trim()).filter(Boolean);
    },
    async quickClaim() {
      if (!this.session) return;
      const paths = this._parsedPaths();
      if (!paths.length || !this.actionForm.intent.trim()) {
        this.actionOutput = "Enter at least one path and an intent.";
        return;
      }
      try {
        const branch = (this.actionForm.branch || this.session.label || "").trim() || null;
        const res = await api("/claims", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1", "X-Agent-Id": this.session.agent_id },
          body: JSON.stringify({
            paths,
            intent: this.actionForm.intent.trim(),
            mode: this.actionForm.mode || "exclusive",
            branch,
          }),
        });
        if (res.status === "contested") {
          const holder = res.conflicts && res.conflicts[0] ? res.conflicts[0].held_by : null;
          const who = holder ? `${holder.human} (${holder.tool})` : "another agent";
          this.actionOutput = `CONTESTED with ${who}: ${res.suggestion || "pick different paths"}`;
        } else {
          this.actionOutput = `${res.status.toUpperCase()} (${res.claim_id})`;
        }
      } catch (err) {
        this.actionOutput = `Claim error: ${err.message}`;
      }
    },
    async quickCheck() {
      if (!this.session) return;
      const paths = this._parsedPaths();
      if (!paths.length) {
        this.actionOutput = "Enter paths to check.";
        return;
      }
      try {
        const res = await api("/claims/check", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1", "X-Agent-Id": this.session.agent_id },
          body: JSON.stringify({ paths }),
        });
        this.actionOutput = res.allowed
          ? "Allowed: paths are free."
          : `Held by ${res.held_by.map((h) => `${h.human} (${h.tool})`).join(", ")}`;
      } catch (err) {
        this.actionOutput = `Check error: ${err.message}`;
      }
    },
    async quickInbox() {
      if (!this.session) return;
      try {
        const list = await api("/inbox?mark_read=true", {
          headers: { "X-Agent-Id": this.session.agent_id },
        });
        this.actionOutput = list.length
          ? list.map((n) => `[${n.kind}] ${(n.payload && n.payload.summary) || ""}`).join("\n")
          : "Inbox empty.";
      } catch (err) {
        this.actionOutput = `Inbox error: ${err.message}`;
      }
    },
    get cliConnectSnippet() {
      const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000";
      const tool = this.sessionForm.tool || "antigravity";
      return `avcs init --server ${origin} --project ${this.project} --mcp ${tool}\navcs hooks install\navcs login --server ${origin}`;
    },
    get mcpEnvSnippet() {
      const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000";
      const tool = this.sessionForm.tool || "antigravity";
      const lbl = (this.sessionForm.label || "").trim();
      return `AVCS_SERVER_URL=${origin}\nAVCS_PROJECT=${this.project}\nAVCS_TOOL=${tool}${lbl ? `\nAVCS_AGENT_LABEL=${lbl}` : ""}`;
    },

    // ---- admin actions ----
    async act(path, label, extraHeaders) {
      if (!confirm(`${label}?`)) return;
      try {
        const headers = Object.assign({ "Content-Type": "application/json", "X-AVCS-CSRF": "1" }, extraHeaders || {});
        await api(path, { method: "POST", headers, body: "{}" });
        this.message = `${label}: done`;
      } catch (err) { this.message = `${label}: ${err.message}`; }
    },
    release(c) {
      const headers = (!this.isAdmin && this.session && c.agent_id === this.session.agent_id)
        ? { "X-Agent-Id": this.session.agent_id }
        : {};
      this.act(`/claims/${c.id}/release`, `Release ${c.human}'s claim ${c.id}`, headers);
    },
    approve(c) { this.act(`/claims/${c.id}/approve`, `Approve ${c.human}'s protected claim ${c.id}`); },
    force(f) { this.act(`/claims/${f.claim_id || f.attempt_id}/force`, `Force the contested claim ${f.claim_id || f.attempt_id}`); },
    async syncMirror() {
      this.syncing = true;
      try {
        const res = await api(`/admin/sync?project=${encodeURIComponent(this.project)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: "{}",
        });
        const info = (res.projects && res.projects[0]) || {};
        this.message = info.error
          ? `Sync warning: ${info.error}`
          : `Synced mirror: ${info.forecast_pairs || 0} forecast pair(s), ${info.honesty_claims || 0} honesty score(s)`;
      } catch (err) { this.message = `Sync failed: ${err.message}`; }
      finally { this.syncing = false; }
    },
    async savePolicies() {
      const protectedList = this.policyForm.protected_text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      try {
        const res = await api(`/projects/${encodeURIComponent(this.project)}/policies`, {
          method: "PUT",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({
            require_claim: Boolean(this.policyForm.require_claim),
            disallow_top_level_dir_exclusive: Boolean(this.policyForm.disallow_top_level_dir_exclusive),
            max_exclusive_paths: Number(this.policyForm.max_exclusive_paths || 25),
            protected: protectedList,
          }),
        });
        this.policyForm.protected_text = (res.protected || []).join("\n");
        this.message = `Saved policies (require_claim=${res.require_claim}, protected=${res.protected.length})`;
      } catch (err) { this.message = `Save policies failed: ${err.message}`; }
    },
    toggleNotice(agentId) {
      this.noticeOpen[agentId] = !this.noticeOpen[agentId];
    },
    async sendNotice(a) {
      const text = (this.noticeDrafts[a.id] || "").trim();
      if (!text) return;
      try {
        await api(`/agents/${encodeURIComponent(a.id)}/notice`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ message: text, kind: "info" }),
        });
        this.noticeDrafts[a.id] = "";
        this.noticeOpen[a.id] = false;
        this.message = `Sent notice to ${a.human} (${a.tool})`;
      } catch (err) { this.message = `Send notice failed: ${err.message}`; }
    },
    async copyPrompt(id, text) {
      try {
        await navigator.clipboard.writeText(text);
        this.copiedStep = id;
        setTimeout(() => { if (this.copiedStep === id) this.copiedStep = null; }, 1500);
      } catch (err) { this.message = "Clipboard blocked by browser; select and copy manually."; }
    },
    get demoStages() {
      const agentsCount = this.agentList.length;
      const hasClaim = Object.keys(this.state.claims).length > 0;
      const hasContested = Object.keys(this.state.contested).length > 0;
      const latestContract = this.contract;
      const hasBlast = Boolean(latestContract && latestContract.blast && latestContract.blast.files && latestContract.blast.files.length);
      const hasVerifyOrDrift = this.state.feed.some((f) => f.type === "verify.failed" || f.type === "drift.detected");
      const hasDone = Object.values(this.state.claims).some((c) => c.status === "done");
      const raw = [
        {
          id: "setup",
          title: "1. Connect Two Agent Tools",
          done: agentsCount >= 2,
          who: "Antigravity + OpenCode",
          detail: `${agentsCount}/2 agent session(s) connected.`,
          prompt: "Check the AgentVCS ledger and tell me what claims or contracts currently exist.",
        },
        {
          id: "claim",
          title: "2. Claim Before Editing",
          done: hasClaim,
          who: "Antigravity (asha / feat-asha)",
          detail: "Claim sample_app/auth.py and sample_app/user.py exclusively (do not release yet).",
          prompt: "Claim sample_app/auth.py and sample_app/user.py exclusively via AgentVCS to refactor get_current_user to take FastAPI Request, then pause before releasing.",
        },
        {
          id: "contested",
          title: "3. Collision Prevented (Contested)",
          done: hasContested,
          who: "OpenCode (ben / feat-ben)",
          detail: "Try claiming sample_app/auth.py -> contested! Then pivot to sample_app/tasks.py + shared auth.py.",
          prompt: "Check AgentVCS, try to claim sample_app/auth.py exclusively to add token checks. If contested, tell me who holds it and claim sample_app/tasks.py (exclusive) plus sample_app/auth.py (shared) instead.",
        },
        {
          id: "blast",
          title: "4. Interface Contract & Blast Radius",
          done: hasBlast,
          who: "Antigravity -> OpenCode",
          detail: "Declare get_current_user change with old_symbol, commit & push feat-asha; OpenCode checks inbox.",
          prompt: "Declare an interface change via AgentVCS with old_symbol='sample_app.auth.get_current_user' and new_symbol='get_current_user', before='get_current_user(token: str) -> User', after='get_current_user(request: Request) -> User', then commit and push feat-asha.",
        },
        {
          id: "enforce",
          title: "5. Hook / Policy Enforcement",
          done: hasVerifyOrDrift,
          who: "Verify / Drift",
          detail: "Edit an unclaimed file or another agent's file and push to trigger avcs verify or drift detection.",
          prompt: "Check your AgentVCS inbox, adapt sample_app/tasks.py to Request, also edit sample_app/models.py to add due: str | None = None, commit, and push feat-ben.",
        },
        {
          id: "integrate",
          title: "6. Release, Forecast & Replay",
          done: hasDone,
          who: "Admin / Replay Bar",
          detail: "Release claims (or simulate PR merge webhook), inspect Forecast Matrix, and scrub Replay Bar.",
          prompt: "Release your active AgentVCS claim with a summary of the changes.",
        },
      ];
      let foundActive = false;
      return raw.map((s) => {
        let status = "pending";
        if (s.done) status = "done";
        else if (!foundActive) { status = "active"; foundActive = true; }
        return Object.assign({}, s, { status });
      });
    },
    async logout() { await fetch("/logout", { method: "POST" }); window.location = "/login"; },

    // ---- blast-radius graph ----
    drawGraph() {
      const c = this.contract;
      const el = document.getElementById("blast-graph");
      if (!el || typeof cytoscape === "undefined") return;
      const key = c ? `${c.id}:${c.blast ? c.blast.files.length : "pending"}` : null;
      if (key === this._graphKey) return;
      this._graphKey = key;
      if (this._graph) { this._graph.destroy(); this._graph = null; }
      if (!c || !c.blast) return;
      const elements = [{ data: { id: "contract", label: `${c.kind}: ${c.target}`, type: "contract" } }];
      const agentFiles = {};
      c.blast.agents.forEach((a) => a.files.forEach((f) => { (agentFiles[f] = agentFiles[f] || []).push(a); }));
      c.blast.files.forEach((f) => {
        elements.push({ data: { id: `f:${f}`, label: f, type: agentFiles[f] ? "file" : "unclaimed" } });
        elements.push({ data: { source: "contract", target: `f:${f}` } });
      });
      c.blast.agents.forEach((a) => {
        elements.push({ data: { id: `a:${a.agent_id}`, label: `${a.human} (${a.tool})`, type: "agent",
          color: agentColor(a.agent_id) } });
        a.files.forEach((f) => elements.push({ data: { source: `f:${f}`, target: `a:${a.agent_id}` } }));
      });
      this._graph = cytoscape({
        container: el, elements, userZoomingEnabled: false,
        layout: { name: "breadthfirst", directed: true, roots: ["contract"], spacingFactor: 1.1, padding: 50 },
        style: [
          { selector: "node", style: { label: "data(label)", color: "#e4e4e7", "font-size": 12,
            "text-valign": "bottom", "text-margin-y": 6, "background-color": "#52525b", width: 22, height: 22 } },
          { selector: 'node[type="contract"]', style: { "background-color": "#f43f5e", shape: "diamond", width: 34, height: 34 } },
          { selector: 'node[type="unclaimed"]', style: { "background-color": "#71717a", shape: "round-rectangle" } },
          { selector: 'node[type="file"]', style: { "background-color": "#f59e0b", shape: "round-rectangle" } },
          { selector: 'node[type="agent"]', style: { "background-color": "data(color)", width: 28, height: 28 } },
          { selector: "edge", style: { width: 1.5, "line-color": "#3f3f46", "target-arrow-shape": "triangle",
            "target-arrow-color": "#52525b", "curve-style": "bezier" } },
        ],
      });
    },
  };
}

window.dashboard = dashboard;
