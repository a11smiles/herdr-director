// Branch coverage for lib/models.js: the cache, the four builders, and the fact derivation they share.
// Needs the app's services stubbed. Run: node --import ./tests/unit/stubs/register.mjs tests/unit/models-branches.test.mjs
import assert from "node:assert/strict";
import { T, S } from "./stubs/stub-store.mjs";
import * as M from "../../mods/director/lib/models.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.stack ?? e.message}`); } }
const DAY = 86400000;
const NOW = Date.now();
const day = (ms) => new Date(ms).toISOString().slice(0, 10);
T.cfg = { repos: [], types: { bug: "Bug", question: "Question", task: "Task", feature: "Feature" },
  statuses: { work: ["Todo", "Doing", "Done"], wip: ["Doing"], done: ["Done"] }, roi: {} };
S.deps = {}; S.mergedPRs = {};

const current = { id: "i2", title: "Now", startDate: day(NOW - 3 * DAY), duration: 14 };
const past = { id: "i1", title: "Before", startDate: day(NOW - 40 * DAY), duration: 14 };
const next = { id: "i3", title: "Later", startDate: day(NOW + 20 * DAY), duration: 14 };
const it = (n, extra = {}) => ({ number: n, itemId: `id${n}`, repo: "o/r", title: `Item ${n}`, type: "Task", state: "OPEN", status: "Todo", createdAt: NOW - 30 * DAY, updatedAt: NOW - DAY, ...extra });
const project = (items, extra = {}) => ({ fetchedAt: 1, ver: 1, repoName: "o/r", items,
  iteration: { configuration: { iterations: [current, next], completedIterations: [past] } },
  status: { options: [{ name: "Todo" }, { name: "Doing" }, { name: "Done" }] }, ...extra });
let uniq = 0;
const build = (kind, p) => { const key = `b${uniq++}`; S.projects[key] = p; M.model(kind, key); assert.equal(M.buildWanted(10), 1); return M.model(kind, key); };

await test("model() is null without a project, queues a build, and serves a stale copy while rebuilding", () => {
  S.projects = {};
  assert.equal(M.model("board", "p"), null);
  S.projects.p = project([it(1)]);
  assert.equal(M.model("board", "p"), null, "queued, not built");
  assert.equal(M.isStale("board", "p"), true);
  assert.equal(M.buildWanted(), 1);
  const first = M.model("board", "p");
  assert.ok(first && !M.isStale("board", "p"));
  S.projects.p = project([it(1), it(2)], { fetchedAt: 2 });
  assert.equal(M.model("board", "p"), first, "a stale model beats a blank page");
});

await test("buildWanted skips what is current or gone, respects its limit, and captures a builder's error", () => {
  S.projects = { p: project([it(1)]), q: project([it(2)]), bad: project(null) };
  for (const k of ["board", "deps"]) for (const p of ["p", "q"]) M.model(k, p);
  M.model("board", "bad");
  delete S.projects.q;
  assert.equal(M.buildWanted(1), 1, "the limit stops it");
  M.refreshBuilt();
  S.projects.q = project([it(2)]);
  M.buildWanted(10);
  assert.ok(M.model("board", "bad").error, "a thrown build is stored as an error");
  assert.equal(M.buildWanted(), 0, "nothing left to build");
});

await test("board groups work by status, drops questions, and hides finished past iterations", () => {
  const items = [it(1, { status: "Doing", iteration: current }), it(2, { type: "Question" }), it(3, { status: undefined }),
    it(4, { iteration: past }), it(5, { iteration: past, state: "CLOSED", status: "Done" }), it(6, { iteration: next }), it(7, { iteration: current, status: "Done" })];
  const m = build("board", project(items));
  assert.equal(m.count, 6);
  assert.deepEqual(Object.keys(m.byStatus).sort(), ["", "Doing", "Done", "Todo"]);
  assert.deepEqual(m.menu.map((x) => x.iter.title), ["Before", "Now", "Later"], "the past one still holds unfinished work");
  assert.deepEqual(m.menu.map((x) => [x.open, x.total]), [[1, 2], [1, 2], [1, 1]]);
  const m2 = build("board", project([it(5, { iteration: past, state: "CLOSED", status: "Done" })], { fetchedAt: 9 }));
  assert.ok(!m2.menu.some((x) => x.iter.title === "Before"), "a finished past iteration drops out of the menu");
});

