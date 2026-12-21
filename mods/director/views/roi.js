// ROI: the economics of agent work, after "Economics of Agent Value" (§4, §5): unit cost per
// accepted outcome (U = TCAD ÷ A, A = O × R), net contribution as cost avoidance
// (N = A × (U₀ − U₁)), the rolled acceptance funnel, the escalation rule by harness and model,
// and estimated savings from local models. Every figure carries its period P.
// The model is built outside render (lib/roi.js, in the status bar's timer); this only draws it.
// It is one project's: the repository picked in the project pane beside it (views/nav.js). Cost lines that name
// no repository are in it whole.
import { div, PathBuilder } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, openOverlay } from "herdr";
import { panel, muted, button, chip, shortDate, ago, icon } from "../lib/ui.js";
import { pick, setPick, openRepos } from "../lib/nav.js";
import { R, roiModel, roiRepo, periodDays, PERIODS, sourceStatus, refreshRoi, githubCovers } from "../lib/roi.js";
import { DAY, stageFallout, WORK_KINDS } from "../lib/roi-math.js";

// The categorical palette pm.js uses (validated for the dark surface); hues follow the entity.
export const PALETTE = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c"];
export const OTHER = "#8A9199";
const ASSIGNED = new Map();
const colorFor = (key) => { if (!ASSIGNED.has(key)) ASSIGNED.set(key, PALETTE[ASSIGNED.size % PALETTE.length]); return ASSIGNED.get(key); };
// Outcome colors (status meaning): accepted good, corrected warning, regressed/rejected serious, pending/open neutral.
// Outcome groups for the bar: provisional acceptances join accepted, and merged-in-window PRs that needed a fix
// join corrected, so the bar matches the acceptance rate. Each entry: [key, label, color, count from counts].
const OUTCOME = [
  ["accepted", "Accepted first time", "#3FBFA0", (c) => c.accepted + (c.provisional ?? 0)],
  ["corrected", "Merged after a fix", "#E8A33D", (c) => c.corrected + (c.pending - (c.provisional ?? 0))],
  ["regressed", "Reverted or blamed", "#F2705F", (c) => c.regressed],
  ["rejected", "Closed unmerged", "#B5524A", (c) => c.rejected],
  ["open", "Still open", "#3A424B", (c) => c.open],
];
const COST = [["tok", "C_tok · tokens (cash: overages)", PALETTE[0]], ["hum", "C_hum · human time", PALETTE[1]], ["cmp", "C_cmp · compute", PALETTE[2]], ["lic", "C_lic · licenses", PALETTE[3]], ["ena", "C_ena · enablement", PALETTE[4]]];

const pct = (v) => `${Math.max(0, Math.min(100, v)).toFixed(3)}%`;
const niceMax = (v) => { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)); return [1, 2, 2.5, 5, 10].map((m) => m * p).find((x) => x >= v); };
const commas = (n) => String(Math.round(Math.abs(n))).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
export const money = (v) => {
  if (v == null || !Number.isFinite(v)) return "—";
  const s = v < 0 ? "−" : "";
  const a = Math.abs(v);
  return a >= 100 ? `${s}$${commas(a)}` : `${s}$${a.toFixed(2)}`;
};
export const compact = (v) => {
  if (v == null || !Number.isFinite(v)) return "—";
  const a = Math.abs(v), s = v < 0 ? "−" : "";
  if (a >= 1e9) return `${s}${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}${(a / 1e6).toFixed(1)}M`;
  if (a >= 1e4) return `${s}${Math.round(a / 1e3)}k`;
  if (a >= 1e3) return `${s}${(a / 1e3).toFixed(1)}k`;
  return `${s}${Math.round(a * 10) / 10}`;
};
export const rate = (r) => (r == null ? "—" : `${Math.round(r * 100)}%`);
const ratio = (x) => (x == null || !Number.isFinite(x) ? "—" : `${x.toFixed(2)}×`);
export const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const dayLabel = (d) => shortDate(Date.parse(`${d}T12:00:00Z`));

// ---------- chart parts (pm.js's approach: native paths for lines, elements for bars) ----------

/** A small (?) whose tooltip carries the explanation, so panels don't need paragraphs. */
export function help(id, text) {
  const t = theme();
  return div().id(id).size(16).flex_none().flex().items_center().justify_center().rounded_full().border(1).border_color(t.input)
    .text_size(10).font_semibold().text_color(t.dim).cursor_pointer().tooltip(text).hover((st) => st.text_color(t.foreground).border_color(t.accent)).child("?");
}

/** A row of cards that share its width evenly (flex), wrapping when there isn't room for each one's minimum. */
export function cards(...items) {
  return h_flex().gap(14).flex_wrap().items_stretch()
    .children(items.filter(Boolean).map((c) => c.flex_basis(0).flex_grow(1).min_w(380)));
}

export function frame(id, title, subtitle, legend, body, foot, tip) {
  const t = theme();
  return v_flex().id(id).flex_1().min_w(380).gap(12).p(16).rounded(12).bg(t.surface).border(1).border_color(t.border)
    .child(h_flex().items_start().gap(10)
      .child(v_flex().flex_1().gap(2)
        .child(h_flex().gap(6).items_center().child(div().text_size(13.5).font_semibold().child(title)).when(Boolean(tip), (el) => el.child(help(`${id}-help`, tip))))
        .when(Boolean(subtitle), (el) => el.child(div().text_size(12).text_color(t.dim).child(subtitle))))
      .when(Boolean(legend?.length), (el) => el.child(h_flex().gap(12).flex_wrap().max_w(420).children(legend.map(([name, color, kind]) =>
        h_flex().gap(6).items_center().text_size(11.5).text_color(t.muted)
          .child(kind === "line" ? div().w(14).h(2).rounded(1).bg(color) : kind === "dash" ? div().w(14).h(0).border_t(2).border_dashed().border_color(color) : div().size(9).rounded(2).bg(color))
          .child(name))))))
    .child(body)
    .when(Boolean(foot), (el) => el.child(div().text_size(11.5).text_color(t.dim).line_height(1.45).child(foot)));
}

/** Plot area from yMin to yMax: gridlines, layers, x labels. */
function plot(id, yMin, yMax, xLabels, layers, fmt = compact, h = 170) {
  const t = theme();
  const ticks = [0, 0.5, 1];
  const grid = window.paint_path(ticks.reduce((pb, f) => pb.move_to("0%", pct(100 - f * 100)).line_to("100%", pct(100 - f * 100)), PathBuilder.stroke(1).dash_array([3, 4])).build(), t.border)
    .absolute().top(0).left(0).size_full();
  const zero = yMin < 0 ? window.paint_path(PathBuilder.stroke(1).move_to("0%", pct(yPos(0, yMin, yMax))).line_to("100%", pct(yPos(0, yMin, yMax))).build(), t.input).absolute().top(0).left(0).size_full() : null;
  return v_flex().gap(6)
    .child(h_flex().gap(8).h(h)
      .child(v_flex().w(44).h_full().justify_between().items_end().text_size(10.5).text_color(t.dim).font_family("JetBrains Mono")
        .children([...ticks].reverse().map((f) => div().child(fmt(yMin + (yMax - yMin) * f)))))
      .child(div().id(`${id}-plot`).relative().flex_1().h_full().border_b(1).border_color(t.input).child(grid)
        .when(Boolean(zero), (el) => el.child(zero)).children(layers.flat(Infinity).filter(Boolean))))
    .child(h_flex().pl(52).justify_between().text_size(10.5).text_color(t.dim).font_family("JetBrains Mono")
      .children(xLabels.map((l) => div().child(l))));
}
const xAt = (i, n) => (n <= 1 ? 50 : (i / (n - 1)) * 100);
const yPos = (v, min, max) => 100 - ((v - min) / (max - min || 1)) * 100;
const layer = (path, color) => window.paint_path(path, color).absolute().top(0).left(0).size_full();

