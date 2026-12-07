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
    _graph: null,
    _graphKey: null,

    async init() {
      if (!this.project) return;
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

    // ---- admin actions ----
    async act(path, label) {
      if (!confirm(`${label}?`)) return;
      try {
        await api(path, { method: "POST", headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
                          body: "{}" });
        this.message = `${label}: done`;
      } catch (err) { this.message = `${label}: ${err.message}`; }
    },
    release(c) { this.act(`/claims/${c.id}/release`, `Release ${c.human}'s claim ${c.id}`); },
    approve(c) { this.act(`/claims/${c.id}/approve`, `Approve ${c.human}'s protected claim ${c.id}`); },
    force(f) { this.act(`/claims/${f.claim_id || f.attempt_id}/force`, `Force the contested claim ${f.claim_id || f.attempt_id}`); },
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
          { selector: "node", style: { label: "data(label)", color: "#f5f7fa", "font-size": 15,
            "text-valign": "bottom", "text-margin-y": 6, "background-color": "#5b6b84", width: 26, height: 26 } },
          { selector: 'node[type="contract"]', style: { "background-color": "#ff5c7a", shape: "diamond", width: 40, height: 40 } },
          { selector: 'node[type="unclaimed"]', style: { "background-color": "#8a94a6", shape: "round-rectangle" } },
          { selector: 'node[type="file"]', style: { "background-color": "#ffd166", shape: "round-rectangle" } },
          { selector: 'node[type="agent"]', style: { "background-color": "data(color)", width: 34, height: 34 } },
          { selector: "edge", style: { width: 2, "line-color": "#46536b", "target-arrow-shape": "triangle",
            "target-arrow-color": "#46536b", "curve-style": "bezier" } },
        ],
      });
    },
  };
}

window.dashboard = dashboard;
