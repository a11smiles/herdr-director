// Project management: Graphs, Dependencies and Roadmap for one GitHub project.
// Lines and areas are native paths (PathBuilder, painted by the window); bars and dots are
// ordinary elements so they can be hovered and clicked to drill into the issues behind them.
import { div, PathBuilder } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme } from "herdr";
import { pill, chip, button, panel, muted, ghColor, icon, shortDate, monthLabel, dropdown, dropdownCatcher } from "../lib/ui.js";
import { S, cfg, projectKey, statusColor, findIssue, findPR, typeColor } from "../lib/store.js";
import { model, isStale } from "../lib/models.js";
import { dateOnly, addDays } from "../lib/dates.js";
import { pick, setPick } from "../lib/nav.js";
import { fmtRange } from "./dashboard.js";
import { selectedProject, notReady } from "./board.js";

const DAY = 86400000;
const PALETTE = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c"];
const PR_COLOR = "#8a63d2";
const niceMax = (v) => { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 2.5, 5, 10].map((m) => m * p).find((x) => x >= v); };
const pct = (v) => `${Math.max(0, Math.min(100, v)).toFixed(3)}%`;

// ---------- chart parts ----------

function frame(id, title, subtitle, legend, body, foot) {
  const t = theme();
  return v_flex().id(id).flex_1().min_w(380).gap(12).p(16).rounded(12).bg(t.surface).border(1).border_color(t.border)
    .child(h_flex().items_start().gap(10)
      .child(v_flex().flex_1().gap(2)
        .child(div().text_size(13.5).font_semibold().child(title))
        .child(div().text_size(12).text_color(t.dim).child(subtitle)))
      .when(Boolean(legend?.length), (el) => el.child(h_flex().gap(12).flex_wrap().children(legend.map(([name, color, kind]) =>
        h_flex().gap(6).items_center().text_size(11.5).text_color(t.muted)
          .child(kind === "line" ? div().w(14).h(2).rounded(1).bg(color) : kind === "dash" ? div().w(14).h(0).border_t(2).border_dashed().border_color(color) : div().size(9).rounded(2).bg(color))
          .child(name))))))
    .child(body)
    .when(Boolean(foot), (el) => el.child(div().text_size(11.5).text_color(t.dim).child(foot)));
}

/** Plot area: y gridlines, absolutely-placed layers, x labels under it. */
function plot(id, yMax, xLabels, layers, h = 170) {
  const t = theme();
  const ticks = [0, 0.5, 1];
  const grid = window.paint_path(ticks.reduce((pb, f) => pb.move_to("0%", pct(100 - f * 100)).line_to("100%", pct(100 - f * 100)), PathBuilder.stroke(1).dash_array([3, 4])).build(), t.border)
    .absolute().top(0).left(0).size_full();
  return v_flex().gap(6)
    .child(h_flex().gap(8).h(h)
      .child(v_flex().w(30).h_full().justify_between().items_end().text_size(10.5).text_color(t.dim).font_family("JetBrains Mono")
        .children([...ticks].reverse().map((f) => div().child(fmtNum(yMax * f)))))
      .child(div().id(`${id}-plot`).relative().flex_1().h_full().border_b(1).border_color(t.input).child(grid).children(layers.flat(Infinity).filter(Boolean))))
    .child(h_flex().pl(38).justify_between().text_size(10.5).text_color(t.dim).font_family("JetBrains Mono")
      .children(xLabels.map((l) => div().child(l))));
}
const fmtNum = (v) => (v >= 100 ? String(Math.round(v)) : String(Math.round(v * 10) / 10));

const xAt = (i, n) => (n <= 1 ? 50 : (i / (n - 1)) * 100);
const yAt = (v, max) => 100 - (v / max) * 100;

function linePath(values, max, width = 2, dash) {
  let pb = PathBuilder.stroke(width);
  if (dash) pb = pb.dash_array(dash);
  values.forEach((v, i) => { pb = i ? pb.line_to(pct(xAt(i, values.length)), pct(yAt(v, max))) : pb.move_to(pct(xAt(i, values.length)), pct(yAt(v, max))); });
  return pb.build();
}

function areaPath(top, bottom, max) {
  const n = top.length;
  const pts = top.map((v, i) => [pct(xAt(i, n)), pct(yAt(v, max))]);
  for (let i = n - 1; i >= 0; i--) pts.push([pct(xAt(i, n)), pct(yAt(bottom[i], max))]);
  return PathBuilder.fill().add_polygon(pts, true).build();
}

const layer = (path, color) => window.paint_path(path, color).absolute().top(0).left(0).size_full();

/** A clickable point mark: ≥8px dot inside a bigger hit target, ringed in the surface color. */
function dot(id, x, y, color, tip, onClick, size = 9) {
  const t = theme();
  return div().id(id).absolute().left(pct(x)).top(pct(y)).ml(-9).mt(-9).size(18).flex().items_center().justify_center().cursor_pointer()
    .tooltip(tip).on_click(onClick)
    .child(div().size(size).rounded_full().bg(color).border(2).border_color(t.surface).hover((s) => s.size(size + 3)));
}