function linePath(values, min, max, width = 2, dash) {
  let pb = PathBuilder.stroke(width);
  if (dash) pb = pb.dash_array(dash);
  values.forEach((v, i) => { const x = pct(xAt(i, values.length)), y = pct(yPos(v, min, max)); pb = i ? pb.line_to(x, y) : pb.move_to(x, y); });
  return pb.build();
}

/** Column hover targets over a line chart: one per x, its tooltip lists every series there. A flex row over
 *  the plot, so the columns tile it exactly: each point's column reaches halfway to its neighbours, so the
 *  first and last are half as wide. */
function hoverColumns(id, n, tipAt) {
  if (!n) return [];
  return [h_flex().absolute().top(0).left(0).size_full().children(Array.from({ length: n }, (_x, i) =>
    div().id(`${id}-h${i}`).h_full().flex_basis(0).flex_grow(n > 1 && (i === 0 || i === n - 1) ? 1 : 2)
      .hover((st) => st.bg("#FFFFFF0D")).tooltip(tipAt(i))))];
}

/** A line chart over xs. series: [{ name, color, values, dash? }]. */
function lineChart(id, xs, series, { fmt = compact, xLabel = (x) => x, tipValue = fmt } = {}) {
  const all = series.flatMap((s) => s.values);
  const lo = Math.min(0, ...all), hi = Math.max(0, ...all);
  const max = niceMax(hi), min = lo < 0 ? -niceMax(-lo) : 0;
  const n = xs.length;
  const labels = n ? [xLabel(xs[0]), xLabel(xs[Math.floor((n - 1) / 2)]), xLabel(xs[n - 1])] : [];
  return plot(id, min, max, labels, [
    series.map((s) => (n > 1 ? layer(linePath(s.values, min, max, 2, s.dash), s.color) : null)),
    hoverColumns(id, n, (i) => `${xLabel(xs[i])}\n${series.map((s) => `${s.name}: ${tipValue(s.values[i])}`).join("\n")}`),
  ], fmt);
}

/** The least height, in px, a non-zero segment of a stacked bar is drawn at: a line a few percent of its bar (Plans next to Your time) would otherwise vanish under the 2px divider. */
export const SEG_MIN_H = 4;
/** Stacked columns. cols: [{ label, segs: [{ v, color, name }] }]; a 2px surface gap between segments. */
export function stackedBars(id, cols, fmt = compact) {
  const t = theme();
  const max = niceMax(Math.max(1, ...cols.map((c) => c.segs.reduce((a, s) => a + s.v, 0))));
  const n = cols.length;
  const labels = n ? [cols[0].label, cols[Math.floor((n - 1) / 2)].label, cols[n - 1].label] : [];
  const body = h_flex().absolute().top(0).left(0).size_full().items_end().gap(2)
    .children(cols.map((c, ci) => {
      const total = c.segs.reduce((a, s) => a + s.v, 0);
      const segs = c.segs.filter((s) => s.v > 0);
      return div().id(`${id}-c${ci}`).flex_1().h_full().flex().flex_col().justify_end().items_center()
        .tooltip(`${c.label}: ${fmt(total)}${segs.length ? `\n${[...segs].reverse().map((s) => `${s.name}: ${fmt(s.v)}`).join("\n")}` : ""}`)
        .child(v_flex().w_full().max_w(28).h(pct((total / max) * 100)).min_h(total > 0 ? 2 : 0).rounded_t(4).overflow_hidden()
          .children([...segs].reverse().map((s, si) => div().w_full().h(pct((s.v / total) * 100)).min_h(SEG_MIN_H).bg(s.color).when(si > 0, (el) => el.border_t(2).border_color(t.surface)))));
    }));
  return plot(id, 0, max, labels, [body], fmt);
}

/** One labeled horizontal bar row. */
export function hbar(id, label, value, max, color, text, tip, valueW, textColor) {
  const t = theme();
  if (tip != null && typeof tip !== "string") tip = String(tip);
  const v = Math.max(0, Math.min(value, max)), rest = Math.max(0, max - v);
  // All flex: the columns share the row by flex_grow, and the fill and the empty track grow in
  // proportion to the value and what's left of max.
  return h_flex().id(id).gap(10).items_center().text_size(12.5).when(Boolean(tip), (el) => el.tooltip(tip))
    .child(div().flex_basis(0).flex_grow(2).min_w(0).truncate().text_color(t.muted).child(label))
    .child(h_flex().flex_basis(0).flex_grow(3).min_w(40).h(14)
      .child(div().h_full().flex_basis(0).flex_grow(v).min_w(v > 0 ? 2 : 0).rounded_r(4).bg(color))
      .child(div().h_full().flex_basis(0).flex_grow(rest || (v ? 0 : 1))))
    .child(div().flex_none().when(valueW != null, (el) => el.w(valueW)).text_right().font_family("JetBrains Mono").text_size(12).when(textColor != null, (el) => el.font_semibold().text_color(textColor)).child(text));
}

/** Bar rows that line up: the number column is the same width in every row and in every card (room for 16
 *  characters, such as "100% · 9999/9999", or the card's longest number if that's longer; 12 px JetBrains Mono
 *  advances 0.6 em a character), so labels and bars start and end at the same place in cards of one width.
 *  rows: hbar's arguments without valueW. */
const BAR_VALUE_CHARS = 16;
export function bars(rows) {
  const w = Math.ceil(Math.max(BAR_VALUE_CHARS, ...rows.map((r) => String(r[5] ?? "").length)) * 7.2) + 2;
  return v_flex().gap(8).children(rows.map(([id, label, value, max, color, text, tip, textColor]) => hbar(id, label, value, max, color, text, tip, w, textColor)));
}

