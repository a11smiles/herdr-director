// Project management over richer and emptier projects than the smoke fixture: many iterations, points, bugs, snapshots,
// merged PRs, dependency conflicts and outside issues, and a project with no iterations, no open work or a failing deps query.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, idsOf, handler, clickAll, mkcx, settle, now, DAY } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { pm } = await import("../../mods/director/views/pm.js");
const models = await import("../../mods/director/lib/models.js");

const day = (n) => new Date(now + n * DAY).toISOString().slice(0, 10);
const ITERS = Array.from({ length: 6 }, (_x, i) => ({ id: `I${i}`, title: `Iteration ${i + 1}`, startDate: day((i - 3) * 14), duration: 14 }));

function rich({ iterations = ITERS, items = 70, deps = true } = {}) {
  fixture("full");
  const p = store.S.projects["o/1"];
  p.iterations = iterations;
  p.items = Array.from({ length: items }, (_x, i) => {
    const status = ["Todo", "In Progress", "Done", "Asked"][i % 4];
    return { itemId: `r${i}`, number: i + 1, title: `Work item ${i + 1} with a rather long title to force truncation of the bar`, url: `https://example.test/${i + 1}`, repo: i % 9 === 8 ? "o/other" : "o/app",
      type: i % 7 === 0 ? "Bug" : i % 11 === 0 ? "Feature" : i % 13 === 0 ? "Question" : "Task", status, createdAt: now - (i + 3) * DAY, updatedAt: now - i * DAY / 2, statusAt: now - (i % 20) * DAY,
      closedAt: status === "Done" ? now - (i % 30) * DAY : null, iteration: iterations.length ? iterations[i % iterations.length] : null, estimate: i % 5 === 0 ? null : (i % 8) + 1,
      start: i % 3 === 0 ? day(-(i % 30)) : null, target: i % 3 === 0 ? day(5 + (i % 40)) : i % 6 === 1 ? day(-3) : null, state: status === "Done" ? "CLOSED" : "OPEN", labels: [], assignees: [], body: "", parent: i > 4 ? { number: (i % 4) + 1, title: "Parent", repo: "o/app" } : null };
  });
  store.S.deps = { "o/app": deps ? Array.from({ length: 30 }, (_x, i) => [`o/app#${i + 1}`, `o/app#${((i * 7 + 3) % 60) + 1}`]).concat([["x/outside#4", "o/app#2"], ["o/app#3", "x/outside#9"]]) : [] };
  store.S.mergedPRs = { "o/app": Array.from({ length: 20 }, (_x, i) => ({ repo: "o/app", number: 500 + i, title: `PR ${i}`, mergedAt: now - i * 3 * DAY, createdAt: now - (i * 3 + 2) * DAY, additions: 5, deletions: 1, author: "me", url: "u" })) };
  store.S.snapshots["o/1"].data.days = Array.from({ length: 40 }, (_x, d) => ({ date: new Date(now - (40 - d) * DAY).toISOString().slice(0, 10), counts: { Todo: 20 - (d >> 2), "In Progress": 5, Done: d }, points: { Todo: 50, "In Progress": 9, Done: d * 3 } }));
  return p;
}

/** Draws with the model builder in between, like the app does, and clicks every handler of the final draw. */
let VER = 0;
async function drawModel(shared, props = {}, clicks = true) {
  store.S.projects["o/1"].ver = ++VER; // the model cache is keyed on it
  const v = draw(pm, props, shared);
  models.buildWanted(10);
  await settle(5);
  models.buildWanted(10);
  const tree = pm.render.call(v.self, mkcx());
  if (clicks) { const errors = []; clickAll(tree, errors); assert.deepEqual(errors, []); models.buildWanted(10); }
  return { tree, text: textOf(tree), v };
}
const clearPicks = { "pm.tab": undefined, "pm.metric": undefined, "pm.drill": undefined, "pm.burndown": undefined, "pm.menu": undefined, "dep.sel": undefined, "dep.linked": undefined, "dep.lane": undefined, "rm.zoom": undefined, "rm.tasks": undefined, "rm.done": undefined };

test("graphs: points and items, a drill-down with PRs, the burn-down picker, many dots and snapshots", async () => {
  rich();
  let r = await drawModel({ ...clearPicks, "pm.tab": "graphs" });
  assert.match(r.text, /Burn up/);
  assert.match(r.text, /Throughput/);
  assert.match(r.text, /Aging work in progress/);
  assert.match(r.text, /Cumulative flow/);
  r = await drawModel({ ...clearPicks, "pm.tab": "graphs", "pm.metric": "points", "pm.burndown": "Iteration 2", "pm.menu": true });
  assert.match(r.text, /Iteration 2/);
  const keys = ["o/app#1", "o/app#2", "o/app#999"];
  r = await drawModel({ ...clearPicks, "pm.tab": "graphs", "pm.drill": { title: "Some items", total: 90, keys } });
  assert.match(r.text, /Some items/);
  assert.match(r.text, /and \d+ more/);
  H.setShared("director.pm.drill", { title: "PRs", total: 1, keys: ["o/app#505"] });
  r = await drawModel({ ...clearPicks, "pm.tab": "graphs", "pm.drill": { title: "PRs", total: 1, keys: ["o/app#505"] } });
  assert.ok(idsOf(r.tree).includes("drill-x"));
});

