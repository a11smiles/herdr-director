// Precomputed models for the heavy views (graphs, dependencies, roadmap, board).
//
// herdr gives a mod's render about 50 ms of QuickJS time, and renders happen whenever herdr's
// live data changes. So nothing here runs inside render: the status bar's copy builds models in
// its timer (a much larger budget) and views only read them. A view that finds its model missing
// or stale asks for it with want() and shows "Preparing…" for a moment.
import { S, cfg, snapshotsOf, bump } from "./store.js";
import { nextVersion, onRelease } from "./keep.js";
import { definedIterations } from "./iterations.js";
import { dateOnly, addDays } from "./dates.js";
import { statusSet, sameStatus, ownNames, firstAt, countFor } from "./status.js";

const DAY = 86400000;
const dayStart = (ms) => { const d = new Date(ms); d.setHours(0, 0, 0, 0); return d.getTime(); };
const median = (xs) => { if (!xs.length) return 0; const s = [...xs].sort((a, b) => a - b), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };

// ---------- cache ----------

const CACHE = new Map(); // `${kind}:${projectKey}` -> { key, model }
const WANTED = new Set();

/** The version a model depends on: a new fetch, a status edit, a new snapshot day, a new day. */
function versionOf(pkey) {
  const d = S.projects[pkey];
  if (!d) return null;
  const snaps = snapshotsOf(pkey);
  return `${d.fetchedAt}:${d.ver ?? 0}:${snaps?.days?.length ?? 0}:${new Date().toDateString()}:${(S.deps[d.repoName] ?? []).length}:${(S.mergedPRs[d.repoName] ?? []).length}`;
}

/** The model if it's current; otherwise null, and it's queued for the next build pass. */
export function model(kind, pkey) {
  const v = versionOf(pkey);
  if (!v) return null;
  const hit = CACHE.get(`${kind}:${pkey}`);
  if (hit && hit.key === v) return hit.model;
  WANTED.add(`${kind}:${pkey}`);
  return hit?.model ?? null; // a stale model is better than a blank page while the new one builds
}
export const isStale = (kind, pkey) => CACHE.get(`${kind}:${pkey}`)?.key !== versionOf(pkey);

const BUILDERS = { charts: buildCharts, deps: buildDeps, roadmap: buildRoadmap, board: buildBoard };

/** Builds what views asked for. Called from the status bar's timer, never from render. */
export function buildWanted(max = 2) {
  let built = 0;
  for (const want of [...WANTED]) {
    WANTED.delete(want);
    const [kind, ...rest] = want.split(":");
    const pkey = rest.join(":");
    const v = versionOf(pkey);
    if (!v || CACHE.get(want)?.key === v) continue;
    try { CACHE.set(want, { key: v, model: BUILDERS[kind](S.projects[pkey], pkey) }); }
    catch (e) { CACHE.set(want, { key: v, model: { error: String(e?.message ?? e) } }); }
    if (++built >= max) break;
  }
  if (built) bump();
  return built;
}

/** How many models are held, for the sync log's footprint. */
export const modelCount = () => CACHE.size;
const VERSION = nextVersion();
// What a newer version of this module (or an out-of-memory retry) drops: the models are built again from the project.
onRelease("models", VERSION, () => { const kinds = [...CACHE.keys()]; CACHE.clear(); WANTED.clear(); for (const k of kinds) WANTED.add(k); });

/** After a fetch, rebuild the models that were already in use. */
export function refreshBuilt() {
  for (const k of CACHE.keys()) WANTED.add(k);
}

// ---------- shared item facts ----------

