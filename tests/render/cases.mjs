// The ROI view and its Cost inputs dialog, drawn in about 20 situations (no repositories, still reading GitHub,
// GitHub failing, PRs without cost inputs, full data at 30, 90 and 180 days, the dialog empty and full), then the
// Machines page's local-inference panel. Each draw is checked by el.mjs; every click handler is fired once, with
// the cx the app would give that click. Run from the repository: node tests/render/run.mjs
import { problems, reset, walk, count } from "./el.mjs";
import * as H from "./stubs/herdr.mjs";
import { spawnSync, execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { fixtureUpdater } from "./signed-fixture.mjs";
const store = await import(new URL("../../mods/director/lib/store.js", import.meta.url).href);
const roi = await import(new URL("../../mods/director/lib/roi.js", import.meta.url).href);
const M = await import(new URL("../../mods/director/lib/roi-math.js", import.meta.url).href);
const { roiView } = await import(new URL("../../mods/director/views/roi.js", import.meta.url).href);
const { roiSettings } = await import(new URL("../../mods/director/views/roi-settings.js", import.meta.url).href);
const D = M.DAY, now = Date.now();
// The app gives each callback its own cx, and one kept from drawing does nothing when a click uses it (no error,
// no work). mkcx() makes one; kill() marks it dead; a dead cx that's used is a problem, which is how a click
// handler that captured the drawing cx shows up here.
const mkcx = (what) => {
  const c = { dead: false, notify() { if (c.dead) problems.push(`${what}: notify() on a cx kept from drawing`); },
    spawn(f) { if (c.dead) { problems.push(`${what}: spawn() on a cx kept from drawing`); return; } Promise.resolve().then(() => f(mkcx(`${what} (task)`))).catch((e) => problems.push("spawn: " + e.message)); },
    stop_propagation() {}, open_url() {} };
  return c;
};
const cx = mkcx("render");
let failures = 0, renders = 0, lastTree = null;
function render(view, name, P = null, mode = null) {
  reset();
  if (P) H.setShared("director.roi.period", P); if (mode) H.setShared("director.roi.localMode", mode);
  if (!name.startsWith("github")) { roi.R.gh.at = Date.now(); roi.R.gh.since = Date.now() - 400 * 864e5; roi.R.gh.loading = false; roi.R.gh.error = null; }
  const self = Object.create(null);
  for (const [k, f] of Object.entries(view)) if (typeof f === "function" && k !== "init" && k !== "render") self[k] = f.bind(self);
  const rcx = mkcx("draw");
  view.init?.call(self, rcx);
  const t0 = performance.now();
  const tree = view.render.call(self, rcx);
  lastTree = tree;
  const ms = performance.now() - t0;
  rcx.dead = true; // what a click handler must not use
  const seen = new Map(); let clicks = 0;
  walk(tree, (st) => { if (st.id) { if (seen.has(st.id)) problems.push("duplicate id " + st.id); seen.set(st.id, st); } });
  // fire every click handler once
  walk(tree, (st) => { for (const [n, a] of st.calls) if (n === "on_click") { clicks++; try { a[0]({}, mkcx("click " + st.id)); } catch (e) { problems.push("click " + st.id + ": " + e.message); } } });
  renders++;
  const bad = [...new Set(problems)];
  console.log((bad.length ? "FAIL " : "ok   ") + name + "  (" + count + " elements, " + ms.toFixed(1) + " ms, " + clicks + " clicks)" + (bad.length ? "\n     " + bad.slice(0, 12).join("\n     ") : ""));
  if (bad.length) failures++;
  return self;
}
roi.R.gh.repo = "o/app"; roi.R.gh.at = Date.now(); roi.R.gh.since = Date.now() - 400 * D;
const conf0 = { repos: [], types: { bug: "Bug" }, editor: ["micro"] };
const setCfg = (c) => { store.S.config = { ...conf0, projects: (c.repos ?? []).filter((r) => r.repo === "o/app").map((r) => ({ repo: r.repo, project: { owner: "o", number: 1 } })), ...c }; store.S.configText = JSON.stringify(c); };

// 1: no repos
setCfg({}); roi.R.model = null; render(roiView, "no repositories");
// 2: repos, nothing loaded
setCfg({ repos: [{ repo: "o/app" }] }); render(roiView, "repos, model not built");
// 3: model with no data at all
const build = (P, d, conf) => M.buildRoi({ now, periodDays: P, repo: "o/app", conf: { ...roi.roiConf(), ...conf }, prs: d.prs ?? [], trains: d.trains ?? [], evidence: d.evidence ?? {}, ledger: d.ledger ?? [], inference: d.inference ?? [], earliest: d.earliest ?? null,
  github: { repos: ["app"], owners: [{ owner: "o", kind: "org" }, { owner: "me", kind: "user" }], items: Array.from({ length: 60 }, (_x, i) => ({ at: now - i * 864e5, product: i % 3 ? "actions" : "code_quality", repo: "app", net: 3 + i % 5 })) },
  ci: { from: now - 400 * 864e5, runs: (d.prs ?? []).flatMap((p, i) => [{ repo: p.repo, at: (p.createdAt ?? now) + 3600000, pr: p.number, minutes: 5 + (i * 7) % 40, weighted: 5 + (i * 7) % 40 }]).concat((d.trains ?? []).map((t) => ({ repo: t.repo, at: (t.createdAt ?? now) + 600000, pr: t.number, minutes: 30, weighted: 30 })), [{ repo: "o/app", at: now - 864e5, pr: null, minutes: 12, weighted: 12 }]) } });
roi.R.model = build(30, {}, {}); render(roiView, "built, no data, no config", 30);

// synthetic data
const rnd = (() => { let s = 7; return () => (s = (s * 16807) % 2147483647) / 2147483647; })();
const harnesses = [["Claude Code", "claude-opus-5-5", "claude-code"], ["Codex", "gpt-5.5-codex", "codex"], ["Copilot CLI", "claude-sonnet-5-5", "copilot-cli"]];
const prs = [], trains = [], evidence = { "o/app": [] }, ledger = [], inference = [];
for (let i = 1; i <= 420; i++) {
  const created = now - rnd() * 360 * D, h = harnesses[i % 3];
  const merged = rnd() < 0.8 ? created + rnd() * 5 * D : null;
  const meta = rnd() < 0.7 ? { agents: [{ role: "developer", harness: h[0], model: h[1], activeSeconds: 600 + rnd() * 6000, tokens: { input: 1e5 * rnd(), output: 1e4 * rnd() } }],
    attribution: { contributionBand: ["75-99%", "100%", "50-74%"][i % 3], retained: { agentLines: Math.round(rnd() * 200), humanLines: Math.round(rnd() * 20), unattributedLines: 0, totalLines: 0 } } } : null;
  if (meta) meta.attribution.retained.totalLines = meta.attribution.retained.agentLines + meta.attribution.retained.humanLines;
  prs.push({ repo: "o/app", number: i, title: "PR " + i, createdAt: created, mergedAt: merged && merged < now ? merged : null, state: merged && merged < now ? "MERGED" : rnd() < 0.5 ? "OPEN" : "CLOSED",
    headRefName: "b" + i, labels: i % 17 === 0 ? ["tooling"] : i % 11 === 0 ? ["documentation"] : [], closing: [{ number: 1000 + i, type: ["Bug", "Feature", "Task"][i % 3], labels: [] }],
    verdicts: rnd() < 0.2 ? [{ verdict: "Not Ready", at: created + D, source: "marker" }, { verdict: "Ready", at: created + 2 * D, source: "marker" }] : [{ verdict: "Ready", at: created + D, source: i % 5 ? "marker" : "comment" }],
    changesRequested: [], meta });
  if (rnd() < 0.1) evidence["o/app"].push(M.evidenceOf({ kind: "bug", number: 5000 + i, title: "Bug", body: (i % 2 ? "Caused by #" : "Seen with #") + i, labels: [], createdAt: created + 10 * D, url: "https://x/" + i }, "o/app"));
}
for (let k = 0; k < 40; k++) { const ps = prs.filter((p) => p.number % 40 === k && !p.mergedAt).slice(0, 5); trains.push({ repo: "o/app", number: 9000 + k, createdAt: now - k * 8 * D, mergedAt: k % 6 ? now - k * 8 * D + D : null, state: k % 6 ? "MERGED" : "CLOSED", checks: [{ name: "CodeQL", ok: true }], body: { included: ps.slice(1).map((p) => p.number), leftOut: ps.slice(0, 1).map((p) => ({ pr: p.number, reason: "gate failure", failure: true })) }, meta: null }); }
for (let d = 0; d < 360; d++) for (let s = 0; s < 6; s++) { const h = harnesses[s % 3]; ledger.push({ day: M.isoDay(now - d * D), harness: h[2], session: d + "-" + s, role: ["developer", "reviewer", "qa-analyst", "train-operator"][s % 4], repo: "o/app", branch: "b" + (d + s), models: [{ model: h[1], calls: 10 }, { model: "claude-haiku-5-5", calls: s }], activeSeconds: 900 + rnd() * 3000, tokens: { input: 2e5 * rnd(), cachedInput: 1e6 * rnd(), cacheWrite: 1e4, output: 2e4 * rnd(), reasoning: 0 }, cost: { premiumRequests: s === 2 ? 3 : null, credits: null } }); }
for (let d = 0; d < 180; d++) for (let k = 0; k < 288; k += 6) for (const [m, srv] of [["mini", "qwen3-4b"], ["studio", "qwen3-coder-30b-a3b"]]) inference.push({ at: new Date(now - d * D - k * 300000).toISOString(), machine: m, server: srv, model: srv, promptTokens: Math.round(rnd() * 20000), outputTokens: Math.round(rnd() * 3000), up: rnd() > 0.05 });
const full = { licenses: [{ name: "Claude Max", monthly: 200, months: { "2025-01": 180, "2026-11": 200, "2026-12": 250 } }, { name: "Copilot", monthly: 39, from: "2026-11" }], overages: [{ month: M.isoDay(now).slice(0, 7), provider: "Claude", amount: 25 }], computeMonthly: 40, loadedRate: 120,
  oversightHoursWeekly: 3.5, humanMinutes: { question: 10, merge: 5, train: 0, alert: 2 },
  localDefaultDisplaces: "claude-haiku-5-5", localDisplaces: { "qwen3-coder-30b-a3b": "claude-sonnet-5-5" }, localCost: { studio: { watts: 120, kwhPrice: 0.15, hardware: 4000, lifeMonths: 36 } }, enablement: [{ name: "eval suite", cost: 3000, date: M.isoDay(now - 20 * D) }] };

// 4: partial: PRs only, no costs
roi.R.model = build(30, { prs: prs.slice(0, 120) }, {}); render(roiView, "partial: PRs only, no cost inputs", 30);
// 5: full, every period, both local modes
for (const P of [30, 90, 180]) {
  H.setShared("director.roi.period", P);
  const t0 = performance.now();
  roi.R.model = build(P, { prs, trains, evidence, ledger, inference, earliest: now - 360 * D }, full);
  const bt = performance.now() - t0;
  setCfg({ repos: [{ repo: "o/app" }], roi: full });
  for (const mode of ["total", "prompt", "output"]) { H.setShared("director.roi.evidence", mode !== "output"); H.setShared("director.roi.localMode", mode); render(roiView, "full data P=" + P + " local=" + mode + " (model built in " + bt.toFixed(0) + " ms)", P, mode); }
  const m = roi.R.model;
  console.log("     O=" + m.cur.O + " R=" + (m.cur.R ?? 0).toFixed(3) + " A=" + (m.cur.A ?? 0).toFixed(1) + " TCAD=" + m.cur.total.toFixed(0) + " U=" + (m.cur.U ?? 0).toFixed(2) + " N=" + (m.N ?? 0).toFixed(0) + " rolled=" + (m.funnel.rolled ?? 0).toFixed(3) + " pairs=" + m.agents.pairs.length + " localNet=" + m.local.total.net.toFixed(2) + " warnings=" + m.warnings.map((w) => w.kind).join(","));
}
// 5b: GitHub still reading, and GitHub failed
roi.R.model = build(30, { inference }, full); roi.R.gh.at = 0; roi.R.gh.loading = true; render(roiView, "github still reading (P=30)", 30);
roi.R.gh.at = Date.now(); roi.R.gh.since = null; roi.R.gh.loading = false; roi.R.gh.error = "HTTP 502"; render(roiView, "github failed (P=30)", 30);
// 6: local tokens but no prices
H.setShared("director.roi.period", 30);
roi.R.model = build(30, { inference, ledger }, { apiEquivalent: {} }); render(roiView, "local tokens without prices", 30);

// The harness · model panel: which model to use by default, and a plain verdict per row (about as good / costs more / move work off it / too few PRs).
{
  const row = (key, attempts, decided, R, perAttempt) => ({ key, attempts, decided, R, perAttempt, U: perAttempt / R, A: attempts * R, cost: perAttempt * attempts, weight: 1 });
  const cheap = row("claude-code · claude-haiku-5-5", 20, 20, 0.7, 10), mid = row("codex · gpt-6.1-sol", 20, 20, 0.95, 12), big = row("claude-code · claude-opus-5-5", 20, 20, 0.72, 40), tiny = row("copilot-cli · gpt-6", 2, 2, 1, 50);
  const pair = (a, b) => ({ from: a.key, to: b.key, fromRow: a, toRow: b, cRatio: b.perAttempt / a.perAttempt, rRatio: b.R / a.R, passes: b.perAttempt / a.perAttempt < b.R / a.R, ceiling: 1 / a.R });
  const mm = build(30, { prs: prs.slice(0, 120) }, full);
  mm.agents = { basis: "active", weighted: true, levels: ["R0", "R2"], byRisk: { R0: { rows: [cheap], pairs: [], prs: 20 }, R2: { rows: [mid, big], pairs: [], prs: 40 } }, roles: [{ role: "developer", prs: 3, active: 100, models: [] }, { role: "security", prs: 4, active: 5400, models: [{ key: "codex · gpt-6.2-sol", prs: 4, active: 5400, added: 10 }] }], rows: [cheap, mid, big, tiny, { key: "no-developer", attempts: 6, decided: 6, R: 1, perAttempt: 1, U: 1 }, { key: "unattributed", attempts: 90, decided: 80, R: 0.7, perAttempt: 0.4, U: 0.6 }], pairs: [pair(cheap, mid), pair(mid, big), pair(big, tiny)] };
  roi.R.model = mm;
  let tree;
  render({ render() { tree = roiView.render.call(this, cx); return tree; } }, "roi: harness · model panel with verdicts", 30);
  const text = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") text.push(k); });
  const all = text.join(" | ");
  const checks = [
    ["says which model to use by default", /Use codex · gpt-6\.1-sol for development by default/.test(all)],
    ["marks the best row Use this", all.includes("Use this")],
    ["a model within 25% of the best is about as good", all.includes("About as good") && /1\.13× the best's cost per accepted PR: no real difference/.test(all)],
    ["a model far above the best says to move the work, with the extra dollars each", all.includes("Move work off it") && /4\.40× the best's cost per accepted PR \(\$42\.9\d more each\)/.test(all)],
    ["a row with few PRs says to run more work first", all.includes("Too few PRs") && all.includes("Run more work on it before judging")],
    ["PRs with no agent recorded (human or no metadata) are left out", !all.includes("Unattributed") && !all.includes("No agent was recorded")],
    ["states what moving the work would have saved, with its assumption", /would have saved about \$[\d,.]+ in this period/.test(all) && all.includes("Harder work may need a pricier model")],
    ["PRs with no developer recorded are left out too", !all.includes("No developer recorded") && !all.includes("no-developer")],
    ["other roles are listed by use, not graded", all.includes("OTHER ROLES · USE ONLY") && all.includes("security") && all.includes("codex · gpt-6.2-sol (4 PRs, 1.5 h)") && all.includes("Compared by developer only")],
    ["a risk selector splits the comparison", all.includes("RISK OF THE CHANGE") && all.includes("R0 (20)") && all.includes("R2 (40)")],
    ["no ratios or arrows between models are left", !all.includes("C₂÷C₁") && !all.includes("Gets accepted more often") && !all.includes("→")],
  ];
  for (const [name, ok] of checks) { console.log((ok ? "ok   " : "FAIL ") + "roi panel: " + name); if (!ok) failures++; }
}

// The Compliance view: no repository, still reading, full data, and a period with nothing merged.
{
  const { complianceView } = await import(new URL("../../mods/director/views/compliance.js", import.meta.url).href);
  const state = await import(new URL("../../mods/director/lib/compliance-state.js", import.meta.url).href);
  const { buildCompliance } = await import(new URL("../../mods/director/lib/compliance.js", import.meta.url).href);
  const DAYMS = 864e5;
  const agent = (role, model, added) => ({ id: `${role}-${model}`, role, harness: "Claude Code", model, sessions: ["s"], commits: 3, wallSeconds: 90, activeSeconds: 5400, tokens: null, lines: { added, removed: 4 } });
  const meta = (o = {}) => ({ schemaVersion: 1, agents: [agent("developer", "claude-sonnet-5-5", 120), agent("architect", "claude-opus-5-5", 8)],
    attribution: { contributionBand: "100%", retained: { agentLines: o.agent ?? 900, humanLines: o.human ?? 0, unattributedLines: 0, totalLines: (o.agent ?? 900) + (o.human ?? 0) } },
    assessments: { confidence: { level: o.conf ?? "unknown", limitations: ["no approved confidence rubric yet, so the level is unknown"] }, risk: { level: o.risk ?? "unknown", domains: ["tooling"], securityReview: o.sec ?? "not-performed" } } });
  const prs = Array.from({ length: 13 }, (_x, i) => ({ repo: "o/app", number: 100 + i, title: `Change ${i}`, url: "https://github.com/o/app/pull/" + (100 + i), isTrain: false, mergedAt: now - (i + 1) * 2 * DAYMS,
    meta: i === 12 || (i % 3 === 2 && i !== 11) ? null : meta(i === 0 ? { sec: "performed", risk: "low", conf: "high" } : i === 1 ? { human: 50 } : {}) }));
  const note = (model) => ({ harness: "claude-code", model, effort: "high", role: "developer", added: 20, removed: 2, session: "s" });
  const list = Array.from({ length: 30 }, (_x, i) => ({ sha: `abcdef${String(i).padStart(2, "0")}9999`, at: now - (i + 1) * DAYMS, author: i % 5 ? "Ann" : "Bob", subject: `Commit ${i}`, note: i % 5 ? note("claude-sonnet-5-5") : null }));
  const commits = [{ repo: "o/app", available: true, error: null, asOf: now - DAYMS, list }];
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  const treeOf = {};
  const draw = (name) => { let tree; H.setShared("director.compliance.period", 30); render({ render() { tree = complianceView.render.call(this, cx); return tree; } }, name); treeOf.full = tree; return textOf(tree); }; // each draw clicks every button once, including the period ones
  const check = (name, ok, extra = "") => { console.log((ok ? "ok   " : "FAIL ") + "compliance: " + name + (ok ? "" : " " + extra)); if (!ok) failures++; };
  H.setShared("director.compliance.period", 30);
  setCfg({ repos: [] }); state.C.model = null;
  check("no repository offers to add one", draw("compliance: no repositories").includes("Add a repository"));
  setCfg({ repos: [{ repo: "o/app" }] }); state.C.model = null;
  check("while the model is built it says it is reading", draw("compliance: reading").includes("Reading pull requests and commit notes"));
  state.C.model = buildCompliance({ now, periodDays: 30, prs, commits, repo: "o/app" }); state.C.key = "o/app:30";
  const all = draw("compliance: full data");
  const stretches = (tileId) => { let row = null; walk(treeOf.full, (st) => { if (st.kids.some((k) => k?.__st?.id === tileId)) row = st; }); return Boolean(row?.calls.some(([n]) => n === "items_stretch")); };
  check("the headline tiles stretch to the tallest one, so no tile is shorter than its neighbors", stretches("cmp-cov"));
  check("PR metadata coverage is the share that carry it", /PR METADATA/i.test(all) && all.includes("9 of 12 merged PRs carry it") && all.includes("3 PRs merged without it") && /1 PR merged before .* when metadata began/.test(all));
  check("agent-authored share and the human lines are shown", all.includes("Agent-authored share of retained lines") && /Human: \d+ lines/.test(all));
  check("assessments are five pies in one full-width card", (() => { const found = new Set(); walk(treeOf.full, (st) => { if (st.id) found.add(st.id); }); return ["band", "conf", "risk", "sec", "dom"].every((k) => found.has(`cmp-as-${k}`)); })() && /AGENT CONTRIBUTION/.test(all) && /SECURITY REVIEW/.test(all) && /RISK/.test(all) && /CONFIDENCE/.test(all) && /DOMAINS/.test(all) && all.includes("Most common limitation"));
  check("confidence evidence shows the risk x confidence grid and the checks behind it", /RISK × CONFIDENCE/.test(all) && /CHECKS \(TOP 20\) · LEAST OFTEN PASSED FIRST/.test(all) && all.includes("What confidence rests on"));
  check("a lane × risk grid says how many PRs are below the lane their risk requires", /LANE × RISK/.test(all) && /Red means the lane is lower than the risk calls for/.test(all));
  check("the PRs needing attention are listed with their reasons", /NEEDS ATTENTION · 11 PRs/i.test(all) && all.includes("No metadata") && all.includes("Risk not rated") && all.includes("Human-written lines"));
  check("who wrote the code, by harness · model and by role", all.includes("claude-code · claude-sonnet-5-5") && all.includes("architect") && all.includes("developer"));
  check("commit notes: coverage, the agents that made them, and commits without a note", all.includes("have an agent note") && all.includes("high") && all.includes("LATEST COMMITS WITHOUT A NOTE"));
  check("the old ROI chart is gone from ROI (it lives here)", !/Agent-authored share/.test(await (async () => { setCfg({ repos: [{ repo: "o/app" }] }); roi.R.model = build(30, { prs: prs.slice(0, 5).map((p) => ({ ...p, createdAt: now - 5 * DAYMS })) }, full); let t; render({ render() { t = roiView.render.call(this, cx); return t; } }, "roi: without the retained chart", 30); treeOf.roi = t; return textOf(t); })()));
  { let row = null; walk(treeOf.roi, (st) => { if (st.kids.some((k) => k?.__st?.id === "roi-u")) row = st; }); check("ROI's headline tiles stretch to the tallest one too", Boolean(row?.calls.some(([n]) => n === "items_stretch"))); }
  // The checks' count column: every row shares one width, wide enough for the longest label ("125 of 126 passed").
  // With 1-, 2- and 3-digit counts the width must grow with the digits (a fixed 116 px wrapped three-digit counts).
  for (const w of [9, 99, 999]) {
    const full = buildCompliance({ now, periodDays: 30, prs, commits, repo: "o/app" });
    full.prs.withMeta = w;
    full.assessments.checks = [1, Math.min(w, 42), w].map((passed, i) => ({ name: `check ${i}`, passed, notRun: 0, failed: 0 }));
    state.C.model = full; state.C.key = "o/app:30";
    draw(`compliance: checks at ${w} PRs`);
    const cols = [];
    walk(treeOf.full, (st) => { const call = (n) => st.calls.find(([m]) => m === n)?.[1][0]; if (call("font_family") === "JetBrains Mono" && typeof st.kids[0] === "string" && /\bof [\d,]+ passed$/.test(st.kids[0])) cols.push({ width: call("w"), label: st.kids[0] }); });
    const longest = Math.max(...cols.map((c) => c.label.length));
    check(`count column at ${String(w).length} digits: one width on every row, wide enough for its longest label`,
      cols.length === 3 && new Set(cols.map((c) => c.width)).size === 1 && cols.every((c) => c.width >= longest * 7.2) && cols[0].width < longest * 7.2 + 12, JSON.stringify(cols));
  }
  state.C.model = buildCompliance({ now, periodDays: 30, prs: [], commits: [], repo: "o/app" }); state.C.key = "o/app:30";
  const empty = draw("compliance: nothing merged");
  check("an empty period says so instead of showing zeros as data", empty.includes("No merged task PRs in this period") && empty.includes("No commits read"));
  state.C.model = null; roi.R.model = null;
}

// settings dialog: empty config, full config, collect
setCfg({ repos: [] }); const s0 = render(roiSettings, "settings, empty config"); console.log("     collect:", JSON.stringify(s0.collect()).slice(0, 200));
setCfg({ repos: [], roi: full }); const s1 = render(roiSettings, "settings, full config");
const back = s1.collect();
// Lines written before accounts come back with the account they were read as (Claude lines the default account, Copilot its own).
const expected = { ...full, licenses: M.withAccounts(full).licenses, overages: M.withAccounts(full).overages };
const same = ["licenses", "overages", "computeMonthly", "loadedRate", "oversightHoursWeekly", "humanMinutes"].filter((k) => JSON.stringify(back[k]) !== JSON.stringify(expected[k]));
console.log(same.length ? "FAIL settings round trip differs: " + same.map((k) => k + " " + JSON.stringify(back[k]) + " vs " + JSON.stringify(expected[k])).join("; ") : "ok   settings round trip (every edited key survives)");
if (same.length) failures++;
{
  // A month cell edited, cleared, or filled with 0 is saved as such; a month outside the grid survives; a new row is a subscription.
  const cur = s1.months[s1.months.length - 1];
  const row = s1.subs.claude[0];
  row.cells[cur].set_value("0");
  const out = s1.collect().licenses.find((l) => l.name === "Claude Max");
  const ok = out.months[cur] === 0 && out.months["2025-01"] === 180 && out.monthly === 200;
  row.cells[cur].set_value("");
  const cleared = s1.collect().licenses.find((l) => l.name === "Claude Max");
  const ok2 = !(cur in cleared.months) && Object.keys(cleared.months).every((k) => k in (full.licenses[0].months));
  const fresh = s1.newSub(); fresh.name.set_value("Seat"); fresh.monthly.set_value("20"); fresh.from.set_value("2026-10"); fresh.cells[cur].set_value("25"); s1.subs.claude.push(fresh);
  const seat = s1.collect().licenses.find((l) => l.name === "Seat");
  const ok3 = JSON.stringify(seat) === JSON.stringify({ name: "Seat", monthly: 20, from: "2026-10", months: { [cur]: 25 }, account: "claude" });
  console.log(ok && ok2 && ok3 ? "ok   subscription month grid: edit, 0, clear, out-of-grid month kept, new row" : "FAIL subscription month grid " + JSON.stringify([ok, ok2, ok3, out, cleared, seat]));
  if (!(ok && ok2 && ok3)) failures++;
  s1.subs.claude.pop(); fresh.from.set_value("2026-13"); s1.subs.claude.push(fresh);
  try { s1.collect(); console.log("FAIL bad since accepted"); failures++; } catch { console.log("ok   bad since refused"); }
  s1.subs.claude.pop();
}
{
  // Months before Since show a muted "–" instead of the grey default, follow Since while it is edited, and a typed amount there is saved.
  const row = s1.subs.claude[0], ms = s1.months, cur = ms[ms.length - 1];
  const ph = (m) => (s1.beforeSince(row, m) ? s1.cellState(row, m) === row.off[m] : false);
  const orig = row.from.value();
  row.from.set_value(cur);
  const early = ms.slice(0, -1), a1 = early.every(ph) && !ph(cur);
  row.from.set_value("");
  const a2 = ms.every((m) => !ph(m));
  row.from.set_value(cur); row.cells[ms[0]].set_value("");
  s1.cellState(row, ms[0]).set_value("33");
  const saved = s1.collect().licenses.find((l) => l.name === "Claude Max");
  const a3 = saved.months[ms[0]] === 33;
  row.from.set_value(ms[0]); const a4 = s1.cellState(row, ms[0]) === row.cells[ms[0]] && row.cells[ms[0]].value() === "33";
  row.from.set_value(orig);
  const curM = ms[ms.length - 1];
  setCfg({ repos: [], roi: { ...full, licenses: full.licenses.map((l, n) => (n ? l : { ...l, from: curM, months: undefined })) } });
  render(roiSettings, "settings, since in the current month");
  const muted = []; walk(lastTree, (st) => { if (/^rs-cell-0-0-/.test(st.id ?? "") && st.calls.some(([n]) => n === "opacity")) muted.push(st.id); });
  const a5 = muted.length === ms.length - 1 && !muted.some((x) => x.endsWith(curM));
  setCfg({ repos: [], roi: full });
  const ok = a1 && a2 && a3 && a4 && a5;
  console.log(ok ? "ok   months before Since: muted dash placeholder, follows Since, typed amount kept" : "FAIL months before Since " + JSON.stringify([a1, a2, a3, a4, a5, muted]));
  if (!ok) failures++;
}
s1.f.acct0.set_value("Bad line"); try { s1.collect(); console.log("FAIL bad license accepted"); failures++; } catch (e) { console.log("ok   bad license refused: " + e.message); }
// The Machines page's local-inference panel: every button is clicked with its own cx, and Set up helpers and
// Check machine must then reach the machine (a call to the helper through exec).
{
  const { inferencePanel } = await import(new URL("../../mods/director/views/inference.js", import.meta.url).href);
  const calls = [];
  globalThis.__exec = async (cmd, args, opts) => { calls.push({ cmd, args, on: opts?.on }); return { code: 0, stdout: "{}", stderr: "" }; };
  setCfg({ repos: [], inference: { servers: [] } });
  const panelView = { render: () => inferencePanel({ name: "mac-mini", layout: "ready" }) };
  render(panelView, "machines: local inference panel (mac-mini ready)");
  await new Promise((r) => setTimeout(r, 100));
  const ran = calls.filter((c) => c.on === "mac-mini" && /inference-server/.test(JSON.stringify(c.args)));
  const ok = ran.length >= 1;
  console.log((ok ? "ok   " : "FAIL ") + "inference buttons reach the machine (" + calls.length + " calls, " + ran.length + " to mac-mini's helper)");
  if (!ok) failures++;
  delete globalThis.__exec;

  // A server that's still downloading its model says so, with the size, speed and time left, instead of "Not answering".
  const { I } = await import(new URL("../../mods/director/lib/inference.js", import.meta.url).href);
  const MB = 1024 * 1024;
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  const show = (download, error) => {
    setCfg({ repos: [], inference: { servers: [{ machine: "mac-mini", id: "mini-fast", alias: "qwen3-4b", port: 8080, model: { hf: "o/m:Q4_K_M" }, ctx: 16384, parallel: 2 }] } });
    I.status["mac-mini"] = { servers: [{ id: "mini-fast", loaded: true, health: "down", inHours: true, download, error }] };
    return textOf(inferencePanel({ name: "mac-mini", layout: "ready" }));
  };
  const cases = [
    ["download with total, speed and time left", { bytes: 289 * MB, total: 2381 * MB, bytesPerSecond: 3 * MB, secondsLeft: 700 }, /Downloading the model: 289 MB of 2\.3 GB \(12%\) · 3\.0 MB\/s · about 12 min left/],
    ["download with the total unknown", { bytes: 5 * MB, total: null, bytesPerSecond: null, secondsLeft: null }, /Downloading the model: 5 MB(?! of)/],
    ["download nearly done", { bytes: 2380 * MB, total: 2381 * MB, bytesPerSecond: 5 * MB, secondsLeft: 20 }, /\(99%\) · 5\.0 MB\/s · under a minute left/],
  ];
  for (const [name, d, re] of cases) {
    const text = show(d, "<urlopen error [Errno 61] Connection refused>");
    const ok = re.test(text) && !/Not answering/.test(text);
    console.log((ok ? "ok   " : "FAIL ") + "panel: " + name + (ok ? "" : "\n     " + text.slice(0, 300)));
    if (!ok) failures++;
  }
  const refused = show(null, "<urlopen error [Errno 61] Connection refused>");
  const ok2 = /Not answering/.test(refused) && !/Downloading/.test(refused);
  console.log((ok2 ? "ok   " : "FAIL ") + "panel: refused with no download still says Not answering");
  if (!ok2) failures++;
}
// The dashboard's System panel: machine cards side by side, two to a row on a wide window, one per row on a narrow one.
{
  const { dashboard } = await import(new URL("../../mods/director/views/dashboard.js", import.meta.url).href);
  const { I } = await import(new URL("../../mods/director/lib/inference.js", import.meta.url).href);
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  const names = ["Mac Studio", "mac-mini", "laptop"];
  const rowsOf = (tree) => { const rows = []; walk(tree, (st) => { if (/^sys-row-\d+$/.test(st.id ?? "")) rows.push(st.kids.length); }); return rows; };
  for (const [machines, width, want] of [[2, 1600, [2]], [3, 1600, [2, 2]], [1, 1600, [2]], [2, 600, [1, 1]], [3, 600, [1, 1, 1]]]) {
    globalThis.__machines = names.slice(0, machines).map((name) => ({ name, layout: "ready" }));
    setCfg({ repos: [], inference: { servers: [] }, types: { question: "Question", bug: "Bug" }, statuses: { question: { asked: "Asked", resolved: "Resolved" }, work: ["Complete"] }, projects: [], usage: [] });
    let tree;
    const view = { render() { this.dashW = width; tree = dashboard.render.call(this, cx); return tree; } };
    render(view, `dashboard: ${machines} machine(s) at ${width}px`);
    const got = rowsOf(tree);
    const ok = JSON.stringify(got) === JSON.stringify(want);
    console.log((ok ? "ok   " : "FAIL ") + `dashboard rows of cards (${machines} machines, ${width}px): ${JSON.stringify(got)}${ok ? "" : " wanted " + JSON.stringify(want)}`);
    if (!ok) failures++;
  }
  // Every reachable machine shows a Models row ("none" without a local model), so the cards have the same lines.
  const modelsRow = (tree) => { const out = []; walk(tree, (st) => { if (st.kids.includes("Models")) out.push(st); }); return out; };
  globalThis.__machines = [{ name: "Mac Studio", layout: "ready" }, { name: "mac-mini", layout: "ready" }, { name: "laptop", layout: "unavailable" }];
  setCfg({ repos: [], types: { question: "Question", bug: "Bug" }, statuses: { question: { asked: "Asked", resolved: "Resolved" }, work: ["Complete"] }, projects: [], usage: [],
    inference: { servers: [{ machine: "mac-mini", id: "mini-fast", alias: "qwen3-4b", port: 8080, model: { hf: "o/m:Q4_K_M" } }] } });
  I.status["mac-mini"] = { servers: [{ id: "mini-fast", loaded: true, health: "ok", inHours: true, slots: 2, busy: 0 }] };
  let tree2;
  render({ render() { this.dashW = 1600; tree2 = dashboard.render.call(this, cx); return tree2; } }, "dashboard: machines with and without models");
  const rows = modelsRow(tree2).length, none = textOf(tree2).includes("none"), chip = textOf(tree2).includes("qwen3-4b · ready");
  const ok3 = rows === 2 && none && chip;
  console.log((ok3 ? "ok   " : "FAIL ") + `dashboard Models rows: ${rows} (wanted 2: studio "none", mini's model; none for the unreachable one)`);
  if (!ok3) failures++;
  delete I.status["mac-mini"];
  delete globalThis.__machines;
}
// The control panel: a Task under work with no session is its own waiting row and never counts as a session.
{
  const { control } = await import(new URL("../../mods/director/views/control.js", import.meta.url).href);
  setCfg({ repos: [], types: { question: "Question", bug: "Bug" }, statuses: { question: { asked: "Asked", resolved: "Resolved" }, work: ["Complete"] }, projects: [], usage: [], branchIssuePattern: "(?:^|[/_-])(\\d+)(?:[-_]|$)" });
  globalThis.__machines = [];
  H.sessionData.spaces = [{ id: "sp1", name: "issue-123", branch: "issue-123", status: "working", folder: "/w" }];
  H.sessionData.agents = [{ address: "t1", space: "sp1", status: "working", program: { name: "Claude Code" } }];
  store.S.repoOf.sp1 = { repo: "o/app" };
  store.S.underWork = { "o/app": [{ issue: 123, place: "seated", who: "lead", reason: "lead 1", since: null },
    { issue: 456, place: "parked", who: "Question #789", reason: "waits for the answer to its Question", since: Math.floor(now / 1000) - 7200 },
    { issue: 900, place: "parked", who: "owner", reason: "needs your decision", since: Math.floor(now / 1000) - 10800 }] };
  // render() fires every click once, so the header's click toggles the section after each draw: draw 1 is closed, draw 2 open, draw 3 closed.
  const draw = (label) => {
    let tree;
    render({ render() { this.cpW = 1000; tree = control.render.call(this, cx); return tree; } }, label);
    const texts = [], ids = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") texts.push(k); ids.push(st.id ?? ""); });
    return { text: texts.join(" | "), ids };
  };
  const check = (name, ok, got) => { console.log((ok ? "ok   " : "FAIL ") + `control panel ${name}${ok ? "" : ": " + JSON.stringify(got).slice(0, 500)}`); if (!ok) failures++; };
  const closed = draw("control panel: waiting section closed");
  check("closed: one session card, one Waiting header with its summary, no rows",
    closed.text.includes("Waiting · 2") && closed.text.includes("1 on you · 1 on other Tasks") && closed.text.includes("1 session") && !closed.text.includes("waiting on") &&
    closed.ids.filter((i) => /^cp-(sp1$|wait-)/.test(i)).join() === "cp-sp1", closed);
  const open = draw("control panel: waiting section open");
  const rows = open.ids.filter((i) => /^cp-wait-o\/app/.test(i));
  check("open: rows in order (on you before Question), one line each, session count unchanged",
    rows.join() === "cp-wait-o/app-900,cp-wait-o/app-456" && open.text.includes("waiting on Question #789") && open.text.includes("waiting on you") && open.text.includes("2h") && open.text.includes("3h") && open.text.includes("1 session") && !open.text.includes("1 session ·"), open);
  const again = draw("control panel: waiting section closed again");
  check("closed again after a second click", !again.text.includes("waiting on") && again.text.includes("Waiting · 2"), again);
  store.S.underWork = {};
  const none = draw("control panel: nothing waiting");
  check("zero: no Waiting section", !none.text.includes("Waiting") && !none.ids.some((i) => i.startsWith("cp-waiting")), none);
  H.sessionData.spaces = []; H.sessionData.agents = []; delete store.S.underWork; delete globalThis.__machines;
}
// The automation form's model and reasoning controls: suggestions and levels per agent, picking them, what's saved,
// that switching agent clears them (they belong to the agent), and that a bad model name is refused.
{
  const { automationsView, autoStatus } = await import(new URL("../../mods/director/views/automations.js", import.meta.url).href);
  setCfg({ repos: [{ repo: "o/app", machines: { "": { clone: "~/p/app" } } }], types: { question: "Question", bug: "Bug" }, statuses: { question: { asked: "Asked", resolved: "Resolved" }, work: ["Complete"] }, projects: [], usage: [] });
  const self = Object.create(null);
  for (const [k, f] of Object.entries(automationsView)) if (typeof f === "function") self[k] = f.bind(self);
  self.init(mkcx("init"));
  self.startForm(null);
  const f = self.af, ids = () => { const out = []; const rcx = mkcx("draw"); const tree = self.form(rcx); walk(tree, (st) => { if (st.id) out.push([st.id, st]); }); rcx.dead = true; return { out, tree }; };
  const click = (id) => { const { out } = ids(); const st = out.find(([i]) => i === id)?.[1]; const h = st?.calls.find(([n]) => n === "on_click"); if (!h) { problems.push("no clickable " + id); return false; } h[1][0]({}, mkcx("click " + id)); return true; };
  const has = (id) => ids().out.some(([i]) => i === id);
  const check = (name, ok, extra = "") => { console.log((ok ? "ok   " : "FAIL ") + "automation form: " + name + (ok ? "" : " " + extra)); if (!ok) failures++; };
  reset();
  f.agent = "codex";
  check("Codex shows its model suggestions and levels", ["af-m-gpt-6.1-sol", "af-m-gpt-6-astra", "af-r-default", "af-r-medium", "af-r-xhigh"].every(has) && !has("af-m-claude-opus-5-5"));
  f.name.set_value("Hourly train"); f.prompt.set_value("Run the train.");
  check("nothing picked saves nothing (the agent's own default)", (() => { const r = self.formFields(); return r.model === null && r.reasoning === null; })());
  click("af-m-gpt-6.1-sol"); click("af-r-medium");
  check("picking a model and a level saves them", (() => { const r = self.formFields(); return r.model === "gpt-6.1-sol" && r.reasoning === "medium" && r.agent === "codex"; })());
  f.model.set_value("my-new-model");
  check("a typed model name is saved", self.formFields().model === "my-new-model");
  click("af-a-claude");
  check("switching agent clears them and shows that agent's suggestions", f.agent === "claude" && f.model.value() === "" && f.reasoning === "" && has("af-m-claude-sonnet-5-5") && has("af-r-max") && !has("af-m-gpt-6-astra"));
  f.model.set_value("--dangerously-skip-permissions");
  let err = null; try { self.formFields(); } catch (e) { err = e.message; }
  check("a model name that looks like an option is refused", /Model/.test(err ?? ""), String(err));
  f.model.set_value("claude-sonnet-5-5"); click("af-r-high");
  check("Claude: model and level saved", (() => { const r = self.formFields(); return r.model === "claude-sonnet-5-5" && r.reasoning === "high"; })());
  f.kind = "script"; f.script.set_value("echo hi");
  check("a script saves neither", (() => { const r = self.formFields(); return r.model === null && r.reasoning === null && r.agent === null; })());
  f.kind = "agent";
  const bad = [...new Set(problems)];
  check("the form draws without problems", bad.length === 0, bad.slice(0, 5).join("; "));

  // The automation's page says which model its runs use (or that it's the agent's own default).
  const { A } = await import(new URL("../../mods/director/lib/automations.js", import.meta.url).href);
  const previousState = A.state;
  A.state = { ...previousState, directors: { "o/app": null }, once: { finished: 100 } };
  const once = { repo: "o/app", active: true, schedule: { once: 100 } };
  check("finished once automation stays Done after Director exits", autoStatus({ ...once, id: "finished" })[0] === "Done");
  check("pending once automation stops with its Director", autoStatus({ ...once, id: "pending" })[0] === "Director stopped");
  A.state = previousState;
  const { setShared: setSel } = await import(new URL("./stubs/herdr.mjs", import.meta.url).href);
  const base = { repo: "o/app", kind: "agent", agent: "codex", bypass: true, schedule: { cron: "0 * * * *" }, prompt: "Run the train.", active: true, created: Date.now() };
  A.items = [{ ...base, id: "a1", name: "Hourly train", model: "gpt-6.1-sol", reasoning: "medium" }, { ...base, id: "a2", name: "Old one" }];
  for (const [id, want] of [["a1", "gpt-6.1-sol · medium reasoning"], ["a2", "the agent's own default"]]) {
    setSel("director.auto.sel", id);
    const view = Object.create(null);
    for (const [k, fn] of Object.entries(automationsView)) if (typeof fn === "function") view[k] = fn.bind(view);
    view.init(mkcx("init"));
    reset();
    const rcx = mkcx("draw"); const tree = view.render(rcx); rcx.dead = true;
    const text = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") text.push(k); });
    check(`the page of automation ${id} says "${want}"`, text.join(" | ").includes(want), text.join(" | ").slice(0, 200));
    const problemsNow = [...new Set(problems)];
    check(`the page of automation ${id} draws without problems`, problemsNow.length === 0, problemsNow.slice(0, 4).join("; "));
  }
  A.items = [];
}
// Project management Graphs: the burn down follows the iteration picked in the toolbar (current by default).
{
  const { pm } = await import(new URL("../../mods/director/views/pm.js", import.meta.url).href);
  const models = await import(new URL("../../mods/director/lib/models.js", import.meta.url).href);
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  const day = (ms) => new Date(ms).toISOString().slice(0, 10);
  const its = [["Iteration 1", -30], ["Iteration 2", -9], ["Iteration 3", 12]].map(([title, off]) => ({ id: title, title, startDate: day(now + off * D), duration: 14 }));
  const proj = { owner: "o", number: 1 };
  setCfg({ repos: [], projects: [{ repo: "o/app", project: proj }], statuses: { work: ["In Progress", "Complete"], done: ["Complete"], wip: ["In Progress"], question: {} },
    types: { question: "Question", bug: "Bug" }, fields: { status: "Status", iteration: "Iteration", estimate: "Estimate", start: "Start", target: "Target" } });
  const key = store.projectKey({ project: proj });
  store.S.projects[key] = { title: "Plan", url: "u", repoName: "o/app", fetchedAt: now, fullAt: now, status: { options: [{ name: "In Progress" }, { name: "Complete" }] },
    items: Array.from({ length: 9 }, (_x, i) => ({ itemId: `i${i}`, number: i + 1, title: `Item ${i + 1}`, url: "u", repo: "o/app", type: "Task", status: i % 2 ? "Complete" : "In Progress",
      statusAt: now - (i + 1) * D, createdAt: now - 40 * D, closedAt: i % 2 ? now - (i + 1) * D : null, updatedAt: now - D, iteration: its[i % 3], estimate: 2, labels: [] })) };
  H.setShared("director.pm.tab", "graphs"); H.setShared("director.pm.burndown", null); H.setShared("director.pm.menu", false);
  const view = Object.create(null); view.render = pm.render;
  render(pm, "pm graphs: model preparing");
  const built = models.buildWanted(8);
  let tree;
  const draw = (name) => { H.setShared("director.pm.tab", "graphs"); return render({ render() { tree = pm.render.call(this, cx); return tree; } }, name); };
  draw("pm graphs: burn down, current iteration");
  const t0 = textOf(tree);
  const okCur = /Burn down/.test(t0) && t0.includes("Iteration 2");
  console.log((okCur ? "ok   " : "FAIL ") + "pm graphs: burn down starts on the current iteration"); if (!okCur) failures++;
  H.setShared("director.pm.menu", true);
  draw("pm graphs: iteration dropdown open");
  let pick1;
  const textIn = (st) => { const out = []; for (const k of st.kids) if (typeof k === "string") out.push(k); else walk(k, (x) => { for (const kk of x.kids) if (typeof kk === "string") out.push(kk); }); return out.join(" | "); };
  walk(tree, (st) => { if (/^pm-burndown-opt-/.test(st.id ?? "") && textIn(st).includes("Iteration 1")) pick1 = st; });
  const okOpt = Boolean(pick1);
  console.log((okOpt ? "ok   " : "FAIL ") + "pm graphs: the dropdown lists the past iteration"); if (!okOpt) failures++;
  if (pick1) for (const [n, a] of pick1.calls) if (n === "on_click") a[0]({}, mkcx("pick iteration"));
  draw("pm graphs: burn down, a past iteration");
  const burnTitle = (() => { let out = ""; walk(tree, (st) => { if (st.id === "g-burndown") out = textIn(st); }); return out; })();
  const okPast = burnTitle.includes("Iteration 1") && !burnTitle.includes("Iteration 2");
  console.log((okPast ? "ok   " : "FAIL ") + "pm graphs: picking Iteration 1 shows its burn down"); if (!okPast) failures++;
  H.setShared("director.pm.burndown", null);
}
{
  const { reposView } = await import("../../mods/director/views/repos.js");
  const home = mkdtempSync(join(tmpdir(), "director-install-"));
  const kit = join(home, ".process");
  const clone = join(home, "test checkout");
  const env = { ...process.env, HOME: home, GIT_CONFIG_NOSYSTEM: "1", PYTHONDONTWRITEBYTECODE: "1" };
  process.once("exit", () => rmSync(home, { recursive: true, force: true }));
  const update = fixtureUpdater(fileURLToPath(new URL("../../", import.meta.url)), home);
  const app = join(home, "app");
  const helpers = join(app, "director/bin");
  mkdirSync(helpers, { recursive: true });
  copyFileSync(fileURLToPath(new URL("../../director/bin/director-automation", import.meta.url)), join(helpers, "director-automation"));
  // Keep native scheduler discovery and installation inside the test machine.
  for (const tool of ["launchctl", "crontab", "schtasks"]) {
    writeFileSync(join(helpers, tool), "#!/bin/sh\necho dev.herdr.director.automations\n", { mode: 0o755 });
  }
  Object.assign(env, { HERDR_APP_HOME: app, PATH: helpers + ":" + env.PATH });
  execFileSync(update, [], { env });
  const publicSigner = join(home, "fixture-signers");
  execFileSync("ssh-keygen", ["-q", "-t", "ed25519", "-N", "", "-f", join(home, "fixture-key")], { env });
  const journalKey = "process-journal " + readFileSync(join(home, "fixture-key.pub"), "utf8");
  writeFileSync(publicSigner, journalKey);
  writeFileSync(join(kit, "broker-profile.json"), JSON.stringify({ allowedSigners: publicSigner }), { mode: 0o600 });
  execFileSync("git", ["init", "-q", "-b", "trunk", clone], { env });
  execFileSync("git", ["-C", clone, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
    "commit", "--allow-empty", "-qm", "initial"], { env });
  execFileSync("git", ["-C", clone, "remote", "add", "origin", "git@github.com:example/test.git"], { env });
  // Use the checkout as a read-only Git server so default branch discovery runs offline.
  const ssh = join(home, "git-transport");
  writeFileSync(ssh, '#!/bin/sh\nexec git upload-pack "$TEST_GIT_SERVER"\n', { mode: 0o700 });
  Object.assign(env, { GIT_SSH: ssh, GIT_SSH_VARIANT: "ssh", TEST_GIT_SERVER: clone });
  setCfg({ repos: [{ repo: "example/test", machines: { remote: { clone, worktrees: "/remote/trees" } } }] });
  globalThis.__machines = [{ name: "remote", layout: "ready" }];
  let invocation;
  globalThis.__exec = async (...args) => {
    invocation = args;
    const run = spawnSync(args[0], args[1], { env, encoding: "utf8" });
    return { code: run.status, stdout: run.stdout, stderr: run.stderr };
  };
  const tree = reposView.overview();
  let action;
  walk(tree, (el) => { if (el.id === "rp-config-example/test-remote") action = el.calls.find(([n]) => n === "on_click")?.[1][0]; });
  action?.({}, mkcx("install project configuration"));
  await new Promise((r) => setTimeout(r, 0));
  const assets = [
    ["templates/trusted-train.yml", ".github/workflows/trusted-train.yml"],
    ...["agent_logs.py", "pr-metadata.py", "train_project.py"].map(name => ["scripts/" + name, ".github/process-validator/" + name]),
  ];
  const configPath = join(clone, ".process/project.json");
  const initial = JSON.parse(readFileSync(configPath, "utf8"));
  const defaults = initial.repository.slug === "example/test" && initial.repository.defaultBranch === "trunk" &&
    Object.keys(initial).length === 1;
  const installed = () => assets.every(([source, dest]) => source.endsWith("/train_project.py")
    ? readFileSync(join(clone, dest), "utf8").includes("HOSTED_TRAIN_PREFIX = 'train/'")
    : readFileSync(join(kit, source)).equals(readFileSync(join(clone, dest))));
  const fresh = defaults && installed() && readFileSync(join(clone, ".process/journal.allowed-signers"), "utf8") === journalKey;
  const automationRows = () => JSON.parse(readFileSync(join(app, "director/automations.json"), "utf8")).items;
  const firstRows = automationRows();
  if (firstRows.length !== 8 || firstRows.some(row => !row.active || row.checkout !== realpathSync(clone))) {
    console.log("FAIL repository onboarding must activate eight jobs on the selected checkout");
    failures++;
  }
  console.log((fresh ? "ok   " : "FAIL ") + "repository Install creates project defaults and the bundled train validator");
  if (!fresh) failures++;
  rmSync(join(app, "director/automations.json"));
  if ("schedules" in initial) throw new Error("Default schedules must stay in the machine configuration");
  const wizard = {
    w: { repo: "example/test", machine: "remote", existing: true, check: { state: "clone", matches: true } },
    cloneIn: { value: () => clone }, wtIn: { value: () => join(clone, ".worktrees") },
    canUseFolder: () => true,
  };
  await reposView.finishFolder.call(wizard, mkcx("onboard project"));
  if (wizard.w || automationRows().length !== 8) {
    console.log("FAIL adding a checkout must install its automations", wizard.w?.error);
    failures++;
  }
  const wizardRows = automationRows();
  initial.director = {settings: {openPrLimit: 2}};
  const config = JSON.stringify(initial);
  writeFileSync(configPath, config);
  rmSync(join(clone, ".github/workflows/trusted-train.yml"));
  action?.({}, mkcx("restore project workflow"));
  await new Promise((r) => setTimeout(r, 0));
  const ok = invocation?.[2]?.on === "remote" && invocation[1].includes(clone) &&
    invocation[1].includes("example/test") && invocation[1][1].includes("init-project") &&
    readFileSync(configPath, "utf8") === config && installed() && JSON.stringify(automationRows()) === JSON.stringify(wizardRows);
  console.log((ok ? "ok   " : "FAIL ") + "repository Install preserves project.json and installs the bundled train validator");
  if (!ok) failures++;
  delete globalThis.__machines;
  delete globalThis.__exec;
}
// Questions page: a Question with a follow-up after the owner's answer (selected, so its conversation draws) beside
// one answered after its follow-up; the left panel and the rail badge count the same Questions.
{
  const { questions } = await import(new URL("../../mods/director/views/questions.js", import.meta.url).href);
  const { status } = await import(new URL("../../mods/director/views/chrome.js", import.meta.url).href);
  const { nav } = await import(new URL("../../mods/director/views/nav.js", import.meta.url).href);
  const { rail } = await import(new URL("../../mods/director/views/chrome.js", import.meta.url).href);
  const navMod = await import(new URL("../../mods/director/lib/nav.js", import.meta.url).href);
  setCfg({ repos: [], projects: [{ repo: "o/app", project: { owner: "o", number: 1 } }], types: { question: "Question", bug: "Bug" },
    statuses: { question: { asked: "Asked", answered: "Answered", resolved: "Resolved" }, work: ["Complete"] } });
  const q = (number, status) => ({ repo: "o/app", number, itemId: `i${number}`, type: "Question", status, state: "OPEN", title: `Q${number}`, createdAt: now, updatedAt: 5 });
  store.S.projects = { "o/1": { repoName: "o/app", items: [q(1, "Asked"), q(2, "Asked"), q(3, "Answered")], status: { id: "s", options: [] } } };
  const mark = "<!-- process-question-review:x -->\n";
  store.S.threads = {
    "o/app#1": { updatedAt: 5, comments: [{ id: "a", author: "me", at: now - 3e5, body: "Option A" }, { id: "b", author: "me", at: now - 1e5, body: mark + "Follow-up: which identity?" }] },
    "o/app#2": { updatedAt: 5, comments: [{ id: "c", author: "me", at: now - 3e5, body: mark + "Follow-up" }, { id: "d", author: "me", at: now - 1e5, body: "Answered it" }] },
  };
  store.S.specs = { "o/app#1": { body: "Original", at: Date.now() }, "o/app#2": { body: "Original", at: Date.now() } };
  navMod.setPick("q.filter", "open"); navMod.setPick("q.project", "all"); navMod.setPick("q.sel", "o/app#1");
  render(questions, "questions: a follow-up is the current question");
  const qt = []; walk(lastTree, (st) => { for (const k of st.kids) if (typeof k === "string") qt.push(k); });
  const okQ = qt.includes("Process") && qt.includes("me");
  console.log((okQ ? "ok   " : "FAIL ") + "questions: the follow-up reads Process, the owner's answer keeps the login");
  if (!okQ) failures++;
  navMod.setPick("q.sel", "o/app#2");
  render(questions, "questions: answered after its follow-up");
  navMod.go("questions");
  render(nav, "questions left panel");
  render(rail, "rail with the awaiting count");
}
// Status bar total: one agent plus one live child terminal in a session is two agents, the same as the dashboard tile.
{
  const { status } = await import(new URL("../../mods/director/views/chrome.js", import.meta.url).href);
  const { dashboard } = await import(new URL("../../mods/director/views/dashboard.js", import.meta.url).href);
  H.sessionData.spaces = [{ id: "sa", name: "a", branch: null, folder: "/tmp/a", machine: null, status: "working", tabs: [] }];
  H.sessionData.agents = [{ address: "ta", space: "sa", pane_name: "claude", program: { name: "claude", key: "claude", agent: true }, status: "working" }];
  H.sessionData.terminals = [{ address: "tk", state: "live", parent: "ta", name: "helper", program: { name: "node" }, labels: { "herdr.space": "sa", "process.action": "x", "herdr.tab": "t1" } }];
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  render(status, "status bar with one session");
  const bar = textOf(status.render(cx)), tile = textOf(dashboard.render.call(Object.create(null), cx));
  const okS = bar.includes("1 session · 2 agents") && /AGENTS \| 2 \|/.test(tile);
  console.log((okS ? "ok   " : "FAIL ") + "status bar and dashboard tile both count 2 agents");
  if (!okS) failures++;
  H.sessionData.spaces = []; H.sessionData.agents = []; H.sessionData.terminals = [];
}
// A blocked terminal in no session is an Alert: its page, the Alerts list, the dashboard and the status bar draw it.
{
  const { alerts } = await import(new URL("../../mods/director/views/more.js", import.meta.url).href);
  const { status } = await import(new URL("../../mods/director/views/chrome.js", import.meta.url).href);
  const { nav } = await import(new URL("../../mods/director/views/nav.js", import.meta.url).href);
  const { dashboard } = await import(new URL("../../mods/director/views/dashboard.js", import.meta.url).href);
  const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
  H.sessionData.spaces = []; H.sessionData.agents = [];
  H.sessionData.terminals = [{ address: "t56q", state: "live", status: "blocked", name: "ask-validator2", program: { name: "director-ask" }, report: { kind: "question", title: "Ship it?", msg: "Validator wants a decision" }, labels: {} },
    { address: "t57", state: "live", status: "idle", name: "ask-idle", labels: {} }];
  store.S.reqScreen = { t56q: "Ship it?\n 1. Yes\n 2. No" };
  H.setShared("director.view", "alerts"); H.setShared("director.alert", "t56q");
  const page = render(alerts, "alerts page: a blocked terminal in no session");
  const body = textOf(lastTree), list = textOf(nav.render.call(Object.create(null), cx)), sbar = textOf(status.render(cx));
  const okA = body.includes("Ship it?") && body.includes("No session") && !body.includes("Open the session") && list.includes("1 waiting on you")
    && list.includes("question · No session · ask-validator2") && !list.includes("ask-idle") && /BLOCKED ON YOU \| 1 \|/.test(textOf(dashboard.render.call(Object.create(null), cx))) && sbar.includes("1 blocked on you");
  console.log((okA ? "ok   " : "FAIL ") + "a sessionless Alert is listed, counted and drawn");
  if (!okA) { failures++; console.log(body, "\n", list); }
  H.sessionData.terminals = []; H.setShared("director.view", undefined); H.setShared("director.alert", undefined);
}
await new Promise((r) => setTimeout(r, 50));
console.log("\n" + renders + " renders, " + failures + " failures");
process.exit(failures ? 1 : 0);
