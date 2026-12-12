// lib/store.js branches: the first-run config carry-over, Copilot meters and budgets, Claude heartbeat hints,
// the history tracker, snapshots and the per-session GitHub reads. Through the render stand-ins for herdr, with
// files in memory and `exec` answering from a table.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test, beforeEach } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const { mkdtempSync, mkdirSync, rmSync } = await import("node:fs");
const { tmpdir } = await import("node:os");
const { join } = await import("node:path");
const H = await import("../render/stubs/herdr.mjs");
const root = mkdtempSync(join(tmpdir(), "director-store-branches-"));
process.once("exit", () => rmSync(root, { recursive: true, force: true }));
globalThis.__appHome = join(root, "app"); globalThis.__home = root;
const dir = join(root, "app/director");
mkdirSync(dir, { recursive: true });
const st = await import("../../mods/director/lib/store.js");
const { S } = st;

const realNow = Date.now;
let skew = 0;
Date.now = () => realNow() + skew;
const HOUR = 3600000;

let calls, answers, files;
beforeEach(() => {
  calls = []; answers = []; files = new Map();
  globalThis.__read = async (p) => files.get(p) ?? null;
  globalThis.__write = async (p, t) => { files.set(p, t); return null; };
  globalThis.__exec = async (cmd, args, opts) => {
    calls.push([cmd, args, opts]);
    const hit = answers.find(([m]) => m(cmd, args, opts));
    const r = hit ? (typeof hit[1] === "function" ? hit[1](cmd, args, opts) : hit[1]) : { code: 0, stdout: "", stderr: "" };
    if (r instanceof Error) throw r;
    return r;
  };
  globalThis.__machines = [{ name: null, layout: "ready" }];
  Object.assign(S, { config: null, configText: null, configError: null, usage: [], ctx: {}, history: null, histText: null, watch: undefined, last: {}, busy: {}, projects: {}, snapshots: {}, prs: {}, specs: {}, projectErrors: {} });
  H.sessionData.spaces = []; H.sessionData.agents = []; H.sessionData.terminals = [];
});
const ok = (stdout) => ({ code: 0, stdout, stderr: "" });
const fail = (stderr) => ({ code: 1, stdout: "", stderr });
const ghIs = (needle) => (c, a) => c === "gh" && a.join(" ").includes(needle);
const withChecking = async (f) => { globalThis.__checking = false; try { return await f(); } finally { globalThis.__checking = true; } };

test("the first run after the rename carries the old hq settings over, and leaves a broken one missing", async () => {
  await withChecking(async () => {
    const old = JSON.stringify({ projects: [{ repo: "o/a", project: { owner: "o", number: 1 }, path: "/code/a/" }, { repo: "OWNER/x" }, { project: null }], resume: { "claude-code": ["claude", "--go"] } });
    files.set(`${root}/app/hq/config.json`, old.replace("/code/a/", "/herdr-app/hq/bin/"));
    await st.loadConfig();
    assert.equal(S.config.repos.length, 1);
    assert.equal(S.config.repos[0].machines[""].worktrees, "/herdr-app/director/bin/.worktrees");
    assert.deepEqual(S.config.resume.claude, ["claude", "--go"], "an old alias is carried to the harness name");
    assert.ok(files.get(`${dir}/config.json`), "the new config was written");
    S.config = null; S.configText = null; files.clear();
    files.set(`${root}/app/hq/config.json`, "{ broken");
    await st.loadConfig();
    assert.equal(S.configError, "missing");
  });
});

const quota = (snaps, extra = {}) => ok(JSON.stringify({ quota_snapshots: snaps, ...extra }));
const COPILOT = [{ name: "Copilot", provider: "github-copilot-billing" }];
const setUsage = (usage, extra = {}) => { S.config = { ...st.cfg(), identities: [], usage, ...extra }; };
const asLogin = () => answers.push([ghIs("user --jq"), ok("me\n")]);