function facts(data, pkey) {
  const c = cfg();
  const snaps = snapshotsOf(pkey) ?? { days: [], firstSeen: {} };
  const doneSet = statusSet(c.statuses.done), wipSet = statusSet(c.statuses.wip);
  // A status first seen on the first snapshot day was already set before Director started
  // recording, so that time says nothing about when the item got there.
  const recordedFrom = snaps.days.length ? Date.parse(snaps.days[0].date) + DAY : Infinity;
  const work = [];
  for (const it of data.items) {
    if (it.type === c.types.question) continue;
    const raw = snaps.firstSeen[it.itemId] ?? {};
    const seen = (n) => { const at = firstAt(raw, n); return at && at >= recordedFrom ? at : null; };
    // GitHub records when the status was last set; the snapshots fill in earlier statuses.
    const setAt = it.statusAt ?? seen(it.status);
    let start = wipSet.has(it.status) ? setAt : null;
    for (const n of c.statuses.wip) { const t = seen(n); if (t && (start === null || t < start)) start = t; }
    work.push({
      it, pts: it.estimate ?? 0,
      done: it.closedAt ?? (doneSet.has(it.status) ? setAt ?? it.updatedAt : null),
      start: start ?? it.createdAt,
      since: setAt ?? it.updatedAt,
    });
  }
  return { c, snaps, work };
}

/** Iterations in use, tagged Current / Next / Previous. */
export function iterationsOf(items, field) {
  const byTitle = new Map();
  // Every iteration the project defines (even one with no issues yet), then any an item still carries.
  for (const i of definedIterations(field)) if (!byTitle.has(i.title)) byTitle.set(i.title, i);
  for (const it of items) if (it.iteration && !byTitle.has(it.iteration.title)) byTitle.set(it.iteration.title, it.iteration);
  const now = Date.now();
  const rank = (i) => { const s = dateOnly(i.startDate), e = addDays(s, i.duration); return now >= s && now < e ? 0 : s > now ? 1 : 2; };
  return [...byTitle.values()]
    .sort((a, b) => rank(a) - rank(b) || (rank(a) === 2 ? dateOnly(b.startDate) - dateOnly(a.startDate) : dateOnly(a.startDate) - dateOnly(b.startDate)))
    .map((i) => ({ ...i, tag: ["Current", "Next", "Previous"][rank(i)] }));
}

// Sums weights into day buckets, then running totals: O(items + days).
function cumulative(entries, start, days, clampLate = false) {
  const add = { count: new Array(days).fill(0), points: new Array(days).fill(0) };
  for (const [ms, pts] of entries) {
    if (ms === null || ms === undefined) continue;
    const i = Math.max(0, Math.floor((ms - start) / DAY));
    if (i >= days && !clampLate) continue;
    if (i >= days) { add.count[days - 1] += 1; add.points[days - 1] += pts; continue; }
    add.count[i] += 1; add.points[i] += pts;
  }
  for (const k of ["count", "points"]) for (let i = 1; i < days; i++) add[k][i] += add[k][i - 1];
  return add;
}

/** One iteration's burn down: items left each day from its start to today (its whole length once it's over, day one
 *  before it starts). work: [{ it, done, pts }]. */
export function burndownFor(iter, work, now) {
  const s = dateOnly(iter.startDate), n = iter.duration;
  const its = work.filter((w) => w.it.iteration?.title === iter.title);
  const upTo = Math.max(0, Math.min(n - 1, Math.floor((now - s) / DAY)));
  const doneCum = cumulative(its.map((w) => [w.done, w.pts]), s, n, true); // work finished after the iteration ended still lowers its last day
  const total = { count: its.length, points: its.reduce((a, w) => a + w.pts, 0) };
  const rem = {};
  for (const k of ["count", "points"]) rem[k] = Array.from({ length: upTo + 1 }, (_, i) => total[k] - doneCum[k][i]);
  return { iter, start: s, days: n, upTo, total, rem, open: its.filter((w) => !w.done).map((w) => w.it), count: its.length };
}

// ---------- charts ----------

