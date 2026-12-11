// AgentVCS event reducer. The SAME function drives the live view and time-travel replay:
// state at any point is reduce() applied to events[0..n] in sequence order.
(function (global) {
  "use strict";

  const PASSIVE_TYPES = ["agent.revoked", "agent.restored", "agent.paused", "agent.resumed", "claim.abandoned", "claim.stale"];

  function initialState() {
    return {
      seq: 0, ts: null,
      agents: {},        // agent_id -> {id, human, tool, label, lastSeen, revoked, humanRevoked}
      claims: {},        // claim_id -> snapshot + status
      contested: {},     // attempt_id -> attempt (+ forced flag)
      contracts: {},     // contract_id -> snapshot + blast
      latestContract: null,
      notices: {},       // agent_id -> [{id, kind, summary, ts, read}]
      decisions: [],
      forecast: {},      // "a|b" -> {branch_a, branch_b, result, files}
      drift: {},         // agent_id -> {claim_id, undeclared, precision, agent_score}
      feed: [],          // conflict feed (newest first)
      ticker: [],        // "what just happened" (newest first)
    };
  }

  function who(state, agentId, fallback) {
    const a = state.agents[agentId];
    if (a) return `${a.human} (${a.tool})`;
    return fallback || agentId || "someone";
  }

  function paths(list) {
    return (list || []).map((p) => (p.mode === "shared" ? p.path + " (shared)" : p.path)).join(", ");
  }

  function pushFeed(state, event, level, text, extra) {
    state.feed.unshift(Object.assign({ seq: event.seq, ts: event.ts, level, text, type: event.type }, extra || {}));
    if (state.feed.length > 200) state.feed.length = 200;
  }

  function upsertClaim(state, snap, ts) {
    // leaseStart lets the dashboard draw how much of the lease is left.
    const extra = ts ? { leaseStart: ts } : {};
    state.claims[snap.id] = Object.assign({}, state.claims[snap.id] || {}, snap, extra);
    if (!state.agents[snap.agent_id]) {
      state.agents[snap.agent_id] = { id: snap.agent_id, human: snap.human, tool: snap.tool, label: snap.label };
    }
  }

  function setStatus(state, id, status, extra) {
    if (state.claims[id]) state.claims[id] = Object.assign({}, state.claims[id], { status }, extra || {});
  }

  function describe(state, e) {
    const p = e.payload || {};
    const actor = who(state, e.agent_id);
    switch (e.type) {
      case "agent.session": return `${p.human} (${p.tool}) connected`;
      case "agent.revoked": return `${p.by} revoked ${p.human} (${p.tool})${p.label ? " " + p.label : ""}` +
        (p.reason ? `: ${p.reason}` : "") + (p.released_claims && p.released_claims.length ? ` · freed ${p.released_claims.length} claim(s)` : "");
      case "agent.restored": return `${p.by} restored ${p.human} (${p.tool})${p.label ? " " + p.label : ""}`;
      case "agent.paused": return `${p.by} PAUSED ${p.human} (${p.tool})${p.label ? " " + p.label : ""}${p.reason ? `: ${p.reason}` : ""}`;
      case "agent.resumed": return `${p.by} resumed ${p.human} (${p.tool})${p.label ? " " + p.label : ""}`;
      case "human.revoked": return `${p.by} revoked all access for ${p.human}` + (p.reason ? `: ${p.reason}` : "");
      case "human.restored": return `${p.by} restored access for ${p.human}`;
      case "claim.created": return `${actor} claimed ${paths(p.claim.paths)}: ${p.claim.intent}`;
      case "claim.renewed": return p.claim ? `${actor} extended claim to ${paths(p.claim.paths)}` : `${actor} renewed a lease`;
      case "claim.context_updated": {
        const syms = p.context && p.context.symbols && p.context.symbols.length ? ` (${p.context.symbols.slice(0, 3).join(", ")})` : "";
        return `${actor} updated working context on ${p.claim_id}${syms}`;
      }
      case "claim.contested": return `${p.human} (${p.tool}) was refused ${paths(p.paths)}: held by ` +
        p.conflicts.map((c) => `${c.held_by.human} (${c.held_by.tool})`).filter((v, i, a) => a.indexOf(v) === i).join(", ");
      case "claim.stale": return `Claim ${p.claim_id} went stale (lease expired)`;
      case "claim.released": return `${actor} released ${p.claim_id}${p.summary ? ": " + p.summary : ""}`;
      case "claim.abandoned": return `Claim ${p.claim_id} abandoned (${p.reason})`;
      case "claim.forced": return `${p.forced_by} FORCED a claim for ${p.claim.human} on ${paths(p.claim.paths)}`;
      case "claim.approval_requested": return `${actor} needs approval for protected ${p.protected_paths.join(", ")}`;
      case "claim.approved": return `${p.approved_by} approved ${p.claim.human}'s claim on ${paths(p.claim.paths)}`;
      case "contract.declared": return `${actor} declared ${p.contract.kind} change: ${p.contract.target}` +
        (p.contract.new_symbol ? ` -> ${p.contract.new_symbol}` : "");
      case "contract.affected": return `Blast radius of ${p.target}: ${p.files.length} file(s), ${p.agents.length} agent(s)`;
      case "contract.committed": return `Contract ${p.contract_id} committed on ${p.branch}`;
      case "contract.merged": return `Contract ${p.contract_id} merged`;
      case "notice.created": return `Notice to ${who(state, p.to_agent)}: ${p.summary}`;
      case "notice.read": return `${actor} read ${p.notice_ids.length} notice(s)`;
      case "verify.passed": return `verify passed on ${p.branch || "?"} (${p.changed_count} files)`;
      case "verify.failed": return `verify BLOCKED ${p.branch || "?"}: ` + p.violations.map((v) => v.file).join(", ");
      case "drift.detected": return `Undeclared edits by ${actor}: ${p.undeclared.join(", ")}`;
      case "forecast.updated": return `Forecast ${p.branch_a} x ${p.branch_b}: ${p.result}`;
      case "decision.logged": return `Decision: ${p.text}`;
      case "webhook.push": return p.deleted ? `Branch ${p.branch} deleted` : `Push to ${p.branch}`;
      case "webhook.merge": return `PR #${p.pr_number || "?"} merged (${p.branch})`;
      default: return e.type;
    }
  }

  function reduce(state, e) {
    if (e.seq <= state.seq) return state;
    const p = e.payload || {};
    state.seq = e.seq;
    state.ts = e.ts;
    // Events that happen TO an agent (revocation, admin release, lease expiry) are not activity by it.
    if (e.agent_id && state.agents[e.agent_id] && PASSIVE_TYPES.indexOf(e.type) < 0) state.agents[e.agent_id].lastSeen = e.ts;

    switch (e.type) {
      case "agent.session":
        state.agents[p.agent_id] = Object.assign({}, state.agents[p.agent_id] || {},
          { id: p.agent_id, human: p.human, tool: p.tool, label: p.label, lastSeen: e.ts });
        break;
      case "agent.revoked":
        state.agents[p.agent_id] = Object.assign({}, state.agents[p.agent_id] ||
          { id: p.agent_id, human: p.human, tool: p.tool, label: p.label },
          { revoked: { at: e.ts, by: p.by, reason: p.reason || null } });
        break;
      case "agent.restored":
        if (state.agents[p.agent_id]) state.agents[p.agent_id] = Object.assign({}, state.agents[p.agent_id], { revoked: null });
        break;
      case "agent.paused":
        state.agents[p.agent_id] = Object.assign({}, state.agents[p.agent_id] ||
          { id: p.agent_id, human: p.human, tool: p.tool, label: p.label },
          { paused: { at: e.ts, by: p.by, reason: p.reason || null } });
        break;
      case "agent.resumed":
        if (state.agents[p.agent_id]) state.agents[p.agent_id] = Object.assign({}, state.agents[p.agent_id], { paused: null });
        break;
      case "human.revoked":
        (p.agents || []).forEach((id) => {
          if (state.agents[id]) {
            state.agents[id] = Object.assign({}, state.agents[id], { humanRevoked: { at: e.ts, by: p.by, reason: p.reason || null } });
          }
        });
        break;
      case "human.restored":
        Object.keys(state.agents).forEach((id) => {
          if (state.agents[id].human === p.human && state.agents[id].humanRevoked) {
            state.agents[id] = Object.assign({}, state.agents[id], { humanRevoked: null });
          }
        });
        break;
      case "claim.created":
      case "claim.approval_requested":
      case "claim.approved":
        upsertClaim(state, p.claim, e.ts);
        if (e.type === "claim.approval_requested") pushFeed(state, e, "info", describe(state, e), { claim_id: p.claim.id });
        break;
      case "claim.renewed":
        if (p.claim) upsertClaim(state, p.claim, e.ts);
        else if (state.claims[p.claim_id]) {
          state.claims[p.claim_id].lease_expires_at = p.lease_expires_at;
          state.claims[p.claim_id].leaseStart = e.ts;
        }
        break;
      case "claim.context_updated":
        if (state.claims[p.claim_id]) {
          state.claims[p.claim_id] = Object.assign({}, state.claims[p.claim_id], { context: p.context });
        }
        break;
      case "claim.stale": setStatus(state, p.claim_id, "stale"); break;
      case "claim.released": setStatus(state, p.claim_id, "done", { endedAt: e.ts, endReason: p.summary || null }); break;
      case "claim.abandoned": setStatus(state, p.claim_id, "abandoned", { endedAt: e.ts, endReason: p.reason || null }); break;
      case "claim.contested": {
        const cid = p.claim_id || p.attempt_id;
        state.contested[cid] = Object.assign({}, p, { claim_id: cid, ts: e.ts, forced: false });
        pushFeed(state, e, "warn", describe(state, e), { attempt_id: cid, claim_id: cid });
        break;
      }
      case "claim.forced":
        upsertClaim(state, p.claim, e.ts);
        if (state.contested[p.attempt_id]) state.contested[p.attempt_id].forced = true;
        state.feed.forEach((f) => {
          if (f.attempt_id === p.attempt_id || f.claim_id === p.attempt_id) f.forced = true;
        });
        pushFeed(state, e, "alert", describe(state, e));
        break;
      case "contract.declared":
        state.contracts[p.contract.id] = Object.assign({ blast: null }, p.contract);
        state.latestContract = p.contract.id;
        break;
      case "contract.affected":
        if (state.contracts[p.contract_id]) state.contracts[p.contract_id].blast = p;
        state.latestContract = p.contract_id;
        break;
      case "contract.committed":
      case "contract.merged":
        if (state.contracts[p.contract_id]) state.contracts[p.contract_id].status = e.type.split(".")[1];
        break;
      case "notice.created":
        (state.notices[p.to_agent] = state.notices[p.to_agent] || []).unshift(
          { id: p.notice_id, kind: p.kind, priority: p.kind === "directive" ? "high" : "normal", summary: p.summary, ts: e.ts, read: false });
        break;
      case "notice.read":
        Object.values(state.notices).forEach((list) => list.forEach((n) => {
          if (p.notice_ids.indexOf(n.id) >= 0) n.read = true;
        }));
        break;
      case "verify.failed":
        pushFeed(state, e, "alert", describe(state, e));
        break;
      case "drift.detected":
        state.drift[p.agent_id] = p;
        pushFeed(state, e, "warn", describe(state, e));
        break;
      case "forecast.updated":
        state.forecast[p.branch_a + "|" + p.branch_b] = p;
        break;
      case "decision.logged":
        state.decisions.unshift({ text: p.text, human: p.human, ts: e.ts });
        break;
      default:
        break;
    }
    state.ticker.unshift({ seq: e.seq, ts: e.ts, type: e.type, text: describe(state, e) });
    if (state.ticker.length > 50) state.ticker.length = 50;
    return state;
  }

  function replay(events, upto) {
    const state = initialState();
    const n = upto === undefined ? events.length : upto;
    for (let i = 0; i < n; i++) reduce(state, events[i]);
    return state;
  }

  global.AVCSReducer = { initialState, reduce, replay, describe };
})(typeof window !== "undefined" ? window : globalThis);
