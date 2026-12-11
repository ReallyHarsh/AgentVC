// AgentVCS dashboard: loads the event log, then follows /stream (SSE). Rendering is Alpine.js.
// Every view is derived from the same reducer state, so live mode and replay always agree.
/* global Alpine, AVCSReducer, cytoscape */
"use strict";

const LIVE_STATUSES = ["active", "stale", "pending_approval"];
const SERIES_SLOTS = 8;
const ONLINE_MS = 5 * 60 * 1000;
const IDLE_MS = 60 * 60 * 1000;
const ACTIVITY_BUCKETS = 36;

const STREAM_TYPES = ["agent.session", "agent.revoked", "agent.restored", "agent.paused", "agent.resumed", "human.revoked", "human.restored", "claim.created", "claim.contested", "claim.renewed", "claim.context_updated", "claim.stale",
  "claim.released", "claim.abandoned", "claim.forced", "claim.approval_requested", "claim.approved",
  "contract.declared", "contract.affected", "contract.committed", "contract.merged", "notice.created",
  "notice.read", "verify.passed", "verify.failed", "drift.detected", "forecast.updated",
  "decision.logged", "webhook.push", "webhook.merge"];

// ---- icons (inline SVG, stroke-based, 24px grid) ----
const ICON_PATHS = {
  grid: '<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>',
  lock: '<rect x="4.5" y="10.5" width="15" height="10" rx="2"/><path d="M8 10.5V7a4 4 0 0 1 8 0v3.5"/>',
  alert: '<path d="M10.3 4.3 2.6 17.6A2 2 0 0 0 4.3 20.6h15.4a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0z"/><path d="M12 9.5v4M12 17h.01"/>',
  bot: '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 13.5h.01M15 13.5h.01M9.5 17h5"/>',
  folder: '<path d="M3.5 7.5a2 2 0 0 1 2-2h3.6l2 2h7.4a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
  merge: '<circle cx="6" cy="5.5" r="2"/><circle cx="6" cy="18.5" r="2"/><circle cx="18" cy="12" r="2"/><path d="M6 7.5v9M6 7.5c0 3 2.5 4.5 10 4.5"/>',
  target: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="1"/>',
  inbox: '<path d="M3.5 13.5 6.2 5.5h11.6l2.7 8v5a1.5 1.5 0 0 1-1.5 1.5H5a1.5 1.5 0 0 1-1.5-1.5z"/><path d="M3.5 13.5h4.8l1.2 2.5h5l1.2-2.5h4.8"/>',
  history: '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5"/><path d="M3.5 3.5v5h5M12 7.5V12l3 2"/>',
  plug: '<path d="M9 3v5M15 3v5M6.5 8h11v3a5.5 5.5 0 0 1-11 0zM12 16.5V21"/>',
  shield: '<path d="M12 3.5 19.5 6v5.5c0 4.5-3.2 7.7-7.5 9-4.3-1.3-7.5-4.5-7.5-9V6z"/>',
  bell: '<path d="M6 16v-5a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 21h4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6 6 6M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
  refresh: '<path d="M19.5 11A7.5 7.5 0 0 0 5.6 7.5M4.5 4v4h4M4.5 13a7.5 7.5 0 0 0 13.9 3.5M19.5 20v-4h-4"/>',
  play: '<path d="M7.5 4.5v15l12-7.5z"/>',
  pause: '<path d="M8.5 5v14M15.5 5v14"/>',
  back: '<path d="M18.5 5.5v13L9 12zM5.5 5.5v13"/>',
  forward: '<path d="M5.5 5.5v13L15 12zM18.5 5.5v13"/>',
  check: '<path d="m5 12.5 4.5 4.5L19.5 7"/>',
  x: '<path d="m6.5 6.5 11 11M17.5 6.5l-11 11"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  branch: '<circle cx="6.5" cy="5.5" r="2"/><circle cx="6.5" cy="18.5" r="2"/><circle cx="17.5" cy="7.5" r="2"/><path d="M6.5 7.5v9M17.5 9.5a6 6 0 0 1-6 6h-3"/>',
  file: '<path d="M13.5 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9z"/><path d="M13.5 3.5V9H19"/>',
  eye: '<path d="M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  zap: '<path d="M13 2.5 4.5 14H11l-1 7.5L18.5 10H12z"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/>',
  logout: '<path d="M14.5 4.5h3a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-3M10 16.5 5.5 12 10 7.5M5.5 12H15"/>',
  activity: '<path d="M3 12h4l3-7.5 4 15 3-7.5h4"/>',
  ban: '<circle cx="12" cy="12" r="8.5"/><path d="m6 6 12 12"/>',
  commit: '<circle cx="12" cy="12" r="3.2"/><path d="M3 12h5.8M15.2 12H21"/>',
  message: '<path d="M4.5 5.5h15v10.5H9l-4.5 4z"/>',
  book: '<path d="M5 4.5h9a4 4 0 0 1 4 4v11H9a4 4 0 0 1-4-4z"/><path d="M9 9h5M9 12.5h3"/>',
  unlock: '<rect x="4.5" y="10.5" width="15" height="10" rx="2"/><path d="M8 10.5V7a4 4 0 0 1 7.6-1.7"/>',
  chevronRight: '<path d="m9.5 6 6 6-6 6"/>',
  chevronDown: '<path d="m6 9.5 6 6 6-6"/>',
  plus: '<path d="M12 5.5v13M5.5 12h13"/>',
  minus: '<path d="M5.5 12h13"/>',
  fit: '<path d="M4.5 9V4.5H9M19.5 9V4.5H15M4.5 15v4.5H9M19.5 15v4.5H15"/>',
  external: '<path d="M14 4.5h5.5V10M19.5 4.5 11 13M18 14v4.5a1 1 0 0 1-1 1H5.5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1H10"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
  checkCircle: '<circle cx="12" cy="12" r="8.5"/><path d="m8.5 12.2 2.4 2.4 4.6-5"/>',
  xCircle: '<circle cx="12" cy="12" r="8.5"/><path d="m9.2 9.2 5.6 5.6M14.8 9.2l-5.6 5.6"/>',
  present: '<rect x="3.5" y="4.5" width="17" height="11" rx="2"/><path d="M12 15.5v4M8.5 19.5h7"/>',
  sliders: '<path d="M4 7h9M17 7h3M4 12h3M11 12h9M4 17h11M19 17h1"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="17" r="2"/>',
  database: '<ellipse cx="12" cy="5.5" rx="7.5" ry="2.8"/><path d="M4.5 5.5v13c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8v-13M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8"/>',
  users: '<circle cx="9" cy="8" r="3.2"/><path d="M3.5 19.5a5.5 5.5 0 0 1 11 0M15.5 5a3.2 3.2 0 0 1 0 6.2M17.5 14.2a5.5 5.5 0 0 1 3 5.3"/>',
  terminal: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="m7.5 9.5 3 2.5-3 2.5M12.5 15h4"/>',
  filter: '<path d="M4 5.5h16l-6.2 7.3v5.2l-3.6 1.8v-7z"/>',
  hourglass: '<path d="M6.5 3.5h11M6.5 20.5h11M7.5 3.5c0 5 9 5 9 8.5s-9 3.5-9 8.5M16.5 3.5c0 5-9 5-9 8.5s9 3.5 9 8.5"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 8.5-8.5M16 7l2.5 2.5M14 9l2 2"/>',
  userX: '<circle cx="9" cy="8" r="3.5"/><path d="M3 20a6 6 0 0 1 12 0M16.5 9.5l4 4M20.5 9.5l-4 4"/>',
  userCheck: '<circle cx="9" cy="8" r="3.5"/><path d="M3 20a6 6 0 0 1 12 0M16 11.5l2 2 3.5-4"/>',
  flag: '<path d="M5 21V4.5M5 4.5h11.5l-2 4 2 4H5"/>',
  code: '<path d="m8.5 7-5 5 5 5M15.5 7l5 5-5 5M13.5 4.5l-3 15"/>',
};