/** A single horizontal stacked bar with a legend under it. parts: [{ key, label, v, color }]. */
export function stackBar(id, parts, fmt) {
  const t = theme();
  const total = parts.reduce((a, p) => a + Math.max(0, p.v), 0);
  const shown = parts.filter((p) => p.v > 0);
  return v_flex().gap(10)
    .child(h_flex().id(id).w_full().h(16).rounded(4).overflow_hidden().bg(t.input)
      .children(shown.map((p, i) => div().id(`${id}-${p.key}`).h_full().flex_basis(0).flex_grow(p.v).bg(p.color)
        .when(i > 0, (el) => el.border_l(2).border_color(t.surface)).tooltip(`${p.label}: ${fmt(p.v)} (${Math.round((p.v / (total || 1)) * 100)}%)`))))
    .child(h_flex().gap(14).flex_wrap().children(parts.map((p) => h_flex().gap(6).items_center().text_size(11.5).text_color(t.muted)
      .child(div().size(9).rounded(2).bg(p.color)).child(`${p.label}: ${fmt(p.v)}`))));
}

export function seg(id, label, on, onClick) {
  const t = theme();
  return div().id(id).h(26).px(10).flex().items_center().rounded(6).text_size(12).cursor_pointer()
    .bg(on ? t.selected : t.surface).border(1).border_color(on ? t.input : t.border).text_color(on ? t.foreground : t.muted).on_click(onClick).child(label);
}

export function tile(id, label, big, sub, note, tip) {
  const t = theme();
  return v_flex().id(id).flex_1().min_w(190).gap(6).p(16).rounded(12).bg(t.surface).border(1).border_color(t.border)
    .child(h_flex().gap(6).items_center().child(div().text_size(11).font_semibold().text_color(t.muted).child(label.toUpperCase())).when(Boolean(tip), (el) => el.child(help(`${id}-help`, tip))))
    .child(div().font_family("JetBrains Mono").text_size(28).child(big))
    .when(Boolean(sub), (el) => el.child(div().text_size(12).text_color(t.dim).line_height(1.4).child(sub)))
    .when(Boolean(note), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(note)));
}

export const tableRow = (cells, widths, opts = {}) => {
  const t = theme();
  return h_flex().gap(10).items_center().py(5).text_size(12.5)
    .when(Boolean(opts.head), (el) => el.text_size(11).font_semibold().text_color(t.muted).border_b(1).border_color(t.border))
    .children(cells.map((c, i) => div().when(widths[i] === 0, (el) => el.flex_1().min_w(0).truncate()).when(widths[i] > 0, (el) => el.w(widths[i]).flex_none())
      .when(i > 0 && !opts.left, (el) => el.text_right()).when(i > 0 && !opts.head, (el) => el.font_family("JetBrains Mono").text_size(12)).child(c == null || c === "" ? " " : String(c))));
};

// ---------- sections ----------
// ---------- the redesigned page: numbers first, charts next, explanations in (?) ----------

const bucketLabel = (b) => (b.size === 1 ? shortDate(b.start) : `wk ${shortDate(b.start)}`);

function kpis(M) {
  const c = M.cur, prev = M.prev;
  const delta = (now, before, lowerIsBetter) => {
    // A period with no PRs is no baseline: its cost was plans and nothing else.
    if (now == null || before == null || !before || !prev.O) return "";
    const d = (now - before) / before;
    const good = lowerIsBetter ? d < 0 : d > 0;
    return `${d > 0 ? "▲" : "▼"} ${Math.abs(Math.round(d * 100))}% ${good ? "better" : "worse"} than the ${M.periodDays} days before`;
  };
  // Compare like with like: only the days that have token data (the ledger can start after the period does).
  const covered = M.trend.filter((b) => (b.apiEq || 0) > 0);
  const paidCovered = covered.reduce((a, b) => a + (b.aiPaid || 0), 0), apiCovered = covered.reduce((a, b) => a + (b.apiEq || 0), 0);
  const value = apiCovered > 0 && paidCovered > 0 ? apiCovered / paidCovered : null;
  return h_flex().gap(14).flex_wrap().items_stretch()
    .child(tile("roi-u", "Cost per accepted PR", c.U == null ? "—" : money(c.U), c.U == null ? "No accepted PRs yet" : [`Cash: ${money(c.Ucash)}`, delta(c.U, prev.U, true)].filter(Boolean).join(" · "),
      c.total <= 0 ? "Set your plans in Cost inputs" : null,
      "Everything agent work cost you in the period (plans, overages, GitHub, compute, your time, enablement) divided by the PRs that were accepted first time and held. Lower is better. Cash leaves out your time and enablement: only what was paid out."))
    .child(tile("roi-r", "Accepted first time", rate(c.R), c.decided ? `${c.counts.accepted + (c.counts.provisional ?? 0)} of ${c.decided} merged or closed${c.counts.provisional ? ` · ${c.counts.provisional} provisional` : ""}` : "No decided PRs yet",
      null, `A PR counts once it's merged with no Not Ready verdict, never dropped from a train, and not reverted or blamed by a bug within ${M.conf.stabilizationDays} days. PRs merged more recently are still pending.`))
    .child(tile("roi-a", "Accepted PRs", c.A == null ? "—" : String(Math.round(c.A)), `of ${c.O} opened`, null, "Task PRs opened in the period × the acceptance rate (train PRs aren't counted)."))
    .child(tile("roi-t", "Total cost", money(c.total), delta(c.total, prev.total, true), null, "Plans + overages + compute + your time + enablement (tooling work spread over its life)."))
    .child(tile("roi-v", "Value for money", value == null ? "—" : `${value.toFixed(1)}×`, value == null ? "Needs your plan costs and token data" : `${money(apiCovered)} of API usage for ${money(paidCovered)}${covered.length < M.trend.length ? ` (${covered.length} ${covered[0]?.size === 1 ? "days" : "weeks"} with token data)` : ""}`,
      null, "What your agents' tokens would have cost at published API prices, divided by what you actually paid. Above 1× means your plans cost less than paying per token."));
}

function lineOf(M, key, map = (v) => v) {
  const pts = M.trend.map((b) => ({ b, v: b[key] })).filter((x) => x.v != null && Number.isFinite(x.v));
  return { xs: pts.map((x) => x.b), values: pts.map((x) => map(x.v)) };
}

function unitCostChart(M) {
  const l = lineOf(M, "U");
  return frame("roi-uc", "Cost per accepted PR", null, null,
    l.values.length > 1 ? lineChart("roi-uc-l", l.xs, [{ name: "Cost per accepted PR", values: l.values, color: PALETTE[0] }], { fmt: money, xLabel: bucketLabel })
      : muted("Not enough accepted PRs yet to draw a trend."), null,
    "Per day or week. Gaps are periods with no accepted PR yet (recent PRs are still inside the stabilization window).");
}

function acceptanceChart(M) {
  const l = lineOf(M, "R", (r) => r * 100);
  return frame("roi-ac", "Accepted first time", null, null,
    l.values.length > 1 ? lineChart("roi-ac-l", l.xs, [{ name: "Accepted", values: l.values, color: PALETTE[2] }], { fmt: (v) => `${Math.round(v)}%`, xLabel: bucketLabel })
      : muted("Not enough decided PRs yet to draw a trend."), null,
    "Share of PRs opened in each day or week that were accepted first time and held.");
}