await test("the roadmap places items by start, target or iteration, groups them under features, and caps rows", () => {
  const items = [
    it(10, { type: "Feature", start: day(NOW), target: day(NOW + 10 * DAY) }),
    it(11, { parent: { type: "Feature", number: 10 }, iteration: current }),
    it(12, { parent: { type: "Feature", number: 99 }, target: day(NOW + 5 * DAY) }),
    it(13, { start: day(NOW) }),
    it(14, { start: "garbage" }),
    it(15, {}),
    it(16, { type: "Question", iteration: current }),
    it(17, { iteration: current, state: "CLOSED", status: "Done" }),
  ];
  const m = build("roadmap", project(items));
  assert.equal(m.withTasks.placed, 4, "unplaced, unparsable and Question items are left out");
  assert.equal(m.withoutTasks.placed, 1, "tasks are optional");
  assert.equal(m.withTasksDone.placed, 5, "done work only when asked");
  assert.ok(m.withTasks.rows.some((r) => r.none), "ungrouped work gets a headless group");
  assert.equal(m.withTasks.rows.find((r) => r.head?.number === 99).head.title, "", "a feature outside the project has a blank title");
  assert.ok(m.withTasks.statuses.includes("Todo"));
  const many = Array.from({ length: 200 }, (_, i) => it(100 + i, { start: day(NOW) }));
  const big = build("roadmap", project(many, { fetchedAt: 3 }));
  assert.equal(big.withTasks.rows.length, 150);
  assert.ok(big.withTasks.total > 150);
  const empty = build("roadmap", project([], { fetchedAt: 4 }));
  assert.equal(empty.withTasks.placed, 0);
});

await test("dependencies lay out lanes, depth, outside blockers, conflicts and the row cap", () => {
  const a = it(1, { iteration: past }), b = it(2, { iteration: current }), c = it(3, { iteration: current }), d = it(4), e = it(5, { iteration: next }), f = it(6, { state: "CLOSED" });
  S.deps["o/r"] = [["o/r#1", "o/r#2"], ["o/r#2", "o/r#3"], ["o/r#3", "o/r#2"], ["o/r#5", "o/r#1"], ["o/x#9", "o/r#1"], ["o/r#2", "o/r#2"], ["o/r#6", "o/r#1"]];
  const m = build("deps", project([a, b, c, d, e, f, it(7, { type: "Question" })]));
  assert.deepEqual(m.all.lanes.map((l) => l.title), ["Outside this project", "Before", "Now", "Later", "No iteration"]);
  assert.equal(m.all.conflicts, 1, "a blocker in a later lane than what it blocks");
  assert.ok(m.all.edges.find((x) => x.a === "o/x#9").conflict === false, "an outside blocker never conflicts");
  assert.equal(m.linked.info["o/r#7"], undefined, "linked view keeps only items on a link");
  assert.ok(m.all.info["o/r#7"] === undefined, "questions are not work");
  assert.equal(m.all.current, 2);
  assert.equal(m.linked.linked, 6);
  S.deps["o/r"] = [];
  const none = build("deps", project(Array.from({ length: 405 }, (_, i) => it(1000 + i)), { fetchedAt: 5 }));
  assert.equal(none.all.lanes[0].hidden, 5, "rows past the cap are hidden");
  assert.equal(none.all.current, 0);
  assert.equal(none.linked.lanes[0].height, 58);
  S.deps = {};
});

