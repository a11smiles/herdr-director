// The ROI view over smaller and odder models than the render test's: two periods of PRs, no costs, a failing GitHub, a personal
// account only, local models without prices, and the number formatters it exports.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, idsOf, clickAll, now, DAY } from "./views-harness.mjs";
const { roiView, money, compact, rate, plural } = await import("../../mods/director/views/roi.js");
const roi = await import("../../mods/director/lib/roi.js");
const M = await import("../../mods/director/lib/roi-math.js");

test("money, compact, rate and plural spell numbers the way the tiles show them", () => {
  assert.equal(money(null), "—");
  assert.equal(money(Infinity), "—");
  assert.equal(money(-5), "−$5.00");
  assert.equal(money(1234567), "$1,234,567");
  assert.equal(compact(undefined), "—");
  assert.deepEqual([2.5e9, -3e6, 12000, 1500, 7.26].map(compact), ["2.5B", "−3.0M", "12k", "1.5k", "7.3"]);
  assert.equal(rate(null), "—");
  assert.equal(rate(0.256), "26%");
  assert.deepEqual([plural(1, "PR"), plural(2, "PR")], ["1 PR", "2 PRs"]);
});

const setCfg = (c) => { store.S.config = { repos: [], types: { bug: "Bug" }, editor: ["micro"], projects: (c.repos ?? []).map((r) => ({ repo: r.repo, project: { owner: "o", number: 1 } })), ...c }; store.S.configText = JSON.stringify(c); };
const rnd = (() => { let s = 11; return () => (s = (s * 16807) % 2147483647) / 2147483647; })();
const HARN = [["Claude Code", "claude-opus-5-5", "claude-code"], ["Codex", "gpt-5.5-codex", "codex"]];

function data({ prs = 90, span = 55, trains = 6, withMeta = true, ledger = true, inference = true } = {}) {
  const out = { prs: [], trains: [], evidence: { "o/app": [] }, ledger: [], inference: [] };
  for (let i = 1; i <= prs; i++) {
    const created = now - rnd() * span * DAY, h = HARN[i % 2], merged = i % 5 ? created + rnd() * 3 * DAY : null;
    const meta = withMeta && i % 4 ? { agents: [{ role: "developer", harness: h[0], model: h[1], activeSeconds: 900 + rnd() * 4000, tokens: { input: 1e5, output: 1e4 } }],
      attribution: { contributionBand: "75-99%", retained: { agentLines: 80, humanLines: 5, unattributedLines: 0, totalLines: 85 } } } : null;
    out.prs.push({ repo: "o/app", number: i, title: `PR ${i}`, createdAt: created, mergedAt: merged && merged < now ? merged : null, state: merged && merged < now ? "MERGED" : i % 2 ? "OPEN" : "CLOSED", headRefName: `b${i}`,
      labels: i % 9 === 0 ? ["tooling"] : [], closing: [{ number: 900 + i, type: ["Bug", "Feature", "Task"][i % 3], labels: [] }],
      verdicts: i % 6 === 0 ? [{ verdict: "Not Ready", at: created + DAY, source: "marker" }, { verdict: "Ready", at: created + 2 * DAY, source: "marker" }] : [{ verdict: "Ready", at: created + DAY, source: "marker" }], changesRequested: [], meta });
    if (i % 8 === 0) out.evidence["o/app"].push(M.evidenceOf({ kind: "bug", number: 5000 + i, title: "Bug", body: `Caused by #${i}`, labels: [], createdAt: created + 10 * DAY, url: "https://example.test/b" }, "o/app"));
  }
  for (let k = 0; k < trains; k++) out.trains.push({ repo: "o/app", number: 9000 + k, createdAt: now - k * 8 * DAY, mergedAt: k % 3 ? now - k * 8 * DAY + DAY : null, state: k % 3 ? "MERGED" : "CLOSED", checks: [{ name: "CodeQL", ok: true }],
    body: { included: [k * 3 + 1, k * 3 + 2], leftOut: [{ pr: k * 3 + 3, reason: "gate failure", failure: true }] }, meta: null });
  if (ledger) for (let d = 0; d < span; d++) for (let s = 0; s < 4; s++) { const h = HARN[s % 2]; out.ledger.push({ day: M.isoDay(now - d * DAY), harness: h[2], session: `${d}-${s}`, role: ["developer", "reviewer"][s % 2], repo: "o/app", branch: `b${d + s}`, models: [{ model: h[1], calls: 5 }], activeSeconds: 900, tokens: { input: 1e5, cachedInput: 4e5, cacheWrite: 1e4, output: 2e4, reasoning: 0 }, cost: { premiumRequests: s === 2 ? 2 : null, credits: null } }); }
  if (inference) for (let d = 0; d < span; d++) for (let k = 0; k < 4; k++) for (const [m, srv] of [["mini", "qwen3-4b"], ["studio", "qwen3-coder-30b-a3b"]]) out.inference.push({ at: new Date(now - d * DAY - k * 3600000).toISOString(), machine: m, server: srv, model: srv, promptTokens: 5000, outputTokens: 800, up: k !== 3 });
  return out;
}
const FULL = { licenses: [{ name: "Claude Max", monthly: 200 }], overages: [{ month: M.isoDay(now).slice(0, 7), provider: "Claude", amount: 25 }], computeMonthly: 40, loadedRate: 120, oversightHoursWeekly: 3,
  humanMinutes: { question: 10, merge: 5, train: 2, alert: 2 }, localDefaultDisplaces: "claude-haiku-5-5", localDisplaces: { "qwen3-coder-30b-a3b": "claude-sonnet-5-5" },
  localCost: { studio: { watts: 120, kwhPrice: 0.15, hardware: 4000, lifeMonths: 36 } }, enablement: [{ name: "eval suite", cost: 3000, date: M.isoDay(now - 20 * DAY) }] };
