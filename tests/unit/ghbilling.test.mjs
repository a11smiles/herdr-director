// Tests for lib/ghbilling.js: GitHub's billed usage per organization. Run: node tests/unit/ghbilling.test.mjs
import assert from "node:assert/strict";
import { createBilling, compactItem, githubCost, monthsUpTo, MONTHS_BACK, CURRENT_EVERY } from "../../mods/director/lib/ghbilling.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack.split("\n").slice(0, 3).join("\n     ")}`); } }
const NOW = Date.parse("2026-11-20T12:00:00Z");
const item = (date, product, sku, repo, net, qty = 1) => ({ date, product, sku, repositoryName: repo, quantity: qty, unitType: "Minutes", netAmount: net, grossAmount: net });

function fake(responses) {
  const calls = [], files = {};
  const B = createBilling({
    gh: async (args) => { const p = args[args.length - 1]; calls.push(p); const r = responses(p); if (r instanceof Error) throw r; return JSON.stringify(r); },
    readTextFile: async (p) => files[p] ?? null, writeTextFile: async (p, t) => { files[p] = t; return null; }, dir: () => "/c",
  });
  return { B, calls, files };
}
const orgResponses = (p) => {
  if (p === "users/acme") return { type: "Organization" };
  if (p === "users/me") return { type: "User" };
  const m = /year=(\d+)&month=(\d+)/.exec(p);
  if (m && m[1] === "2026" && m[2] === "11") return { usageItems: [item("2026-11-02T00:00:00Z", "actions", "Actions Linux", "app", 10), item("2026-11-03T00:00:00Z", "ghas", "Code Security", "", 21)] };
  if (m && m[1] === "2026" && m[2] === "10") return { usageItems: [item("2026-10-15T00:00:00Z", "code_quality", "Code Quality AI Credits", "app", 5)] };
  return { usageItems: [] };
};

await test("an organization's last 13 months are read once; a personal account is skipped (its Actions and Copilot are free)", async () => {
  const { B, calls } = fake(orgResponses);
  await B.syncAll(["acme", "me"], NOW);
  assert.equal(calls.filter((c) => c.startsWith("organizations/acme")).length, MONTHS_BACK);
  assert.ok(!calls.some((c) => c.startsWith("organizations/me")), "no billing read for the user");
  assert.equal(B.owner("me").kind, "user");
  assert.equal(B.items(["acme", "me"]).length, 3);
});

await test("later syncs read only the current month, every 6 hours", async () => {
  const { B, calls } = fake(orgResponses);
  await B.syncAll(["acme"], NOW);
  // Nov 20: October settled long ago (more than 5 days into November), so only November is due.
  calls.length = 0;
  await B.syncAll(["acme"], NOW + 3600000);
  assert.equal(calls.length, 0, "nothing due within 6 hours");
  await B.syncAll(["acme"], NOW + CURRENT_EVERY);
  assert.deepEqual(calls, ["organizations/acme/settings/billing/usage?year=2026&month=11"]);
});

await test("early in a month, last month is read again until it settles", async () => {
  const early = Date.parse("2026-11-02T12:00:00Z");
  const { B, calls } = fake(orgResponses);
  await B.syncAll(["acme"], early);
  calls.length = 0;
  await B.syncAll(["acme"], early + CURRENT_EVERY);
  assert.deepEqual(calls.sort(), ["organizations/acme/settings/billing/usage?year=2026&month=10", "organizations/acme/settings/billing/usage?year=2026&month=11"]);
});

await test("a failure is kept with its reason and retried later, and listeners hear only real changes", async () => {
  let deny = true;
  const { B } = fake((p) => (deny && p.startsWith("organizations/") ? new Error("HTTP 403: Must be an organization owner or billing manager") : orgResponses(p)));
  let heard = 0;
  B.onChanged(() => heard++);
  await B.syncAll(["acme"], NOW);
  assert.match(B.owner("acme").error, /billing manager/);
  assert.equal(heard, 1);
  deny = false;
  await B.syncAll(["acme"], NOW + 60000);
  assert.ok(B.owner("acme").error, "not retried at once");
  await B.syncAll(["acme"], NOW + CURRENT_EVERY);
  assert.equal(B.owner("acme").error, null);
  const n = heard;
  await B.syncAll(["acme"], NOW + 2 * CURRENT_EVERY); // same report again
  assert.equal(heard, n, "unchanged report: nobody told");
});

