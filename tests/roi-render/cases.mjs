// The ROI view and its Cost inputs dialog, drawn in about 20 situations (no repositories, still reading GitHub,
// GitHub failing, PRs without cost inputs, full data at 30, 90 and 180 days, the dialog empty and full). Each
// draw is checked by el.mjs; every click handler is fired once. Run from the repository: node tests/roi-render/run.mjs
import { problems, reset, walk, count } from "./el.mjs";
import * as H from "./stubs/herdr.mjs";
const store = await import(new URL("../../mods/director/lib/store.js", import.meta.url).href);
const roi = await import(new URL("../../mods/director/lib/roi.js", import.meta.url).href);
const M = await import(new URL("../../mods/director/lib/roi-math.js", import.meta.url).href);
const { roiView } = await import(new URL("../../mods/director/views/roi.js", import.meta.url).href);
const { roiSettings } = await import(new URL("../../mods/director/views/roi-settings.js", import.meta.url).href);
const D = M.DAY, now = Date.now();
const cx = { notify() {}, spawn(f) { Promise.resolve().then(() => f(cx)).catch((e) => problems.push("spawn: " + e.message)); }, stop_propagation() {}, open_url() {} };
let failures = 0, renders = 0;
function render(view, name, P = null, mode = null) {
  reset();
  if (P) H.setShared("director.roi.period", P); if (mode) H.setShared("director.roi.localMode", mode);
  if (!name.startsWith("github")) { roi.R.gh.at = Date.now(); roi.R.gh.since = Date.now() - 400 * 864e5; roi.R.gh.loading = false; roi.R.gh.error = null; }
  const self = Object.create(null);
  for (const [k, f] of Object.entries(view)) if (typeof f === "function" && k !== "init" && k !== "render") self[k] = f.bind(self);
  view.init?.call(self, cx);
  const t0 = performance.now();
  const tree = view.render.call(self, cx);
  const ms = performance.now() - t0;
  const seen = new Map(); let clicks = 0;
  walk(tree, (st) => { if (st.id) { if (seen.has(st.id)) problems.push("duplicate id " + st.id); seen.set(st.id, st); } });
  // fire every click handler once
  walk(tree, (st) => { for (const [n, a] of st.calls) if (n === "on_click") { clicks++; try { a[0]({}, cx); } catch (e) { problems.push("click " + st.id + ": " + e.message); } } });
  renders++;
  const bad = [...new Set(problems)];
  console.log((bad.length ? "FAIL " : "ok   ") + name + "  (" + count + " elements, " + ms.toFixed(1) + " ms, " + clicks + " clicks)" + (bad.length ? "\n     " + bad.slice(0, 12).join("\n     ") : ""));
  if (bad.length) failures++;
  return self;
}
roi.R.gh.at = Date.now(); roi.R.gh.since = Date.now() - 400 * D;
const conf0 = { repos: [], types: { bug: "Bug" }, editor: ["micro"] };
const setCfg = (c) => { store.S.config = { ...conf0, ...c }; store.S.configText = JSON.stringify(c); };

// 1: no repos
setCfg({}); roi.R.model = null; render(roiView, "no repositories");
// 2: repos, nothing loaded
setCfg({ repos: [{ repo: "o/app" }] }); render(roiView, "repos, model not built");
// 3: model with no data at all
const build = (P, d, conf) => M.buildRoi({ now, periodDays: P, conf: { ...roi.roiConf(), ...conf }, prs: d.prs ?? [], trains: d.trains ?? [], evidence: d.evidence ?? {}, ledger: d.ledger ?? [], inference: d.inference ?? [], earliest: d.earliest ?? null,
  github: { repos: ["r"], owners: [{ owner: "o", kind: "org" }, { owner: "me", kind: "user" }], items: Array.from({ length: 60 }, (_x, i) => ({ at: now - i * 864e5, product: i % 3 ? "actions" : "code_quality", repo: "r", net: 3 + i % 5 })) },
  ci: { from: now - 400 * 864e5, runs: (d.prs ?? []).flatMap((p, i) => [{ repo: p.repo, at: (p.createdAt ?? now) + 3600000, pr: p.number, minutes: 5 + (i * 7) % 40, weighted: 5 + (i * 7) % 40 }]).concat((d.trains ?? []).map((t) => ({ repo: t.repo, at: (t.createdAt ?? now) + 600000, pr: t.number, minutes: 30, weighted: 30 })), [{ repo: "o/r", at: now - 864e5, pr: null, minutes: 12, weighted: 12 }]) } });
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
const full = { licenses: [{ name: "Claude Max", monthly: 200 }, { name: "Copilot", monthly: 39 }], overages: [{ month: M.isoDay(now).slice(0, 7), provider: "Claude", amount: 25 }], computeMonthly: 40, loadedRate: 120,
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

// settings dialog: empty config, full config, collect
setCfg({ repos: [] }); const s0 = render(roiSettings, "settings, empty config"); console.log("     collect:", JSON.stringify(s0.collect()).slice(0, 200));
setCfg({ repos: [], roi: full }); const s1 = render(roiSettings, "settings, full config");
const back = s1.collect();
const same = ["licenses", "overages", "computeMonthly", "loadedRate", "oversightHoursWeekly", "humanMinutes"].filter((k) => JSON.stringify(back[k]) !== JSON.stringify(full[k]));
console.log(same.length ? "FAIL settings round trip differs: " + same.map((k) => k + " " + JSON.stringify(back[k]) + " vs " + JSON.stringify(full[k])).join("; ") : "ok   settings round trip (every edited key survives)");
if (same.length) failures++;
s1.f.licenses.set_value("Bad line"); try { s1.collect(); console.log("FAIL bad license accepted"); failures++; } catch (e) { console.log("ok   bad license refused: " + e.message); }
await new Promise((r) => setTimeout(r, 50));
console.log("\n" + renders + " renders, " + failures + " failures");
process.exit(failures ? 1 : 0);