function valueChart(M) {
  let paid = 0, api = 0;
  const xs = M.trend.filter(b => b.apiEq != null), P = [], A = [];
  for (const b of xs) { paid += b.aiPaid || 0; api += b.apiEq || 0; P.push(paid); A.push(api); }
  const any = api > 0 || paid > 0;
  return frame("roi-val", "What you paid vs. API prices", null, [["Paid", PALETTE[3], "line"], ["Same tokens at API prices", PALETTE[0], "line"]],
    any && xs.length > 1 ? lineChart("roi-val-l", xs, [{ name: "Paid", values: P, color: PALETTE[3] }, { name: "At API prices", values: A, color: PALETTE[0] }], { fmt: money, xLabel: bucketLabel })
      : muted(xs.length < 2 ? "Two periods with priced token usage are needed to draw the comparison." : "Set your plans in Cost inputs to compare."), null,
    "Cumulative for periods with priced usage. Paid includes agent plans and overages. API prices use the configured per-token rates.");
}

const LINE_COLORS = { planning: PALETTE[0], development: PALETTE[2], qa: PALETTE[3], review: PALETTE[4], other: OTHER, gh: PALETTE[5], hum: PALETTE[1], cmp: "#7a5cc7", ena: "#2fb7c9" };
function costByLineChart(M) {
  const kindNames = Object.fromEntries(WORK_KINDS.map((k) => [k.key, k.name]));
  const names = { ...kindNames, gh: "GitHub", hum: "Your time", cmp: "Compute", ena: "Enablement" };
  const keys = [...WORK_KINDS.map((k) => k.key), "gh", "hum", "cmp", "ena"];
  // The agents' spend (plans, overages and account-tied compute charged to this project) is split by the kind of work; Compute is what no account owns.
  const val = (b, k) => (kindNames[k] ? b.kinds?.[k] : k === "cmp" ? b.computeWhole : b.costs?.[k]) || 0;
  const cols = M.trend.map((b) => ({ label: bucketLabel(b), segs: keys.map((k) => ({ v: val(b, k), color: LINE_COLORS[k], name: names[k] })) }));
  const any = cols.some((c) => c.segs.some((x) => x.v > 0));
  const pct = (x) => `${Math.round(x * 1000) / 10}%`;
  const acct = (M.scope?.accounts ?? []).map((r) => `${r.name}: ${money(r.cost)} · this project ${pct(r.share)} · charged ${money(r.charged)}${r.note ? ` (${r.note})` : ""}`);
  const unattr = (M.scope?.unattributed ?? []).map((u) => `${u.name} ${compact(u.tokens)} tokens`);
  const accountText = acct.length ? `\nBy account (a plan's cost is shared by tokens used): ${acct.join("; ")}.${unattr.length ? ` Not attributed to a project, charged to none: ${unattr.join(", ")}.` : ""}` : "";
  const kindText = `\nAgent spend by kind of work, this period: ${WORK_KINDS.map((k) => `${k.name} ${money(M.cur.kinds?.[k.key] || 0)}`).join("; ")}. Each account's charge is divided by the tokens this project's sessions of each kind used on it. ${WORK_KINDS.map((k) => `${k.name}: ${k.what}`).join(". ")}.`;
  return frame("roi-cbl", "Cost by line", null, keys.map((k) => [names[k], LINE_COLORS[k], "box"]),
    any ? stackedBars("roi-cbl-b", cols, money) : muted("Set your plans in Cost inputs."), null,
    `Agent lines: your subscriptions, overages and compute tied to an account, spread over time and split by the kind of work the agents did. GitHub: what GitHub billed your organizations, day by day (${ghBreakdown(M)}). Your time: Questions, merges by hand and prompts × minutes, plus oversight hours from the first PR on (${M.cur.events?.merge ?? 0} merges by hand; ${M.cur.events?.mergeAutomated ?? 0} automated, not counted). Enablement: tooling PRs spread over their life.${accountText}${kindText}`);
}

const CI_KINDS = [["task", "Task PRs", PALETTE[0]], ["train", "Trains", PALETTE[2]], ["other", "Main, Dependabot, other", OTHER]];
const mins = (m) => (m == null ? "—" : m >= 600 ? `${compact(m / 60)} h` : `${Math.round(m)} min`);

/** Actions runner minutes per bucket, by what they ran for. */
function ciChart(M) {
  const c = M.cur.ci;
  const tip = "Billable minutes of GitHub-hosted runners (each job rounded up to a minute, as GitHub bills it; self-hosted runners are free), from each workflow run's jobs. A run belongs to the PR it ran for (its pull request, or \"PR #n\" in a code-scanning run's name), a train, or neither. Each run gets a share of the Actions dollars GitHub billed in the period, by its minutes weighted for the runner's price; each harness and model then pays its own PRs' CI.";
  if (!c?.runs) return frame("roi-ci", "CI runner minutes", null, null, muted(M.githubOwners?.some((o) => o.kind === "org") ? "Reading workflow runs from GitHub…" : "No organization-owned repositories: a personal account's Actions are free."), null, tip);
  const cols = M.trend.map((b) => ({ label: bucketLabel(b), segs: CI_KINDS.map(([k, name, color]) => ({ v: b.ci?.[k] || 0, color, name })) }));
  const pt = c.perTask;
  const sub = [`${mins(c.minutes)} in ${c.runs} runs`, pt.n ? `task PRs: median ${mins(pt.minutes.median)} and ${money(pt.cost)} each` : null, c.covered ? null : "still reading older runs"].filter(Boolean).join(" · ");
  return frame("roi-ci", "CI runner minutes", sub, CI_KINDS.map(([k, name, color]) => [`${name}: ${mins(c.byKind[k].minutes)}`, color, "box"]),
    stackedBars("roi-ci-b", cols, mins), null, tip);
}

/** The task PRs and trains that used the most CI this period. */
function ciTopPanel(M) {
  const c = M.cur.ci;
  const top = c ? [...c.perPr.entries()].sort((a, b) => b[1].minutes - a[1].minutes).slice(0, 8) : [];
  const max = top[0]?.[1].minutes ?? 0;
  return panel("roi-ci-top", "Most CI per PR",
    top.length ? bars(top.map(([key, x], i) => [`roi-cit-${i}`, `#${key.split("#")[1]}${M.trainNumbers?.has(key) ? " (train)" : ""}`, x.minutes, max, PALETTE[0], `${mins(x.minutes)} · ${money(x.cost)}`, `${x.runs} runs`])) : muted("No CI runs measured for PRs in this period yet."));
}

/** GitHub's billed lines this period by product, and which owners it covers, for the Cost by line tooltip. */
function ghBreakdown(M) {
  const by = Object.entries(M.cur.direct?.ghByProduct ?? {}).sort((a, b) => b[1] - a[1]);
  const owners = M.githubOwners ?? [];
  const free = owners.filter((o) => o.kind === "user").map((o) => o.owner);
  const failed = owners.filter((o) => o.error).map((o) => `${o.owner}: ${o.error}`);
  return [by.length ? `this period ${by.map(([k, v]) => `${k} ${money(v)}`).join(", ")}` : "nothing billed this period",
    free.length ? `${free.join(", ")} is a personal account, free` : null, failed.length ? `couldn't read ${failed.join("; ")}` : null].filter(Boolean).join("; ");
}