test("graphs without iterations, without history, and with a single snapshot day", async () => {
  const p = rich({ iterations: [], items: 6, deps: false });
  store.S.snapshots["o/1"].data.days = store.S.snapshots["o/1"].data.days.slice(0, 1);
  store.S.mergedPRs = {};
  p.items.forEach((it) => { it.status = "Todo"; it.closedAt = null; it.state = "OPEN"; it.type = "Task"; });
  let r = await drawModel({ ...clearPicks, "pm.tab": "graphs" });
  assert.match(r.text, /Needs an iteration/);
  assert.match(r.text, /Nothing in progress|in progress/);
  assert.match(r.text, /No iterations yet/);
  assert.match(r.text, /this fills in from tomorrow/);
  store.S.projects["o/1"].items = [];
  r = await drawModel({ ...clearPicks, "pm.tab": "graphs" });
  assert.match(r.text, /Burn up/);
});

test("dependencies: lanes, conflicts, selection, jumping, folding, the outside lane and no open work", async () => {
  rich();
  let r = await drawModel({ ...clearPicks, "pm.tab": "deps" });
  assert.match(r.text, /open blocking links/);
  assert.ok(idsOf(r.tree).some((i) => i.startsWith("dn-")));
  const card = idsOf(r.tree).find((i) => i.startsWith("dn-"));
  const key = card.slice(3);
  r = await drawModel({ ...clearPicks, "pm.tab": "deps", "dep.sel": key });
  assert.match(r.text, /WAITS ON/);
  assert.match(r.text, /BLOCKS/);
  r = await drawModel({ ...clearPicks, "pm.tab": "deps", "dep.sel": key, "dep.lane": 3, "dep.linked": true, "dep.menu": true });
  assert.match(r.text, /Linked work only/);
  r = await drawModel({ ...clearPicks, "pm.tab": "deps", "dep.lane": 99, "dep.all.0": true, "dep.all.1": true, "dep.all.2": true });
  assert.match(r.text, /Show fewer|Later|Earlier/);
  assert.equal(typeof handler(r.tree, "dep-prev"), "function");
  store.S.depErrors["o/app"] = "rate limited";
  r = await drawModel({ ...clearPicks, "pm.tab": "deps" });
  assert.match(r.text, /rate limited/);
  delete store.S.depErrors["o/app"];
  rich({ deps: false, items: 3 });
  store.S.projects["o/1"].items.forEach((it) => { it.status = "Done"; it.state = "CLOSED"; it.closedAt = now; });
  r = await drawModel({ ...clearPicks, "pm.tab": "deps", "dep.linked": true });
  assert.match(r.text, /No open issue is blocked|No open work/);
  r = await drawModel({ ...clearPicks, "pm.tab": "deps" });
  assert.match(r.text, /No open work in this project/);
});

test("roadmap: every zoom, tasks, done, rows beyond the cap, and nothing scheduled", async () => {
  rich();
  for (const zoom of ["iteration", "month", "quarter", "bogus"]) {
    for (const [tasks, done] of [[false, false], [true, false], [true, true], [false, true]]) {
      const r = await drawModel({ ...clearPicks, "pm.tab": "roadmap", "rm.zoom": zoom, "rm.tasks": tasks, "rm.done": done }, {}, zoom === "month");
      assert.match(r.text, /Bars use/);
    }
  }
  const r = await drawModel({ ...clearPicks, "pm.tab": "roadmap", "rm.tasks": true, "rm.done": true }, {}, false);
  assert.match(r.text, /Showing the first|Today/);
  rich({ iterations: [], items: 3 });
  store.S.projects["o/1"].items.forEach((it) => { it.start = null; it.target = null; it.iteration = null; });
  assert.match((await drawModel({ ...clearPicks, "pm.tab": "roadmap" })).text, /No open item is scheduled/);
  assert.match((await drawModel({ ...clearPicks, "pm.tab": "roadmap", "rm.done": true })).text, /No item has/);
});

test("items with no status, no iteration and no estimate still draw in every tab, and bars say 'No status'", async () => {
  const p = rich({ iterations: [], items: 12 });
  for (const it of p.items) { it.status = null; it.estimate = null; it.iteration = null; it.parent = null; it.start = day(-2); it.target = day(3); }
  p.items[0].status = "In Progress";
  const tips = [];
  for (const tab of ["roadmap", "graphs", "deps"]) {
    const r = await drawModel({ ...clearPicks, "pm.tab": tab, "pm.metric": "points", "rm.tasks": true }, {}, false);
    assert.ok(r.text.length > 0);
    const { walk } = await import("../render/el.mjs");
    walk(r.tree, (st) => { for (const [n, a] of st.calls) if (n === "tooltip") tips.push(a[0]); });
  }
  assert.ok(tips.some((t) => / · No status$/.test(t)), "a bar with no status says so");
});

test("the page waits for a project, shows 'Preparing…', and an error from the model builder", async () => {
  fixture("bare");
  assert.ok(draw(pm).tree);
  rich();
  const first = draw(pm, {}, { ...clearPicks, "pm.tab": "graphs" });
  assert.match(textOf(first.tree), /Preparing…|Burn up/);
  const keys = Object.keys(store.S.projects);
  store.S.projects[keys[0]].items = null;
  models.buildWanted(10);
  await settle(5);
  models.buildWanted(10);
  assert.ok(textOf(pm.render.call(first.self, mkcx())).length > 0);
});