function icon(name) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON_PATHS[name] || ""}</svg>`;
}

// ---- view metadata ----
// `tint` is the section's identity color (decorative only; status colors are never reused).
const VIEWS = [
  { id: "overview", label: "Overview", icon: "grid", group: "Workspace", tint: "yellow",
    title: "Overview", sub: "Live state of the coordination ledger" },
  { id: "agents", label: "Agents", icon: "bot", group: "Workspace", tint: "blue",
    title: "Agent management", sub: "Connected tool sessions, what they hold and how honest their claims are" },
  { id: "access", label: "Access", icon: "key", group: "Workspace", tint: "lavender",
    title: "Access management", sub: "Who may act on this ledger: revoke or restore agent sessions and people" },
  { id: "claims", label: "Claims", icon: "lock", group: "Coordination", tint: "mint",
    title: "Claim board", sub: "Who is editing which paths, on which branch" },
  { id: "conflicts", label: "Conflicts", icon: "alert", group: "Coordination", tint: "coral",
    title: "Conflict feed", sub: "Prevented collisions, blocked pushes and undeclared edits" },
  { id: "warnings", label: "Agent warnings", icon: "flag", group: "Coordination", tint: "orange",
    title: "Agent warnings", sub: "Coordination rule breaks per agent, derived from ledger events" },
  { id: "repository", label: "Repository heatmap", icon: "folder", group: "Analysis", tint: "cyan",
    title: "Repository heatmap", sub: "Claim activity per path, from the event log" },
  { id: "contracts", label: "Interface contracts", icon: "code", group: "Analysis", tint: "tan",
    title: "Interface contracts", sub: "Declared signature, schema and route changes and their status" },
  { id: "blast", label: "Blast radius", icon: "target", group: "Analysis", tint: "pink",
    title: "Blast radius", sub: "Files and agents likely affected by a declared interface change" },
  { id: "forecast", label: "Merge forecast", icon: "merge", group: "Analysis", tint: "acid",
    title: "Merge forecast", sub: "Predicted merge risk between active branches (git merge-tree)" },
  { id: "activity", label: "Decisions & inbox", icon: "inbox", group: "Activity", tint: "magenta",
    title: "Decision log & inbox", sub: "The shared decision log and notices delivered to agents" },
  { id: "events", label: "History & replay", icon: "history", group: "Activity", tint: "rose",
    title: "Event history", sub: "Every ledger event, searchable, with time-travel replay" },
  { id: "connect", label: "Connect session", icon: "plug", group: "Tools", tint: "cyan",
    title: "Connect agent session", sub: "Register a browser session or connect another machine" },
  { id: "admin", label: "Administration", icon: "shield", group: "Tools", admin: true, tint: "yellow",
    title: "Administration", sub: "Mirror sync, project policies and presenter mode" },
];
const VIEW_IDS = VIEWS.map((v) => v.id);

// ---- event categories ----
const EVENT_CATEGORIES = [
  { id: "all", label: "All events" },
  { id: "session", label: "Sessions" },
  { id: "access", label: "Access" },
  { id: "claim", label: "Claims" },
  { id: "conflict", label: "Conflicts" },
  { id: "verify", label: "Verify" },
  { id: "drift", label: "Drift" },
  { id: "contract", label: "Contracts" },
  { id: "notice", label: "Notices" },
  { id: "git", label: "Git & forecast" },
  { id: "decision", label: "Decisions" },
];

function eventMeta(e) {
  const t = e.type;
  const p = e.payload || {};
  if (t === "agent.session") return { cat: "session", label: "session", icon: "plug", tone: "neutral" };
  if (t === "agent.revoked" || t === "human.revoked") return { cat: "access", label: "revoked", icon: "userX", tone: "critical" };
  if (t === "agent.restored" || t === "human.restored") return { cat: "access", label: "restored", icon: "userCheck", tone: "good" };
  if (t === "agent.paused") return { cat: "access", label: "paused", icon: "pause", tone: "warning" };
  if (t === "agent.resumed") return { cat: "access", label: "resumed", icon: "play", tone: "good" };
  if (t === "claim.contested") return { cat: "conflict", label: "contested", icon: "ban", tone: "warning" };
  if (t === "claim.forced") return { cat: "conflict", label: "forced", icon: "zap", tone: "critical" };
  if (t === "verify.failed") return { cat: "verify", label: "verify failed", icon: "xCircle", tone: "critical" };
  if (t === "verify.passed") return { cat: "verify", label: "verify passed", icon: "checkCircle", tone: "good" };
  if (t === "drift.detected") return { cat: "drift", label: "drift", icon: "alert", tone: "warning" };
  if (t === "claim.stale") return { cat: "claim", label: "stale", icon: "hourglass", tone: "serious" };
  if (t === "claim.approval_requested") return { cat: "claim", label: "approval", icon: "shield", tone: "info" };
  if (t === "claim.approved") return { cat: "claim", label: "approved", icon: "checkCircle", tone: "good" };
  if (t === "claim.released") return { cat: "claim", label: "released", icon: "unlock", tone: "neutral" };
  if (t === "claim.abandoned") return { cat: "claim", label: "abandoned", icon: "unlock", tone: "neutral" };
  if (t.startsWith("claim.")) return { cat: "claim", label: t.split(".")[1], icon: "lock", tone: "info" };
  if (t.startsWith("contract.")) return { cat: "contract", label: t.split(".")[1], icon: "target", tone: "info" };
  if (t.startsWith("notice.")) return { cat: "notice", label: t === "notice.read" ? "read" : "notice", icon: "message", tone: "neutral" };
  if (t === "forecast.updated") {
    const tone = p.result === "conflict" ? "critical" : p.result === "same_file_clean" ? "warning" : p.result === "clean" ? "good" : "neutral";
    return { cat: "git", label: "forecast", icon: "merge", tone };
  }
  if (t === "webhook.merge") return { cat: "git", label: "merged", icon: "merge", tone: "good" };
  if (t === "webhook.push") return { cat: "git", label: p.deleted ? "branch deleted" : "push", icon: "commit", tone: "neutral" };
  if (t === "decision.logged") return { cat: "decision", label: "decision", icon: "book", tone: "neutral" };
  return { cat: "other", label: t, icon: "activity", tone: "neutral" };
}

const ATTENTION_TYPES = ["claim.contested", "claim.forced", "verify.failed", "drift.detected"];
const NOTIFY_TYPES = ["claim.contested", "claim.forced", "verify.failed", "drift.detected", "agent.revoked", "agent.paused", "human.revoked",
  "claim.approval_requested", "contract.affected", "notice.created", "forecast.updated"];

const FORECAST_META = {
  conflict: { label: "Conflict", short: "High", tone: "critical", icon: "xCircle",
    hint: "git merge-tree reports conflicting hunks" },
  same_file_clean: { label: "Overlap", short: "Medium", tone: "warning", icon: "alert",
    hint: "Both branches edit the same files but merge cleanly" },
  clean: { label: "Clean", short: "Low", tone: "good", icon: "checkCircle", hint: "No overlapping changes" },
  unknown: { label: "Unknown", short: "?", tone: "neutral", icon: "info", hint: "The mirror could not compute this pair" },
  none: { label: "Not pushed", short: "—", tone: "muted", icon: "clock", hint: "No forecast yet: one branch is not pushed" },
  self: { label: "", short: "", tone: "self", icon: "", hint: "" },
};
const FORECAST_RANK = { conflict: 0, same_file_clean: 1, unknown: 2, none: 3, clean: 4, self: 5 };

const NOTICE_KIND_LABEL = {
  contract_change: "interface change", claim_overlap: "overlap", claim_taken_over: "taken over",
  approval: "approval", info: "info", warning: "admin warning", directive: "priority directive",
};

// Agent warnings: severity is fixed per rule, never inferred from color alone.
const SEVERITY = {
  critical: { label: "Critical", tone: "critical", icon: "xCircle", rank: 0 },
  high: { label: "High", tone: "serious", icon: "alert", rank: 1 },
  medium: { label: "Medium", tone: "warning", icon: "flag", rank: 2 },
  low: { label: "Low", tone: "neutral", icon: "info", rank: 3 },
};
const SEVERITY_ORDER = ["critical", "high", "medium", "low"];

function overlaps(a, b) {
  return a === b || (a.endsWith("/") && b.startsWith(a)) || (b.endsWith("/") && a.startsWith(b));
}

function cleanRepoUrl(url) {
  if (!url) return null;
  // Never display credentials embedded in a remote URL.
  const safe = String(url).replace(/\/\/[^/@\s]+@/, "//");
  const gh = safe.match(/github\.com[/:]([^/]+\/[^/.]+?)(\.git)?\/?$/);
  if (gh) return { display: gh[1], full: safe, href: `https://github.com/${gh[1]}` };
  const parts = safe.replace(/\\/g, "/").replace(/\/+$/, "").split("/").filter(Boolean);
  return { display: parts.slice(-2).join("/") || safe, full: safe, href: /^https?:\/\//.test(safe) ? safe : null };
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

  // Non-reactive caches: derived views over the event log are memoized by a key.
  const memo = {};
  function cached(name, key, compute) {
    if (memo[name] && memo[name].key === key) return memo[name].value;
    const value = compute();
    memo[name] = { key, value };
    return value;
  }
  const agentOrder = [];          // first-seen order: stable colors in live mode and replay
  const allAgents = {};           // every agent ever seen, for describing any event
  const describeCache = {};
  let modalResolve = null;
  let playTimer = null;
  let toastId = 0;

  function noteAgents(e) {
    const p = e.payload || {};
    const add = (id, human, tool, label) => {
      if (!id) return;
      if (agentOrder.indexOf(id) < 0) agentOrder.push(id);
      if (human && !allAgents[id]) allAgents[id] = { id, human, tool, label };
    };
    if (e.type === "agent.session") add(p.agent_id, p.human, p.tool, p.label);
    if (p.claim) add(p.claim.agent_id, p.claim.human, p.claim.tool, p.claim.label);
    if (e.agent_id) add(e.agent_id);
  }

  return {
    project, isAdmin,
    me: "",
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
    passkeyForm: { tool: "antigravity", label: "", ttl_seconds: 600 },
    activePasskey: null,
    generatingPasskey: false,
    resetConfirmText: "",
    resettingSystem: false,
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
    policySaved: { protected: (pol.protected || []).slice(), require_claim: Boolean(pol.require_claim) },
    savingPolicies: false,
    lastSync: null,
    _graph: null,
    _lastReason: "",
    _graphKey: null,
    _ripplePending: false,
    _rippleTimers: [],
    _conflictPulseTimer: null,

    // ---- UI state ----
    views: VIEWS,
    eventCategories: EVENT_CATEGORIES,
    view: "overview",
    navOpen: false,
    theme: "dark",
    loading: true,
    loadError: "",
    repo: null,
    toasts: [],
    modal: null,
    notifOpen: false,
    lastSeenSeq: 0,
    claimFilter: "all",
    claimQuery: "",
    feedFilter: "all",
    eventQuery: "",
    eventCategory: "all",
    eventLimit: 60,
    expandedEvent: null,
    heatScope: "all",
    noticeFilter: "all",
    selectedContract: null,
    selectedNode: null,
    contractFilter: "all",
    warnSeverity: "all",
    warnAgent: "all",
    warnQuery: "",
    humans: [],
    humansLoaded: false,
    humansError: "",
    accessBusy: false,
    newHumanForm: { name: "", is_admin: false },
    createdInvite: null,
    newProjectForm: { id: "", repo_url: "", default_branch: "main" },
    creatingHuman: false,
    creatingProject: false,
    quickClaimOpen: false,
    noticeKinds: {},
    steerAgentId: null,
    steerText: "",
    steerKind: "directive",
    steerBusy: false,
    steerPresets: [
      "Use JWT instead of session cookies",
      "Stop editing and check inbox before continuing",
      "Pause current edits and release your claim",
    ],
    revokedNotice: false,
    hoverBucket: null,
    playing: false,
    icon,

    async init() {
      if (!this.project) return;
      this.theme = document.documentElement.getAttribute("data-theme") || "dark";
      this.me = (this.$el && this.$el.dataset && this.$el.dataset.me) || "";
      this.loadSession();
      this.syncViewFromHash();
      window.addEventListener("hashchange", () => this.syncViewFromHash());
      setInterval(() => { this.now = Date.now(); }, 1000);
      this.$watch("message", (text) => { if (text) this.toast(text); });
      this.$watch("view", (v) => {
        this.$nextTick(() => this.drawGraph(true));
        setTimeout(() => this.drawGraph(true), 60);  // nested x-if blocks render a tick later
        if (v === "access") this.loadHumans();
      });
      this.loadRepo();
      this.loadHumans();
      try {
        let since = 0;
        for (;;) {
          const batch = await api(`/events?project=${encodeURIComponent(this.project)}&since=${since}&limit=5000`);
          batch.forEach((e) => { noteAgents(e); this.events.push(e); AVCSReducer.reduce(this.state, e); });
          if (batch.length < 5000) break;
          since = batch[batch.length - 1].seq;
        }
      } catch (err) {
        this.loadError = err.message || "Could not load the event log.";
        this.loading = false;
        return;
      }
      this.state = Object.assign({}, this.state);
      this.replayIndex = this.events.length;
      const stored = Number(localStorage.getItem(this._seenKey()));
      const latest = this.events.length ? this.events[this.events.length - 1].seq : 0;
      this.lastSeenSeq = Number.isFinite(stored) && stored > 0 ? stored : latest;
      if (!stored) localStorage.setItem(this._seenKey(), String(latest));
      this.loading = false;
      this.refreshStats();
      this.connect();
      this.$watch("state", () => this.$nextTick(() => this.drawGraph()), { deep: false });
      this.$nextTick(() => this.drawGraph(true));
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
        noteAgents(e);
        this.events.push(e);
        if (this.live) {
          AVCSReducer.reduce(this.state, e);
          this.replayIndex = this.events.length;
          this.state = Object.assign({}, this.state);
        }
        if (["drift.detected", "claim.released", "claim.created", "agent.session"].includes(e.type)) this.refreshStats();
        if (e.type.startsWith("human.") || e.type.startsWith("agent.re")) { this.refreshStats(); this.loadHumans(); }
        if (this.live && (e.type === "contract.declared" || e.type === "contract.affected")) {
          const p = e.payload || {};
          const cid = p.contract_id || (p.contract && p.contract.id);
          if (cid) this.selectedContract = cid;
          if (e.type === "contract.affected") {
            const nFiles = (p.files || []).length;
            const nAgents = (p.agents || []).length;
            this.toast(`Blast-radius ripple: ${p.target} -> ${nFiles} file(s), ${nAgents} agent(s)`, nAgents ? "warning" : "good");
          } else {
            const target = (p.contract && p.contract.target) || "interface";
            this.toast(`Interface change declared: ${target} (computing ripple...)`, "info");
          }
          if (this.view === "blast") {
            this._graphKey = null;
            this.$nextTick(() => {
              this.drawGraph(true);
              setTimeout(() => this.playBlastRipple(), 80);
            });
          } else {
            this._ripplePending = true;
          }
        }
      };
      STREAM_TYPES.forEach((t) => source.addEventListener(t, handle));
      source.addEventListener("access.revoked", () => {
        source.close();
        this.connected = false;
        this.revokedNotice = true;
        setTimeout(() => { window.location = "/login"; }, 4000);
      });
    },

    async refreshStats() {
      try {
        const list = await api(`/agents?project=${encodeURIComponent(this.project)}`);
        const stats = {};
        list.forEach((a) => { stats[a.agent_id] = a; });
        this.agentStats = stats;
      } catch (err) { /* stats are decoration */ }
    },

    async loadRepo() {
      try {
        const list = await api("/projects");
        const p = list.find((x) => x.id === this.project);
        if (p) this.repo = Object.assign({ default_branch: p.default_branch }, cleanRepoUrl(p.repo_url) || {});
      } catch (err) { this.repo = null; }
    },

    // ---- navigation & chrome ----
    syncViewFromHash() {
      const id = (window.location.hash || "").replace(/^#\/?/, "");
      const next = VIEW_IDS.includes(id) ? id : "overview";
      if (next !== this.view) window.scrollTo(0, 0);
      this.view = next;
      this.navOpen = false;
    },
    go(id) {
      if (window.location.hash !== `#${id}`) window.location.hash = id;
      else this.syncViewFromHash();
    },
    get navGroups() {
      const groups = [];
      VIEWS.forEach((v) => {
        if (v.admin && !this.isAdmin) return;
        let g = groups.find((x) => x.name === v.group);
        if (!g) { g = { name: v.group, items: [] }; groups.push(g); }
        g.items.push(v);
      });
      return groups;
    },
    get currentView() { return VIEWS.find((v) => v.id === this.view) || VIEWS[0]; },
    get viewIndex() {
      const list = VIEWS.filter((v) => !v.admin || this.isAdmin);
      const pad = (n) => String(n).padStart(2, "0");
      return `${pad(list.findIndex((v) => v.id === this.view) + 1)} / ${pad(list.length)}`;
    },
    navBadge(id) {
      if (id === "claims") {
        const n = this.claimList.filter((c) => c.status === "pending_approval").length;
        return n ? { n, tone: "warning", title: `${n} awaiting approval` } : null;
      }
      if (id === "conflicts") {
        const n = this.feedItems.filter((f) => f.open).length;
        return n ? { n, tone: "critical", title: `${n} open` } : null;
      }
      if (id === "activity") {
        const n = this.noticeList.filter((x) => !x.read).length;
        return n ? { n, tone: "info", title: `${n} unread notices` } : null;
      }
      if (id === "agents") return this.agentList.length ? { n: this.agentList.length, tone: "neutral" } : null;
      if (id === "warnings") {
        const c = this.warningCounts;
        const n = c.critical + c.high;
        return n ? { n, tone: c.critical ? "critical" : "serious", title: `${c.critical} critical, ${c.high} high` } : null;
      }
      if (id === "access") {
        const n = this.agentList.filter((a) => a.access.revoked).length;
        return n ? { n, tone: "neutral", title: `${n} revoked session(s)` } : null;
      }
      if (id === "contracts") return this.contractList.length ? { n: this.contractList.length, tone: "neutral" } : null;
      return null;
    },
    toggleTheme() {
      this.theme = this.theme === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", this.theme);
      try { localStorage.setItem("avcs_theme", this.theme); } catch (err) {}
      this._graphKey = null;
      this.$nextTick(() => this.drawGraph(true));
    },
    toast(text, tone) {
      const t = tone || (/(fail|error|denied|forbidden|refused|blocked)/i.test(text) ? "critical" : /^sync warning/i.test(text) ? "warning" : "good");
      const id = ++toastId;
      this.toasts.push({ id, text, tone: t });
      setTimeout(() => { this.toasts = this.toasts.filter((x) => x.id !== id); }, 5200);
      if (this.message === text) this.message = "";
    },
    dismissToast(id) { this.toasts = this.toasts.filter((x) => x.id !== id); },
    onEscape() {
      if (this.modal) this.closeModal(false);
      else if (this.steerAgentId) this.closeSteer();
      else if (this.notifOpen) this.notifOpen = false;
      else if (this.navOpen) this.navOpen = false;
    },

    // ---- confirmation dialog (replaces window.confirm for guarded actions) ----
    askConfirm(opts) {
      this.modal = Object.assign({ tone: "danger", confirmLabel: "Confirm", items: [], requireText: "", input: "", reason: "", reasonField: false }, opts);
      this.$nextTick(() => {
        const el = document.querySelector(".modal [data-autofocus]");
        if (el) el.focus();
      });
      return new Promise((resolve) => { modalResolve = resolve; });
    },
    get modalReady() {
      return Boolean(this.modal) && (!this.modal.requireText ||
        this.modal.input.trim().toLowerCase() === this.modal.requireText.toLowerCase());
    },
    closeModal(ok) {
      if (ok && !this.modalReady) return;
      this._lastReason = ok && this.modal && this.modal.reasonField ? (this.modal.reason || "").trim() : "";
      this.modal = null;
      if (modalResolve) { const r = modalResolve; modalResolve = null; r(Boolean(ok)); }
    },

    // ---- notifications (derived from the live event log) ----
    _seenKey() { return `avcs_seen:${this.project}`; },
    get notifications() {
      return cached("notif", this.events.length, () => {
        const out = [];
        for (let i = this.events.length - 1; i >= 0 && out.length < 20; i--) {
          const e = this.events[i];
          if (!NOTIFY_TYPES.includes(e.type)) continue;
          if (e.type === "forecast.updated" && (e.payload || {}).result !== "conflict") continue;
          const meta = eventMeta(e);
          const viewFor = { "claim.contested": "conflicts", "claim.forced": "conflicts", "verify.failed": "conflicts",
            "drift.detected": "conflicts", "claim.approval_requested": "claims", "contract.affected": "blast",
            "notice.created": "activity", "forecast.updated": "forecast" }[e.type];
          out.push({ seq: e.seq, ts: e.ts, text: this.describeEvent(e), tone: meta.tone, icon: meta.icon, view: viewFor });
        }
        return out;
      });
    },
    get unreadNotifications() { return this.notifications.filter((n) => n.seq > this.lastSeenSeq).length; },
    toggleNotifications() {
      this.notifOpen = !this.notifOpen;
      if (!this.notifOpen) this.markNotificationsSeen();
    },
    markNotificationsSeen() {
      const latest = this.events.length ? this.events[this.events.length - 1].seq : 0;
      this.lastSeenSeq = latest;
      try { localStorage.setItem(this._seenKey(), String(latest)); } catch (err) {}
    },
    openNotification(n) {
      this.notifOpen = false;
      this.markNotificationsSeen();
      if (n.view) this.go(n.view);
    },

    // ---- replay ----
    scrub(value) {
      this.replayIndex = Number(value);
      this.live = this.replayIndex >= this.events.length;
      this.state = AVCSReducer.replay(this.events, this.replayIndex);
    },
    goLive() { this.stopPlay(); this.scrub(this.events.length); },
    step(delta) {
      this.stopPlay();
      this.scrub(Math.max(0, Math.min(this.events.length, this.replayIndex + delta)));
    },
    replayTo(seq) {
      const idx = this.events.findIndex((e) => e.seq === seq);
      if (idx >= 0) { this.stopPlay(); this.scrub(idx + 1); }
    },
    togglePlay() {
      if (this.playing) { this.stopPlay(); return; }
      if (this.replayIndex >= this.events.length) this.scrub(0);
      this.playing = true;
      playTimer = setInterval(() => {
        if (this.replayIndex >= this.events.length) { this.stopPlay(); this.goLive(); return; }
        this.scrub(this.replayIndex + 1);
      }, 450);
    },
    stopPlay() {
      this.playing = false;
      if (playTimer) { clearInterval(playTimer); playTimer = null; }
    },
    get replayLabel() {
      if (this.live) return "LIVE";
      const e = this.events[this.replayIndex - 1];
      return e ? `#${e.seq} ${e.ts.replace("T", " ").slice(0, 19)}` : "start";
    },
    get replayEvent() {
      if (this.live) return null;
      const e = this.events[this.replayIndex - 1];
      return e ? { seq: e.seq, text: this.describeEvent(e), time: this.time(e.ts) } : null;
    },
    get replayMarks() {
      return cached("marks", this.events.length, () => {
        const n = this.events.length;
        const out = [];
        this.events.forEach((e, i) => {
          if (ATTENTION_TYPES.includes(e.type) && out.length < 300) {
            out.push({ seq: e.seq, left: ((i + 1) / Math.max(1, n)) * 100, tone: eventMeta(e).tone });
          }
        });
        return out;
      });
    },
    get refNow() { return this.live ? this.now : Date.parse(this.state.ts || new Date().toISOString()); },

    // ---- claims ----
    get claimList() {
      return Object.values(this.state.claims).filter((c) => LIVE_STATUSES.includes(c.status))
        .sort((a, b) => (a.status === b.status ? 0 : a.status === "active" ? -1 : 1));
    },
    get releasedClaims() {
      return Object.values(this.state.claims).filter((c) => c.status === "done" || c.status === "abandoned")
        .sort((a, b) => String(b.endedAt || "").localeCompare(String(a.endedAt || ""))).slice(0, 30);
    },
    // Live claims that another agent was refused against (and no admin override happened).
    get contestedClaimIds() {
      const ids = {};
      Object.values(this.state.contested).forEach((a) => {
        if (a.forced) return;
        (a.conflicts || []).forEach((x) => { ids[x.claim_id] = (ids[x.claim_id] || 0) + 1; });
      });
      return ids;
    },
    get claimCounts() {
      const list = this.claimList;
      return {
        released: this.releasedClaims.length,
        all: list.length,
        active: list.filter((c) => c.status === "active").length,
        stale: list.filter((c) => c.status === "stale").length,
        pending_approval: list.filter((c) => c.status === "pending_approval").length,
      };
    },
    get claimGroups() {
      const q = this.claimQuery.trim().toLowerCase();
      const match = (c) => !q || [c.human, c.tool, c.branch, c.intent, c.task, c.id, c.label]
        .concat(c.paths.map((p) => p.path)).some((v) => v && String(v).toLowerCase().includes(q));
      const list = this.claimList.filter((c) => (this.claimFilter === "all" || c.status === this.claimFilter) && match(c));
      const released = this.releasedClaims.filter(match);
      const order = [
        { status: "pending_approval", title: "Awaiting approval", hint: "Protected paths: a human must approve before editing" },
        { status: "active", title: "Active", hint: "Lease is live; other agents are refused overlapping exclusive claims" },
        { status: "stale", title: "Stale", hint: "Lease expired: another agent may take these paths over" },
      ];
      const groups = order.map((g) => Object.assign({}, g, { claims: list.filter((c) => c.status === g.status) }));
      if (this.claimFilter === "all" || this.claimFilter === "released") {
        groups.push({ status: "released", title: "Released", hint: "Recently released or abandoned: the paths are free again",
          claims: this.claimFilter === "released" ? released : released.slice(0, 6) });
      }
      return groups.filter((g) => g.claims.length);
    },
    claimStatus(c) {
      if (c.status === "done") return { label: "Released", tone: "neutral", icon: "unlock" };
      if (c.status === "abandoned") return { label: "Abandoned", tone: "neutral", icon: "unlock" };
      if (c.status === "pending_approval") return { label: "Needs approval", tone: "warning", icon: "shield" };
      if (c.status === "stale") return { label: "Stale", tone: "serious", icon: "hourglass" };
      if (c.forced_by) return { label: "Forced", tone: "critical", icon: "zap" };
      return { label: "Active", tone: "good", icon: "lock" };
    },
    modeMeta(mode) {
      if (mode === "shared") return { label: "shared", icon: "eye", cls: "shared", title: "Shared: depends on this path" };
      if (mode === "inferred_shared") return { label: "inferred", icon: "link", cls: "inferred", title: "Inferred from Python imports" };
      return { label: "exclusive", icon: "lock", cls: "excl", title: "Exclusive: editing this path" };
    },
    leasePct(c) {
      if (c.status !== "active") return 0;
      const end = Date.parse(c.lease_expires_at);
      const start = c.leaseStart ? Date.parse(c.leaseStart) : end - 1800 * 1000;
      const total = Math.max(1, end - start);
      return Math.max(0, Math.min(100, ((end - this.refNow) / total) * 100));
    },
    canAct(c) { return this.live && (this.isAdmin || (this.session && c.agent_id === this.session.agent_id)); },

    // ---- agents ----
    get agentList() {
      return Object.values(this.state.agents).map((a) => {
        const stats = this.agentStats[a.id] || {};
        const drift = this.state.drift[a.id];
        const score = this.live ? stats.honesty_score : (drift ? drift.agent_score : null);
        const lastSeen = (this.live && stats.last_seen) || a.lastSeen;
        const age = lastSeen ? this.refNow - Date.parse(lastSeen) : Infinity;
        const claims = this.claimList.filter((c) => c.agent_id === a.id);
        return Object.assign({}, a, {
          color: this.color(a.id),
          initials: this.initials(a.human),
          active: claims.filter((c) => c.status === "active").length,
          claims,
          files: claims.flatMap((c) => c.paths.map((p) => Object.assign({ status: c.status }, p))),
          score: score === null || score === undefined ? null : Math.round(score * 100),
          undeclared: drift ? drift.undeclared : (this.live ? (stats.undeclared_recent || []) : []),
          lastSeen,
          presence: age < ONLINE_MS ? "online" : age < IDLE_MS ? "idle" : "offline",
          unread: (this.state.notices[a.id] || []).filter((n) => !n.read).length,
          access: this.accessOf(a),
          warnings: this.agentWarningSummary(a.id),
        });
      });
    },
    accessOf(a) {
      if (a.revoked) {
        return { revoked: true, paused: false, scope: "session", label: "Session revoked", by: a.revoked.by, at: a.revoked.at,
          reason: a.revoked.reason, tone: "critical" };
      }
      if (a.humanRevoked) {
        return { revoked: true, paused: false, scope: "human", label: "Owner revoked", by: a.humanRevoked.by, at: a.humanRevoked.at,
          reason: a.humanRevoked.reason, tone: "critical" };
      }
      if (a.paused) {
        return { revoked: false, paused: true, scope: "session", label: "Paused", by: a.paused.by, at: a.paused.at,
          reason: a.paused.reason, tone: "warning" };
      }
      return { revoked: false, paused: false, scope: null, label: "Active", tone: "good" };
    },
    get onlineAgents() { return this.agentList.filter((a) => a.presence === "online"); },
    presenceLabel(p) { return { online: "Active", idle: "Idle", offline: "Offline" }[p]; },
    scoreTone(score) { return score === null ? "muted" : score >= 90 ? "good" : score >= 60 ? "warning" : "critical"; },
    initials(name) { return String(name || "?").replace(/[^A-Za-z0-9]/g, "").slice(0, 2).toUpperCase() || "?"; },
    color(id) {
      let idx = agentOrder.indexOf(id);
      if (idx < 0) { agentOrder.push(id); idx = agentOrder.length - 1; }
      return `var(--series-${(idx % SERIES_SLOTS) + 1})`;
    },
    agentById(id) {
      const a = this.state.agents[id] || allAgents[id];
      return a ? { human: a.human, tool: a.tool, label: a.label, color: this.color(id), initials: this.initials(a.human) } : null;
    },
    agentName(id) {
      const a = this.agentById(id);
      if (!a) return id === "unattributed" ? "Unattributed" : (id || "unknown");
      return `${a.human} · ${a.tool}${a.label ? " · " + a.label : ""}`;
    },
    filterClaimsBy(text) { this.claimQuery = text; this.claimFilter = "all"; this.go("claims"); },

    // ---- agent warnings (derived from real ledger events; nothing is synthesized) ----
    get warningItems() {
      const key = `${this.events.length}|${this.replayIndex}`;
      return cached("warnings", key, () => {
        const out = [];
        const claims = this.state.claims;
        const ownersOf = (branch) => {
          const ids = {};
          Object.values(claims).forEach((c) => { if (branch && c.branch === branch) ids[c.agent_id] = true; });
          return Object.keys(ids);
        };
        const holderText = (h) => (h ? `${h.human} (${h.tool})` : "another agent");
        const add = (e, n, agentId, severity, rule, reason, extra) => out.push(Object.assign({
          key: `${e.seq}:${n}:${agentId || "-"}`, seq: e.seq, ts: e.ts, type: e.type,
          agentId: agentId || null, severity, rule, reason, files: [] }, extra || {}));
        this.events.slice(0, this.replayIndex).forEach((e) => {
          const p = e.payload || {};
          switch (e.type) {
            case "claim.contested": {
              const holders = (p.conflicts || []).map((c) => holderText(c.held_by)).filter((v, i, a) => a.indexOf(v) === i);
              add(e, 0, p.agent_id, "high", "Conflicting claim attempt",
                `Asked for ${(p.paths || []).map((x) => x.path).join(", ")} while ${holders.join(", ") || "another agent"} held it exclusively; the server refused.`,
                { files: (p.paths || []).map((x) => x.path), branch: p.branch });
              break;
            }
            case "claim.created":
              (p.warnings || []).forEach((w, n) => {
                if (w.kind === "held_exclusive") {
                  add(e, n, p.claim.agent_id, "medium", "Shared claim over an exclusive hold",
                    `Claimed ${w.path} as shared while ${holderText(w.held_by)} holds it exclusively.`,
                    { files: [w.path], branch: p.claim.branch });
                } else if (w.kind === "shared_dependents") {
                  add(e, n, p.claim.agent_id, "low", "Exclusive claim over shared dependents",
                    `Took ${w.path} exclusively while ${this.plural((w.agents || []).length, "agent")} depend on it (they were notified).`,
                    { files: [w.path], branch: p.claim.branch });
                }
              });
              break;
            case "verify.failed":
            case "verify.passed": {
              const rules = {
                agent_paused: ["critical", "Session paused by admin (push blocked)"],
                held_by_other: ["critical", "Edited a path held by another agent"],
                protected_unapproved: ["critical", "Edited a protected path without approval"],
                undeclared_edit: e.type === "verify.failed" ? ["high", "Edited without a claim (push blocked)"] : ["medium", "Edited without a claim"],
                stale_claim: ["low", "Edited under an expired lease"],
              };
              const groups = {};
              (p.violations || []).concat(p.warnings || []).forEach((v) => {
                (groups[v.kind] = groups[v.kind] || []).push(v);
              });
              const agents = e.agent_id ? [e.agent_id] : ownersOf(p.branch);
              Object.entries(groups).forEach(([kind, list], n) => {
                const rule = rules[kind] || ["medium", kind.replace(/_/g, " ")];
                const reason = list.length === 1 ? list[0].message || `${list[0].file}: ${kind}` :
                  `${list.length} files on ${p.branch || "a branch"}${p.ci ? " (CI)" : ""}: ${list.map((v) => v.file).join(", ")}`;
                (agents.length ? agents : [null]).forEach((id) => add(e, n, id, rule[0], rule[1], reason,
                  { files: list.map((v) => v.file), branch: p.branch, ci: p.ci }));
              });
              break;
            }
            case "drift.detected": {
              const pct = Math.round((p.precision || 0) * 100);
              add(e, 0, p.agent_id, p.precision < 0.5 ? "high" : "medium", "Touched files outside its claim",
                `Changed ${(p.undeclared || []).join(", ")} without a claim covering them (claim ${p.claim_id}, ${pct}% of its changes were claimed).`,
                { files: p.undeclared || [] });
              break;
            }
            case "claim.stale": {
              const c = claims[p.claim_id];
              add(e, 0, e.agent_id || (c && c.agent_id), "low", "Lease expired while holding a claim",
                `Claim ${p.claim_id} stopped heartbeating; its paths can now be taken over.`,
                { files: c ? c.paths.map((x) => x.path) : [] });
              break;
            }
            case "notice.created":
              if (p.kind === "warning") {
                add(e, 0, p.to_agent, "medium", "Warning from an admin", p.summary);
              } else if (p.kind === "directive") {
                add(e, 0, p.to_agent, "high", "Priority directive from admin", p.summary);
              }
              break;
            case "agent.paused":
              add(e, 0, p.agent_id, "high", "Session paused",
                `${p.by} paused this session${p.reason ? `: ${p.reason}` : ""}.`, { by: p.by });
              break;
            case "agent.resumed":
              out.forEach((w) => {
                if (w.type === "agent.paused" && w.agentId === p.agent_id && !w.restored) w.restored = { by: p.by, ts: e.ts };
              });
              break;
            case "agent.revoked":
              add(e, 0, p.agent_id, "critical", "Access revoked",
                `${p.by} revoked this session${p.reason ? `: ${p.reason}` : " (no reason given)"}.`, { by: p.by });
              break;
            case "human.revoked":
              (p.agents || []).forEach((id, n) => add(e, n, id, "critical", "Owner's access revoked",
                `${p.by} revoked every session of ${p.human}${p.reason ? `: ${p.reason}` : ""}.`, { by: p.by }));
              break;
            case "agent.restored":
              out.forEach((w) => {
                if (w.type === "agent.revoked" && w.agentId === p.agent_id && !w.restored) w.restored = { by: p.by, ts: e.ts };
              });
              break;
            case "human.restored":
              out.forEach((w) => {
                const who = w.agentId && (this.state.agents[w.agentId] || allAgents[w.agentId]);
                if (w.type === "human.revoked" && who && who.human === p.human && !w.restored) w.restored = { by: p.by, ts: e.ts };
              });
              break;
            default:
              break;
          }
        });
        return out.reverse();
      });
    },
    severityMeta(s) { return SEVERITY[s] || SEVERITY.low; },
    get severityOrder() { return SEVERITY_ORDER; },
    get warningCounts() {
      const c = { all: 0, critical: 0, high: 0, medium: 0, low: 0 };
      this.warningItems.forEach((w) => { c.all += 1; c[w.severity] += 1; });
      return c;
    },
    agentWarningSummary(id) {
      const list = this.warningItems.filter((w) => w.agentId === id);
      const worst = list.reduce((acc, w) => (acc === null || SEVERITY[w.severity].rank < SEVERITY[acc].rank ? w.severity : acc), null);
      return { total: list.length, worst, high: list.filter((w) => w.severity === "critical" || w.severity === "high").length };
    },
    get warningsByAgent() {
      const map = {};
      this.warningItems.forEach((w) => {
        const id = w.agentId || "unattributed";
        if (!map[id]) map[id] = { id, critical: 0, high: 0, medium: 0, low: 0, total: 0 };
        map[id][w.severity] += 1;
        map[id].total += 1;
      });
      return Object.values(map).sort((a, b) => (b.critical - a.critical) || (b.high - a.high) || (b.total - a.total));
    },
    get warningsFiltered() {
      const q = this.warnQuery.trim().toLowerCase();
      return this.warningItems.filter((w) =>
        (this.warnSeverity === "all" || w.severity === this.warnSeverity) &&
        (this.warnAgent === "all" || (w.agentId || "unattributed") === this.warnAgent) &&
        (!q || [w.rule, w.reason, w.branch].concat(w.files).some((v) => v && String(v).toLowerCase().includes(q))))
        .slice(0, 150);
    },
    showAgentWarnings(id) { this.warnAgent = id; this.warnSeverity = "all"; this.go("warnings"); },

    // ---- access management ----
    async loadHumans() {
      if (!this.isAdmin) return;
      try {
        this.humans = await api("/admin/humans");
        this.humansError = "";
      } catch (err) { this.humansError = err.message; }
      this.humansLoaded = true;
    },
    get accessCounts() {
      const list = this.agentList;
      return {
        sessions: list.length,
        active: list.filter((a) => !a.access.revoked).length,
        revoked: list.filter((a) => a.access.revoked).length,
        people: this.humans.length,
        peopleRevoked: this.humans.filter((h) => h.revoked).length,
      };
    },
    humanSessions(h) {
      return (h.agents || []).filter((x) => x.project === this.project).length;
    },
    async _accessCall(path, label, body) {
      this.accessBusy = true;
      try {
        await api(path, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify(body || {}),
        });
        this.toast(`${label}: done`, "good");
        this.refreshStats();
        this.loadHumans();
      } catch (err) {
        this.toast(`${label} failed: ${err.message}`, "critical");
      } finally { this.accessBusy = false; }
    },
    async revokeAgent(a) {
      const items = [
        "Every agent call with this session ID is refused (403) from now on, including MCP and CLI.",
        "The same tool + label cannot register again until you restore it.",
        `${this.plural(a.claims.length, "live claim")} will be abandoned so other agents can take the paths.`,
        `To cut off every session ${a.human} has, revoke the person instead.`,
      ];
      const ok = await this.askConfirm({
        title: `Revoke ${a.human}'s ${a.tool} session?`,
        body: `${a.human} · ${a.tool}${a.label ? " · " + a.label : ""} · ${a.id}`,
        paths: a.files.map((p) => p.path),
        items, tone: "danger", confirmLabel: "Revoke session", reasonField: true,
      });
      if (!ok) return;
      await this._accessCall(`/agents/${encodeURIComponent(a.id)}/revoke`, `Revoke ${a.human} (${a.tool})`,
        { reason: this._lastReason || null });
    },
    async restoreAgent(a) {
      const ok = await this.askConfirm({
        title: `Restore ${a.human}'s ${a.tool} session?`,
        body: `${a.human} · ${a.tool}${a.label ? " · " + a.label : ""}`,
        items: ["The session can call the ledger again with its existing credentials.",
          "Abandoned claims are not given back; the agent must claim again."],
        tone: "primary", confirmLabel: "Restore session",
      });
      if (ok) await this._accessCall(`/agents/${encodeURIComponent(a.id)}/restore`, `Restore ${a.human} (${a.tool})`);
    },
    async revokeHuman(h) {
      const sessions = (h.agents || []).length;
      const ok = await this.askConfirm({
        title: `Revoke all access for ${h.name}?`,
        body: `${h.is_admin ? "Administrator" : "Member"} · ${this.plural(sessions, "agent session")} across all projects`,
        items: [
          "Their personal token stops working immediately: dashboard, CLI, MCP and CI all get 401.",
          "Open dashboard tabs are signed out within a few seconds.",
          "All of their live claims, in every project, are abandoned.",
          "Restoring re-enables the same token. Rotate it with avcs-admin rotate-token if it may have leaked.",
        ],
        tone: "danger", confirmLabel: "Revoke access", reasonField: true, requireText: h.name,
      });
      if (!ok) return;
      await this._accessCall(`/admin/humans/${encodeURIComponent(h.name)}/revoke`, `Revoke ${h.name}`,
        { reason: this._lastReason || null });
    },
    async restoreHuman(h) {
      
      const ok = await this.askConfirm({
        title: `Restore access for ${h.name}?`,
        body: h.revoked_reason ? `Revoked by ${h.revoked_by}: ${h.revoked_reason}` : `Revoked by ${h.revoked_by}`,
        items: ["Their existing token works again for every session that is not revoked on its own."],
        tone: "primary", confirmLabel: "Restore access",
      });
      if (ok) await this._accessCall(`/admin/humans/${encodeURIComponent(h.name)}/restore`, `Restore ${h.name}`);
    },
    inviteSnippet(invite) {
      if (!invite) return "";
      const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8000";
      return [
        `# 1. Dashboard: ${origin} (sign in with token below)`,
        `# 2. Local CLI / AI Editors:`,
        `avcs init --server ${origin} --project ${this.project} --mcp antigravity,opencode,claude_code,codex`,
        `set AVCS_TOKEN=${invite.token}`,
        `avcs status`,
      ].join("\n");
    },
    async createHuman() {
      const name = (this.newHumanForm.name || "").trim();
      if (!name) return;
      this.creatingHuman = true;
      try {
        const res = await api("/admin/humans", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ name, is_admin: Boolean(this.newHumanForm.is_admin) }),
        });
        this.createdInvite = res;
        this.newHumanForm = { name: "", is_admin: false };
        this.toast(`Created ${res.name} — copy their one-time token now`, "good");
        this.loadHumans();
      } catch (err) {
        this.toast(`Create user failed: ${err.message}`, "critical");
      } finally { this.creatingHuman = false; }
    },
    async rotateHumanToken(h) {
      const ok = await this.askConfirm({
        title: `Issue a new token for ${h.name}?`,
        body: "Their old token will stop working immediately across CLI, MCP, and dashboard.",
        items: ["A new token will be displayed once so you can share it with them."],
        tone: "danger", confirmLabel: "Rotate token",
      });
      if (!ok) return;
      try {
        const res = await api(`/admin/humans/${encodeURIComponent(h.name)}/rotate`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: "{}",
        });
        this.createdInvite = res;
        this.toast(`Rotated token for ${h.name}`, "good");
      } catch (err) {
        this.toast(`Rotate token failed: ${err.message}`, "critical");
      }
    },
    async createProject() {
      const id = (this.newProjectForm.id || "").trim();
      if (!id) return;
      this.creatingProject = true;
      try {
        const res = await api("/admin/projects", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({
            id,
            repo_url: (this.newProjectForm.repo_url || "").trim() || null,
            default_branch: (this.newProjectForm.default_branch || "main").trim() || "main",
          }),
        });
        this.newProjectForm = { id: "", repo_url: "", default_branch: "main" };
        this.toast(`Project ${res.id} saved — switching...`, "good");
        setTimeout(() => { window.location = `/?project=${encodeURIComponent(res.id)}`; }, 600);
      } catch (err) {
        this.toast(`Create project failed: ${err.message}`, "critical");
      } finally { this.creatingProject = false; }
    },
    async quickClaimAuto() {
      if (!this.session) {
        this.sessionForm.tool = this.sessionForm.tool || "custom";
        await this.connectSession();
      }
      if (this.session) await this.quickClaim();
    },
    get steerAgent() {
      if (!this.steerAgentId) return null;
      return this.agentList.find((a) => a.id === this.steerAgentId) || null;
    },
    openSteer(agentOrId) {
      const id = typeof agentOrId === "string" ? agentOrId : (agentOrId && agentOrId.id);
      if (!id) return;
      this.steerAgentId = id;
      this.steerKind = "directive";
      this.steerText = "";
    },
    closeSteer() {
      this.steerAgentId = null;
      this.steerText = "";
    },
    async sendDirective() {
      const a = this.steerAgent;
      const text = (this.steerText || "").trim();
      if (!a || !text) return;
      this.steerBusy = true;
      try {
        const kind = this.steerKind || "directive";
        const priority = kind === "directive" ? "high" : "normal";
        await api(`/agents/${encodeURIComponent(a.id)}/notice`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ message: text, kind, priority }),
        });
        this.steerText = "";
        this.toast(kind === "directive"
          ? `Priority directive queued for ${a.human} (${a.tool})`
          : `Sent ${kind} to ${a.human} (${a.tool})`, "good");
      } catch (err) {
        this.toast(`Steer failed: ${err.message}`, "critical");
      } finally { this.steerBusy = false; }
    },
    async pauseAgent(a, reason) {
      if (!a) return;
      await this._accessCall(`/agents/${encodeURIComponent(a.id)}/pause`, `Pause ${a.human} (${a.tool})`,
        { reason: (reason || "").trim() || null });
    },
    async resumeAgent(a) {
      if (!a) return;
      await this._accessCall(`/agents/${encodeURIComponent(a.id)}/resume`, `Resume ${a.human} (${a.tool})`);
    },

    // ---- conflict feed ----
    get feedItems() {
      const key = `${this.state.seq}|${this.events.length}|${this.replayIndex}`;
      return cached("feed", key, () => {
        const cutoff = this.replayIndex;
        const bySeq = {};
        this.events.slice(0, cutoff).forEach((e) => { bySeq[e.seq] = e; });
        const laterPass = (branch, seq) => this.events.slice(0, cutoff).some((e) =>
          e.type === "verify.passed" && e.seq > seq && (e.payload || {}).branch === branch);
        return this.state.feed.map((f) => {
          const ev = bySeq[f.seq] || {};
          const p = ev.payload || {};
          const item = Object.assign({}, f);
          if (f.type === "claim.contested") {
            const attempt = this.state.contested[f.attempt_id] || {};
            const holding = (attempt.conflicts || []).some((x) => {
              const held = this.state.claims[x.claim_id];
              return held && (held.status === "active" || held.status === "stale");
            });
            Object.assign(item, {
              kind: "conflict", kindLabel: "Collision prevented", icon: "ban", tone: "warning",
              holderContexts: (attempt.conflicts || []).map((c) => {
                const live = this.state.claims[c.claim_id];
                const ctx = (live && live.context) || c.holder_context;
                if (!ctx) return null;
                return {
                  who: c.held_by ? `${c.held_by.human} (${c.held_by.tool})` : "holder",
                  path: c.path,
                  ctx,
                };
              }).filter(Boolean),
            });
            if (f.forced) Object.assign(item, { open: false, statusLabel: "Overridden by admin", statusTone: "critical" });
            else if (holding) Object.assign(item, { open: true, statusLabel: "Blocked: holder still active", statusTone: "warning" });
            else Object.assign(item, { open: false, statusLabel: "Cleared: holder released", statusTone: "good" });
          } else if (f.type === "claim.forced") {
            Object.assign(item, { kind: "conflict", kindLabel: "Admin override", icon: "zap", tone: "critical",
              open: false, statusLabel: "Forced claim granted", statusTone: "critical" });
          } else if (f.type === "verify.failed") {
            const passed = laterPass(p.branch, f.seq);
            Object.assign(item, { kind: "violation", kindLabel: p.ci ? "CI blocked" : "Push blocked", icon: "xCircle",
              tone: "critical", open: !passed, statusLabel: passed ? "Passed on a later verify" : "Blocked",
              statusTone: passed ? "good" : "critical", branch: p.branch,
              files: (p.violations || []).map((v) => v.file) });
          } else if (f.type === "drift.detected") {
            Object.assign(item, { kind: "warning", kindLabel: "Undeclared edit", icon: "alert", tone: "warning",
              open: true, statusLabel: "Edited without a claim", statusTone: "warning", files: p.undeclared || [] });
          } else if (f.type === "claim.approval_requested") {
            const claim = this.state.claims[f.claim_id];
            const st = claim ? claim.status : "";
            const done = st === "active" || st === "done";
            Object.assign(item, { kind: "approval", kindLabel: "Approval request", icon: "shield", tone: "info",
              open: st === "pending_approval",
              statusLabel: st === "pending_approval" ? "Awaiting approval" : done ? "Approved" : "Closed",
              statusTone: st === "pending_approval" ? "warning" : done ? "good" : "neutral" });
          } else {
            Object.assign(item, { kind: "other", kindLabel: f.type, icon: "info", tone: "neutral", open: false,
              statusLabel: "", statusTone: "neutral" });
          }
          return item;
        });
      });
    },
    get feedCounts() {
      const items = this.feedItems;
      return {
        all: items.length,
        open: items.filter((f) => f.open).length,
        conflict: items.filter((f) => f.kind === "conflict").length,
        violation: items.filter((f) => f.kind === "violation").length,
        warning: items.filter((f) => f.kind === "warning").length,
        approval: items.filter((f) => f.kind === "approval").length,
        resolved: items.filter((f) => !f.open).length,
      };
    },
    get feedFiltered() {
      const f = this.feedFilter;
      return this.feedItems.filter((x) => f === "all" || (f === "open" && x.open) || (f === "resolved" && !x.open) || x.kind === f)
        .slice(0, 80);
    },

    // ---- heatmap ----
    get heatmap() {
      const entries = [];
      this.claimList.forEach((c) => c.paths.forEach((p) => entries.push({ path: p.path, mode: p.mode, claim: c })));
      const rows = {};
      entries.forEach((e) => {
        const row = rows[e.path] = rows[e.path] || { path: e.path, owners: [], collision: false, protected: false };
        row.owners.push({ agent: e.claim.agent_id, human: e.claim.human, tool: e.claim.tool, mode: e.mode,
          color: this.color(e.claim.agent_id) });
      });
      const list = Object.values(rows);
      list.forEach((r) => {
        const others = entries.filter((e) => overlaps(e.path, r.path) && !r.owners.some((o) => o.agent === e.claim.agent_id));
        r.collision = new Set(r.owners.map((o) => o.agent)).size > 1 || others.length > 0;
        r.depth = r.path.replace(/\/$/, "").split("/").length - 1;
      });
      return list.sort((a, b) => a.path.localeCompare(b.path));
    },
    get pathActivity() {
      return cached("activity", `${this.replayIndex}|${this.events.length}`, () => {
        const counts = {};
        const bump = (path, ts, kind) => {
          if (!path) return;
          const r = counts[path] = counts[path] || { count: 0, last: null, alerts: 0 };
          r.count += 1;
          if (!r.last || ts > r.last) r.last = ts;
          if (kind) r.alerts += 1;
        };
        this.events.slice(0, this.replayIndex).forEach((e) => {
          const p = e.payload || {};
          if (p.claim && p.claim.paths) p.claim.paths.forEach((x) => bump(x.path, e.ts));
          if (e.type === "claim.contested") (p.paths || []).forEach((x) => bump(x.path, e.ts, true));
          if (e.type === "verify.failed") (p.violations || []).forEach((v) => bump(v.file, e.ts, true));
          if (e.type === "drift.detected") (p.undeclared || []).forEach((f) => bump(f, e.ts, true));
          if (e.type === "contract.affected") (p.files || []).forEach((f) => bump(f, e.ts));
        });
        return counts;
      });
    },
    get heatRows() {
      const protectedList = (this.policySaved.protected || []);
      const isProtected = (path) => protectedList.some((pat) => overlaps(path, pat) ||
        (pat.includes("*") && new RegExp("^" + pat.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, "[^/]*") + "$").test(path.split("/").pop())));
      const activity = this.pathActivity;
      const held = {};
      this.heatmap.forEach((r) => { held[r.path] = r; });
      const paths = new Set(Object.keys(held));
      if (this.heatScope === "all") Object.keys(activity).forEach((p) => paths.add(p));
      const max = Math.max(1, ...Object.values(activity).map((a) => a.count));
      const rows = Array.from(paths).sort((a, b) => a.localeCompare(b)).map((path) => {
        const act = activity[path] || { count: 0, last: null, alerts: 0 };
        const h = held[path];
        const trimmed = path.replace(/\/$/, "");
        const slash = trimmed.lastIndexOf("/");
        return {
          path, dir: slash >= 0 ? trimmed.slice(0, slash + 1) : "",
          name: slash >= 0 ? path.slice(slash + 1) : path,
          isDir: path.endsWith("/"),
          owners: h ? h.owners : [], collision: h ? h.collision : false,
          protected: isProtected(path),
          count: act.count, alerts: act.alerts, last: act.last,
          level: act.count ? Math.max(1, Math.ceil((act.count / max) * 5)) : 0,
        };
      });
      const out = [];
      let dir = null;
      rows.forEach((r) => {
        if (r.dir !== dir) { dir = r.dir; out.push({ header: true, dir: dir || "(repository root)", key: `d:${dir}` }); }
        out.push(Object.assign({ key: `f:${r.path}` }, r));
      });
      return out;
    },
    get heatSummary() {
      const rows = this.heatRows.filter((r) => !r.header);
      return {
        tracked: rows.length,
        claimed: rows.filter((r) => r.owners.length).length,
        collisions: rows.filter((r) => r.collision).length,
        protectedHits: rows.filter((r) => r.protected).length,
      };
    },

    // ---- forecast ----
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
    forecastMeta(result) { return FORECAST_META[result] || FORECAST_META.unknown; },
    get forecastPairs() {
      const b = this.forecastBranches;
      const out = [];
      for (let i = 0; i < b.length; i++) {
        for (let j = i + 1; j < b.length; j++) {
          const cell = this.forecastCell(b[i], b[j]);
          out.push({ a: b[i], b: b[j], result: cell.result, files: cell.files || [] });
        }
      }
      return out.sort((x, y) => FORECAST_RANK[x.result] - FORECAST_RANK[y.result]);
    },
    get forecastSummary() {
      const pairs = this.forecastPairs;
      const by = (r) => pairs.filter((p) => p.result === r).length;
      return { pairs: pairs.length, conflict: by("conflict"), overlap: by("same_file_clean"), clean: by("clean"),
        pending: by("none") + by("unknown") };
    },
    branchOwners(branch) {
      const seen = {};
      this.claimList.filter((c) => c.branch === branch && c.status === "active").forEach((c) => { seen[c.agent_id] = c; });
      return Object.values(seen).map((c) => ({ human: c.human, color: this.color(c.agent_id), initials: this.initials(c.human) }));
    },

    // ---- contracts & blast radius ----
    get contract() {
      return this.state.latestContract ? this.state.contracts[this.state.latestContract] : null;
    },
    get contractList() { return Object.values(this.state.contracts).slice().reverse(); },
    get activeContract() {
      return (this.selectedContract && this.state.contracts[this.selectedContract]) || this.contract;
    },
    selectContract(id) {
      this.selectedContract = id;
      this.selectedNode = null;
      this.$nextTick(() => this.drawGraph(true));
      setTimeout(() => this.drawGraph(true), 60);
    },
    contractStage(c) { return { proposed: 0, committed: 1, merged: 2 }[c && c.status] || 0; },
    contractAuthor(c) { return c ? this.agentById(c.agent_id) : null; },
    get contractCounts() {
      const list = this.contractList;
      const n = (st) => list.filter((c) => (c.status || "proposed") === st).length;
      return { all: list.length, proposed: n("proposed"), committed: n("committed"), merged: n("merged") };
    },
    get contractsFiltered() {
      return this.contractList.filter((c) => this.contractFilter === "all" || (c.status || "proposed") === this.contractFilter);
    },
    // What the analysis actually reports, without inventing relationships.
    impactOf(c) {
      if (!c) return { state: "none" };
      const b = c.blast;
      if (!b) return { state: "pending", label: "Analysis pending", tone: "info" };
      if (b.error) return { state: "error", label: "Analysis unavailable", tone: "warning", error: b.error };
      const holders = {};
      (b.agents || []).forEach((a) => a.files.forEach((f) => { (holders[f] = holders[f] || []).push(a); }));
      const direct = (b.files || []).map((f) => ({ file: f, holders: holders[f] || [] }));
      return {
        state: direct.length ? "ok" : "empty",
        label: direct.length ? `${this.plural(direct.length, "file")} · ${this.plural((b.agents || []).length, "agent")}` : "No references found",
        tone: direct.length ? ((b.agents || []).length ? "serious" : "warning") : "good",
        direct, downstream: b.agents || [], unclaimed: b.unclaimed_files || [],
        method: b.method, ref: b.ref,
      };
    },
    methodLabel(m) {
      return { "ast+grep": "Python ast name match + git grep", path: "Python import graph + path grep",
        grep_fixed: "git grep (fixed string)", grep_fixed_route: "git grep for the route", none: "not computed" }[m] || m || "—";
    },
    openBlast(id) { this.selectedContract = id; this.selectedNode = null; this.go("blast"); },

    // ---- inbox & decisions ----
    get noticeList() {
      const out = [];
      Object.entries(this.state.notices).forEach(([agent, list]) => list.forEach((n) =>
        out.push(Object.assign({ to: (this.state.agents[agent] || {}).human || agent, agent,
          tool: (this.state.agents[agent] || {}).tool }, n))));
      return out.sort((a, b) => b.ts.localeCompare(a.ts)).slice(0, 30);
    },
    get noticeFiltered() {
      return this.noticeList.filter((n) => this.noticeFilter === "all" || !n.read);
    },
    noticeKind(kind) { return NOTICE_KIND_LABEL[kind] || kind || "notice"; },

    // ---- overview ----
    get overviewStats() {
      const counts = this.claimCounts;
      const ref = this.refNow;
      const upto = this.events.slice(0, this.replayIndex);
      const lastHour = upto.filter((e) => ref - Date.parse(e.ts) <= 3600 * 1000).length;
      const standing = this.feedItems.filter((f) => f.kind === "conflict" && f.open).length;
      const predicted = this.forecastSummary.conflict;
      return {
        agents: this.agentList.length, online: this.onlineAgents.length,
        active: counts.active, branches: this.forecastBranches.length,
        stale: counts.stale, pending: counts.pending_approval,
        conflicts: standing + predicted, standing, predicted,
        events: this.state.seq, lastHour,
      };
    },
    get activityChart() {
      return cached("chart", `${this.replayIndex}|${this.events.length}`, () => {
        const list = this.events.slice(0, this.replayIndex);
        if (list.length < 2) return null;
        const t0 = Date.parse(list[0].ts);
        const t1 = Math.max(Date.parse(list[list.length - 1].ts), t0 + 60 * 1000);
        const width = (t1 - t0) / ACTIVITY_BUCKETS;
        const buckets = Array.from({ length: ACTIVITY_BUCKETS }, (_, i) => ({
          i, from: t0 + i * width, to: t0 + (i + 1) * width, total: 0, attention: 0 }));
        list.forEach((e) => {
          const idx = Math.min(ACTIVITY_BUCKETS - 1, Math.floor((Date.parse(e.ts) - t0) / width));
          buckets[idx].total += 1;
          if (ATTENTION_TYPES.includes(e.type)) buckets[idx].attention += 1;
        });
        const max = Math.max(1, ...buckets.map((b) => b.total));
        buckets.forEach((b) => {
          b.other = b.total - b.attention;
          b.hOther = (b.other / max) * 100;
          b.hAttention = (b.attention / max) * 100;
        });
        return { buckets, max, from: t0, to: t1, total: list.length,
          attention: buckets.reduce((s, b) => s + b.attention, 0) };
      });
    },
    bucketLabel(b) {
      const fmt = (ms) => new Date(ms).toISOString().slice(11, 19);
      return `${fmt(b.from)}–${fmt(b.to)} UTC · ${b.total} event(s)${b.attention ? ` · ${b.attention} needing attention` : ""}`;
    },
    get attentionItems() {
      const items = [];
      this.claimList.filter((c) => c.status === "pending_approval").forEach((c) => items.push({
        key: `p:${c.id}`, tone: "warning", icon: "shield", view: "claims",
        title: `${c.human} needs approval`, detail: c.paths.map((p) => p.path).join(", ") }));
      this.forecastPairs.filter((p) => p.result === "conflict").forEach((p) => items.push({
        key: `f:${p.a}|${p.b}`, tone: "critical", icon: "merge", view: "forecast",
        title: `${p.a} × ${p.b} will conflict`, detail: p.files.join(", ") || "merge-tree reported a conflict" }));
      this.feedItems.filter((f) => f.open && f.kind === "violation").slice(0, 3).forEach((f) => items.push({
        key: `v:${f.seq}`, tone: "critical", icon: "xCircle", view: "conflicts",
        title: `${f.kindLabel} on ${f.branch || "a branch"}`, detail: (f.files || []).join(", ") }));
      this.warningItems.filter((w) => w.severity === "critical" && w.type !== "verify.failed").slice(0, 2).forEach((w) => {
        const who = this.agentById(w.agentId);
        items.push({ key: `w:${w.key}`, tone: "critical", icon: "flag", view: "warnings",
          title: `${who ? who.human + ": " : ""}${w.rule}`, detail: w.files.join(", ") || w.reason });
      });
      this.claimList.filter((c) => c.status === "stale").forEach((c) => items.push({
        key: `s:${c.id}`, tone: "serious", icon: "hourglass", view: "claims",
        title: `${c.human}'s claim went stale`, detail: c.paths.map((p) => p.path).join(", ") }));
      return items.slice(0, 6);
    },
    get recentActivity() {
      return this.state.ticker.slice(0, 8).map((t) => Object.assign({}, t, eventMeta({ type: t.type, payload: {} })));
    },

    // ---- event history ----
    describeEvent(e) {
      if (!describeCache[e.seq]) {
        describeCache[e.seq] = AVCSReducer.describe({ agents: Object.assign({}, allAgents, this.state.agents) }, e);
      }
      return describeCache[e.seq];
    },
    get eventRows() {
      const key = `${this.events.length}|${this.eventCategory}|${this.eventQuery}|${this.eventLimit}`;
      return cached("rows", key, () => {
        const q = this.eventQuery.trim().toLowerCase();
        const out = [];
        let matched = 0;
        for (let i = this.events.length - 1; i >= 0; i--) {
          const e = this.events[i];
          const meta = eventMeta(e);
          if (this.eventCategory !== "all" && meta.cat !== this.eventCategory) continue;
          const text = this.describeEvent(e);
          if (q && !(text.toLowerCase().includes(q) || e.type.includes(q) || String(e.seq) === q.replace("#", ""))) continue;
          matched += 1;
          if (out.length < this.eventLimit) {
            const actor = e.agent_id ? this.agentById(e.agent_id) : null;
            out.push({ idx: i, seq: e.seq, ts: e.ts, type: e.type, text, meta, actor });
          }
        }
        return { rows: out, matched };
      });
    },
    eventPayload(seq) {
      const e = this.events.find((x) => x.seq === seq);
      return e ? JSON.stringify(e.payload, null, 2) : "";
    },
    toggleEvent(seq) { this.expandedEvent = this.expandedEvent === seq ? null : seq; },

    lease(c) {
      const ms = Date.parse(c.lease_expires_at) - (this.live ? this.now : Date.parse(this.state.ts || c.lease_expires_at));
      if (c.status !== "active") return c.status.replace("_", " ");
      if (ms <= 0) return "expiring";
      const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
      return `${m}:${String(s).padStart(2, "0")}`;
    },
    ago(ts) {
      if (!ts) return "never";
      const s = Math.max(0, Math.round((this.refNow - Date.parse(ts)) / 1000));
      return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)}m ago` : s < 86400 ? `${Math.floor(s / 3600)}h ago` : `${Math.floor(s / 86400)}d ago`;
    },
    time(ts) { return ts ? ts.slice(11, 19) : ""; },
    date(ts) { return ts ? ts.slice(0, 10) : ""; },
    plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; },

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
    get passkeyPromptSnippet() {
      if (!this.activePasskey) return "";
      const origin = window.location.origin;
      return `Connect to AgentVCS at ${origin} using passkey ${this.activePasskey.passkey}`;
    },
    get passkeyCliSnippet() {
      if (!this.activePasskey) return "";
      const origin = window.location.origin;
      return `avcs pair ${this.activePasskey.passkey} --server ${origin}`;
    },
    async generatePasskey() {
      this.generatingPasskey = true;
      try {
        const label = (this.passkeyForm.label || "").trim() || null;
        const res = await api("/agents/passkey", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({
            project: this.project,
            tool: this.passkeyForm.tool || "custom",
            label,
            ttl_seconds: Number(this.passkeyForm.ttl_seconds) || 600,
          }),
        });
        this.activePasskey = res;
        this.toast(`Passkey generated for ${res.tool} (single-use, expires ${new Date(res.expires_at).toLocaleTimeString()})`);
      } catch (err) {
        this.toast(`Passkey generation failed: ${err.message}`, "critical");
      } finally {
        this.generatingPasskey = false;
      }
    },
    async resetWholeSystem() {
      if (this.resetConfirmText.trim() !== "RESET") return;
      this.resettingSystem = true;
      try {
        const res = await api("/admin/reset", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ confirm: "RESET" }),
        });
        this.resetConfirmText = "";
        this.activePasskey = null;
        this.session = null;
        try { sessionStorage.removeItem(this._sessionStorageKey()); } catch (err) {}
        this.events = [];
        this.toast(`System reset complete — cleared ${res.total_deleted} records`);
        window.location.reload();
      } catch (err) {
        this.toast(`Reset failed: ${err.message}`, "critical");
      } finally {
        this.resettingSystem = false;
      }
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

    // ---- guarded actions (all send the CSRF header; the server re-checks permissions) ----
    async act(path, label, extraHeaders, confirmOpts) {
      const ok = await this.askConfirm(Object.assign({ title: `${label}?` }, confirmOpts || {}));
      if (!ok) return;
      try {
        const headers = Object.assign({ "Content-Type": "application/json", "X-AVCS-CSRF": "1" }, extraHeaders || {});
        await api(path, { method: "POST", headers, body: "{}" });
        this.message = `${label}: done`;
      } catch (err) { this.message = `${label}: ${err.message}`; }
    },
    release(c) {
      const own = this.session && c.agent_id === this.session.agent_id;
      const headers = (!this.isAdmin && own) ? { "X-Agent-Id": this.session.agent_id } : {};
      const items = [`${this.plural(c.paths.length, "path")} become free for other agents to claim.`];
      if (this.isAdmin && !own) {
        items.push(`${c.human} (${c.tool}) is notified, and the claim is recorded as abandoned by an admin.`);
        items.push("The agent may still have uncommitted work on these files.");
      }
      this.act(`/claims/${c.id}/release`, `Release ${c.human}'s claim ${c.id}`, headers, {
        title: "Release this claim?",
        body: `${c.human} (${c.tool}) · ${c.intent}`,
        paths: c.paths.map((p) => p.path),
        items, tone: "danger", confirmLabel: "Release claim",
      });
    },
    approve(c) {
      this.act(`/claims/${c.id}/approve`, `Approve ${c.human}'s protected claim ${c.id}`, null, {
        title: "Approve edits to protected paths?",
        body: `${c.human} (${c.tool}) · ${c.intent}`,
        paths: c.paths.map((p) => p.path),
        items: ["The agent may then edit these protected paths on its branch.",
          "The server re-checks for overlapping claims before granting."],
        tone: "primary", confirmLabel: "Approve claim",
      });
    },
    force(f) {
      const id = f.claim_id || f.attempt_id;
      this.act(`/claims/${id}/force`, `Force the contested claim ${id}`, null, {
        title: "Force this contested claim?",
        body: f.text,
        items: ["Overrides the collision check and grants the claim.",
          "Displaced exclusive claims are abandoned and their holders are notified.",
          "Refused by the server for protected paths."],
        tone: "danger", confirmLabel: "Force claim", requireText: "force",
      });
    },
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
        this.lastSync = { at: new Date().toISOString(), text: this.message, ok: !info.error };
      } catch (err) {
        this.message = `Sync failed: ${err.message}`;
        this.lastSync = { at: new Date().toISOString(), text: this.message, ok: false };
      } finally { this.syncing = false; }
    },
    get policyProtectedList() {
      return this.policyForm.protected_text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    },
    get policyDiff() {
      const next = this.policyProtectedList;
      const prev = this.policySaved.protected;
      return { removed: prev.filter((p) => !next.includes(p)), added: next.filter((p) => !prev.includes(p)) };
    },
    async savePolicies() {
      const protectedList = this.policyProtectedList;
      const diff = this.policyDiff;
      const loosening = diff.removed.length > 0 || (this.policySaved.require_claim && !this.policyForm.require_claim);
      const items = [];
      if (diff.removed.length) items.push(`Removes protection from: ${diff.removed.join(", ")}`);
      if (diff.added.length) items.push(`Adds protection to: ${diff.added.join(", ")}`);
      if (this.policySaved.require_claim !== Boolean(this.policyForm.require_claim)) {
        items.push(this.policyForm.require_claim ? "verify will BLOCK unclaimed edits" : "verify will only WARN on unclaimed edits");
      }
      items.push("Applies immediately to every agent on this project.");
      const ok = await this.askConfirm({
        title: loosening ? "Loosen project policies?" : "Save project policies?",
        body: `Project ${this.project}`, items,
        tone: loosening ? "danger" : "primary", confirmLabel: "Save policies",
      });
      if (!ok) return;
      this.savingPolicies = true;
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
        this.policySaved = { protected: (res.protected || []).slice(), require_claim: Boolean(res.require_claim) };
        this.message = `Saved policies (require_claim=${res.require_claim}, protected=${res.protected.length})`;
      } catch (err) { this.message = `Save policies failed: ${err.message}`; }
      finally { this.savingPolicies = false; }
    },
    resetPolicyForm() {
      this.policyForm.protected_text = this.policySaved.protected.join("\n");
      this.policyForm.require_claim = this.policySaved.require_claim;
    },
    toggleNotice(agentId) {
      this.noticeOpen[agentId] = !this.noticeOpen[agentId];
    },
    async sendNotice(a) {
      const text = (this.noticeDrafts[a.id] || "").trim();
      if (!text) return;
      try {
        const kind = this.noticeKinds[a.id] || "directive";
        const priority = kind === "directive" ? "high" : "normal";
        await api(`/agents/${encodeURIComponent(a.id)}/notice`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-AVCS-CSRF": "1" },
          body: JSON.stringify({ message: text, kind, priority }),
        });
        this.noticeDrafts[a.id] = "";
        this.noticeOpen[a.id] = false;
        this.toast(`Sent ${kind === "directive" ? "priority directive" : kind} to ${a.human} (${a.tool})`, "good");
      } catch (err) { this.toast(`Send notice failed: ${err.message}`, "critical"); }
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

    // ---- blast-radius graph (Cytoscape) ----
    _css(name) {
      return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    },
    _clearGraphTimers() {
      if (this._conflictPulseTimer) { clearInterval(this._conflictPulseTimer); this._conflictPulseTimer = null; }
      (this._rippleTimers || []).forEach((t) => clearTimeout(t));
      this._rippleTimers = [];
    },
    drawGraph(force) {
      const c = this.activeContract;
      const el = document.getElementById("blast-graph");
      if (!el || typeof cytoscape === "undefined" || this.view !== "blast") return;
      const conflictPairs = (this.forecastPairs || []).filter((p) => p.result === "conflict");
      const conflictKey = conflictPairs.map((p) => `${p.a}|${p.b}`).sort().join(",");
      const key = c ? `${c.id}:${c.blast ? c.blast.files.length : "pending"}:${conflictKey}:${this.theme}` : null;
      if (!force && key === this._graphKey) return;
      this._graphKey = key;
      this._clearGraphTimers();
      if (this._graph) { this._graph.destroy(); this._graph = null; }
      if (!c || !c.blast) return;
      const elements = [{ data: { id: "contract", label: `${c.kind}: ${c.target}`, type: "contract" } }];
      const agentFiles = {};
      const conflictFiles = new Set();
      conflictPairs.forEach((p) => (p.files || []).forEach((f) => conflictFiles.add(f)));
      c.blast.agents.forEach((a) => a.files.forEach((f) => { (agentFiles[f] = agentFiles[f] || []).push(a); }));
      c.blast.files.forEach((f) => {
        const isConflictFile = conflictFiles.has(f);
        elements.push({ data: { id: `f:${f}`, label: f, type: agentFiles[f] ? "file" : "unclaimed" }, classes: isConflictFile ? "conflict-node" : "" });
        elements.push({ data: { id: `e:c->${f}`, source: "contract", target: `f:${f}`, kind: "direct" }, classes: isConflictFile ? "conflict-edge" : "" });
      });
      const seriesHex = (id) => {
        const v = this.color(id).match(/--series-\d+/);
        return v ? this._css(v[0]) : "#888888";
      };
      const presentAgents = new Set();
      c.blast.agents.forEach((a) => {
        presentAgents.add(a.agent_id);
        elements.push({ data: { id: `a:${a.agent_id}`, label: `${a.human} (${a.tool})`, type: "agent",
          color: seriesHex(a.agent_id) } });
        a.files.forEach((f) => {
          elements.push({
            data: { id: `e:${f}->${a.agent_id}`, source: `f:${f}`, target: `a:${a.agent_id}`, kind: "down" },
            classes: conflictFiles.has(f) ? "conflict-edge" : "",
          });
        });
      });
      const branchAgents = {};
      this.claimList.filter((cl) => cl.status === "active" && cl.branch).forEach((cl) => {
        (branchAgents[cl.branch] = branchAgents[cl.branch] || new Set()).add(cl.agent_id);
      });
      const addedConflictEdges = new Set();
      conflictPairs.forEach((p) => {
        const left = Array.from(branchAgents[p.a] || []);
        const right = Array.from(branchAgents[p.b] || []);
        left.forEach((la) => right.forEach((ra) => {
          if (la === ra) return;
          const pairKey = la < ra ? `${la}|${ra}` : `${ra}|${la}`;
          if (addedConflictEdges.has(pairKey)) return;
          addedConflictEdges.add(pairKey);
          if (!presentAgents.has(la)) {
            const info = this.agentById(la);
            if (!info) return;
            presentAgents.add(la);
            elements.push({ data: { id: `a:${la}`, label: `${info.human} (${info.tool})`, type: "agent", color: seriesHex(la) } });
          }
          if (!presentAgents.has(ra)) {
            const info = this.agentById(ra);
            if (!info) return;
            presentAgents.add(ra);
            elements.push({ data: { id: `a:${ra}`, label: `${info.human} (${info.tool})`, type: "agent", color: seriesHex(ra) } });
          }
          elements.push({
            data: { id: `e:conflict:${pairKey}`, source: `a:${la}`, target: `a:${ra}`, kind: "conflict", label: `CONFLICT (${p.a} x ${p.b})` },
            classes: "conflict-edge",
          });
        }));
      });
      const ink = this._css("--text-2"), surface = this._css("--surface"), line = this._css("--border-strong");
      const critical = this._css("--critical"), warning = this._css("--warning");
      const font = getComputedStyle(document.body).fontFamily;
      this._graph = cytoscape({
        container: el, elements, userZoomingEnabled: false, userPanningEnabled: true, boxSelectionEnabled: false,
        minZoom: 0.3, maxZoom: 2.5,
        layout: { name: "breadthfirst", directed: true, roots: ["contract"], spacingFactor: 1.15, padding: 36 },
        style: [
          { selector: "node", style: { label: "data(label)", color: ink, "font-size": 11, "font-family": font,
            "text-valign": "bottom", "text-margin-y": 7, "background-color": this._css("--text-3"), width: 20, height: 20,
            "text-background-color": surface, "text-background-opacity": 0.92, "text-background-padding": 3,
            "text-background-shape": "roundrectangle", "border-width": 2, "border-color": surface,
            "transition-property": "opacity", "transition-duration": "150ms" } },
          { selector: 'node[type="contract"]', style: { "background-color": this._css("--critical"), shape: "diamond",
            width: 30, height: 30, "font-weight": 600, color: this._css("--text") } },
          { selector: 'node[type="unclaimed"]', style: { "background-color": this._css("--text-3"), shape: "round-rectangle" } },
          { selector: 'node[type="file"]', style: { "background-color": this._css("--warning"), shape: "round-rectangle" } },
          { selector: 'node[type="agent"]', style: { "background-color": "data(color)", width: 26, height: 26 } },
          { selector: "edge", style: { width: 1.5, "line-color": line, "target-arrow-shape": "triangle",
            "target-arrow-color": line, "curve-style": "bezier", "arrow-scale": 0.8 } },
          { selector: 'edge[kind="down"]', style: { "line-style": "dashed", "line-dash-pattern": [5, 4] } },
          { selector: ".faded", style: { opacity: 0.18 } },
          { selector: "node.picked", style: { "border-color": this._css("--accent"), "border-width": 3 } },
          { selector: "node.conflict-node", style: { "border-color": critical, "border-width": 3 } },
          { selector: "node.ripple-origin", style: { width: 42, height: 42, "border-color": critical, "border-width": 5, "border-opacity": 0.85 } },
          { selector: "node.ripple-file", style: { width: 30, height: 30, "border-color": warning, "border-width": 4, "border-opacity": 0.95 } },
          { selector: "node.ripple-agent", style: { width: 36, height: 36, "border-color": critical, "border-width": 4, "border-opacity": 0.9 } },
          { selector: "edge.ripple-direct", style: { width: 3.5, "line-color": warning, "target-arrow-color": warning, opacity: 1 } },
          { selector: "edge.ripple-down", style: { width: 3.5, "line-color": critical, "target-arrow-color": critical, opacity: 1 } },
          { selector: 'edge[kind="conflict"]', style: {
            "line-color": critical, "target-arrow-color": critical, "source-arrow-color": critical,
            "source-arrow-shape": "triangle", "line-style": "dashed", "line-dash-pattern": [6, 4],
            width: 2.5, label: "data(label)", color: critical, "font-size": 10, "font-family": font,
            "text-background-color": surface, "text-background-opacity": 0.92, "text-background-padding": 2,
          } },
          { selector: "edge.conflict-edge", style: { "line-color": critical, "target-arrow-color": critical, width: 2.5 } },
          { selector: "edge.conflict-edge.pulse-hi", style: { width: 4.5, opacity: 1 } },
        ],
      });
      const g = this._graph;
      const conflictEdges = g.edges(".conflict-edge");
      if (conflictEdges.length > 0) {
        let hi = false;
        this._conflictPulseTimer = setInterval(() => {
          if (!this._graph || this._graph !== g) { this._clearGraphTimers(); return; }
          hi = !hi;
          if (hi) conflictEdges.addClass("pulse-hi");
          else conflictEdges.removeClass("pulse-hi");
        }, 620);
      }
      g.on("mouseover", "node", (evt) => {
        const hood = evt.target.closedNeighborhood();
        g.elements().not(hood).addClass("faded");
      });
      g.on("mouseout", "node", () => g.elements().removeClass("faded"));
      g.on("tap", "node", (evt) => {
        const d = evt.target.data();
        g.nodes().removeClass("picked");
        evt.target.addClass("picked");
        this.selectedNode = this._nodeDetail(c, d, agentFiles);
      });
      g.on("tap", (evt) => { if (evt.target === g) { g.nodes().removeClass("picked"); this.selectedNode = null; } });
      if (this._ripplePending) {
        this._ripplePending = false;
        setTimeout(() => this.playBlastRipple(), 120);
      }
    },
    playBlastRipple() {
      const g = this._graph;
      const area = document.querySelector(".graph-area");
      if (!g || !area || this.view !== "blast") return;
      (this._rippleTimers || []).forEach((t) => clearTimeout(t));
      this._rippleTimers = [];
      g.elements().removeClass("ripple-origin ripple-file ripple-agent ripple-direct ripple-down");

      const origin = g.$id("contract");
      if (!origin || !origin.length) return;

      const pos = origin.renderedPosition();
      [0, 320, 640].forEach((delay) => {
        this._rippleTimers.push(setTimeout(() => {
          const ring = document.createElement("span");
          ring.className = "ripple-ring";
          ring.style.left = `${pos.x}px`;
          ring.style.top = `${pos.y}px`;
          area.appendChild(ring);
          setTimeout(() => ring.remove(), 1400);
        }, delay));
      });

      origin.addClass("ripple-origin");
      this._rippleTimers.push(setTimeout(() => origin.removeClass("ripple-origin"), 900));

      origin.outgoers('edge[kind="direct"]').forEach((edge, i) => {
        this._rippleTimers.push(setTimeout(() => {
          edge.addClass("ripple-direct");
          const fileNode = edge.target();
          if (fileNode && fileNode.length) fileNode.addClass("ripple-file");
          this._rippleTimers.push(setTimeout(() => {
            edge.removeClass("ripple-direct");
            if (fileNode && fileNode.length) fileNode.removeClass("ripple-file");
          }, 950));
        }, 220 + i * 85));
      });

      g.edges('edge[kind="down"]').forEach((edge, i) => {
        this._rippleTimers.push(setTimeout(() => {
          edge.addClass("ripple-down");
          const agentNode = edge.target();
          if (agentNode && agentNode.length) agentNode.addClass("ripple-agent");
          this._rippleTimers.push(setTimeout(() => {
            edge.removeClass("ripple-down");
            if (agentNode && agentNode.length) agentNode.removeClass("ripple-agent");
          }, 1100));
        }, 560 + i * 110));
      });
    },
    _nodeDetail(c, d, agentFiles) {
      if (d.type === "contract") {
        return { title: c.target, kind: `${c.kind} contract · ${c.status || "proposed"}`,
          lines: [c.before ? `before: ${c.before}` : "", c.after ? `after: ${c.after}` : ""].filter(Boolean) };
      }
      if (d.type === "agent") {
        const id = d.id.slice(2);
        const entry = c.blast.agents.find((a) => a.agent_id === id) || { files: [] };
        return { title: d.label, agentId: id, kind: "downstream · holds a claim on referencing files (notified)", lines: entry.files };
      }
      const f = d.id.slice(2);
      const holders = (agentFiles[f] || []).map((a) => `${a.human} (${a.tool})`);
      return { title: f, kind: holders.length ? "direct impact · claimed file" : "direct impact · unclaimed file",
        lines: holders.length ? holders.map((h) => `claimed by ${h}`) : ["No active claim covers this file"] };
    },
    graphZoom(factor) {
      const g = this._graph;
      if (!g) return;
      g.zoom({ level: g.zoom() * factor, renderedPosition: { x: g.width() / 2, y: g.height() / 2 } });
    },
    graphFit() { if (this._graph) this._graph.fit(undefined, 36); },
  };
}

window.dashboard = dashboard;