test("Copilot shows its own allowance when GitHub reports one: credits, premium requests, unlimited, and other keys", async () => {
  setUsage(COPILOT); asLogin();
  const cases = [
    [{ ai_credits: { percent_remaining: 40, credits_used: 600, entitlement: 1000, overage_count: 1500 } }, { quota_reset_date_utc: "2030-01-01T00:00:00Z" }, ["AI credits", 60, "600 of 1,000 credits used · 1,500 over"]],
    [{ premium_interactions: { entitlement: 300, remaining: 75 } }, {}, ["premium requests", 75, "225 of 300 used"]],
    [{ premium_interactions: { unlimited: true } }, { quota_reset_date: 1900000000 }, ["premium requests", 0, "unlimited on your plan"]],
    [{ chat_messages: { percent_remaining: 90, token_based_billing: true }, completions: { unlimited: true } }, {}, ["AI credits", 10, null]],
    [{ chat_messages: { percent_remaining: 100 } }, {}, ["chat messages", 0, null]],
  ];
  for (const [snaps, extra, [label, pct, detail]] of cases) {
    answers.length = 1;
    answers.push([ghIs("copilot_internal"), quota(snaps, extra)]);
    await st.refreshUsage(true);
    const row = S.usage[0];
    assert.deepEqual([row.quota, row.window, row.pct, row.detail ?? null], [true, label, pct, detail], label);
  }
});

test("Copilot falls back to billing when there is no allowance, and finds the budget that applies to you", async () => {
  skew += 2 * HOUR;
  setUsage(COPILOT); asLogin();
  const budgets = (list) => ok(JSON.stringify({ budgets: list }));
  answers.push(
    [ghIs("copilot_internal"), quota({ unlimited_thing: { unlimited: true }, empty: null })],
    [ghIs("ai_credit/usage"), fail("not found")],
    [ghIs("settings/billing/usage?"), ok(JSON.stringify({ usageItems: [{ product: "Copilot", netAmount: "4.5" }, { product: "Actions", netAmount: 100 }, { sku: "copilot_x", netAmount: 1 }] }))],
    [ghIs("user/orgs"), ok(JSON.stringify([{ login: "acme" }, { login: "denied" }, { login: "empty" }]))],
    [(c, a) => c === "gh" && a.includes("graphql"), ok(JSON.stringify({ data: { viewer: { enterprises: { nodes: [{ slug: "big" }] } } } }))],
    [ghIs("/organizations/denied/"), fail("403")],
    [ghIs("/organizations/empty/"), ok("[]")],
    [ghIs("/organizations/acme/"), budgets([
      { budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "organization", budget_amount: 50, prevent_further_usage: true },
      { budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "user", budget_entity_name: "someone", budget_amount: 5 },
      { budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "user", budget_entity_name: "me", budget_amount: 20 },
      { budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "region", budget_amount: 7 },
      { budget_type: "ProductPricing", budget_product_sku: "actions", budget_scope: "user", budget_entity_name: "me", budget_amount: 9 },
      { budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "user", budget_entity_name: "me", budget_amount: 0 }])],
    [ghIs("/enterprises/big/"), budgets([{ budget_type: "BundlePricing", budget_scope: "enterprise", budget_amount: 99 }, { budget_type: "BundlePricing", budget_scope: "cost_center", budget_amount: 98 },
      { budget_type: "BundlePricing", budget_scope: "multi_user_customer", budget_amount: 97 }])]);
  await st.refreshUsage(true);
  const row = S.usage[0];
  assert.equal(row.metered, true);
  assert.equal(row.spend, 5.5);
  assert.equal(row.budget, 20, "your own budget outranks the organization's");
  assert.match(row.budgetFrom, /^your budget in org acme$/);
  assert.ok(Math.abs(row.pct - 27.5) < 1e-9);
  await st.refreshUsage(true);
  assert.equal(calls.filter(([c, a]) => ghIs("user/orgs")(c, a)).length, 1, "budgets are looked up at most hourly");
});