/** Bars from the baseline, 4px rounded tops, 2px gaps, clickable. groups: [{label, bars:[{v, color, tip, onClick}]}]. */
function bars(id, groups, max, h = 170) {
  const t = theme();
  return h_flex().id(id).absolute().top(0).left(0).size_full().items_end().gap(2)
    .children(groups.map((g, gi) => h_flex().flex_1().h_full().items_end().justify_center().gap(2)
      .children(g.bars.map((b, bi) => div().id(`${id}-${gi}-${bi}`).flex_1().max_w(28).h_full().flex().flex_col().justify_end().cursor_pointer()
        .tooltip(b.tip).on_click(b.onClick ?? (() => {}))
        .child(div().w_full().h(pct((b.v / max) * 100)).min_h(b.v > 0 ? 2 : 0).rounded_t(4).bg(b.color).hover((s) => s.opacity(0.85)))))));
}


// ---------- the eight graphs (drawn from the precomputed "charts" model) ----------

function graphs(self, data, M) {
  const t = theme();
  const metric = pick("pm.metric", "count");
  const unit = metric === "points" ? "points" : "items";
  const val = (x) => (metric === "points" ? x.points : x.count);
  // The drill-down list lives in shared state (title + issue keys), so herdr redraws on a click.
  const drill = (title, items) => () => setPick("pm.drill", { title, total: items.length, keys: items.slice(0, 40).map((it) => `${it.repo}#${it.number}`) });
  const drillState = pick("pm.drill", null);
  const drillItems = drillState ? drillState.keys.map((k) => { const [r, n] = k.split("#"); return findIssue(r, Number(n)) ?? findPR(r, Number(n)); }).filter(Boolean) : [];
  const charts = [];
  const short = shortDate;

  // Burn up
  {
    const B = M.burnup, scope = B.scope[metric], done = B.done[metric], last = scope.length - 1;
    const max = niceMax(Math.max(1, ...scope));
    charts.push(frame("g-burnup", "Burn up", `Scope and finished ${unit}, last 8 weeks`, [["Scope", PALETTE[0], "line"], ["Done", PALETTE[2], "line"]],
      plot("burnup", max, [short(B.start), short(B.start + 27 * DAY), "today"], [
        layer(areaPath(done, done.map(() => 0), max), `${PALETTE[2]}2E`),
        layer(linePath(scope, max), PALETTE[0]),
        layer(linePath(done, max), PALETTE[2]),
        dot("bu-scope", 100, yAt(scope[last], max), PALETTE[0], `Scope: ${fmtNum(scope[last])} ${unit}`, drill("In scope", B.scopeItems)),
        dot("bu-done", 100, yAt(done[last], max), PALETTE[2], `Done: ${fmtNum(done[last])} ${unit}`, drill("Done", B.doneItems)),
      ]), `${fmtNum(scope[last] - done[last])} ${unit} remaining.`));
  }

  // Burn down: the iteration picked in the toolbar (the current one until you pick), like the board and dependencies.
  const bdTitles = Object.keys(M.burndowns ?? {});
  const bdPicked = pick("pm.burndown", null);
  const bdTitle = bdTitles.includes(bdPicked) ? bdPicked : M.burndown?.iter.title ?? bdTitles[0];
  const D = M.burndowns?.[bdTitle];
  if (D) {
    const rem = D.rem[metric], total = D.total[metric], n = D.days;
    const max = niceMax(Math.max(total, 1));
    let pb = PathBuilder.stroke(2);
    rem.forEach((v, i) => { pb = i ? pb.line_to(pct(xAt(i, n)), pct(yAt(v, max))) : pb.move_to(pct(xAt(i, n)), pct(yAt(v, max))); });
    const ideal = PathBuilder.stroke(1.5).dash_array([5, 5]).move_to("0%", pct(yAt(total, max))).line_to("100%", "100%").build();
    charts.push(frame("g-burndown", "Burn down", `${D.iter.title} · ${fmtRange(D.iter)}`, [["Remaining", PALETTE[1], "line"], ["Ideal", t.dim, "dash"]],
      plot("burndown", max, [short(D.start), short(addDays(D.start, Math.floor(n / 2))), short(addDays(D.start, n - 1))], [
        layer(ideal, t.dim), rem.length > 1 ? layer(pb.build(), PALETTE[1]) : null,
        dot("bd-now", xAt(D.upTo, n), yAt(rem[D.upTo] ?? 0, max), PALETTE[1], `${fmtNum(rem[D.upTo] ?? 0)} ${unit} left`, drill(`Open in ${D.iter.title}`, D.open)),
      ]), `${D.open.length} of ${D.count} items still open.`));
  } else charts.push(frame("g-burndown", "Burn down", "Needs an iteration", null, muted("No item is in an iteration yet.")));

  // Velocity
  {
    const V = M.velocity, max = niceMax(Math.max(1, ...V.map(val)));
    const past = V.filter((x) => x.iter.tag !== "Current");
    charts.push(frame("g-velocity", "Velocity", `Finished ${unit} per iteration`, null,
      V.length ? plot("velocity", max, V.map((x) => x.iter.title.replace(/^Iteration\s*/i, "It ")), [
        bars("vel", V.map((x) => ({ bars: [{ v: val(x), color: x.iter.tag === "Current" ? `${PALETTE[0]}80` : PALETTE[0], tip: `${x.iter.title}: ${fmtNum(val(x))} ${unit}`, onClick: drill(`Finished in ${x.iter.title}`, x.items) }] })), max),
      ]) : muted("No iterations yet."),
      `${past.length ? `Average of finished iterations: ${fmtNum(past.reduce((a, x) => a + val(x), 0) / past.length)} ${unit}. The current one is lighter. ` : ""}Only finished items assigned to an iteration count here; Throughput counts all of them.`));
  }

  // Cycle time (most recent 120 dots)
  {
    const C = M.cycle, pts = C.points.slice(0, 120), max = niceMax(Math.max(1, ...pts.map((f) => f.d)));
    charts.push(frame("g-cycle", "Cycle time", "Days from In Progress to done, last 60 days", [["Item", PALETTE[4], "dot"], ["Median", t.dim, "dash"]],
      plot("cycle", max, [short(C.since), short(C.since + 30 * DAY), "today"], [
        C.points.length ? layer(PathBuilder.stroke(1.5).dash_array([5, 5]).move_to("0%", pct(yAt(C.median, max))).line_to("100%", pct(yAt(C.median, max))).build(), t.dim) : null,
        pts.map((f, i) => dot(`ct-${i}`, ((f.end - C.since) / (60 * DAY)) * 100, yAt(f.d, max), PALETTE[4], `#${f.it.number} ${f.it.title}: ${fmtNum(f.d)} days`, drill(`#${f.it.number}`, [f.it]), 8)),
      ]), C.points.length ? `Median ${fmtNum(C.median)} days across ${C.points.length} items${C.points.length > pts.length ? ` (the latest ${pts.length} drawn)` : ""}. Start times come from Director's daily snapshots, so older items count from creation.` : "Nothing finished in the last 60 days."));
  }

  // Throughput: finished items and merged PRs side by side, each with its own average line.
  {
    const T = M.throughput, prs = (w) => w.prs ?? [];
    const max = niceMax(Math.max(1, T.average ?? 0, T.prAverage ?? 0, ...T.weeks.flatMap((w) => [w.items.length, prs(w).length])));
    const avgColor = `${PALETTE[2]}80`, prAvgColor = `${PR_COLOR}80`;
    // Each average spans the weeks it's taken over: from the project's first week to this one.
    const avgLine = (v, color) => (T.weeksCounted ? layer(PathBuilder.stroke(2).dash_array([6, 5])
      .move_to(pct((T.first / 12) * 100), pct(yAt(v ?? 0, max))).line_to("100%", pct(yAt(v ?? 0, max))).build(), color) : null);
    const span = T.weeksCounted && T.weeksCounted < 12 ? ` over the ${T.weeksCounted} week${T.weeksCounted === 1 ? "" : "s"} since the project started` : "";
    charts.push(frame("g-throughput", "Throughput", "Items finished and PRs merged per week, last 12 weeks",
      [["Items", PALETTE[2], "box"], ["PRs", PR_COLOR, "box"], ...(T.weeksCounted ? [["Items avg", avgColor, "dash"], ["PRs avg", prAvgColor, "dash"]] : [])],
      plot("throughput", max, [short(T.weeks[0].start), short(T.weeks[6].start), "this week"], [
        bars("thr", T.weeks.map((w) => ({ bars: [
          { v: w.items.length, color: PALETTE[2], tip: `Items finished week of ${short(w.start)}: ${w.items.length}`, onClick: drill(`Finished week of ${short(w.start)}`, w.items) },
          { v: prs(w).length, color: PR_COLOR, tip: `PRs merged week of ${short(w.start)}: ${prs(w).length}`, onClick: drill(`PRs merged week of ${short(w.start)}`, prs(w)) },
        ] })), max),
        avgLine(T.average, avgColor),
        avgLine(T.prAverage, prAvgColor),
      ]), `Average ${fmtNum(T.average ?? 0)} items and ${fmtNum(T.prAverage ?? 0)} merged PRs per week${span}. Counts every finished item; Velocity counts only those in an iteration.`));
  }

  // Bugs
  {
    const G = M.bugs, max = niceMax(Math.max(1, ...G.weeks.flatMap((w) => [w.opened.length, w.closed.length])));
    charts.push(frame("g-bugs", "Bugs", "Opened and closed per week", [["Opened", PALETTE[1], "box"], ["Closed", PALETTE[0], "box"]],
      plot("bugs", max, [short(G.weeks[0].start), short(G.weeks[4].start), "this week"], [
        bars("bug", G.weeks.map((w) => ({ bars: [
          { v: w.opened.length, color: PALETTE[1], tip: `Opened week of ${short(w.start)}: ${w.opened.length}`, onClick: drill(`Bugs opened week of ${short(w.start)}`, w.opened) },
          { v: w.closed.length, color: PALETTE[0], tip: `Closed week of ${short(w.start)}: ${w.closed.length}`, onClick: drill(`Bugs closed week of ${short(w.start)}`, w.closed) },
        ] })), max),
      ]), `${G.open} open bug${G.open === 1 ? "" : "s"} now.`));
  }

  // Aging WIP (the 25 oldest per column)
  {
    const A = M.aging, cols = A.cols;
    const shown = cols.map((col) => (A.by[col] ?? []).slice(0, 25));
    const max = niceMax(Math.max(1, ...shown.flat().map((w) => w.age)));
    const oldest = shown.flat().sort((a, b) => b.age - a.age)[0];
    charts.push(frame("g-aging", "Aging work in progress", "Days each item has sat in its current status", null,
      plot("aging", max, cols, [
        shown.map((list, ci) => list.map((w, i) =>
          dot(`ag-${ci}-${i}`, ((ci + 0.5) / cols.length) * 100 + (list.length > 1 ? ((i / (list.length - 1)) - 0.5) * (40 / cols.length) : 0), yAt(w.age, max),
            ghColor(statusColor(data, cols[ci])), `#${w.it.number} ${w.it.title}: ${fmtNum(w.age)} days`, drill(`#${w.it.number}`, [w.it])))),
      ]), oldest ? `Oldest: #${oldest.it.number}, ${fmtNum(oldest.age)} days. ${A.total} in progress.` : "Nothing in progress."));
  }

  // Cumulative flow
  {
    const F = M.cfd;
    if (F.days.length >= 2) {
      const max = niceMax(F[`max_${metric}`]);
      charts.push(frame("g-cfd", "Cumulative flow", `${unit} per status, from Director's daily snapshots`, F.order.map((st) => [st, ghColor(statusColor(data, st)), "box"]),
        plot("cfd", max, [F.days[0].slice(5), F.days[Math.floor(F.days.length / 2)].slice(5), F.days[F.days.length - 1].slice(5)],
          F.stacks[metric].map((s) => layer(areaPath(s.top, s.bottom, max), `${ghColor(statusColor(data, s.st))}B3`))),
        "Bands that widen show where work is piling up."));
    } else charts.push(frame("g-cfd", "Cumulative flow", "From Director's daily snapshots", null,
      muted(`GitHub keeps no status history, so Director records one snapshot a day while it runs. ${F.days.length} so far; this fills in from tomorrow.`)));
  }

  const rows = [];
  for (let i = 0; i < charts.length; i += 2) rows.push(h_flex().gap(14).flex_wrap().items_stretch().child(charts[i]).when(Boolean(charts[i + 1]), (el) => el.child(charts[i + 1])));

  const drillPanel = drillState ? panel("drill", null,
    h_flex().items_center().gap(10).child(div().font_semibold().child(drillState.title)).child(div().text_size(12).text_color(t.dim).child(`${drillState.total} item(s)`))
      .child(div().flex_1()).child(div().id("drill-x").cursor_pointer().text_color(t.dim).on_click(() => setPick("pm.drill", null)).child("✕")),
    drillItems.map((it) => h_flex().id(`dr-${it.repo}-${it.number}`).gap(10).items_center().py(4).cursor_pointer().on_click((_e, cx) => cx.open_url(it.url))
      .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).w(60).child(`#${it.number}`))
      .child(div().flex_1().min_w(0).truncate().text_size(13).child(it.title))
      .when(it.kind === "pr", (el) => el.child(pill("PR", "PURPLE", true)))
      .when(Boolean(it.type), (el) => el.child(pill(it.type, typeColor(it.repo, it.type), true)))
      .when(Boolean(it.status), (el) => el.child(pill(it.status, statusColor(data, it.status), true)))),
    drillState.total > drillItems.length ? muted(`and ${drillState.total - drillItems.length} more`) : null) : null;

  const bdMeta = (i) => [i.tag, fmtRange(i)].filter(Boolean).join(" · ");
  const bdDropdown = bdTitles.length ? dropdown({
    id: "pm-burndown", openKey: "pm.menu", value: bdTitle, width: 260, onPick: (v) => setPick("pm.burndown", v),
    label: D ? `${D.iter.title}${D.iter.tag ? ` · ${D.iter.tag}` : ""}` : "Iteration",
    options: M.iterations.filter((i) => M.burndowns[i.title]).map((i) => ({ value: i.title, label: i.title, sub: bdMeta(i) })),
  }) : null;
  return [
    v_flex().relative()
      .child(h_flex().gap(8).items_center()
        .child(div().text_size(12).text_color(t.dim).child("Measure"))
        .child(seg("m-count", "Items", metric === "count", () => setPick("pm.metric", "count")))
        .child(seg("m-points", "Estimate points", metric === "points", () => setPick("pm.metric", "points")))
        .when(Boolean(bdDropdown), (el) => el.child(div().w(16)).child(div().text_size(12).text_color(t.dim).child("Burn down iteration")).child(bdDropdown)))
      .when(Boolean(dropdownCatcher("pm.menu")), (el) => el.child(dropdownCatcher("pm.menu"))),
    drillPanel,
    ...rows,
  ];
}