function outcomeBar(M) {
  const c = M.cur;
  const parts = OUTCOME.map(([k, label, color, count]) => ({ key: k, label, v: count(c.counts), color }));
  return frame("roi-out", `${c.O} task PRs opened`, null, null,
    c.O ? v_flex().gap(10).child(stackBar("roi-out-bar", parts, (v) => String(v))).children([evidenceList(c)].filter(Boolean)) : muted("No task PRs in this period."), null,
    `Accepted first time: merged with no Not Ready verdict and still standing after ${M.conf.stabilizationDays} days. Corrected: merged after a Not Ready or a train drop. Regressed: reverted, or a bug blames it. Pending: merged too recently to judge.`);
}

function flowChart(M) {
  const f = M.cur.flow, l = lineOf(M, "lead");
  const fmtH = (h) => (h == null ? "—" : h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${(h / 24).toFixed(1)} d`);
  return frame("roi-flow", "Time to merge", `Median ${fmtH(f.lead.median)} · 90% within ${fmtH(f.lead.p90)}${f.queue.n ? ` · waiting after Complete ${fmtH(f.queue.median)}` : ""}`, null,
    l.values.length > 1 ? lineChart("roi-flow-l", l.xs, [{ name: "Median opened → merged", values: l.values, color: PALETTE[4] }], { fmt: fmtH, xLabel: bucketLabel })
      : muted("Not enough merged PRs yet."), null,
    "Elapsed time from a PR opening to merging. It's waiting time, not effort, so it never adds to cost. Time after Complete is recorded from today.");
}




/** The evidence behind each regressed PR, so the owner can audit it. */
function evidenceList(c) {
  const t = theme();
  const reg = c.settled.filter((s) => s.outcome === "regressed");
  if (!reg.length) return null;
  const open = Boolean(pick("roi.evidence", false));
  return v_flex().gap(6)
    .child(h_flex().id("roi-ev-toggle").gap(6).items_center().cursor_pointer().text_size(12.5).text_color(t.muted).hover((s) => s.text_color(t.foreground))
      .on_click(() => setPick("roi.evidence", !open))
      .child(icon(open ? "chevron-down" : "chevron-right", 14)).child(`Why ${plural(reg.length, "PR")} regressed`))
    .when(open, (el) => el.children(reg.slice(0, 60).map((s, i) => v_flex().id(`roi-ev-${i}`).gap(2).pl(20).py(3)
      .child(h_flex().id(`roi-ev-pr-${i}`).gap(8).items_center().cursor_pointer().on_click((_e, cx) => cx.open_url(s.pr.url))
        .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`#${s.pr.number}`))
        .child(div().flex_1().min_w(0).truncate().text_size(12.5).child(s.pr.title ?? "")))
      .children(s.evidence.slice(0, 3).map((e, j) => div().id(`roi-ev-${i}-${j}`).pl(4).text_size(11.5).text_color(t.dim).truncate()
        .when(Boolean(e.url), (el2) => el2.cursor_pointer().hover((st) => st.text_color(t.foreground)).on_click((_e, cx) => cx.open_url(e.url)))
        .tooltip(e.text).child(`${shortDate(e.at)} · ${e.text}`)))))
      .when(reg.length > 60, (el2) => el2.child(dimLine(`and ${reg.length - 60} more`))));
}

// Explanations live behind a small "(?) Details" tooltip instead of paragraphs under each panel.
let DIM = 0;
const dimLine = (text) => h_flex().gap(6).items_center().text_size(11.5).text_color(theme().dim).child(help(`roi-d-${DIM++}`, text)).child("Details");



function contribution(M) {
  const t = theme();
  if (M.U0 == null) return panel("roi-dn", "Net contribution", muted("N needs a baseline: roi.baselineUnitCost (U₀, the pre-adoption cost per accepted outcome on the same cost scope) and roi.baselineNote (how it was derived). Set both in Cost inputs. U above needs no baseline."));
  const d = M.dN;
  const rows = d ? [["Volume: more accepted outcomes at the previous margin", d.volume], ["Rate: previous volume at the new unit cost", d.rate], ["Interaction", d.interaction], ["Total ΔN", d.total]] : [];
  return panel("roi-dn", `Net contribution · cost avoidance (not cash) · last ${M.periodDays} days vs the ${M.periodDays} before`,
    h_flex().gap(24).flex_wrap()
      .child(v_flex().gap(2).child(muted("This period")).child(div().font_family("JetBrains Mono").text_size(18).child(money(M.N))))
      .child(v_flex().gap(2).child(muted("Previous period")).child(div().font_family("JetBrains Mono").text_size(18).child(money(M.Nprev))))
      .child(v_flex().gap(2).child(muted("U₀ baseline")).child(div().font_family("JetBrains Mono").text_size(18).child(money(M.U0)))),
    d ? v_flex().children([tableRow(["ΔN decomposition (§4.8)", "Amount", "Share"], [0, 120, 70], { head: true }),
      ...rows.map(([k, v], i) => tableRow([k, money(v), d.total ? `${Math.round((v / d.total) * 100)}%` : "—"], [0, 120, 70]).id(`roi-dn-${i}`))])
      : muted("ΔN needs accepted outcomes and costs in both periods."),
    dimLine(`Baseline: ${M.conf.baselineNote}. N moves with U₀; U does not. Every additional accepted outcome is valued at the full U₀, so a demand-constrained team should discount the volume term.`));
}

function funnelPanel(M) {
  const t = theme(), F = M.funnel;
  return panel("roi-funnel", `Where PRs fall out · ${rate(F.rolled)} make it through`,
    bars(F.stages.map((s, i) => [`roi-f-${i}`, s.label, s.rate ?? 0, 1, rateColor(s.rate), stageFallout(s).text, s.provisional ? `${s.note} (${s.provisional} still inside their window, counted as passing for now)` : s.note, rateColor(s.rate)])),
    dimLine("Stage pass rates multiply: four stages at 95% roll up to 81% (§4.6). Trains are read from train-metadata, else from the train PR's Included PRs table and Left out list; set roi.trainChecks to use check runs instead. A stage with no data is left out of the product."));
}

// Fewer decided PRs than this and a rate or a comparison is more guess than measurement.
const MIN_DECIDED = 5;
const CLOSE = 1.25, FAR = 2; // up to 1.25x the best's cost per accepted PR is close enough; past 2x the work should move
const GOOD = "#3FBFA0", WARN = "#c98500", BAD = "#F2705F";
const rateColor = (r) => (r == null ? theme().dim : r >= 0.8 ? GOOD : r >= 0.6 ? WARN : BAD);