test("Copilot ignores a budgets answer of null or {} and still finds the budget from the next place", async () => {
  skew += 2 * HOUR;
  setUsage(COPILOT); asLogin();
  answers.push(
    [ghIs("copilot_internal"), fail("404")], [ghIs("ai_credit/usage"), ok(JSON.stringify({ usageItems: [{ netAmount: 2 }] }))],
    [ghIs("user/orgs"), ok(JSON.stringify([{ login: "nullish" }, { login: "bare" }, { login: "real" }]))],
    [(c, a) => c === "gh" && a.includes("graphql"), ok(JSON.stringify({ data: null }))],
    [ghIs("/organizations/nullish/"), ok("null")], [ghIs("/organizations/bare/"), ok("{}")],
    [ghIs("/organizations/real/"), ok(JSON.stringify({ budgets: [{ budget_type: "ProductPricing", budget_product_sku: "copilot", budget_scope: "organization", budget_amount: 40 }] }))]);
  await st.refreshUsage(true);
  assert.equal(S.usage[0].budget, 40);
  assert.match(S.usage[0].budgetFrom, /org real/);
});

test("Copilot reports why there is no budget, takes a pinned one, and shrugs off failing reports", async () => {
  skew += 2 * HOUR;
  setUsage([{ name: "A", provider: "github-copilot-billing" }]); asLogin();
  answers.push([ghIs("copilot_internal"), fail("404")], [ghIs("billing"), fail("403")], [ghIs("user/orgs"), fail("nope")],
    [(c, a) => c === "gh" && a.includes("graphql"), fail("scope")]);
  await st.refreshUsage(true);
  assert.equal(S.usage[0].spend, 0, "no report at all counts as nothing spent");
  assert.equal(S.usage[0].budget, null);
  assert.match(S.usage[0].budgetNote, /no budgets API for personal accounts/);
  skew += 2 * HOUR;
  answers.length = 0; asLogin();
  answers.push([ghIs("copilot_internal"), ok("[]")], [ghIs("ai_credit/usage"), ok(JSON.stringify({ usageItems: [{ netAmount: 3 }] }))], [ghIs("user/orgs"), ok(JSON.stringify([{ login: "o1" }, { login: "o2" }]))],
    [(c, a) => c === "gh" && a.includes("graphql"), ok(JSON.stringify({ data: null }))], [ghIs("/organizations/"), fail("403")]);
  await st.refreshUsage(true);
  assert.match(S.usage[0].budgetNote, /in your 2 orgs and enterprises \(budgets need admin or billing-manager access\)/);
  skew += 2 * HOUR;
  answers.length = 0; asLogin();
  answers.push([ghIs("user/orgs"), ok("[{\"login\":\"solo\"}]")], [ghIs("/organizations/solo/"), ok("[]")], [(c, a) => c === "gh" && a.includes("graphql"), ok(JSON.stringify({ data: { viewer: { enterprises: { nodes: [] } } } }))]);
  await st.refreshUsage(true);
  assert.match(S.usage[0].budgetNote, /in your 1 org and enterprises$/);
  setUsage([{ name: "P", provider: "github-copilot-billing", budget: 12 }]);
  await st.refreshUsage(true);
  assert.deepEqual([S.usage[0].budget, S.usage[0].budgetFrom], [12, "budget for director/config.json"]);
});

test("a Claude meter without data names its own identity's status line heartbeat", async () => {
  S.config = { ...st.cfg(), identities: [{ key: "w", name: "Work", configDir: "/cfg" }], usage: [] };
  files.set(`${dir}/usage/claude-statusline-w.json`, JSON.stringify({ at: realNow(), version: "9" }));
  answers.push([(c, a) => a[1] === "-c", ok("")]);
  await st.refreshUsage(true);
  assert.match(S.usage[0].hint, /last ran the status line .* \(v9\) but sent no plan usage/);
  files.set(`${dir}/usage/claude-statusline-w.json`, JSON.stringify({ at: realNow(), rate_limits: {} }));
  await st.refreshUsage(true);
  assert.equal(S.usage[0].hint, null, "a heartbeat with plan usage has nothing to explain");
  files.set(`${dir}/usage/claude-statusline-w.json`, "{");
  await st.refreshUsage(true);
  assert.match(S.usage[0].hint, /for this identity yet/);
});