await test("a blocker in the same lane pushes what it blocks one column deeper, and a diamond waits for both", () => {
  const items = [it(11, { iteration: current }), it(12, { iteration: current }), it(13, { iteration: current }), it(14, { iteration: current })];
  S.deps["o/r"] = [["o/r#11", "o/r#12"], ["o/r#11", "o/r#13"], ["o/r#12", "o/r#14"], ["o/r#13", "o/r#14"]];
  const m = build("deps", project(items));
  const x = (n) => m.all.info[`o/r#${n}`].x;
  assert.ok(x(11) < x(12) && x(12) === x(13) && x(13) < x(14), "columns by depth: 11, then 12 and 13, then 14");
  S.deps = {};
});
await test("a status the project spells differently from the config still counts: work in progress, aging, the flow and the board", () => {
  const options = [{ name: "Todo" }, { name: "In progress" }, { name: "Done" }];
  const saved = T.cfg;
  T.cfg = { ...saved, statuses: { work: ["Todo", "In Progress", "Done"], wip: ["In Progress"], done: ["Done"] } };
  T.snaps = { days: [{ date: day(NOW - 2 * DAY), counts: { "In progress": 3 }, points: {} }], firstSeen: {} };
  const items = [it(1, { status: "In progress", statusAt: NOW - 4 * DAY }), it(2, { status: "Todo" }), it(3, { status: "done" })];
  const charts = build("charts", project(items, { status: { options } }));
  assert.deepEqual(charts.aging.cols, ["In progress"], "the project's spelling is the column");
  assert.equal(charts.aging.total, 1, "its item is work in progress");
  assert.deepEqual(charts.cfd.order, ["Done", "In progress", "Todo"]);
  assert.equal(charts.cfd.stacks.count.find((s) => s.st === "In progress").top[0], 3);
  const board = build("board", project(items, { status: { options } }));
  assert.deepEqual(Object.keys(board.byStatus).sort(), ["In progress", "Todo", "done"]);
  assert.equal(board.menu.reduce((n, m) => n + m.open, 0) <= 2, true, "the done item is finished");
  T.cfg = saved; T.snaps = null;
});
await test("charts: burn up, burn down, velocity, cycle, throughput, bugs, aging and the flow, with and without snapshots", () => {
  const items = [
    it(1, { iteration: current, createdAt: NOW - 20 * DAY, closedAt: NOW - 2 * DAY, estimate: 3, status: "Done" }),
    it(2, { iteration: current, status: "Doing", statusAt: NOW - 6 * DAY, estimate: 2 }),
    it(3, { iteration: past, status: "Done", updatedAt: NOW - 30 * DAY, createdAt: NOW - 50 * DAY }),
    it(4, { type: "Bug", createdAt: NOW - 10 * DAY, closedAt: NOW - 3 * DAY, status: "Done" }),
    it(5, { type: "Bug", createdAt: NOW - 8 * DAY }),
    it(6, { type: "Question" }),
    it(7, { status: "Doing", createdAt: NOW - 100 * DAY }),
    it(8, { status: "Done", statusAt: NOW - 4 * DAY }),
  ];
  S.mergedPRs["o/r"] = [{ mergedAt: NOW - 3 * DAY }, { mergedAt: NOW - 400 * DAY }, { mergedAt: null }];
  T.snaps = { days: [{ date: day(NOW - 5 * DAY), counts: { Todo: 4, Doing: 1 }, points: { Todo: 6 } }, { date: day(NOW - 1 * DAY), counts: { Done: 2 } }],
    firstSeen: { id2: { Doing: NOW - 3 * DAY, Todo: 5 }, id7: { Doing: NOW - 2 * DAY } } };
  const m = build("charts", project(items));
  assert.equal(m.burnup.scopeItems.length, 7);
  assert.equal(m.burndown.iter.title, "Now");
  assert.ok(m.burndowns.Before && m.burndowns.Later);
  assert.ok(m.velocity.every((v) => v.iter.tag !== "Next"));
  assert.ok(m.velocity.find((v) => v.iter.title === "Now").count >= 1);
  assert.ok(m.cycle.points.length >= 2 && m.cycle.median >= 0);
  assert.equal(m.throughput.weeks.reduce((a, w) => a + w.prs.length, 0), 1);
  assert.equal(m.bugs.open, 1);
  assert.ok(m.bugs.weeks.some((w) => w.opened.length) && m.bugs.weeks.some((w) => w.closed.length));
  assert.deepEqual(m.aging.cols, ["Doing"]);
  assert.equal(m.aging.total, 2);
  assert.deepEqual(m.cfd.order, ["Done", "Doing", "Todo"]);
  assert.equal(m.cfd.days.length, 2);
  assert.ok(m.cfd.max_count >= 4 && m.cfd.max_points >= 6);
  T.snaps = null; S.mergedPRs = {};
  const bare = build("charts", project([], { fetchedAt: 6, iteration: null, status: null }));
  assert.equal(bare.burndown, null);
  assert.equal(bare.throughput.first, 12);
  assert.equal(bare.throughput.average, 0);
  assert.deepEqual(bare.cfd.order, []);
});

await test("iterationsOf lists defined and carried iterations, current first, then next, then the most recent past", () => {
  const field = { configuration: { iterations: [next, current], completedIterations: [past, { id: "x", title: "", startDate: "2020-01-01", duration: 1 }] } };
  const older = { id: "i0", title: "Older", startDate: day(NOW - 90 * DAY), duration: 14 };
  const got = M.iterationsOf([{ iteration: older }, { iteration: current }, { number: 1 }], field);
  assert.deepEqual(got.map((i) => [i.title, i.tag]), [["Now", "Current"], ["Later", "Next"], ["Before", "Previous"], ["Older", "Previous"]]);
  assert.deepEqual(M.iterationsOf([], undefined), []);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