/** What to do about one harness · model, from its cost per accepted PR next to the best one's. */
function verdictOf(r, best) {
  if (r.key === "unattributed") return null;
  if (r.decided < MIN_DECIDED) return { label: "Too few PRs", kind: "few", note: `Only ${r.decided} decided. Run more work on it before judging.` };
  if (best && r.key === best.key) return { label: "Use this", kind: "best", note: "The cheapest way to get a PR accepted." };
  if (r.U == null || !best) return null;
  const x = r.U / best.U, save = r.U - best.U;
  if (x <= CLOSE) return { label: "About as good", kind: "close", note: `${ratio(x)} the best's cost per accepted PR: no real difference.` };
  if (x <= FAR) return { label: "Costs more", kind: "more", note: `${ratio(x)} the best's cost per accepted PR (${money(save)} more each). Use it only when the work needs it.` };
  return { label: "Move work off it", kind: "off", note: `${ratio(x)} the best's cost per accepted PR (${money(save)} more each).` };
}

const SKIP = (k) => k === "unattributed" || k === "no-developer";
const hrs = (sec) => (sec >= 3600 ? `${(sec / 3600).toFixed(1)} h` : `${Math.round(sec / 60)} min`);

/** Who filled each role: use only, since acceptance judges the developer. */
function rolesList(G) {
  const t = theme(), roles = (G.roles ?? []).filter((r) => r.role !== "developer");
  if (!roles.length) return null;
  return v_flex().gap(8).pt(6)
    .child(div().text_size(11).font_semibold().text_color(t.muted).child("OTHER ROLES · USE ONLY"))
    .child(div().text_size(11.5).text_color(t.dim).child("These roles don't write the change, so a PR being accepted doesn't measure them. They're shown by how much they were used, not graded."))
    .children(roles.map((r, i) => v_flex().id(`roi-role-${i}`).gap(2)
      .child(h_flex().gap(8).items_center().text_size(12.5).child(div().font_semibold().child(r.role)).child(div().text_size(11.5).text_color(t.dim).child(`${plural(r.prs, "PR")} · ${hrs(r.active)}`)))
      .child(div().text_size(12).text_color(t.muted).child(r.models.map((m) => `${m.key} (${plural(m.prs, "PR")}, ${hrs(m.active)})`).join(" · ")))));
}

function agentsPanel(M) {
  const t = theme(), G = M.agents;
  const sel = pick("roi.risk", "all"), risk = sel !== "all" && G.byRisk?.[sel] ? sel : "all";
  // PRs with no agent recorded, or none as developer, are human work or have no metadata: nothing to compare, so they're left out.
  const rows = (risk === "all" ? G.rows : G.byRisk[risk].rows).filter((r) => !SKIP(r.key));
  const best = rows.filter((r) => !SKIP(r.key) && r.decided >= MIN_DECIDED && r.U != null).sort((a, b) => a.U - b.U)[0] ?? null;
  // What moving the pricier models' accepted PRs to the best one would have saved, at the best one's cost.
  const saving = best ? rows.filter((r) => r.key !== best.key && !SKIP(r.key) && r.decided >= MIN_DECIDED && r.U > best.U * CLOSE && r.A > 0)
    .reduce((a, r) => a + (r.U - best.U) * r.A, 0) : 0;
  const KIND = { best: GOOD, close: GOOD, more: WARN, off: BAD, few: t.dim };

  const summary = best ? v_flex().gap(4)
    .child(div().text_size(15).font_semibold().child(risk === "all" ? `Use ${best.key} for development by default` : `Use ${best.key} for ${risk === "unrated" ? "unrated" : risk} changes`))
    .child(div().text_size(12.5).text_color(t.muted).child(`A PR that gets accepted costs ${money(best.U)} on it, the lowest of the models with enough PRs to judge (${rate(best.R)} of its ${plural(best.decided, "decided PR")} were accepted).`
      + (saving > 0 ? ` Doing the work that cost more elsewhere at that price would have saved about ${money(saving)} in this period.` : "")))
    .when(saving > 0, (el) => el.child(div().text_size(11.5).text_color(t.dim).child("That assumes it would do as well on the other models' work. Harder work may need a pricier model.")))
    : v_flex().gap(4)
      .child(div().text_size(15).font_semibold().child("No clear recommendation yet"))
      .child(div().text_size(12.5).text_color(t.muted).child(`Needs at least ${MIN_DECIDED} decided PRs developed by a harness · model that recorded itself as the developer.`));

  const col = (w, el) => el.w(w).flex_none();
  const head = h_flex().gap(10).items_center().py(5).text_size(11).font_semibold().text_color(t.muted).border_b(1).border_color(t.border)
    .child(div().flex_1().min_w(0).child("Harness · model"))
    .child(col(70, div().text_right().child("PRs tried")))
    .child(col(150, div().text_right().child("Accepted")))
    .child(col(150, div().text_right().child("Cost per accepted PR")))
    .child(col(140, div().text_right().child("What to do")));
  const row = (r, i) => {
    const v = verdictOf(r, best);
    return h_flex().id(`roi-ag-${i}`).gap(10).items_center().py(8).text_size(12.5).border_b(1).border_color(t.border)
      .child(v_flex().flex_1().min_w(0).gap(2)
        .child(div().min_w(0).truncate().text_color(t.foreground).child(r.key))
        .child(div().min_w(0).truncate().text_size(11.5).text_color(t.dim).child(v?.note ?? " ")))
      .child(col(70, div().text_right().font_family("JetBrains Mono").text_size(12).child(String(r.attempts))))
      .child(col(150, h_flex().gap(8).items_center().justify_end()
        .child(div().w(60).h(6).flex_none().rounded(3).bg(t.input).child(div().h_full().rounded(3).w(`${Math.round((r.R ?? 0) * 100)}%`).bg(rateColor(r.R))))
        .child(div().w(40).text_right().font_family("JetBrains Mono").text_size(12).child(rate(r.R)))))
      .child(col(150, div().text_right().font_family("JetBrains Mono").text_size(12.5).when(v?.kind === "best", (el) => el.font_semibold().text_color(GOOD)).child(money(r.U))))
      .child(col(140, h_flex().justify_end().child(v ? chip(v.label, { color: KIND[v.kind], h: 22 }) : div())));
  };
  const table = rows.length ? v_flex().child(head).children(rows.map(row)) : muted("No task PRs in this period.");

  return panel("roi-agents", "Which model to use for development",
    rows.length ? summary : null,
    v_flex().gap(14).child(div().text_size(11.5).text_color(t.dim).child("Compared by developer only: a PR is credited to the model that wrote it. Models used for scope, security or project management are not in this table."))
      .when((G.levels ?? []).length > 1, (el) => el.child(v_flex().gap(6)
        .child(div().text_size(11).font_semibold().text_color(t.muted).child("RISK OF THE CHANGE · compare models on work of the same risk"))
        .child(h_flex().gap(6).flex_wrap()
          .child(seg("roi-risk-all", `All (${plural(G.rows.filter((r) => !SKIP(r.key)).reduce((a, r) => a + r.attempts, 0), "PR")})`, risk === "all", () => setPick("roi.risk", "all")))
          .children(G.levels.map((l) => seg(`roi-risk-${l}`, `${l === "unrated" ? "Unrated" : l} (${G.byRisk[l].prs})`, risk === l, () => setPick("roi.risk", l)))))))
      .child(table).when(Boolean(rolesList(G)), (el) => el.child(rolesList(G))),
    dimLine(`A PR is credited to its developer agent (the role that writes the change); architect, security and other roles are listed by use, not graded. Cost per accepted PR is what a PR that lands costs you on average, failures included: the harness · model's share of full cost (TCAD shared among groups by agent ${G.basis === "tokens" ? "tokens" : "active time"}; pr-metadata, else ledger sessions on the PR's branch; roi.costAttribution switches to ${G.basis === "tokens" ? "active" : "tokens"}) divided by the PRs accepted (U). Accepted is the share of decided PRs that were accepted (R). Rows are judged against the cheapest one with at least ${MIN_DECIDED} decided PRs: within ${ratio(CLOSE)} of it is about as good, up to ${ratio(FAR)} costs more, past that the work should move. This is the same test as §4.7's escalation rule (a pricier model pays only when C₂÷C₁ < R₂÷R₁, which is exactly U₂ < U₁), without the pairs.`));
}

