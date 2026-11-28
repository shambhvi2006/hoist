/* Hoist UI: Scan → Plan → Migrate → Parity → Experiment → Verdict, timeline on the side.
   Live mode calls the API; replay mode renders a recorded real run and the approve buttons step through it. */
"use strict";

const STAGES = [
  ["scan", "Scan"], ["plan", "Plan"], ["migrate", "Migrate"],
  ["parity", "Parity & PR"], ["experiment", "Experiment"], ["verdict", "Verdict"],
];
const ENVS = ["development", "staging", "production"];
const S = { mode: window.HOIST.mode, planId: null, b: null, stage: "scan", replayUpTo: 0, sims: {}, verdictKey: null, health: null };
const $ = (sel) => document.querySelector(sel);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v) => v === null || v === undefined ? '<span class="muted">— missing</span>' : typeof v === "boolean" ? (v ? "on" : "off") : `<code>${esc(JSON.stringify(v))}</code>`;
const pct = (x) => (x * 100).toFixed(1) + "%";
const replay = () => S.mode === "replay";

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const d = body?.detail;
    const msg = Array.isArray(d) ? d.map((x) => `${(x.loc || []).join(".")}: ${x.msg}`).join("; ") : d || body || r.statusText;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return body;
}
const post = (path, data) => api(path, { method: "POST", body: JSON.stringify(data || {}) });

function toast(msg, error = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (error ? " error" : ""); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), error ? 9000 : 3500);
}

async function busy(btn, label, fn) {
  const old = btn.textContent; btn.disabled = true; btn.textContent = label;
  try { await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; btn.textContent = old; }
}

/* A click mints a single-use approval token; only then is the write route called. */
async function approved(action, subject, fn) {
  if (replay()) { S.replayUpTo++; return go(nextStage()); }
  const { token } = await api("/api/approve", {
    method: "POST", headers: { "X-Hoist-UI-Key": window.HOIST.uiKey },
    body: JSON.stringify({ action, subject_id: subject, run_id: S.planId }),
  });
  return fn(token);
}

function nextStage() { const i = STAGES.findIndex(([k]) => k === S.stage); return STAGES[Math.min(i + 1, STAGES.length - 1)][0]; }

function reached() {
  const b = S.b || {};
  const exps = b.experiments || [];
  const live = { scan: true, plan: !!b.plan, migrate: !!b.apply, parity: !!b.parity, experiment: !!b.apply, verdict: exps.some((e) => e.verdicts.length) };
  if (!replay()) return live;
  const out = {}; STAGES.forEach(([k], i) => (out[k] = i <= S.replayUpTo && live[k] !== false)); out.scan = true;
  return out;
}

function renderSteps() {
  const r = reached();
  $("#steps").innerHTML = STAGES.map(([k, label], i) =>
    `<button data-k="${k}" ${S.stage === k ? 'aria-current="step"' : ""} ${r[k] ? "" : "disabled"}>${i + 1}. ${label}</button>`).join("");
  $("#steps").querySelectorAll("button").forEach((b) => (b.onclick = () => go(b.dataset.k)));
  $("#run-pill").textContent = S.planId ? `${S.b?.plan?.repo || ""} · ${S.planId}` : "";
}

async function loadBundle() {
  if (!S.planId) return;
  S.b = await api(`/api/${replay() ? "replay" : "run"}/${S.planId}`);
  renderTimeline();
}

function renderTimeline() {
  const ev = (S.b?.timeline || []).slice().reverse();
  $("#timeline").innerHTML = ev.length ? ev.map((e) => {
    const t = new Date(e.ts * 1000).toLocaleTimeString();
    const res = typeof e.result === "string" ? e.result : e.result && typeof e.result === "object" ? Object.entries(e.result).slice(0, 4).map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ") : "";
    const fb = e.args && e.args.fallback ? ' <span class="badge check">MCP fallback</span>' : "";
    return `<li class="${e.ok ? "" : "fail"}"><span class="k ${esc(e.kind)}">${esc(e.kind.replace("_", " "))}</span><span class="a">${esc(e.action)}</span>${fb}<span class="t">${t}</span><div class="muted small">${esc(res).slice(0, 220)}</div></li>`;
  }).join("") : '<li class="muted">Nothing yet.</li>';
}