function buildCharts(data, pkey) {
  const { c, snaps, work } = facts(data, pkey);
  const now = Date.now(), today = dayStart(now);
  const out = { at: now };

  // Burn up: 56 days.
  {
    const start = today - 55 * DAY;
    out.burnup = {
      start,
      scope: cumulative(work.map((w) => [w.it.createdAt, w.pts]), start, 56),
      done: cumulative(work.map((w) => [w.done, w.pts]), start, 56),
      scopeItems: work.map((w) => w.it),
      doneItems: work.filter((w) => w.done).map((w) => w.it),
    };
  }

  const iters = iterationsOf(work.map((w) => w.it), data.iteration);
  out.iterations = iters;

  // Burn down: one per iteration, so the view can show any of them (the current one by default).
  out.burndowns = Object.fromEntries(iters.map((i) => [i.title, burndownFor(i, work, now)]));
  out.burndown = out.burndowns[iters.find((i) => i.tag === "Current")?.title] ?? null;

  // Velocity: finished per iteration, the last 8 that have started.
  {
    const list = iters.filter((i) => i.tag !== "Next").sort((a, b) => dateOnly(a.startDate) - dateOnly(b.startDate)).slice(-8);
    const by = new Map(list.map((i) => [i.title, { iter: i, items: [], count: 0, points: 0 }]));
    for (const w of work) { const b = w.done && by.get(w.it.iteration?.title); if (b) { b.items.push(w.it); b.count += 1; b.points += w.pts; } }
    out.velocity = [...by.values()];
  }

  // Cycle time: finished in the last 60 days, newest first.
  {
    const since = today - 59 * DAY;
    const fin = work.filter((w) => w.done && w.done >= since).map((w) => ({ it: w.it, end: w.done, d: Math.max(0, (w.done - w.start) / DAY) }))
      .sort((a, b) => b.end - a.end);
    out.cycle = { since, points: fin, median: median(fin.map((f) => f.d)) };
  }

  // Throughput (12 weeks) and bugs (8 weeks), bucketed by week.
  const weekStart = today + DAY - 12 * 7 * DAY;
  const week = (ms) => (ms === null || ms < weekStart ? -1 : Math.floor((ms - weekStart) / (7 * DAY)));
  {
    const weeks = Array.from({ length: 12 }, (_, i) => ({ start: weekStart + i * 7 * DAY, items: [], prs: [] }));
    for (const w of work) { const i = week(w.done); if (i >= 0 && i < 12) weeks[i].items.push(w.it); }
    for (const pr of S.mergedPRs[data.repoName] ?? []) { const i = week(pr.mergedAt); if (i >= 0 && i < 12) weeks[i].prs.push(pr); }
    // Average over the weeks since the project's oldest working date (its first item), so weeks
    // before the project existed don't drag it down; quiet weeks after that do count.
    const born = Math.min(...work.map((w) => w.it.createdAt).filter(Number.isFinite));
    const first = Number.isFinite(born) ? Math.max(0, week(born)) : 12;
    const counted = weeks.slice(first);
    out.throughput = { weeks, first, weeksCounted: counted.length,
      average: counted.length ? counted.reduce((a, x) => a + x.items.length, 0) / counted.length : 0,
      prAverage: counted.length ? counted.reduce((a, x) => a + x.prs.length, 0) / counted.length : 0 };
  }
  {
    const weeks = Array.from({ length: 12 }, (_, i) => ({ start: weekStart + i * 7 * DAY, opened: [], closed: [] })).slice(-8);
    const off = 4;
    let open = 0;
    for (const w of work) {
      if (w.it.type !== c.types.bug) continue;
      if (!w.done) open += 1;
      const a = week(w.it.createdAt) - off, b = week(w.done) - off;
      if (a >= 0 && a < 8) weeks[a].opened.push(w.it);
      if (b >= 0 && b < 8 && w.done) weeks[b].closed.push(w.it);
    }
    out.bugs = { weeks, open };
  }

  // Aging WIP: per status column, oldest first.
  {
    const cols = ownNames(c.statuses.wip, data.status?.options); // the project's spelling
    const by = new Map(cols.map((n) => [n, []]));
    for (const w of work) { const l = by.get(cols.find((n) => sameStatus(n, w.it.status))); if (l) l.push({ it: w.it, age: Math.max(0, (now - w.since) / DAY) }); }
    for (const l of by.values()) l.sort((a, b) => b.age - a.age);
    out.aging = { cols, by: Object.fromEntries(by), total: [...by.values()].reduce((a, l) => a + l.length, 0) };
  }

  // Cumulative flow: stacked statuses from the daily snapshots.
  {
    const order = ownNames([...c.statuses.work].reverse(), data.status?.options);
    const days = snaps.days.slice(-56);
    const res = { order, days: days.map((d) => d.date), stacks: { count: [], points: [] } };
    for (const k of ["count", "points"]) {
      let base = days.map(() => 0);
      for (const st of order) {
        const top = days.map((d, i) => base[i] + (countFor(k === "points" ? d.points : d.counts, st) ?? 0));
        res.stacks[k].push({ st, top, bottom: base });
        base = top;
      }
      res[`max_${k}`] = Math.max(1, ...base);
    }
    out.cfd = res;
  }
  return out;
}