const tickLoops = async (setup) => {
  const timers = [], tasks = [];
  const cx = { spawn(f) { const p = Promise.resolve().then(() => f(cx)); tasks.push(p); return p; }, notify() {}, timer: { every: (ms, f) => timers.push([ms, f]) } };
  S.loopsStarted = false;
  files.set(`${dir}/config.json`, JSON.stringify({ repos: [] }));
  setup?.();
  st.startLoops(cx);
  await Promise.all(tasks.splice(0));
  const tick = timers.find(([ms]) => ms === 5000)[1];
  return async () => { S.last = {}; tick(cx); await Promise.all(tasks.splice(0)); };
};

test("history records an agent once it has been gone for two passes, with its screen, and survives a failing write", async () => {
  await withChecking(async () => {
    const space = { id: "s1", name: "work", branch: "task/7-x", folder: "/f", machine: null };
    const set = () => {
      H.sessionData.spaces = [space];
      H.sessionData.agents = [{ address: "t1", space: "s1", program: { name: "claude", key: "claude" }, space_name: "work" }, { address: "auto", space: "s1", program: { name: "codex" } }, { address: "away", space: "s2", app: "tool" }];
      H.sessionData.terminals = [{ address: "t1", started_ms: 5, argv: ["claude"], cwd: "/w", report: { msg: "doing" } }, { address: "auto", labels: { "director.automation": "nightly" } }];
    };
    globalThis.__machines = [{ name: null, layout: "ready" }, { name: "off", layout: "unavailable" }];
    const tick = await tickLoops(set);
    await tick();
    assert.deepEqual(Object.keys(S.watch).sort(), ["away", "t1"], "automation runs are not History");
    S.watch.away.machine = "off";
    H.sessionData.agents = [];
    H.sessionData.terminals = [{ address: "t1", finished_ms: 99, exit_code: 2 }];
    answers.push([(c) => Array.isArray(c) && c[0] === "read", ok("bye\n")]);
    await tick();
    assert.equal(S.history.length, 0, "one missed pass is a blip");
    await tick();
    assert.equal(S.history.length, 1);
    assert.deepEqual([S.history[0].exit, S.history[0].ended, S.history[0].screen, S.history[0].branch, S.history[0].repo], [2, 99, "bye\n", "task/7-x", null]);
    assert.ok(S.watch.away, "an agent on an unreachable machine is kept");
    assert.ok(files.get(`${dir}/history.json`));
    // a failing write rereads the file for the next try
    S.watch.t9 = { address: "t9", started: 1, missed: 1 };
    globalThis.__write = async () => { throw new Error("disk"); };
    answers.length = 0;
    await tick();
    assert.equal(S.history.length, 2);
    assert.equal(S.histText, files.get(`${dir}/history.json`));
  });
});

test("snapshots: a saved file is read once, today is recorded with first-seen statuses, and a failure forgets it", async () => {
  await withChecking(async () => {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 3 } }] }));
    await st.loadConfig();
    const proj = { id: "P", title: "T", url: "u", fields: {}, status: null, iteration: null, repoName: "o/a", fetchedAt: 1, fullAt: 1, items: [] };
    files.set(`${dir}/snapshots/o_3.json`, JSON.stringify({ days: [{ date: "2000-01-01", counts: {}, points: {} }], firstSeen: { x: { Todo: 5 } } }));
    assert.equal(st.snapshotsOf("o/3"), null);
    await st.ensureSnapshots("o/3");
    assert.equal(st.snapshotsOf("o/3").days.length, 1);
    files.set(`${dir}/snapshots/bad.json`, "{");
    await st.ensureSnapshots("bad");
    assert.equal(st.snapshotsOf("bad"), null, "an unreadable file is ignored");
    const reply = (items) => ({ data: { repositoryOwner: { projectV2: { id: "P", title: "T", url: "u", fields: { nodes: [{ name: "Status", options: [] }] }, items: { pageInfo: { hasNextPage: false }, nodes: items } } } } });
    const node = (n, status, est) => ({ id: `n${n}`, fieldValues: { nodes: [{ field: { name: "Status" }, name: status, updatedAt: "2026-01-01T00:00:00Z" }, ...(est ? [{ field: { name: "Estimate" }, number: est }] : [])] },
      content: { __typename: "Issue", number: n, title: "t", url: "u", state: "OPEN", createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-01T00:00:00Z", repository: { nameWithOwner: "o/a" } } });
    answers.push([ghIs("projectV2(number"), ok(JSON.stringify(reply([node(1, "Todo", 2), node(2, "Todo"), node({}, null)].map((n, i) => i === 2 ? { ...n, fieldValues: { nodes: [] } } : n))))]);
    await st.refreshGithub(true);
    const snap = st.snapshotsOf("o/3");
    const today = snap.days.at(-1);
    assert.deepEqual([today.counts.Todo, today.points.Todo], [2, 2]);
    assert.ok(snap.firstSeen.n1.Todo > 0);
    assert.equal(proj.items.length, 0);
    globalThis.__write = async () => { throw new Error("full"); };
    await st.refreshGithub(true);
    assert.equal(st.snapshotsOf("o/3"), null, "a failed save forgets the snapshot so it is reread");
  });
});