function seg(id, label, on, onClick) {
  const t = theme();
  return div().id(id).h(26).px(10).flex().items_center().rounded(6).text_size(12).cursor_pointer()
    .bg(on ? t.selected : t.surface).border(1).border_color(on ? t.input : t.border).text_color(on ? t.foreground : t.muted).on_click(onClick).child(label);
}

// ---------- Dependencies (from the "deps" model) ----------
// Iterations are lanes, left to right in date order. Inside a lane, work blocked by nothing in
// that lane starts at the left and its dependents follow to the right. Three lanes show at a time.

const LANES_SHOWN = 3, ROWS_SHOWN = 50;

function dependencies(self, data, Mall) {
  const t = theme();
  const linkedOnly = Boolean(pick("dep.linked", false));
  const M = linkedOnly ? Mall.linked : Mall.all;
  const depError = S.depErrors[data.repoName];
  if (depError) return [panel("dep-err", null, muted(`GitHub didn't return dependencies: ${depError}`))];
  const lanes = M.lanes.filter((l) => l.count > 0);
  if (!lanes.length) return [panel("dep-none", null, muted(linkedOnly ? "No open issue is blocked by another open issue." : "No open work in this project."))];
  const laneIdx = new Map(lanes.map((l, i) => [M.lanes.indexOf(l), i]));
  const curPos = laneIdx.get(M.current) ?? 0;
  const maxStart = lanes.length - 1; // the picked lane always comes first, even near the end
  const start = Math.min(maxStart, Math.max(0, Number(pick("dep.lane", curPos)) || 0));
  const shown = lanes.slice(start, start + LANES_SHOWN);
  const visibleLane = new Set(shown.map((l) => M.lanes.indexOf(l)));
  const offset = shown[0].x;
  const width = shown[shown.length - 1].x + shown[shown.length - 1].width - offset;
  const { W, H, GY = 10, info } = M;
  // Each column of a lane draws its first ROWS_SHOWN cards; "Show all" draws the rest (to keep the
  // page inside herdr's render budget, big lanes start folded).
  const capOf = (li) => (pick(`dep.all.${li}`, false) ? Infinity : ROWS_SHOWN);
  const rowsOf = (l) => Math.min(l.rows, capOf(M.lanes.indexOf(l)));
  const laneH = (l) => Math.max(H, rowsOf(l) * (H + GY) - GY);
  const folded = (n) => n.hidden || n.row >= capOf(n.lane);
  const foldedIn = (li) => { let c = 0; for (const n of Object.values(info)) if (n.lane === li && folded(n)) c++; return c; };
  const HEAD = 52, height = HEAD + Math.max(...shown.map(laneH)) + 16;
  const sel = pick("dep.sel", null);
  const selInfo = sel ? info[sel] : null;
  const visible = (k) => { const n = info[k]; return n && visibleLane.has(n.lane) && !folded(n); };
  const laneName = (k) => M.lanes[info[k]?.lane]?.title ?? "";
  const label = (k) => `#${info[k]?.it.number ?? k.split("#")[1]}`;

  // Links between shown cards: ordinary, the selected card's, and conflicts (blocker in a later lane).
  let plain = PathBuilder.stroke(1.5), hot = PathBuilder.stroke(2), bad = PathBuilder.stroke(2).dash_array([6, 4]);
  let nPlain = 0, nHot = 0, nBad = 0;
  for (const e of M.edges) {
    if (!visible(e.a) || !visible(e.b)) continue;
    const p = info[e.a], q = info[e.b];
    const x1 = p.x - offset + W, y1 = HEAD + p.y + H / 2, x2 = q.x - offset, y2 = HEAD + q.y + H / 2;
    const back = x2 < x1;
    const mx = back ? Math.max(x1, x2) + 40 : (x1 + x2) / 2;
    const draw = (pb) => (back ? pb.move_to(x1, y1).cubic_bezier_to(x2, y2, x1 + 60, y1, x2 - 60, y2) : pb.move_to(x1, y1).cubic_bezier_to(x2, y2, mx, y1, mx, y2));
    if (e.conflict) { bad = draw(bad); nBad++; }
    else if (sel && (e.a === sel || e.b === sel)) { hot = draw(hot); nHot++; }
    else { plain = draw(plain); nPlain++; }
  }

  const laneBands = shown.map((l) => {
    const li = M.lanes.indexOf(l);
    const it = l.iter, more = foldedIn(li), all = capOf(li) === Infinity;
    return v_flex().id(`lane-${li}`).absolute().left(l.x - offset).top(0).w(l.width).h(height).rounded(12)
      .bg(l.tag === "Current" ? t.selected : t.surface).border(1).border_color(l.tag === "Current" ? t.input : t.border)
      .child(v_flex().px(LANE_PAD_V).pt(10).gap(2)
        .child(h_flex().gap(8).items_center()
          .child(div().text_size(13).font_semibold().child(l.title))
          .when(Boolean(l.tag), (el) => el.child(chip(l.tag, { h: 18 }))))
        .child(h_flex().gap(6).items_center().text_size(11.5).text_color(t.dim)
          .child(`${it ? `${fmtRange(it)} · ` : ""}${l.count} open · ${l.blocked} blocked`)
          .when(more > 0 || all, (el) => el.child(div().id(`lane-more-${li}`).cursor_pointer().text_color(t.accent).hover((st) => st.text_color(t.foreground))
            .on_click(() => setPick(`dep.all.${li}`, !all)).child(all ? "· Show fewer" : `· Show ${more} more`)))));
  });

  const cards = [];
  for (const l of shown) {
    const li = M.lanes.indexOf(l);
    for (const n of Object.values(info)) {
      if (n.lane !== li || folded(n)) continue;
      const it = n.it, on = n.k === sel;
      const conflict = n.inc.some((b) => info[b] && !info[b].it.outside && info[b].lane > n.lane);
      const offIn = n.inc.filter((b) => !visible(b)), offOut = n.out.filter((d) => !visible(d));
      const tip = [
        n.inc.length ? `Waits on ${n.inc.map((b) => `${label(b)} (${laneName(b)})`).join(", ")}` : "Blocked by nothing open",
        n.out.length ? `Blocks ${n.out.map((d) => `${label(d)} (${laneName(d)})`).join(", ")}` : null,
      ].filter(Boolean).join("\n");
      cards.push(v_flex().id(`dn-${n.k}`).absolute().left(n.x - offset).top(HEAD + n.y).w(W).h(H).px(10).py(7).gap(4).rounded(8).cursor_pointer()
        .bg(on ? t.selected : t.raised).border(on ? 2 : 1).border_color(on ? t.accent : conflict ? "#F2705F" : t.border)
        .hover((s) => s.border_color(t.accent))
        .tooltip(tip).on_click(() => setPick("dep.sel", on ? null : n.k))
        // Number, then the status in its GitHub color, then the link counts.
        .child(h_flex().gap(6).items_center().text_size(11).min_w(0)
          .child(div().flex_none().font_family("JetBrains Mono").text_color(t.dim).child(`#${it.number}`))
          .when(Boolean(it.status), (el) => el.child(div().flex_none().font_medium().text_color(ghColor(statusColor(data, it.status))).child(it.status)))
          .when(offIn.length > 0 || n.out.length > 0, (el) => el.child(div().flex_1().min_w(0).truncate().text_color(t.dim).child(
            [offIn.length ? `← ${offIn.length}` : null, n.out.length ? `blocks ${n.out.length}${offOut.length ? ` (${offOut.length} →)` : ""}` : null].filter(Boolean).join(" · ")))))
        .child(div().text_size(12).truncate().text_color(it.outside ? t.dim : t.foreground).child(it.title)));
    }
  }

  const jump = (k) => () => {
    const n = info[k];
    if (!n) return;
    const pos = laneIdx.get(n.lane) ?? 0;
    if (pos < start || pos >= start + LANES_SHOWN) setPick("dep.lane", pos);
    setPick("dep.sel", k);
  };
  const detail = selInfo ? panel("dep-detail", null,
    h_flex().gap(10).items_center()
      .child(div().font_family("JetBrains Mono").text_color(t.dim).child(`#${selInfo.it.number}`))
      .child(div().flex_1().min_w(0).truncate().font_semibold().child(selInfo.it.title))
      .child(div().text_size(12).text_color(t.dim).child(laneName(sel)))
      .child(button("dep-gh", "Open on GitHub", (_e, cx) => cx.open_url(selInfo.it.url), null, { icon: "external", h: 28 }))
      .child(div().id("dep-x").cursor_pointer().text_color(t.dim).on_click(() => setPick("dep.sel", null)).child("✕")),
    h_flex().gap(24).items_start()
      .child(v_flex().flex_1().gap(4).child(div().text_size(11).font_semibold().text_color(t.muted).child(`WAITS ON · ${selInfo.inc.length}`))
        .children(selInfo.inc.map((k) => h_flex().id(`dw-${k}`).gap(8).text_size(12.5).cursor_pointer().on_click(jump(k))
          .child(div().font_family("JetBrains Mono").text_color(t.dim).child(label(k))).child(div().flex_1().truncate().child(info[k]?.it.title ?? ""))
          .child(div().text_size(11.5).text_color(info[k] && !info[k].it.outside && info[k].lane > selInfo.lane ? "#F2705F" : t.dim).child(laneName(k))))))
      .child(v_flex().flex_1().gap(4).child(div().text_size(11).font_semibold().text_color(t.muted).child(`BLOCKS · ${selInfo.out.length}`))
        .children(selInfo.out.map((k) => h_flex().id(`db-${k}`).gap(8).text_size(12.5).cursor_pointer().on_click(jump(k))
          .child(div().font_family("JetBrains Mono").text_color(t.dim).child(label(k))).child(div().flex_1().truncate().child(info[k]?.it.title ?? ""))
          .child(div().text_size(11.5).text_color(info[k] && !selInfo.it.outside && info[k].lane < selInfo.lane ? "#F2705F" : t.dim).child(laneName(k))))))) : null;

  // Toolbar: Earlier, Later, the iteration dropdown, then "Outside this project" when there is one.
  const outsideIdx = lanes.findIndex((l) => l.outside);
  const iterLanes = lanes.map((l, i) => ({ l, i })).filter(({ l }) => !l.outside);
  const firstShown = lanes[start];
  const menuLabel = firstShown && !firstShown.outside ? `${firstShown.title}${firstShown.tag ? ` · ${firstShown.tag}` : ""}` : "Iterations";
  // Open/closed lives in shared state, like the lane itself: the same path Earlier/Later use.
  const go = (i) => () => setPick("dep.lane", i);
  const laneDropdown = dropdown({
    id: "dep-lanes", openKey: "dep.menu", label: menuLabel, value: start, width: MENU_W, onPick: (i) => setPick("dep.lane", i),
    options: iterLanes.map(({ l, i }) => ({ value: i, label: l.title, sub: [l.tag, l.iter ? fmtRange(l.iter) : null, `${l.count} open · ${l.blocked} blocked`].filter(Boolean).join(" · ") })),
  });
  const toolbar = h_flex().gap(8).items_center()
    .child(div().w(96).flex_none().child(button("dep-prev", "‹ Earlier", () => setPick("dep.lane", Math.max(0, start - 1)), null, { h: 28, disabled: start === 0 })))
    .child(div().w(84).flex_none().child(button("dep-next", "Later ›", () => setPick("dep.lane", Math.min(maxStart, start + 1)), null, { h: 28, disabled: start + LANES_SHOWN >= lanes.length })))
    .child(laneDropdown)
    .when(outsideIdx >= 0, (el) => el.child(seg("dep-outside", `Outside this project · ${lanes[outsideIdx].count}`, outsideIdx >= start && outsideIdx < start + LANES_SHOWN, go(outsideIdx))))
    .child(div().flex_1())
    .child(seg("dep-linked", linkedOnly ? "Linked work only" : "All open work", linkedOnly, () => setPick("dep.linked", !linkedOnly)));



  return [
    v_flex().relative().gap(14)
      .child(toolbar)
      .child(muted(`${M.linked} open blocking links.${M.conflicts ? ` ${M.conflicts} where the blocker is planned later than the work it blocks, or not planned at all (red, dashed).` : ""} Hover a card for its links; click one to trace them.`))
      .when(Boolean(detail), (el) => el.child(detail))
      .child(div().id("deps-scroll").w_full().overflow_x_scrollbar().pb(8).child(
        div().relative().w(width).h(height)
          .children(laneBands)
          .when(nPlain > 0, (el) => el.child(window.paint_path(plain.build(), t.muted).absolute().top(0).left(0).size_full()))
          .when(nBad > 0, (el) => el.child(window.paint_path(bad.build(), "#F2705F").absolute().top(0).left(0).size_full()))
          .when(nHot > 0, (el) => el.child(window.paint_path(hot.build(), t.accent).absolute().top(0).left(0).size_full()))
          .children(cards)))
      .when(Boolean(dropdownCatcher("dep.menu")), (el) => el.child(dropdownCatcher("dep.menu"))),
  ];
}
const LANE_PAD_V = 16;