// ---------- dependencies ----------

// Dependencies by iteration. Lanes are iterations in date order, then "No iteration"; blockers
// that live outside the project get an "Outside this project" lane first. Inside a lane, columns are
// depth: work blocked by nothing in its own lane (nothing at all, or only earlier lanes) sits in
// column 0, and each item sits one column right of its deepest same-lane blocker. A blocker in a
// later lane than the work it blocks is a scheduling conflict, flagged on the link.
const DEP_W = 200, DEP_H = 58, DEP_GX = 40, DEP_GY = 10, LANE_PAD = 16, LANE_GAP = 24, LANE_ROWS_CAP = 400;

function buildDeps(data) {
  return { all: layoutDeps(data, false), linked: layoutDeps(data, true) };
}

function layoutDeps(data, linkedOnly) {
  const c = cfg();
  const repo = data.repoName;
  const doneSet = statusSet(c.statuses.done);
  let open = data.items.filter((it) => it.state === "OPEN" && it.type !== c.types.question && !doneSet.has(it.status));
  if (linkedOnly) {
    const touched = new Set((S.deps[repo] ?? []).flat());
    open = open.filter((it) => touched.has(`${it.repo}#${it.number}`));
  }
  const key = (it) => `${it.repo}#${it.number}`;
  const node = new Map(open.map((it) => [key(it), { k: key(it), it, inc: [], out: [] }]));

  // Lanes.
  const iters = iterationsOf(open).sort((a, b) => dateOnly(a.startDate) - dateOnly(b.startDate));
  const lanes = iters.map((i) => ({ id: i.title, title: i.title, iter: i, tag: i.tag }));
  const laneOf = new Map(lanes.map((l, i) => [l.id, i]));
  const NONE = lanes.length; lanes.push({ id: "__none", title: "No iteration", iter: null, tag: "" });

  // Links between open items; blockers outside the project get nodes in their own lane.
  const edgesRaw = (S.deps[repo] ?? []).filter(([a, b]) => a !== b && node.has(b));
  let outside = false;
  for (const [a] of edgesRaw) if (!node.has(a)) {
    const [r, n] = a.split("#");
    node.set(a, { k: a, it: { repo: r, number: Number(n), title: "Not in this project", url: `https://github.com/${r}/issues/${n}`, createdAt: Number.MAX_SAFE_INTEGER, outside: true }, inc: [], out: [], lane: -1 });
    outside = true;
  }
  for (const [a, b] of edgesRaw) { node.get(a).out.push(b); node.get(b).inc.push(a); }
  // Blockers from outside the project get their own lane, first.
  const shift = outside ? 1 : 0;
  if (outside) lanes.unshift({ id: "__outside", title: "Outside this project", iter: null, tag: "", outside: true });
  for (const n of node.values()) n.lane = n.it.outside ? 0 : (n.it.iteration ? laneOf.get(n.it.iteration.title) ?? NONE : NONE) + shift;

  // Depth inside each lane (cycle-safe Kahn over same-lane links).
  const nodes = [...node.values()];
  const sameIn = new Map(nodes.map((n) => [n.k, n.inc.filter((b) => node.get(b).lane === n.lane).length]));
  for (const n of nodes) n.depth = 0;
  const queue = nodes.filter((n) => sameIn.get(n.k) === 0);
  for (let i = 0; i < queue.length; i++) {
    const n = queue[i];
    for (const d of n.out) {
      const m = node.get(d);
      if (m.lane !== n.lane) continue;
      m.depth = Math.max(m.depth, n.depth + 1);
      sameIn.set(d, sameIn.get(d) - 1);
      if (sameIn.get(d) === 0) queue.push(m);
    }
  }

  // Rows: each column in order, items placed near their blockers (average blocker row), then oldest first.
  const byLane = lanes.map(() => []);
  for (const n of nodes) byLane[n.lane].push(n);
  const laneInfo = [];
  let x = 0;
  lanes.forEach((lane, li) => {
    const list = byLane[li];
    const cols = [];
    for (const n of list) (cols[n.depth] ??= []).push(n);
    let rows = 0, hidden = 0;
    cols.forEach((col = [], ci) => {
      for (const n of col) {
        const ys = n.inc.map((b) => node.get(b)).filter((b) => b.row !== undefined).map((b) => b.row);
        n.anchor = ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : Infinity;
      }
      col.sort((a, b) => a.anchor - b.anchor || (b.out.length > 0) - (a.out.length > 0) || a.it.createdAt - b.it.createdAt || a.it.number - b.it.number);
      col.forEach((n, ri) => {
        if (ri >= LANE_ROWS_CAP) { n.hidden = true; hidden += 1; return; }
        n.row = ri; n.col = ci;
        n.x = x + LANE_PAD + ci * (DEP_W + DEP_GX);
        n.y = ri * (DEP_H + DEP_GY);
      });
      rows = Math.max(rows, Math.min(col.length, LANE_ROWS_CAP));
    });
    const ncols = Math.max(1, cols.length);
    const width = LANE_PAD * 2 + ncols * DEP_W + (ncols - 1) * DEP_GX;
    laneInfo.push({ ...lane, x, width, rows, height: Math.max(DEP_H, rows * (DEP_H + DEP_GY) - DEP_GY), count: list.length, hidden,
      blocked: list.filter((n) => n.inc.length).length, starts: list.filter((n) => !n.it.outside && n.inc.every((b) => node.get(b).lane < n.lane || node.get(b).it.outside)).length });
    x += width + LANE_GAP;
  });

  // A conflict: the blocker is planned in a later lane (or not planned) than the work it blocks.
  // Blockers outside the project aren't scheduled here, so they never count.
  const edges = edgesRaw.map(([a, b]) => ({ a, b, conflict: !node.get(a).it.outside && node.get(a).lane > node.get(b).lane, cross: node.get(a).lane !== node.get(b).lane }));
  const info = {};
  for (const n of nodes) info[n.k] = { k: n.k, it: n.it, lane: n.lane, x: n.x, y: n.y, row: n.row ?? 0, hidden: Boolean(n.hidden), inc: n.inc, out: n.out };
  const current = laneInfo.findIndex((l) => l.tag === "Current");
  return { W: DEP_W, H: DEP_H, GY: DEP_GY, lanes: laneInfo, info, edges, conflicts: edges.filter((e) => e.conflict).length,
    current: current >= 0 ? current : 0, linked: edgesRaw.length };
}