test("an incremental project read that changed nothing keeps its version, and one past the page cap stops", async () => {
  await withChecking(async () => {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 4 } }] }));
    await st.loadConfig();
    let pages = 0;
    const reply = (items, next) => ok(JSON.stringify({ data: { repositoryOwner: { projectV2: { id: "P", title: "T", url: "u", fields: { nodes: [] }, items: { pageInfo: { hasNextPage: next, endCursor: "c" }, nodes: items } } } } }));
    answers.push([ghIs("projectV2(number"), () => { pages += 1; return reply([], true); }]);
    await st.refreshGithub(true);
    assert.equal(pages, 40, "pages are capped");
    answers.length = 0;
    answers.push([ghIs("projectV2(number"), reply([], false)]);
    const before = S.projects["o/4"].ver ?? 0;
    await st.refreshGithub(true);
    assert.equal(S.projects["o/4"].ver ?? 0, before, "nothing changed, so the version stays");
  });
});

test("loadPr and loadSpec ignore incomplete or fresh requests, keep a PR whose comments failed, and report errors", async () => {
  await st.loadPr({ repo: null, branch: "b" });
  await st.loadPr({ repo: "o/a", branch: null });
  assert.deepEqual(S.prs, {});
  answers.push([ghIs("pr view"), ok(JSON.stringify({ number: 4, title: "t" }))], [ghIs("pulls/4/comments"), fail("rate limited")]);
  await st.loadPr({ repo: "o/a", branch: "b" });
  assert.match(S.prs["o/a@b"].commentsError, /rate limited/);
  assert.equal(st.prOf({ repo: "o/a", branch: "b" }).pr.number, 4);
  const n = calls.length;
  await st.loadPr({ repo: "o/a", branch: "b" });
  assert.equal(calls.length, n, "a fresh read is not repeated");
  assert.equal(st.prOf({ repo: "x", branch: "y" }), null);
  await st.loadSpec(null, 1);
  await st.loadSpec("o/a", 0);
  assert.deepEqual(S.specs, {});
  answers.length = 0;
  answers.push([ghIs("issue view"), fail("gone")]);
  await st.loadSpec("o/a", 3);
  assert.match(st.specOf("o/a", 3).error, /gone/);
  assert.equal(st.specOf("o/a", 9), null);
});

test("findPR looks through every repository's merged PRs", () => {
  S.mergedPRs = { "o/a": [{ repo: "o/a", number: 1 }], "o/b": [{ repo: "o/b", number: 1 }, { repo: "o/b", number: 2 }] };
  assert.equal(st.findPR("o/b", 2).number, 2);
  assert.equal(st.findPR("o/a", 2), null);
  S.mergedPRs = {};
});

test("a sync that throws is logged to sync.log and rethrown", async () => {
  await withChecking(async () => {
    files.set(`${dir}/config.json`, JSON.stringify({ repos: [{ repo: "o/a", project: { owner: "o", number: 5 } }] }));
    await st.loadConfig();
    const real = st.GH.syncAll;
    st.GH.syncAll = async () => { throw new Error("sync exploded"); };
    try {
      await assert.rejects(st.refreshGithub(true), /sync exploded/);
      assert.ok(calls.some((c) => c[0] === "sh" && /sync exploded/.test(c[1][3] ?? "")));
    } finally { st.GH.syncAll = real; }
  });
});