const MENU_W = 240, MENU_LEFT = 96 + 8 + 84 + 8;

// ---------- Roadmap (from the "roadmap" model) ----------

function roadmap(self, data, M) {
  const t = theme(), c = cfg();
  const zoom = pick("rm.zoom", "month"), showTasks = Boolean(pick("rm.tasks", false)), showDone = Boolean(pick("rm.done", false));
  const R = (showTasks ? (showDone ? M.withTasksDone : M.withTasks) : (showDone ? M.withoutTasksDone : M.withoutTasks)) ?? M.withoutTasks;
  const controls = h_flex().gap(8).items_center()
    .child(div().text_size(12).text_color(t.dim).child("Zoom"))
    .child(seg("z-it", "Iteration", zoom === "iteration", () => setPick("rm.zoom", "iteration")))
    .child(seg("z-mo", "Month", zoom === "month", () => setPick("rm.zoom", "month")))
    .child(seg("z-q", "Quarter", zoom === "quarter", () => setPick("rm.zoom", "quarter")))
    .child(div().w(12))
    .child(seg("rm-tasks", showTasks ? "Hide tasks" : "Show tasks", showTasks, () => setPick("rm.tasks", !showTasks)))
    .child(seg("rm-done", showDone ? "Hide done" : "Show done", showDone, () => setPick("rm.done", !showDone)))
    .child(div().flex_1())
    .child(div().text_size(12).text_color(t.dim).child(`Bars use ${c.fields.start} → ${c.fields.target}, or the item's iteration.`));
  // What the bar colors mean: each item's Status, in its GitHub color.
  const key = h_flex().gap(14).flex_wrap().items_center().text_size(11.5).text_color(t.muted)
    .child(div().text_color(t.dim).child("Bar color = Status:"))
    .children((R.statuses ?? []).map((st) => h_flex().gap(6).items_center()
      .child(div().w(14).h(8).rounded(2).bg(`${ghColor(statusColor(data, st))}66`).border(1).border_color(`${ghColor(statusColor(data, st))}CC`)).child(st)));
  if (!R.placed) return [controls, panel("rm-none", null, muted(showDone ? `No item has ${c.fields.start}, ${c.fields.target} or an iteration yet.` : "No open item is scheduled. Show done to see finished work."))];
  const PX = { iteration: 26, month: 9, quarter: 3.2 }[zoom] ?? 9;
  const { min, max, rows } = R;
  const width = Math.ceil(((max - min) / DAY) * PX);
  const X = (ms) => ((ms - min) / DAY) * PX;
  const months = [];
  for (let d = new Date(min); d.getTime() < max; d = new Date(d.getFullYear(), d.getMonth() + 1, 1)) {
    months.push({ x: Math.max(0, X(new Date(d.getFullYear(), d.getMonth(), 1).getTime())), label: monthLabel(d.getTime(), zoom === "quarter" || d.getMonth() === 0) });
  }
  const iters = M.iterations.map((i) => ({ i, x: X(dateOnly(i.startDate)), w: i.duration * PX })).filter((x) => x.x + x.w > 0 && x.x < width);
  const ROW = 34, LABEL = 280, height = rows.length * ROW, todayX = X(Date.now());

  const labelCol = v_flex().w(LABEL).flex_none().border_r(1).border_color(t.border)
    .child(div().h(44).border_b(1).border_color(t.border))
    .children(rows.map((row, i) => !row.it
      ? h_flex().h(ROW).px(12).items_center().bg(t.canvas)
        .child(div().text_size(11).font_semibold().text_color(t.muted).truncate().child(row.none ? "NO FEATURE" : `${c.types.feature.toUpperCase()} #${row.head.number} · ${row.head.title}`))
      : h_flex().id(`rl-${i}`).h(ROW).px(12).gap(8).items_center().cursor_pointer().hover((s) => s.bg(t.hover)).on_click((_e, cx) => cx.open_url(row.it.url))
        .child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).child(`#${row.it.number}`))
        .child(div().flex_1().min_w(0).text_size(12.5).truncate().child(row.it.title))
        .when(Boolean(row.it.type), (el) => el.child(pill(row.it.type, typeColor(row.it.repo, row.it.type), true)))));

  const bands = [], barsEls = [];
  rows.forEach((row, i) => {
    if (!row.it) { bands.push(div().absolute().left(0).top(44 + i * ROW).w(width).h(ROW).bg(t.canvas)); return; }
    const color = ghColor(statusColor(data, row.it.status));
    const w = Math.max(10, X(row.e) - X(row.s));
    barsEls.push(h_flex().id(`rb-${i}`).absolute().left(X(row.s)).top(44 + i * ROW + 7).w(w).h(ROW - 14).px(8).items_center().rounded(5).cursor_pointer()
      .bg(`${color}40`).border(1).border_color(`${color}99`).hover((s) => s.bg(`${color}66`))
      .tooltip(`#${row.it.number} ${row.it.title} · ${row.it.status ?? "No status"}`)
      .on_click((_e, cx) => cx.open_url(row.it.url))
      .child(div().text_size(11.5).text_color(t.foreground).truncate().when(w > 80, (el) => el.child(row.it.title))));
  });

  const timeline = div().id("rm-scroll").flex_1().min_w(0).overflow_x_scrollbar().child(
    div().relative().w(width).h(44 + height)
      .children(months.map((mo) => div().absolute().left(mo.x).top(0).h(44 + height).border_l(1).border_color(t.border)
        .child(div().pl(6).pt(4).text_size(11).text_color(t.muted).child(mo.label))))
      .children(iters.map((x, i) => div().id(`it-${i}`).absolute().left(x.x).top(22).w(Math.max(2, x.w - 2)).h(18).px(6).rounded(4)
        .bg(x.i.tag === "Current" ? t.selected : t.raised).text_size(10.5).text_color(x.i.tag === "Current" ? t.foreground : t.dim).truncate()
        .tooltip(`${x.i.title} · ${fmtRange(x.i)}`).child(x.i.title)))
      .children(bands)
      .children(barsEls)
      .child(div().absolute().left(todayX).top(0).w(2).h(44 + height).bg(t.accent))
      .child(div().absolute().left(todayX + 5).top(4).px(5).rounded(4).bg(t.accent).text_color(t.accent_foreground).text_size(10.5).font_semibold().child("Today")));

  return [
    controls,
    key,
    h_flex().w_full().rounded(12).bg(t.surface).border(1).border_color(t.border).overflow_hidden().child(labelCol).child(timeline),
    R.total > rows.length ? muted(`Showing the first ${rows.length} of ${R.total} rows.${showTasks ? " Hide tasks to see more of the plan." : ""}`) : null,
  ];
}