// ---------- roadmap ----------

const ROW_CAP = 150;

function buildRoadmap(data) {
  const c = cfg();
  const span = (it) => {
    let s = it.start ? dateOnly(it.start) : it.iteration ? dateOnly(it.iteration.startDate) : null;
    let e = it.target ? addDays(dateOnly(it.target), 1) : it.iteration ? addDays(dateOnly(it.iteration.startDate), it.iteration.duration) : null;
    if (s === null && e !== null) s = e - DAY;
    if (e === null && s !== null) e = s + DAY;
    return s === null || Number.isNaN(s) ? null : { s, e };
  };
  const byNumber = new Map(data.items.map((it) => [it.number, it]));
  const doneSet = statusSet(c.statuses.done);
  const isDone = (it) => it.state === "CLOSED" || doneSet.has(it.status);
  const build = (withTasks, withDone) => {
    const placed = [];
    for (const it of data.items) {
      if (it.type === c.types.question || (!withTasks && it.type === c.types.task)) continue;
      if (!withDone && isDone(it)) continue;
      const sp = span(it);
      if (sp) placed.push({ it, s: sp.s, e: sp.e });
    }
    const groupOf = (it) => (it.type === c.types.feature ? it.number : it.parent?.type === c.types.feature ? it.parent.number : null);
    const groups = new Map();
    for (const p of placed) { const k = groupOf(p.it); if (!groups.has(k)) groups.set(k, { k, head: k === null ? null : byNumber.get(k) ?? { number: k, title: "" }, rows: [], first: Infinity }); const g = groups.get(k); g.rows.push(p); g.first = Math.min(g.first, p.s); }
    const ordered = [...groups.values()].sort((a, b) => (a.k === null) - (b.k === null) || a.first - b.first);
    const rows = [];
    for (const g of ordered) {
      g.rows.sort((a, b) => (b.it.type === c.types.feature) - (a.it.type === c.types.feature) || a.s - b.s);
      rows.push({ head: g.head, none: g.k === null });
      for (const r of g.rows) rows.push(r);
    }
    const min = placed.length ? Math.min(Date.now(), ...placed.map((p) => p.s)) : Date.now();
    const max = placed.length ? Math.max(Date.now(), ...placed.map((p) => p.e)) : Date.now();
    const statuses = [...new Set(placed.map((p) => p.it.status).filter(Boolean))];
    return { rows: rows.slice(0, ROW_CAP), total: rows.length, placed: placed.length, statuses, min: dayStart(min) - 7 * DAY, max: max + 14 * DAY };
  };
  // Open work by default; done (closed, or a done status) only when asked for.
  return { withTasks: build(true, false), withoutTasks: build(false, false), withTasksDone: build(true, true), withoutTasksDone: build(false, true), iterations: iterationsOf(data.items, data.iteration) };
}