const build = (P, d, conf, owners = [{ owner: "o", kind: "org" }, { owner: "me", kind: "user" }], ci = true) => M.buildRoi({ now, periodDays: P, repo: "o/app", conf: { ...roi.roiConf(), ...conf }, prs: d.prs, trains: d.trains, evidence: d.evidence, ledger: d.ledger, inference: d.inference, earliest: now - 120 * DAY,
  github: { repos: ["app"], owners, items: Array.from({ length: 40 }, (_x, i) => ({ at: now - i * DAY, product: i % 3 ? "actions" : "code_quality", repo: "app", net: 3 + (i % 5) })) },
  ci: ci ? { from: now - 400 * DAY, runs: d.prs.map((p, i) => ({ repo: p.repo, at: p.createdAt + 3600000, pr: p.number, minutes: 5 + ((i * 7) % 40), weighted: 5 + ((i * 7) % 40) })).concat([{ repo: "o/app", at: now - DAY, pr: null, minutes: 12, weighted: 12 }]) } : { from: now - 400 * DAY, runs: [] } });

function show(model, P = 30, gh = {}) {
  roi.R.gh.repo = "o/app"; roi.R.gh.at = Date.now(); roi.R.gh.since = Date.now() - 400 * DAY; roi.R.gh.loading = false; roi.R.gh.error = null;
  Object.assign(roi.R.gh, gh);
  roi.R.model = model;
  const v = draw(roiView, {}, { "roi.period": P, "roi.evidence": true, "roi.localMode": "total" });
  const errors = [];
  clickAll(v.tree, errors);
  assert.deepEqual(errors, []);
  return textOf(v.tree);
}

test("each period with full costs shows the tiles, deltas against the period before, trends, local savings and warnings", () => {
  setCfg({ repos: [{ repo: "o/app" }], roi: FULL });
  const d = data();
  for (const P of [30, 90]) {
    const t = show(build(P, d, FULL), P);
    assert.match(t, /COST PER ACCEPTED PR/i);
    assert.match(t, /Value for money/i);
    assert.match(t, /Cost by line/);
    assert.match(t, /CI runner minutes/i);
    assert.match(t, /Most CI per PR/i);
  }
  const t = show(build(30, d, FULL), 30);
  assert.match(t, /than the 30 days before|Cash:/);
  H.setShared("director.roi.localMode", "prompt");
  assert.ok(show(build(30, d, FULL, [{ owner: "o", kind: "org", error: "forbidden" }]), 30).length > 0);
});