// ---------- the page ----------

const TABS = [["graphs", "Graphs", "graph", "charts"], ["deps", "Dependencies", "deps", "deps"], ["roadmap", "Roadmap", "roadmap", "roadmap"]];

export const pm = {
  init() {},
  render(cx) {
    const t = theme();
    const { conf, data, error } = selectedProject("pm.project");
    const wait = notReady(conf, data, error);
    if (wait) return wait;
    const key = projectKey(conf);
    const tab = pick("pm.tab", "graphs");
    const kind = (TABS.find((x) => x[0] === tab) ?? TABS[0])[3];
    const M = model(kind, key);
    const body = !M ? [muted("Preparing…")]
      : M.error ? [panel("pm-err", null, muted(`Couldn't build this view: ${M.error}`))]
      : kind === "deps" ? dependencies(this, data, M) : kind === "roadmap" ? roadmap(this, data, M) : graphs(this, data, M);
    return v_flex().size_full()
      .child(v_flex().flex_none().px(28).pt(20).gap(12).border_b(1).border_color(t.border)
        .child(h_flex().gap(10).items_center()
          .child(div().text_size(18).font_semibold().child(data.title))
          .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(conf.repo))
          .child(div().flex_1())
          .when(Boolean(M) && isStale(kind, key), (el) => el.child(div().text_size(12).text_color(t.dim).child("Updating…")))
          .child(button("pm-gh", "Open in GitHub", (_e, cx) => cx.open_url(data.url), null, { icon: "external" })))
        .child(h_flex().gap(2).children(TABS.map(([id, label, ic]) => {
          const on = tab === id;
          return h_flex().id(`pt-${id}`).h(36).px(12).gap(7).items_center().cursor_pointer().text_size(13)
            .text_color(on ? t.foreground : t.muted).hover((s) => s.text_color(t.foreground))
            .when(on, (el) => el.border_b(2).border_color(t.accent))
            .on_click(() => { setPick("pm.drill", null); setPick("pm.tab", id); })
            .child(icon(ic, 15)).child(label);
        }))))
      .child(v_flex().id("pm-body").flex_1().min_h(0).overflow_y_scrollbar().px(28).py(20).gap(14).children(body.filter(Boolean)));
  },
};