function typesPanel(M) {
  const rows = M.byType;
  return panel("roi-types", "Acceptance by kind of work",
    rows.length ? bars(rows.map((r, i) => [`roi-ty-${i}`, `${r.type} (${r.O})`, r.R ?? 0, 1, PALETTE[i % PALETTE.length], r.R == null ? `no decided · ${r.O} open/pending` : `${rate(r.R)} · ${r.counts.accepted + r.counts.provisional}/${r.decided}`])) : muted("No task PRs in this period."),
    dimLine("From the closing issue's type and labels, then the PR's labels: documentation, bug, feature (Feature, Requirement, Task), tooling/chore (tooling, chore, ci, the enablement labels)."));
}

function tokensChart(M) {
  const S = M.tokSeries;
  if (!S.length) return frame("roi-tok", "Tokens by harness and model", `Last ${M.periodDays} days`, null, muted("No session ledger lines in this period."));
  const top = S.slice(0, 5), rest = S.slice(5);
  const series = [...top.map((s) => ({ ...s, color: colorFor(s.key) })), ...(rest.length ? [{ key: "Other", color: OTHER, values: M.buckets.map((_b, i) => rest.reduce((a, s) => a + s.values[i], 0)) }] : [])];
  const cols = M.buckets.map((b, i) => ({ label: b.size === 1 ? shortDate(b.start) : `wk ${shortDate(b.start)}`, segs: series.map((s) => ({ v: s.values[i], color: s.color, name: s.key })) }));
  return frame("roi-tok", "Tokens by harness and model", null,
    series.map((s) => [s.key, s.color, "box"]), stackedBars("roi-tok-b", cols), null);
}

function agentsChart(M) {
  const rows = M.agentHours;
  const max = Math.max(0, ...rows.map((r) => r.hours));
  return frame("roi-agent-hours", "Agent active hours by agent", `Last ${M.periodDays} days (session ledger activeSeconds and tokens, by the agent each session ran as)`, null,
    rows.length ? bars(rows.slice(0, 10).map((r, i) => [`roi-ah-${i}`, r.agent, r.hours, max, PALETTE[0], `${compact(r.hours)} h · ${compact(r.tokens)} tok`])) : muted("No session ledger lines in this period."));
}

// ---------- local models (CONTRACT §7) ----------

function localSection(M) {
  const t = theme(), L = M.local, conf = M.conf;
  const anyTokens = L.total.prompt + L.total.output > 0;
  const status = sourceStatus("inference");
  const head = h_flex().gap(10).items_center().pt(6)
    .child(div().text_size(15).font_semibold().child("Local models"))
    .child(div().text_size(12).text_color(t.dim).child(`Last ${M.periodDays} days · ~/.process/state/inference on ${plural(status.machines.length, "machine")}${M.scope ? " · every project together: a sample names no repository" : ""}`));
  if (!anyTokens) return [head, panel("roi-local-none", null, muted(status.loading ? "Reading inference samples…" : "No local inference samples in this period. They appear when a machine runs Director's inference server (its sampler writes ~/.process/state/inference/<day>.jsonl every 5 minutes)."))];

  const mode = pick("roi.localMode", "total");
  const days = L.series.map((d) => d.day);
  const models = M.localModels.slice(0, 6);
  const val = (dm) => (dm ? (mode === "prompt" ? dm.prompt : mode === "output" ? dm.output : dm.prompt + dm.output) : 0);
  const usage = frame("roi-lu", "Tokens per local model", `Per day, ${mode === "total" ? "prompt + output" : mode} tokens`,
    models.map((m) => [m, colorFor(`local:${m}`), "line"]),
    v_flex().gap(10)
      .child(h_flex().gap(6).child(seg("roi-lm-total", "Total", mode === "total", () => setPick("roi.localMode", "total")))
        .child(seg("roi-lm-prompt", "Prompt", mode === "prompt", () => setPick("roi.localMode", "prompt")))
        .child(seg("roi-lm-output", "Output", mode === "output", () => setPick("roi.localMode", "output"))))
      .child(lineChart("roi-lu-c", days, models.map((m) => ({ name: m, color: colorFor(`local:${m}`), values: M.localDaily.map((d) => val(d.models[m])) })), { xLabel: dayLabel })),
    `Samples with the server down carry zero tokens, so gaps are real. ${L.total.upHours ? `${compact(L.total.upHours)} server-hours up.` : ""}`);

  const priced = L.total.gross > 0;
  const formula = `Estimated API-equivalent cost avoided = Σ (prompt tokens × input price + output tokens × output price) of the paid model each local model displaces (roi.localDisplaces, else roi.localDefaultDisplaces${conf.localDefaultDisplaces ? ` = ${conf.localDefaultDisplaces}` : ""}; prices from roi.apiEquivalent per million), minus local running cost (roi.localCost: watts × hours up × kWh price, plus hardware ÷ life months). An estimate, never cash and never in TCAD or N; on subscriptions the real gain is plan-limit headroom.`;
  const savings = priced
    ? frame("roi-ls", "Estimated savings", `Estimated API-equivalent cost avoided per day, and cumulative net, last ${M.periodDays} days`,
      [["Gross displaced", PALETTE[2], "line"], ["Local running cost", PALETTE[1], "line"], ["Net", PALETTE[0], "line"], ["Cumulative net", t.dim, "dash"]],
      v_flex().gap(14)
        .child(lineChart("roi-ls-d", days, [
          { name: "Gross displaced", color: PALETTE[2], values: L.series.map((d) => d.gross) },
          { name: "Local running cost", color: PALETTE[1], values: L.series.map((d) => d.power + d.hardware) },
          { name: "Net", color: PALETTE[0], values: L.series.map((d) => d.net) },
        ], { fmt: money, xLabel: dayLabel }))
        .child(lineChart("roi-ls-c", days, [{ name: "Cumulative net", color: t.dim, dash: [5, 4], values: L.series.map((d) => d.cumulative) }], { fmt: money, xLabel: dayLabel })),
      formula)
    : frame("roi-ls", "Estimated savings", "Tokens only until prices are set", null,
      muted(`Set roi.apiEquivalent (prices per million tokens for the paid models) and roi.localDefaultDisplaces or roi.localDisplaces (which paid model each local one stands in for) in Cost inputs to turn on the savings figures.${L.unpriced.length ? ` No price yet for what ${L.unpriced.slice(0, 4).join(", ")} displace${L.unpriced.length === 1 ? "s" : ""}.` : ""}`), formula);

  const W = [0, 150, 80, 80, 90, 90, 90];
  const table = panel("roi-lt", `Per model · last ${M.periodDays} days · estimated`,
    v_flex()
      .child(tableRow(["Local model", "Displaces", "Prompt", "Output", "Gross", "Running", "Net"], W, { head: true }))
      .children(L.models.map((m, i) => tableRow([m.model, m.displaced ?? "—", compact(m.prompt), compact(m.output), m.priced ? money(m.gross) : "no price", money(m.cost), m.priced ? money(m.net) : "—"], W).id(`roi-lt-${i}`)))
      .child(tableRow(["Total", "", compact(L.total.prompt), compact(L.total.output), priced ? money(L.total.gross) : "—", money(L.total.power + L.total.hardware), priced ? money(L.total.net) : "—"], W).id("roi-lt-total")),
    L.uncosted.length ? dimLine(`No roi.localCost for ${L.uncosted.join(", ")}: their running cost counts as $0.`) : null);

  const shareSeries = M.share.map((d) => (d.local + d.paid > 0 ? (d.local / (d.local + d.paid)) * 100 : 0));
  const share = frame("roi-lp", "Local vs paid token share", `Local tokens as a share of all tokens per day (paid: session ledger)`, [["Local share", PALETTE[2], "line"]],
    lineChart("roi-lp-c", days, [{ name: "Local share", color: PALETTE[2], values: shareSeries }], { fmt: (v) => `${Math.round(v)}%`, xLabel: dayLabel }),
    `Over the period: ${compact(M.share.reduce((a, d) => a + d.local, 0))} local and ${compact(M.share.reduce((a, d) => a + d.paid, 0))} paid tokens. Paid tokens include cached input, which local servers don't report separately.`);

  return [head, cards(usage, savings), cards(share, table)];
}

