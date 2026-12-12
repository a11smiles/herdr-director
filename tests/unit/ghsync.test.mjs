// Tests for lib/ghsync.js: the shared GitHub snapshot. Run: node tests/unit/ghsync.test.mjs
import assert from "node:assert/strict";
import { createSync, mergedSince, dependencyEdges, BACKFILL_DAYS, FULL_EVERY } from "../../mods/director/lib/ghsync.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack.split("\n").slice(0, 3).join("\n     ")}`); } }
const DAY = 86400000, NOW = Date.UTC(2026, 10, 20, 12);
const pr = (n, o = {}) => ({ number: n, title: `PR ${n}`, url: `u/${n}`, state: "MERGED", createdAt: "2026-11-01T00:00:00Z", mergedAt: "2026-11-02T00:00:00Z", updatedAt: "2026-11-02T00:00:00Z", ...o });
const issue = (n, o = {}) => ({ number: n, title: `Issue ${n}`, state: "OPEN", createdAt: "2026-11-01T00:00:00Z", updatedAt: "2026-11-01T00:00:00Z", blockedBy: { nodes: [] }, ...o });

/** A fake GitHub: answers each aliased search from `data` by matching its query, pages of `page` nodes. */
function fakeGitHub({ prs = [], issues = [], page = 2 } = {}) {
  const calls = [];
  const files = {}, writes = [];
  const pick = (query) => {
    const isPr = query.includes("is:pr"), list = isPr ? prs : issues;
    const upd = /updated:>=(\S+)/.exec(query), updR = /updated:(\S+Z)\.\.(\S+Z)/.exec(query), created = /created:(\S+)\.\.(\S+)/.exec(query);
    return list.filter((n) => (!/is:open/.test(query) || n.state === "OPEN")
      && (!upd || Date.parse(n.updatedAt) >= Date.parse(upd[1]))
      && (!updR || (Date.parse(n.updatedAt) >= Date.parse(updR[1]) && Date.parse(n.updatedAt) <= Date.parse(updR[2])))
      && (!created || (n.createdAt.slice(0, 10) >= created[1] && n.createdAt.slice(0, 10) <= created[2])));
  };
  const graphql = async (query) => {
    calls.push(query);
    const out = {};
    for (const m of query.matchAll(/(\w+): search\(type: ISSUE, first: \d+, query: "([^"]*)"(?:, after: "(\d+)")?\)/g)) {
      const all = pick(m[2]), start = Number(m[3] ?? 0);
      out[m[1]] = { pageInfo: { hasNextPage: start + page < all.length, endCursor: String(start + page) }, nodes: all.slice(start, start + page) };
    }
    if (/issueTypes/.test(query)) out.repository = { issueTypes: { nodes: [{ name: "Bug", color: "RED" }] } };
    return out;
  };
  const deps = {
    graphql, dir: () => "/cache",
    exec: async () => ({ code: 0, stdout: JSON.stringify({ items: [{ sha: "abc1234", commit: { message: "Revert \"x (#5)\"", committer: { date: "2026-11-10T00:00:00Z" } }, html_url: "c" }] }) }),
    readTextFile: async (p) => files[p] ?? null,
    writeTextFile: async (p, text) => { files[p] = text; writes.push(p); return null; },
  };
  return { deps, calls, files, writes, prs, issues };
}

await test("first sync backfills every page of PRs and issues, plus types and reverts, and saves", async () => {
  const gh = fakeGitHub({ prs: [pr(1), pr(2), pr(3)], issues: [issue(10), issue(11, { state: "CLOSED" })] });
  const s = createSync(gh.deps);
  const r = await s.syncRepo("o/r", NOW);
  assert.equal(r.full, true);
  assert.deepEqual(s.prs("o/r").map((p) => p.number).sort(), [1, 2, 3], "all pages read");
  assert.deepEqual(s.issues("o/r").map((i) => i.number).sort(), [10, 11]);
  assert.equal(s.snapshot("o/r").types.Bug, "RED");
  assert.equal(s.snapshot("o/r").reverts[0].sha, "abc1234");
  assert.ok(gh.files["/cache/o__r.json"], "saved to disk");
});

await test("the next sync asks only for what changed since the last one, and merges it", async () => {
  const gh = fakeGitHub({ prs: [pr(1), pr(2)], issues: [issue(10)] });
  const s = createSync(gh.deps);
  await s.syncRepo("o/r", NOW);
  gh.calls.length = 0;
  gh.prs[0] = pr(1, { title: "renamed", updatedAt: "2026-11-20T12:05:00Z" });   // changed after the first sync
  gh.prs.push(pr(3, { createdAt: "2026-11-20T12:06:00Z", updatedAt: "2026-11-20T12:06:00Z" }));
  const r = await s.syncRepo("o/r", NOW + 2 * 60000);
  assert.equal(r.full, false);
  assert.equal(r.changed, 2);
  assert.ok(gh.calls.every((c) => !/created:/.test(c) && !/is:open/.test(c)), "no backfill queries");
  assert.ok(gh.calls.some((c) => /updated:>=2026-11-20T11:59:00Z/.test(c)), "since the last sync, minus a minute");
  assert.equal(s.snapshot("o/r").prs[1].title, "renamed");
  assert.equal(s.prs("o/r").length, 3);
});