await test("a restart loads the saved report with no network, and tells the listeners", async () => {
  const a = fake(orgResponses);
  await a.B.syncAll(["acme"], NOW);
  const calls = [];
  const B2 = createBilling({ gh: async (args) => { calls.push(args); return "{}"; }, readTextFile: async (p) => a.files[p] ?? null, writeTextFile: async () => null, dir: () => "/c" });
  let heard = 0;
  B2.onChanged(() => heard++);
  await B2.loadAll(["acme"]);
  assert.equal(calls.length, 0);
  assert.equal(heard, 1);
  assert.equal(B2.items(["acme"]).length, 3);
});

await test("githubCost: lines inside the period, for watched repositories and organization-wide lines only", () => {
  const items = [
    { at: Date.parse("2026-11-02"), product: "actions", repo: "app", net: 10 },
    { at: Date.parse("2026-11-03"), product: "ghas", repo: "", net: 21 },
    { at: Date.parse("2026-11-04"), product: "actions", repo: "other-repo", net: 99 },
    { at: Date.parse("2026-10-15"), product: "code_quality", repo: "app", net: 5 },
  ];
  const c = githubCost(items, ["app"], Date.parse("2026-11-01"), Date.parse("2026-12-01"));
  assert.equal(c.total, 31);
  assert.deepEqual(c.byProduct, { Actions: 10, "Advanced Security": 21 });
});

await test("monthsUpTo: 13 months ending this one, across a year boundary", () => {
  const m = monthsUpTo(Date.parse("2026-02-10T00:00:00Z"));
  assert.equal(m.length, 13);
  assert.equal(m[0].key, "2025-02"); assert.equal(m[12].key, "2026-02");
});

await test("compactItem fills missing fields; githubCost skips zero-cost lines, tolerates no items and unknown products", () => {
  assert.deepEqual(compactItem({}), { at: 0, product: "", sku: "", repo: "", qty: 0, unit: "", net: 0, gross: 0 });
  const items = [{ at: 5, product: "mystery", repo: "", net: 2 }, { at: 6, product: "actions", repo: "", net: 0 }];
  assert.deepEqual(githubCost(items, [], 0, 10), { total: 2, byProduct: { mystery: 2 }, orgWide: 2 });
  assert.deepEqual(githubCost(undefined, [], 0, 10), { total: 0, byProduct: {}, orgWide: 0 });
  assert.equal(githubCost(items, [], 10, 20).total, 0, "the period end is exclusive");
});

await test("a saved report of another schema or owner is ignored, an unreadable file starts empty, a write failure is tolerated", async () => {
  const mk = (read, write = async () => null) => createBilling({ gh: async () => JSON.stringify({ type: "User" }), readTextFile: read, writeTextFile: write, dir: () => "/c" });
  const wrongOwner = mk(async () => JSON.stringify({ schemaVersion: 1, owner: "someone-else", kind: "org", months: {}, syncedAt: 1 }));
  assert.equal((await wrongOwner.load("acme")).kind, null);
  const broken = mk(async () => { throw new Error("EIO"); });
  assert.equal((await broken.load("acme")).syncedAt, 0);
  const failing = mk(async () => null, async () => { throw new Error("disk full"); });
  assert.equal((await failing.syncAll(["acme"], NOW)).acme.kind, "user", "the sync result stands though saving failed");
});

await test("months that fell out of the window are dropped, overlapping runs are refused, and a throwing listener does not stop the others", async () => {
  const { B, files } = fake(orgResponses);
  await B.syncAll(["acme"], NOW);
  const doc = B.owner("acme");
  doc.months["2020-01"] = { at: 1, final: true, items: [] };
  const heard = [];
  B.onChanged(() => { throw new Error("listener bug"); });
  const off = B.onChanged((o) => heard.push(o));
  const running = B.syncAll(["acme"], NOW + CURRENT_EVERY);
  assert.equal(await B.syncAll(["acme"], NOW + CURRENT_EVERY), null, "a second run while busy is refused");
  await running;
  assert.equal(doc.months["2020-01"], undefined);
  assert.deepEqual(heard, ["acme"]);
  off();
  assert.equal(B.items(["nobody"]).length, 0);
  assert.ok(files["/c/acme.json"]);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