// ---------- status and warnings ----------

function statusLine(M) {
  const t = theme(), g = R.gh, led = sourceStatus("ledger");
  const ghText = g.loading ? "GitHub: reading…" : g.error ? `GitHub: ${g.error}` : g.at ? `GitHub read ${ago(g.at)} (${g.prs.length} PRs, ${g.trains.length} trains)` : "GitHub: waiting";
  const ls = M?.scope?.ledger;
  const ledText = led.loading ? "ledger: reading…" : `ledger: ${led.machines.reduce((a, m) => a + m.files, 0)} day files on ${plural(led.machines.length, "machine")}${ls ? ` (${compact(ls.counted)} session rows of this project; ${compact(ls.elsewhere)} of other repositories and ${compact(ls.noRepo)} that name none aren't counted)` : ""}`;
  const errs = [...led.machines, ...sourceStatus("inference").machines].filter((m) => m.error);
  return h_flex().gap(10).items_center().flex_wrap().text_size(12).text_color(g.error ? "#F2705F" : t.dim)
    .child(div().child(ghText)).child(div().text_color(t.dim).child(`· ${ledText}`))
    .when(errs.length > 0, (el) => el.child(div().text_color("#F2705F").child(`· ${errs.map((m) => `${m.name ?? "this computer"}: ${m.error}`).join("; ")}`)))
    .when(Boolean(R.buildError), (el) => el.child(div().text_color("#F2705F").child(`· couldn't build: ${R.buildError}`)));
}

function warnings(M) {
  if (!M.warnings.length) return null;
  const t = theme();
  return v_flex().id("roi-warn").gap(6).p(12).rounded(10).bg("#251E10").border(1).border_color("#5C4719")
    .children(M.warnings.map((w, i) => h_flex().id(`roi-w-${i}`).gap(8).items_start().text_size(12.5).text_color(t.blocked)
      .child(div().flex_none().child("!")).child(div().flex_1().line_height(1.4).child(w.text))));
}

const openSettings = () => openOverlay({ mod: "director", props: { view: "roi-settings" }, kind: "dialog", width: 720, height: 760 });

export const roiView = {
  init() {},
  render() {
    const t = theme();
    DIM = 0;
    const P = periodDays();
    const M = roiModel();
    const repo = roiRepo();
    const header = v_flex().flex_none().px(28).pt(20).pb(14).gap(10).border_b(1).border_color(t.border)
      .child(h_flex().gap(10).items_center().flex_wrap()
        .child(div().text_size(18).font_semibold().child("ROI"))
        .when(Boolean(repo), (el) => el.child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(repo)))
        .child(div().text_size(12).text_color(t.dim).child(`Last ${P} days (${shortDate(Date.now() - P * DAY)} – today)`))
        .child(div().flex_1())
        .child(h_flex().gap(6).children(PERIODS.map((d) => seg(`roi-p-${d}`, `${d} days`, P === d, () => { setPick("roi.period", d); R.settingsKey = null; }))))
        .child(button("roi-refresh", "Refresh", () => refreshRoi(), null, { icon: "refresh", h: 28 }))
        .child(button("roi-settings", "Cost inputs…", () => openSettings(), "primary", { icon: "settings", h: 28 })))
      .child(statusLine(M));
    let body;
    if (!repo) body = [panel("roi-norepo", null, muted("ROI tracks the repositories that have a GitHub project (the ones that run the process), one at a time. None has one yet: add a repository, or give one its project."), h_flex().child(button("roi-addrepo", "Add a repository", () => openRepos(), "primary")))];
    else if (!M || M.periodDays !== P) body = [muted(R.gh.loading ? "Reading PRs from GitHub…" : "Preparing…")];
    else if (!githubCovers()) body = [
      panel("roi-ghwait", null, R.gh.error && !R.gh.loading
        ? v_flex().gap(10).child(div().text_size(12.5).text_color("#F2705F").child(`GitHub didn't answer: ${R.gh.error}`)).child(h_flex().child(button("roi-retry", "Try again", () => refreshRoi(), null, { h: 28 })))
        : muted(`Reading PRs, trains and Bugs from GitHub for the last ${2 * P} days (this period and the one before it)…`)),
      ...localSection(M),
    ];
    else body = [
      warnings(M),
      kpis(M),
      cards(unitCostChart(M), acceptanceChart(M)),
      cards(valueChart(M), costByLineChart(M)),
      cards(tokensChart(M), agentsChart(M)),
      cards(outcomeBar(M), funnelPanel(M)),
      cards(flowChart(M), typesPanel(M)),
      cards(ciChart(M), ciTopPanel(M)),
      ...localSection(M),
      agentsPanel(M),
      M.U0 != null ? contribution(M) : null,
    ];
    return v_flex().size_full()
      .child(header)
      .child(v_flex().id("roi-body").flex_1().min_h(0).overflow_y_scrollbar().px(28).py(20).gap(14).children(body.filter(Boolean)));
  },
};