await test("a restart resumes from the saved snapshot without a full read", async () => {
  const gh = fakeGitHub({ prs: [pr(1)], issues: [] });
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const again = createSync(gh.deps);          // a new process, same disk
  gh.calls.length = 0;
  const r = await again.syncRepo("o/r", NOW + 60000);
  assert.equal(r.full, false);
  assert.equal(again.prs("o/r").length, 1, "loaded from disk");
});

await test("a full read runs again after FULL_EVERY", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  const s = createSync(gh.deps);
  await s.syncRepo("o/r", NOW);
  assert.equal((await s.syncRepo("o/r", NOW + FULL_EVERY)).full, true);
});

await test("backfill splits the window so no query passes search's 1,000-result cap", async () => {
  const gh = fakeGitHub({});
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const windows = [...gh.calls.join("\n").matchAll(/created:(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})/g)].map((m) => (Date.parse(m[2]) - Date.parse(m[1])) / DAY);
  assert.ok(windows.length >= Math.ceil(BACKFILL_DAYS / 30), `${windows.length} windows`);
  assert.ok(windows.every((d) => d <= 30));
});

await test("listeners hear about changed repositories only", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  const s = createSync(gh.deps), heard = [];
  s.onSynced((repo) => heard.push(repo));
  await s.syncRepo("o/r", NOW);                 // full: heard
  await s.syncRepo("o/r", NOW + 60000);         // nothing changed: silent
  assert.deepEqual(heard, ["o/r"]);
});

await test("syncAll never runs two syncs at once", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  const s = createSync(gh.deps);
  const [a, b] = await Promise.all([s.syncAll(["o/r"], NOW), s.syncAll(["o/r"], NOW)]);
  assert.ok(a && b === null, "the second call returns at once");
});

await test("selectors: merged PRs since a time, and open dependency edges", () => {
  const merged = mergedSince([pr(1, { mergedAt: "2026-11-10T00:00:00Z" }), pr(2, { mergedAt: "2026-08-01T00:00:00Z" }), pr(3, { mergedAt: null })], "o/r", Date.parse("2026-09-01"));
  assert.deepEqual(merged.map((p) => p.number), [1]);
  const edges = dependencyEdges([issue(10, { blockedBy: { nodes: [{ number: 9, state: "OPEN", repository: { nameWithOwner: "o/r" } }, { number: 8, state: "CLOSED" }] } }),
    issue(11, { state: "CLOSED", blockedBy: { nodes: [{ number: 9, state: "OPEN" }] } })], "o/r");
  assert.deepEqual(edges, [["o/r#9", "o/r#10"]]);
});

await test("reopened after 5 days: catches up on everything changed meanwhile, in one-day windows, with no full read", async () => {
  const gh = fakeGitHub({ prs: [pr(1)], issues: [issue(10)] });
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const later = NOW + 5 * DAY, s = createSync(gh.deps);   // Director closed, then reopened 5 days later
  gh.calls.length = 0;
  gh.prs.push(pr(2, { createdAt: "2026-11-22T00:00:00Z", updatedAt: "2026-11-22T09:00:00Z" }));
  gh.issues[0] = issue(10, { state: "CLOSED", updatedAt: "2026-11-24T15:00:00Z" });
  const r = await s.syncRepo("o/r", later);
  assert.equal(r.full, false, "a gap of days is caught up incrementally");
  assert.deepEqual(s.prs("o/r").map((p) => p.number).sort(), [1, 2]);
  assert.equal(s.snapshot("o/r").issues[10].state, "CLOSED");
  const ranges = gh.calls.join("\n").match(/updated:\S+\.\.\S+Z/g) ?? [];
  assert.ok(ranges.length >= 10, `one-day windows for issues and PRs (${ranges.length})`);
});

await test("loadAll shows the saved data at once, without touching the network", async () => {
  const gh = fakeGitHub({ prs: [pr(1), pr(2)] });
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const s = createSync(gh.deps), heard = [];
  s.onSynced((r) => heard.push(r));
  gh.calls.length = 0;
  assert.deepEqual(await s.loadAll(["o/r", "o/none"]), ["o/r"]);
  assert.equal(s.prs("o/r").length, 2); assert.equal(gh.calls.length, 0, "no GitHub calls"); assert.deepEqual(heard, ["o/r"]);
});