// ---------- board ----------

function buildBoard(data) {
  const c = cfg();
  const work = data.items.filter((it) => it.type !== c.types.question);
  const byStatus = {};
  for (const it of work) (byStatus[it.status ?? ""] ??= []).push(it);
  for (const l of Object.values(byStatus)) l.sort((a, b) => a.number - b.number);
  // The board's iteration menu: past iterations only while they still hold unfinished work,
  // then the current one and everything after it, in date order.
  const doneSet = statusSet(c.statuses.done);
  const unfinished = (it) => it.state === "OPEN" && !doneSet.has(it.status);
  const openBy = new Map(), allBy = new Map();
  for (const it of work) {
    const k = it.iteration?.title;
    if (!k) continue;
    allBy.set(k, (allBy.get(k) ?? 0) + 1);
    if (unfinished(it)) openBy.set(k, (openBy.get(k) ?? 0) + 1);
  }
  const iterations = iterationsOf(work, data.iteration);
  const menu = iterations.filter((i) => i.tag !== "Previous" || (openBy.get(i.title) ?? 0) > 0)
    .sort((a, b) => dateOnly(a.startDate) - dateOnly(b.startDate))
    .map((i) => ({ iter: i, open: openBy.get(i.title) ?? 0, total: allBy.get(i.title) ?? 0 }));
  return { byStatus, iterations, menu, count: work.length };
}