test("no costs, no metadata, no tokens or no CI each leave the panels explaining what is missing", () => {
  setCfg({ repos: [{ repo: "o/app" }] });
  let t = show(build(30, data({ withMeta: false, ledger: false, inference: false }), {}), 30);
  assert.match(t, /Cost by line/i);
  t = show(build(30, data({ prs: 4, trains: 0 }), {}, [{ owner: "me", kind: "user" }], false), 30);
  assert.match(t, /Not enough|No organization-owned|No CI runs/);
  t = show(build(30, { prs: [], trains: [], evidence: {}, ledger: [], inference: [] }, FULL), 30);
  assert.match(t, /No accepted PRs yet|No decided PRs yet/);
  t = show(build(30, data({ prs: 20, ledger: true }), { apiEquivalent: {} }), 30);
  assert.ok(t.length > 0);
  t = show(build(30, data({ prs: 20, span: 20 }), { ...FULL, overages: [], licenses: [] }, [{ owner: "o", kind: "org" }]), 180);
  assert.ok(t.length > 0);
});

test("the page before data: no repositories, still reading, GitHub failing with a retry, and a model for another period", () => {
  setCfg({});
  assert.match(show(null), /Add a repository/);
  setCfg({ repos: [{ repo: "o/app" }] });
  assert.match(show(null, 30, { loading: true }), /Reading PRs from GitHub|Preparing/);
  assert.match(show(build(90, data({ prs: 5 }), {}), 30), /Reading PRs from GitHub|Preparing/);
  roi.R.gh.at = 0;
  const t = show(build(30, data({ prs: 5 }), {}), 30, { at: 0, error: "HTTP 502" });
  assert.match(t, /GitHub didn't answer: HTTP 502|Reading PRs, trains and Bugs/);
  assert.match(show(build(30, data({ prs: 5 }), {}), 30, { at: 0, since: null, loading: false, error: null }), /Reading PRs, trains and Bugs/);
  assert.ok(idsOf(draw(roiView).tree).includes("roi-refresh"));
});

test("ROI is one project's: it names the repository, says which cost lines are not split, and shows nothing of a repository with no project", () => {
  setCfg({ repos: [{ repo: "o/app" }, { repo: "o/untracked" }], projects: [{ repo: "o/app", project: { owner: "o", number: 1 } }], roi: FULL });
  const d = data({ prs: 20 });
  d.ledger.push({ day: M.isoDay(now - DAY), harness: "codex", session: "elsewhere", repo: "o/untracked", models: [], activeSeconds: 60, tokens: { input: 5 } }, { day: M.isoDay(now - DAY), harness: "codex", session: "nowhere", models: [], activeSeconds: 60, tokens: { input: 5 } });
  const t = show(build(30, d, FULL), 30);
  assert.match(t, /o\/app only: its pull requests, trains, Bugs, Questions, CI runs/);
  assert.match(t, /Not split by repository, so counted here in full \(the same amounts appear under every project\): Plans \$/);
  assert.match(t, /Overages \$[\d.,k]+ · Compute \$/);
  assert.match(t, /Your weekly oversight hours \$/); assert.match(t, /Enablement you entered \$/);
  assert.match(t, /Local models are every project's together/);
  assert.match(t, /every project together: a sample names no repository/);
  assert.match(t, /session rows of this project; 1 of other repositories and 1 that name none aren't counted/);
  // a project with nothing shared says so
  setCfg({ repos: [{ repo: "o/app" }] });
  assert.match(show(build(30, data({ prs: 4, inference: false }), {}), 30), /No cost in this period is shared with another project/);
  // the model of the project picked before is never drawn as this one's
  setCfg({ repos: [{ repo: "o/app" }, { repo: "o/two" }], projects: [{ repo: "o/two", project: { owner: "o", number: 2 } }, { repo: "o/app", project: { owner: "o", number: 1 } }] });
  assert.match(show(build(30, d, FULL), 30), /Reading PRs from GitHub|Preparing/);
  H.setShared("director.roi.project", "o/1");
  assert.match(show(build(30, d, FULL), 30), /o\/app only/);
  H.setShared("director.roi.project", undefined);
  // only repositories without a project: nothing is tracked
  setCfg({ repos: [{ repo: "o/untracked" }], projects: [] });
  assert.match(show(build(30, d, FULL), 30), /ROI tracks the repositories that have a GitHub project/);
});