await test("compaction keeps what the views read and drops the rest", async () => {
  const { compactPr, compactIssue } = await import("../../mods/director/lib/ghsync.js");
  const long = "x".repeat(9000) + "\n<!-- pr-metadata:\n{}\n-->";
  const p = compactPr({ number: 1, title: "Task", body: long, comments: { nodes: [{ body: "LGTM" }, { body: "Not Ready: tests fail " + "y".repeat(900) }] },
    closingIssuesReferences: { nodes: [{ number: 9, comments: { nodes: [{ body: "<!-- review-verdict head=abc verdict=Ready -->" }, { body: "thanks" }] } }] } });
  assert.ok(p.body.length < 4200 && p.body.endsWith("-->"), "start of body + metadata block");
  assert.equal(p.comments.nodes.length, 1); assert.ok(p.comments.nodes[0].body.length <= 400);
  assert.equal(p.closingIssuesReferences.nodes[0].comments.nodes.length, 1);
  const train = compactPr({ number: 2, title: "[train] 2026-11-20-1330", body: long, comments: { nodes: [] }, closingIssuesReferences: { nodes: [] } });
  assert.equal(train.body, long, "train PRs keep the whole body");
  assert.equal(compactIssue({ number: 3, body: "big", issueType: { name: "Task" }, labels: { nodes: [] } }).body, null);
  assert.equal(compactIssue({ number: 4, body: "Caused by #1", issueType: { name: "Bug" }, labels: { nodes: [] } }).body, "Caused by #1");
});

await test("a long body whose metadata block starts before the cut keeps one whole block, not a cut-off copy too", async () => {
  const { compactPr } = await import("../../mods/director/lib/ghsync.js");
  const block = "<!-- pr-metadata:\n" + JSON.stringify({ schemaVersion: 1, note: "z".repeat(3000) }, null, 2) + "\n-->";
  const body = "x".repeat(2030) + "\n" + block + "\n\n";   // like #2800: the block begins at 2030 and runs past 4000
  const p = compactPr({ number: 5, title: "Task", body, comments: { nodes: [] }, closingIssuesReferences: { nodes: [] } });
  assert.equal(p.body.split("<!-- pr-metadata:").length, 2, "exactly one opening marker");
  const { parseBlock } = await import("../../mods/director/lib/roi-math.js");
  assert.equal(parseBlock(p.body, "pr-metadata")?.schemaVersion, 1);
});

await test("memory: the sync keeps no text copy of a snapshot (the parsed snapshot is all it holds)", async () => {
  const gh = fakeGitHub({ prs: [pr(1)], issues: [issue(2)] });
  const s = createSync(gh.deps);
  await s.syncAll(["o/r"], NOW);
  const s2 = createSync(gh.deps);   // a restart: loads the saved file
  await s2.load("o/r");
  await s2.syncAll(["o/r"], NOW + 60000);
  for (const x of [s, s2]) assert.equal(Object.values(x.G).some((v) => v && typeof v === "object" && Object.values(v).some((t) => typeof t === "string" && t.length > 100)), false, "no saved text kept");
});

await test("memory: a sync that changed nothing doesn't rewrite the snapshot; one that changed something does", async () => {
  const gh = fakeGitHub({ prs: [pr(1)], issues: [issue(2)] });
  const s = createSync(gh.deps);
  await s.syncAll(["o/r"], NOW);
  assert.equal(gh.writes.length, 1, "the first (full) read is saved");
  await s.syncAll(["o/r"], NOW + 2 * 60000);
  await s.syncAll(["o/r"], NOW + 4 * 60000);
  assert.equal(gh.writes.length, 1, "nothing changed: not written again");
  gh.prs.push(pr(3, { updatedAt: new Date(NOW + 5 * 60000).toISOString() }));
  await s.syncAll(["o/r"], NOW + 6 * 60000);
  assert.equal(gh.writes.length, 2, "a changed PR is saved");
});

await test("memory: an unchanged snapshot is still saved now and then, so a restart resumes from near now", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  const s = createSync(gh.deps);
  await s.syncAll(["o/r"], NOW);
  await s.syncAll(["o/r"], NOW + 31 * 60000);
  assert.equal(gh.writes.length, 2, "saved again after half an hour with no changes");
  assert.equal(JSON.parse(gh.files["/cache/o__r.json"]).syncedAt, NOW + 31 * 60000);
});