async function go(stage) {
  S.stage = stage;
  if (replay()) S.replayUpTo = Math.max(S.replayUpTo, STAGES.findIndex(([k]) => k === stage));
  const u = new URL(location); if (S.planId) u.searchParams.set("run", S.planId); u.searchParams.set("stage", stage); history.replaceState(null, "", u);
  renderSteps();
  const main = $("#main");
  try { main.innerHTML = await PAGES[stage](); } catch (e) { main.innerHTML = `<div class="card">${esc(e.message)}</div>`; }
  (BIND[stage] || (() => {}))();
  main.focus({ preventScroll: true }); window.scrollTo(0, 0);
}

/* ------------------------------------------------------------------ pages */

const PAGES = {
  async scan() {
    const runs = await api("/api/runs").catch(() => []);
    const list = runs.length ? `<div class="card"><h2>${replay() ? "Recorded runs" : "Previous runs"}</h2><table><tr><th>Run</th><th>Repo</th><th>Commit</th><th>Flags</th><th></th></tr>${runs.map((r) => `<tr><td class="mono">${esc(r.id)}</td><td>${esc(r.repo)}</td><td class="mono">${esc(r.commit)}</td><td>${r.flags}</td><td><button class="secondary open-run" data-id="${esc(r.id)}">Open</button></td></tr>`).join("")}</table></div>` : "";
    if (replay()) return `<h1>Replay a real Hoist run</h1><p class="muted">Recorded from a real run against a real public repo. Only experiment traffic was simulated, and it is labelled SIMULATED.</p>${list || '<div class="card">No recorded runs in artifacts/.</div>'}`;
    const repo = S.health?.demo_repo_local || "./workspace/demo";
    return `<h1>Find the hidden flags</h1>
      <p class="muted">Hoist reads env vars, settings and hard-coded user lists with tree-sitter, works out each value per environment, and leaves secrets and infrastructure config alone.</p>
      <div class="card"><label for="repo">Local clone of the repo</label>
        <div class="row"><input id="repo" type="text" value="${esc(repo)}"><button id="scan-btn" class="primary">Scan</button></div>
        <p class="muted small">Nothing is written anywhere until you approve the plan.</p></div>${list}`;
  },

  async plan() {
    const p = S.b.plan, m = S.b.meta?.scan || {};
    const applied = !!S.b.apply;
    const kinds = { bool: ["release_toggle", "ops_switch"], user: ["user_list"], other: ["config_value"] };
    const rows = p.flags.map((c) => {
      const opts = c.kind === "user_list" ? kinds.user : c.value_type === "bool" ? kinds.bool : kinds.other;
      const vals = c.kind === "user_list" ? `<td colspan="3">${c.user_ids.length} ids → segment <code>${esc(c.flagsmith_name)}_users</code></td>` : ENVS.map((e) => `<td title="${esc(c.value_sources[e] || "")}">${fmt(c.values[e])}</td>`).join("");
      const files = [...new Set(c.occurrences.map((o) => o.file))];
      return `<tr data-src="${esc(c.source_name)}">
        <td><input type="checkbox" class="inc" checked ${applied ? "disabled" : ""} aria-label="Include ${esc(c.source_name)}"></td>
        <td><input type="text" class="fname" value="${esc(c.flagsmith_name)}" ${applied ? "disabled" : ""} aria-label="Flagsmith name"><div class="muted small mono">${esc(c.source_name)}</div></td>
        <td><select class="kind" ${applied ? "disabled" : ""}>${opts.map((k) => `<option ${k === c.kind ? "selected" : ""}>${k}</option>`).join("")}</select></td>
        ${vals}
        <td>${c.occurrences.length} reads<div class="muted small">${files.map(esc).join("<br>")}</div></td>
        <td>${c.confidence >= 1 ? '<span class="badge good">rule</span>' : `<span class="badge check">check ${Math.round(c.confidence * 100)}%</span>`}<div class="muted small">${esc(c.reason)}</div></td></tr>`;
    }).join("");
    const exc = p.excluded.map((c) => `<li><code>${esc(c.source_name)}</code> — <span class="muted">${esc(c.reason)}</span></li>`).join("");
    const nCheck = p.flags.filter((c) => c.confidence < 1).length;
    return `<h1>${p.flags.length} hidden flags in ${esc(p.repo)}</h1>
      <p class="muted">Commit <code>${esc(p.commit_sha.slice(0, 12))}</code> · ${m.files_scanned ?? "?"} Python files · values from ${esc((m.env_files || []).join(", ") || "code defaults")}${m.seconds ? ` · scanned in ${m.seconds}s` : ""}</p>
      <div class="stats"><div class="stat"><div class="n">${p.flags.length}</div><div class="l">flags to migrate</div></div>
        <div class="stat"><div class="n">${p.files_to_change.length}</div><div class="l">files to change</div></div>
        <div class="stat"><div class="n">${p.flags.reduce((a, c) => a + c.occurrences.length, 0)}</div><div class="l">reads</div></div>
        <div class="stat"><div class="n">${nCheck}</div><div class="l">need a human check</div></div>
        <div class="stat"><div class="n">${p.excluded.length}</div><div class="l">left out (secrets, infra)</div></div></div>
      <div class="card"><table><tr><th></th><th>Flagsmith flag</th><th>Kind</th><th>development</th><th>staging</th><th>production</th><th>Where</th><th>Why</th></tr>${rows}</table></div>
      <div class="card"><h2>Left out on purpose</h2><ul>${exc || "<li>None</li>"}</ul><p class="muted small">Secret values never leave this machine: not to Flagsmith, not to the LLM.</p></div>
      ${(m.notes || []).length ? `<div class="card"><h2>Found but not handled</h2><ul>${m.notes.map((n) => `<li class="small">${esc(n)}</li>`).join("")}</ul></div>` : ""}
      ${applied ? `<p class="badge good">Plan approved and applied</p> <button class="secondary" onclick="go('migrate')">See what changed →</button>` : `<div class="row"><button id="save-plan" class="secondary">Save edits</button><button id="approve-plan" class="primary approve">Approve plan &amp; migrate</button></div>
      <p class="muted small">Approving creates the flags, segments, remote config and tags in Flagsmith through the Flagsmith MCP server, then rewrites the code. Nothing is pushed yet.</p>`}`;
  },

  async migrate() {
    const a = S.b.apply, rw = S.b.rewrite;
    if (!a) return `<div class="card">Approve the plan first.</div>`;
    const nh = (rw?.needs_human || []).filter((n) => n.flag !== "-" || n.why);
    return `<h1>Flags are in Flagsmith</h1>
      <p class="muted">All writes went through the Flagsmith MCP server; the timeline shows each call. Tags and experiment start use the Admin API because the MCP server has no tool for them (logged as fallbacks).</p>
      <div class="stats"><div class="stat"><div class="n">${a.features_created}</div><div class="l">features created</div></div>
        <div class="stat"><div class="n">${a.states_set}</div><div class="l">environment values set</div></div>
        <div class="stat"><div class="n">${a.segments_created}</div><div class="l">segments (user lists)</div></div>
        <div class="stat"><div class="n">${a.tags_created}</div><div class="l">tags</div></div>
        <div class="stat"><div class="n">${rw?.summary?.replaced ?? 0}</div><div class="l">reads rewritten</div></div></div>
      <div class="card"><h2>Code changes</h2><p>New helper <code>${esc(rw?.helper_path)}</code> (falls back to exactly the old values if Flagsmith is down). Rewritten: ${(rw?.files_changed || []).map((f) => `<code>${esc(f)}</code>`).join(", ") || "none"}.</p>
        ${rw?.requirements_file ? `<p>Added <code>flagsmith&gt;=6.3.0</code> to <code>${esc(rw.requirements_file)}</code>.</p>` : ""}
        ${nh.length ? `<h3>Needs a human</h3><ul>${nh.map((n) => n.file === "-" ? `<li>${esc(n.why)}</li>` : `<li><code>${esc(n.file)}:${n.line}</code> ${esc(n.snippet)} — ${esc(n.why)}</li>`).join("")}</ul>` : '<p class="badge good">Nothing needs a human</p>'}
        ${(a.skipped || []).length ? `<h3>Values missing in the repo</h3><ul>${a.skipped.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>` : ""}</div>
      ${S.b.parity ? `<button class="secondary" onclick="go('parity')">See parity →</button>` : `<button id="run-parity" class="primary">Prove nothing changed</button> <span class="muted small">Evaluates every flag in every environment with the Flagsmith SDK, then runs the repo's tests.</span>`}`;
  },

  async parity() {
    const p = S.b.parity, pr = S.b.pr;
    if (!p) return `<div class="card">Run the parity check first.</div>`;
    const sampled = {}; const rows = [];
    for (const r of p.rows) {
      if (r.identity && r.old === false) { const k = `${r.flag}|${r.env}`; (sampled[k] = sampled[k] || []).push(r.match); continue; }
      rows.push(`<tr class="${r.match ? "ok" : "bad"}"><td><code>${esc(r.flag)}</code></td><td>${esc(r.env)}</td><td class="mono small">${esc(r.identity || "")}</td><td>${fmt(r.old)}</td><td>${fmt(r.new)}</td><td class="m">${r.match ? "✓" : "✗"}</td></tr>`);
    }
    for (const [k, ms] of Object.entries(sampled)) { const [f, e] = k.split("|"); const ok = ms.every(Boolean); rows.push(`<tr class="${ok ? "ok" : "bad"}"><td><code>${esc(f)}</code></td><td>${esc(e)}</td><td class="small">${ms.length} random non-listed ids</td><td>off</td><td>${ms.filter(Boolean).length}/${ms.length} off</td><td class="m">${ok ? "✓" : "✗"}</td></tr>`); }
    const t = (x, label) => x ? `<div class="stat"><div class="n">${x.passed}/${x.passed + x.failed + x.errors}</div><div class="l">tests pass ${label} <span class="mono">(${x.duration_s}s)</span></div></div>` : "";
    return `<h1>Parity ${p.matched}/${p.total}</h1>
      <p class="muted">${esc(p.evaluated_with)}. User lists: every listed id must be on, 20 random other ids off.</p>
      <div class="stats"><div class="stat"><div class="n">${p.matched}/${p.total}</div><div class="l">rows match</div></div>${t(p.tests_before, "before")}${t(p.tests_after, "after")}</div>
      <div class="card"><table><tr><th>Flag</th><th>Env</th><th>Identity</th><th>Old code</th><th>Flagsmith</th><th></th></tr>${rows.join("")}</table></div>
      ${pr ? `<div class="card"><h2>Migration PR opened</h2><p><a href="${esc(pr.url)}" target="_blank" rel="noopener">${esc(pr.url)}</a> on branch <code>${esc(pr.branch)}</code>. Hoist never merges.</p></div><button class="secondary" onclick="go('experiment')">Run the first experiment →</button>` :
        `<div class="row"><button id="approve-pr" class="primary approve" ${p.ready_for_pr ? "" : "disabled"}>Approve PR</button>
         ${p.ready_for_pr ? "" : `<label class="row small" style="font-weight:400"><input type="checkbox" id="open-anyway"> Open anyway (writes a warning into the PR)</label>`}</div>
         <p class="muted small">The PR carries the plan table, this parity table, the test results and a "Needs a human" list.</p>`}`;
  },

  async experiment() {
    const p = S.b.plan; const exp = (S.b.experiments || [])[0];
    const toggles = p.flags.filter((c) => c.kind === "release_toggle");
    if (!exp) {
      return `<div class="banner sim">SIMULATED TRAFFIC — experiment users on this page are generated by Hoist's labelled simulator</div>
        <h1>Run the first experiment</h1><p class="muted">Turns one migrated release toggle into a Flagsmith experiment: variants <code>control</code> and <code>treatment</code>, primary metric <code>conversion</code>, guardrail <code>error</code>, 50/50 split.</p>
        <div class="card"><label for="exp-flag">Release toggle</label><select id="exp-flag">${toggles.map((c) => `<option>${esc(c.flagsmith_name)}</option>`).join("")}</select>
        <label for="hyp" style="margin-top:14px">Hypothesis</label><textarea id="hyp">Turning on ${esc(toggles[0]?.flagsmith_name || "the feature")} raises conversion without raising errors.</textarea>
        <div class="row" style="margin-top:14px"><button id="approve-exp" class="primary approve" ${toggles.length ? "" : "disabled"}>Approve experiment</button></div></div>`;
    }
    const r = exp.record;
    const sims = exp.simulations.map((s) => `<tr><td class="mono">${esc(s.run)}</td><td><span class="badge sim">SIMULATED</span> ${esc(s.scenario)}</td><td>${s.n}</td><td>${s.exposed.control} / ${s.exposed.treatment}</td><td>${s.dropped.treatment}</td><td>${s.conversions.control} / ${s.conversions.treatment}</td><td>${s.errors.control} / ${s.errors.treatment}</td><td><button class="secondary review" data-run="${esc(s.run)}">Review</button></td></tr>`).join("");
    const live = Object.entries(S.sims).filter(([, v]) => v.status === "running").map(([k, v]) => `<div class="card"><div class="row"><strong>${esc(k)}</strong><span class="muted">${v.done}/${v.n} simulated users</span></div><div class="progress"><div style="width:${(100 * v.done) / v.n}%"></div></div></div>`).join("");
    return `<div class="banner sim">SIMULATED TRAFFIC — experiment users on this page are generated by Hoist's labelled simulator</div>
      <h1>Experiment on <code>${esc(r.flag)}</code></h1><p class="muted">Flagsmith experiment #${r.id} in ${esc(r.env)} · ${esc(r.hypothesis)}</p>
      ${replay() ? "" : `<div class="card"><h2>Send SIMULATED traffic</h2><div class="row"><select id="scenario"><option value="broken">broken — errors up, exposures lost</option><option value="healthy">healthy</option></select>
        <input id="n" type="text" value="4000" title="healthy needs ~12,000 users to reach 95% most of the time" style="min-width:0;width:110px" aria-label="Simulated users"><button id="run-sim" class="primary">Simulate</button></div>
        <p class="muted small">Each simulated user asks Flagsmith for its variant (recording the exposure), then sends conversion / error events. Every identity is <code>sim-&lt;run&gt;-&lt;n&gt;</code>.</p></div>`}
      ${live}
      <div class="card"><h2>Simulator runs</h2>${sims ? `<table><tr><th>Run</th><th>Scenario</th><th>Users</th><th>Exposed C/T</th><th>Dropped T</th><th>Conv C/T</th><th>Errors C/T</th><th></th></tr>${sims}</table>` : '<p class="muted">None yet.</p>'}</div>`;
  },

  async verdict() {
    const exp = (S.b.experiments || [])[0];
    if (!exp || !exp.verdicts.length) return `<div class="card">Review a simulator run first.</div>`;
    const vs = exp.verdicts; const key = S.verdictKey ?? vs[vs.length - 1].run;
    const v = vs.find((x) => x.run === key) || vs[vs.length - 1];
    const by = Object.fromEntries(v.checks.map((c) => [c.name, c]));
    const w = by.winner.numbers;
    const words = { ship: `Ship ${v.winner}`, keep_running: "Keep running", dont_trust: "Don't trust this" };
    const sim = exp.simulations.find((s) => s.run === v.run);
    const checkLine = (c) => {
      const cls = c.passed ? "pass" : c.blocking ? "fail" : "flag";
      const mark = c.passed ? "✓ pass" : c.blocking ? "✗ fail" : "⚑ flagged";
      return `<li><span class="${cls}">${mark}</span> <strong>${esc(c.name.replace(/_/g, " "))}</strong> — <span class="muted">${esc(c.rule)}</span><div class="small mono">${esc(summarize(c))}</div></li>`;
    };
    const shipped = exp.ship, cleaned = exp.cleanup;
    return `<div class="banner sim">SIMULATED TRAFFIC — this verdict is computed from simulator traffic (run ${esc(v.run || "all")}, scenario ${esc(sim?.scenario || "?")})</div>
      ${vs.length > 1 ? `<div class="row" style="margin-bottom:12px">${vs.map((x) => `<button class="secondary pick-v" data-run="${esc(x.run)}" ${x.run === v.run ? "disabled" : ""}>Run ${esc(x.run)}: ${esc(x.decision)}</button>`).join("")}</div>` : ""}
      <div class="compare">
        <div class="card"><h2>${esc(w.source)} says</h2><div class="big" style="font-size:44px;font-weight:800">${esc(w.best)} ${pct(w.win_probability[w.best])}</div><p class="muted">win probability</p></div>
        <div class="card"><h2>Hoist's checks</h2><ul class="checks">${v.checks.map(checkLine).join("")}</ul><p class="muted small">Exposure counts from: ${v.exposure_source === "flagsmith_results" ? "Flagsmith results API" : "the simulator's own event log"}.</p></div>
      </div>
      <div class="verdict ${esc(v.decision)}"><div class="big">${esc(words[v.decision])}</div><p style="margin-top:10px">${esc(v.explanation)}</p></div>
      ${shipped ? `<div class="card"><h2>Shipped ${esc(shipped.winner)} to 100%</h2><p>Variant weights set via the Flagsmith MCP server: control ${shipped.weights.control}%, treatment ${shipped.weights.treatment}%.</p>
          ${cleaned ? `<p>Cleanup PR: <a href="${esc(cleaned.url)}" target="_blank" rel="noopener">${esc(cleaned.url)}</a> (${cleaned.branches_removed} branches removed). The flag stays in Flagsmith, tagged <code>experiment-done</code>, until a person archives it.</p>` :
          `<button id="approve-cleanup" class="primary approve">Approve cleanup PR</button>`}</div>` :
        `<button id="approve-ship" class="primary approve" ${v.decision === "ship" ? "" : "disabled"}>Approve ship ${v.winner ? esc(v.winner) : ""} to 100%</button>
         ${v.decision === "ship" ? "" : '<span class="muted small"> Ship is only possible when the verdict is “ship”.</span>'}`}`;
  },
};

function summarize(c) {
  const n = c.numbers;
  switch (c.name) {
    case "sample_size": return `exposed control ${n.exposed.control}, treatment ${n.exposed.treatment} (min ${n.minimum_per_variant})${n.hours_to_minimum ? ` · ~${n.hours_to_minimum}h to minimum` : ""}`;
    case "traffic_split": return `observed ${n.observed.control}/${n.observed.treatment} vs expected ${n.expected.control}/${n.expected.treatment} · p = ${Number(n.p_value).toExponential(2)}`;
    case "error_guardrail": return `errors ${pct(n.control_error_rate)} → ${pct(n.treatment_error_rate)} (${n.difference_pp > 0 ? "+" : ""}${n.difference_pp} pp) · p = ${Number(n.p_value).toExponential(2)}`;
    case "segments": return Object.entries(n.by_device).map(([d, s]) => `${d}: ${s.effect_pp > 0 ? "+" : ""}${s.effect_pp} pp [${s.ci_pp[0]}, ${s.ci_pp[1]}]`).join(" · ");
    case "winner": return `${n.best} ${pct(n.win_probability[n.best])} (${n.source})`;
    default: return JSON.stringify(n);
  }
}

/* ------------------------------------------------------------------ actions */

const BIND = {
  scan() {
    document.querySelectorAll(".open-run").forEach((b) => (b.onclick = async () => { S.planId = b.dataset.id; S.replayUpTo = 1; await loadBundle(); go("plan"); }));
    const btn = $("#scan-btn"); if (!btn) return;
    btn.onclick = () => busy(btn, "Scanning…", async () => {
      const r = await post("/api/scan", { repo_path: $("#repo").value });
      S.planId = r.plan.id; await loadBundle(); go("plan");
    });
  },
  plan() {
    const edits = () => ({ flags: [...document.querySelectorAll("tr[data-src]")].map((tr) => ({
      source_name: tr.dataset.src, flagsmith_name: tr.querySelector(".fname").value.trim(),
      kind: tr.querySelector(".kind").value, include: tr.querySelector(".inc").checked })) });
    const save = $("#save-plan");
    if (save) save.onclick = () => busy(save, "Saving…", async () => { await api(`/api/plan/${S.planId}`, { method: "PATCH", body: JSON.stringify(edits()) }); await loadBundle(); go("plan"); toast("Plan saved"); });
    const ap = $("#approve-plan");
    if (ap) ap.onclick = () => busy(ap, "Migrating…", () => approved("approve_plan", S.planId, async (token) => {
      await api(`/api/plan/${S.planId}`, { method: "PATCH", body: JSON.stringify(edits()) });
      await post(`/api/migrate/${S.planId}`, { token }); await loadBundle(); go("migrate");
    }));
  },
  migrate() {
    const b = $("#run-parity"); if (!b) return;
    b.onclick = () => busy(b, "Checking every flag and running tests…", async () => {
      if (replay()) { S.replayUpTo++; return go("parity"); }
      await post(`/api/parity/${S.planId}`, { run_tests: true, baseline: true }); await loadBundle(); go("parity");
    });
  },
  parity() {
    const b = $("#approve-pr"); const any = $("#open-anyway");
    if (any) any.onchange = () => (b.disabled = !any.checked);
    if (b) b.onclick = () => busy(b, "Opening PR…", () => approved("approve_pr", S.planId, async (token) => {
      await post(`/api/pr/${S.planId}`, { token, open_anyway: !!any?.checked }); await loadBundle(); go("parity");
    }));
  },
  experiment() {
    const ae = $("#approve-exp");
    if (ae) ae.onclick = () => busy(ae, "Creating experiment…", () => {
      const flag = $("#exp-flag").value;
      return approved("approve_experiment", `${S.planId}:${flag}`, async (token) => {
        await post("/api/experiment", { token, plan_id: S.planId, flag, hypothesis: $("#hyp").value }); await loadBundle(); go("experiment");
      });
    });
    const sc = $("#scenario");
    if (sc) sc.onchange = () => ($("#n").value = sc.value === "healthy" ? "12000" : "4000");
    const rs = $("#run-sim");
    if (rs) rs.onclick = () => busy(rs, "Starting…", async () => {
      const exp = S.b.experiments[0].record;
      const r = await post("/api/simulate", { experiment_id: exp.id, scenario: $("#scenario").value, n: parseInt($("#n").value, 10) });
      const label = `${$("#scenario").value} ${r.run}`; S.sims[label] = { status: "running", done: 0, n: parseInt($("#n").value, 10) };
      const poll = async () => {
        const p = await api(`/api/simulate/${exp.id}/${r.run}`); S.sims[label] = p;
        if (p.status === "running") { if (S.stage === "experiment") go("experiment"); setTimeout(poll, 1000); }
        else { await loadBundle(); if (S.stage === "experiment") go("experiment"); if (p.status === "error") toast(p.error, true); }
      };
      poll();
    });
    document.querySelectorAll(".review").forEach((b) => (b.onclick = () => busy(b, "Reviewing…", async () => {
      S.verdictKey = b.dataset.run;
      if (replay()) { S.replayUpTo = Math.max(S.replayUpTo, 5); return go("verdict"); }
      await post(`/api/review/${S.b.experiments[0].record.id}`, { run: b.dataset.run }); await loadBundle(); go("verdict");
    })));
  },
  verdict() {
    document.querySelectorAll(".pick-v").forEach((b) => (b.onclick = () => { S.verdictKey = b.dataset.run; go("verdict"); }));
    const exp = S.b.experiments?.[0]; if (!exp) return;
    const as = $("#approve-ship");
    if (as) as.onclick = () => busy(as, "Shipping…", () => replay() ? go("verdict") : approved("approve_ship", String(exp.record.id), async (token) => {
      await post(`/api/ship/${exp.record.id}`, { token, run: S.verdictKey ?? exp.verdicts[exp.verdicts.length - 1].run }); await loadBundle(); go("verdict");
    }));
    const ac = $("#approve-cleanup");
    if (ac) ac.onclick = () => busy(ac, "Opening cleanup PR…", () => replay() ? go("verdict") : approved("approve_cleanup", String(exp.record.id), async (token) => {
      await post(`/api/cleanup/${exp.record.id}`, { token }); await loadBundle(); go("verdict");
    }));
  },
};

/* ------------------------------------------------------------------ boot */

(async function boot() {
  if (replay()) $("#replay-banner").hidden = false;
  S.health = await api("/api/health").catch(() => null);
  const u = new URL(location);
  S.planId = u.searchParams.get("run");
  S.verdictKey = u.searchParams.get("vrun") ?? undefined; // link straight to one simulator run's verdict
  if (S.planId) { await loadBundle().catch((e) => toast(e.message, true)); S.replayUpTo = replay() ? 1 : 0; }
  await go(S.planId ? (u.searchParams.get("stage") || "plan") : "scan");
  setInterval(() => { if (S.planId && !replay()) api(`/api/timeline/${S.planId}`).then((t) => { if (S.b) { S.b.timeline = t; renderTimeline(); } }).catch(() => {}); }, 2500);
})();