await test("memory: many sync cycles over unchanged data retain exactly what the first one did (no growth in the module's own state)", async () => {
  const gh = fakeGitHub({ prs: [pr(1), pr(2, { state: "OPEN", mergedAt: null })], issues: [issue(3), issue(4), issue(5)] });
  const s = createSync(gh.deps);
  let heard = 0;
  s.onSynced(() => heard++);
  const footprint = () => {
    const snap = s.G.repos["o/r"];
    return JSON.stringify({
      repos: Object.keys(s.G.repos), savedAt: Object.keys(s.G.savedAt), listeners: s.G.listeners.size, gKeys: Object.keys(s.G).sort(),
      snapKeys: Object.keys(snap).sort(), prs: Object.keys(snap.prs), issues: Object.keys(snap.issues), types: snap.types, reverts: snap.reverts.length,
      bytes: JSON.stringify({ ...snap, syncedAt: 0, fullAt: 0, typesAt: 0, revertsAt: 0, since: 0 }).length,
    });
  };
  await s.syncAll(["o/r"], NOW);
  const first = footprint(), held = s.G.repos["o/r"];
  const afterFirst = heard;
  for (let i = 1; i <= 120; i++) await s.syncAll(["o/r"], NOW + i * 2 * 60000);             // four hours of two-minute syncs
  assert.equal(footprint(), first, "after 120 incremental syncs");
  const wideStep = 8 * 3600000;
  for (let i = 1; i <= 30; i++) await s.syncAll(["o/r"], NOW + 4 * 3600000 + i * wideStep);     // ten days, so the weekly full re-read runs too
  assert.equal(footprint(), first, "after a weekly full re-read as well");
  assert.equal(s.G.repos["o/r"], held, "the same snapshot object is updated in place, never copied alongside");
  assert.equal(s.G.busy, false);
  assert.ok(heard > afterFirst, "the weekly full re-read told the listeners again");
  assert.equal(s.G.repos["o/r"].lastError ?? null, null);
});

await test("a snapshot that can't be saved is an error for that repository, not silence", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  gh.deps.writeTextFile = async () => { throw new Error("out of memory"); };
  const s = createSync(gh.deps);
  const out = await s.syncAll(["o/r"], NOW);
  assert.match(out["o/r"].error ?? "", /out of memory/);
});

await test("a failed save is retried by the next sync, which also tells the listeners about the change", async () => {
  const gh = fakeGitHub({ prs: [pr(1)], issues: [] });
  let failing = false;
  const write = gh.deps.writeTextFile;
  gh.deps.writeTextFile = async (p, t) => { if (failing) throw new Error("ENOSPC"); return write(p, t); };
  const s = createSync(gh.deps);
  const heard = [];
  s.onSynced((r) => heard.push(r));
  await s.syncAll(["o/r"], NOW);                                   // full read, saved
  heard.length = 0;
  gh.prs[0] = pr(1, { title: "renamed", updatedAt: "2026-11-20T12:05:00Z" });
  failing = true;                                                  // the save fails, and so does the error path's own save
  const bad = await s.syncAll(["o/r"], NOW + 2 * 60000);
  assert.match(bad["o/r"].error, /ENOSPC/);
  assert.equal(JSON.parse(gh.files["/cache/o__r.json"]).prs[1].title, "PR 1", "disk still has the old data");
  assert.deepEqual(heard, [], "nobody was told while it was unsaved");
  failing = false;
  const next = await s.syncAll(["o/r"], NOW + 4 * 60000);          // nothing new on GitHub
  assert.equal(next["o/r"].error, undefined);
  assert.equal(JSON.parse(gh.files["/cache/o__r.json"]).prs[1].title, "renamed", "the retry saved the change");
  assert.deepEqual(heard, ["o/r"], "listeners told once, after the save");
  await s.syncAll(["o/r"], NOW + 6 * 60000);
  assert.deepEqual(heard, ["o/r"], "and not again once reconciled");
});

await test("concurrent loads of one repository share one snapshot object", async () => {
  const gh = fakeGitHub({ prs: [pr(1)] });
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const s = createSync(gh.deps);
  const [a, b] = await Promise.all([s.load("o/r"), s.load("o/r")]);
  assert.equal(a, b);
  assert.equal(s.G.repos["o/r"], a);
});

await test("loadAll during a running syncAll does not replace the snapshot being synced", async () => {
  const gh = fakeGitHub({ prs: [pr(1), pr(2)] });
  await createSync(gh.deps).syncRepo("o/r", NOW);
  const s = createSync(gh.deps);
  gh.prs.push(pr(3, { createdAt: "2026-11-20T12:06:00Z", updatedAt: "2026-11-20T12:06:00Z" }));
  const running = s.syncAll(["o/r"], NOW + 2 * 60000);
  const loaded = await s.loadAll(["o/r"]);
  assert.deepEqual(loaded, [], "skipped while a sync is running");
  await running;
  assert.deepEqual(s.prs("o/r").map((p) => p.number).sort(), [1, 2, 3], "the synced snapshot is the one views read");
  assert.equal(JSON.parse(gh.files["/cache/o__r.json"]).prs[3].number, 3);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
