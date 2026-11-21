// ROI: the economics of agent work, after "Economics of Agent Value" (§4, §5): unit cost per
// accepted outcome (U = TCAD ÷ A, A = O × R), net contribution as cost avoidance
// (N = A × (U₀ − U₁)), the rolled acceptance funnel, the escalation rule by harness and model,
// and estimated savings from local models. Every figure carries its period P.
// The model is built outside render (lib/roi.js, in the status bar's timer); this only draws it.
import { div, PathBuilder } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, openOverlay } from "herdr";
import { panel, muted, button, chip, shortDate, ago, icon } from "../lib/ui.js";
import { cfg } from "../lib/store.js";
import { pick, setPick, openRepos } from "../lib/nav.js";
import { R, wantRoi, roiModel, periodDays, PERIODS, sourceStatus, refreshRoi, githubCovers } from "../lib/roi.js";
import { DAY } from "../lib/roi-math.js";

// The categorical palette pm.js uses (validated for the dark surface); hues follow the entity.
const PALETTE = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c"];
const OTHER = "#8A9199";
const ASSIGNED = new Map();
const colorFor = (key) => { if (!ASSIGNED.has(key)) ASSIGNED.set(key, PALETTE[ASSIGNED.size % PALETTE.length]); return ASSIGNED.get(key); };
// Outcome colors (status meaning): accepted good, corrected warning, regressed/rejected serious, pending/open neutral.
const OUTCOME = [
  ["accepted", "Accepted first pass", "#3FBFA0"], ["corrected", "Merged after a corrective cycle", "#E8A33D"],
  ["regressed", "Regressed (Bug in window)", "#F2705F"], ["rejected", "Closed unmerged", "#B5524A"],
  ["pending", "Pending stabilization", "#6B7480"], ["open", "Still open", "#3A424B"],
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
const compact = (v) => {
  if (v == null || !Number.isFinite(v)) return "—";
  const a = Math.abs(v), s = v < 0 ? "−" : "";
  if (a >= 1e9) return `${s}${(a / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${s}${(a / 1e6).toFixed(1)}M`;
  if (a >= 1e4) return `${s}${Math.round(a / 1e3)}k`;
  if (a >= 1e3) return `${s}${(a / 1e3).toFixed(1)}k`;
  return `${s}${Math.round(a * 10) / 10}`;
};
const rate = (r) => (r == null ? "—" : `${Math.round(r * 100)}%`);
const ratio = (x) => (x == null || !Number.isFinite(x) ? "—" : `${x.toFixed(2)}×`);
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const dayLabel = (d) => shortDate(Date.parse(`${d}T12:00:00Z`));

// ---------- chart parts (pm.js's approach: native paths for lines, elements for bars) ----------

/** A small (?) whose tooltip carries the explanation, so panels don't need paragraphs. */
function help(id, text) {
  const t = theme();
  return div().id(id).size(16).flex_none().flex().items_center().justify_center().rounded_full().border(1).border_color(t.input)
    .text_size(10).font_semibold().text_color(t.dim).cursor_pointer().tooltip(text).hover((st) => st.text_color(t.foreground).border_color(t.accent)).child("?");
}

function frame(id, title, subtitle, legend, body, foot, tip) {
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

/** Column hover targets over a line chart: one per x, its tooltip lists every series there. */
function hoverColumns(id, n, tipAt) {
  const w = 100 / Math.max(1, n);
  const out = [];
  for (let i = 0; i < n; i++) {
    const left = n <= 1 ? 0 : Math.max(0, xAt(i, n) - w / 2);
    out.push(div().id(`${id}-h${i}`).absolute().top(0).h_full().left(pct(left)).w(pct(w)).hover((s) => s.bg("#FFFFFF0D")).tooltip(tipAt(i)));
  }
  return out;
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

/** Stacked columns. cols: [{ label, segs: [{ v, color, name }] }]; a 2px surface gap between segments. */
function stackedBars(id, cols, fmt = compact) {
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
          .children([...segs].reverse().map((s, si) => div().w_full().h(pct((s.v / total) * 100)).bg(s.color).when(si > 0, (el) => el.border_t(2).border_color(t.surface)))));
    }));
  return plot(id, 0, max, labels, [body], fmt);
}

/** One labeled horizontal bar row. */
function hbar(id, label, value, max, color, text, tip) {
  const t = theme();
  return h_flex().id(id).gap(10).items_center().text_size(12.5).when(Boolean(tip), (el) => el.tooltip(tip))
    .child(div().w(190).flex_none().truncate().text_color(t.muted).child(label))
    .child(div().flex_1().h(14).relative()
      .child(div().absolute().left(0).top(0).h_full().w(pct(max > 0 ? (value / max) * 100 : 0)).min_w(value > 0 ? 2 : 0).rounded_r(4).bg(color)))
    .child(div().w(150).flex_none().text_right().font_family("JetBrains Mono").text_size(12).child(text));
}

/** A single horizontal stacked bar with a legend under it. parts: [{ key, label, v, color }]. */
function stackBar(id, parts, fmt) {
  const t = theme();
  const total = parts.reduce((a, p) => a + Math.max(0, p.v), 0);
  const shown = parts.filter((p) => p.v > 0);
  return v_flex().gap(10)
    .child(h_flex().id(id).w_full().h(16).rounded(4).overflow_hidden().bg(t.input)
      .children(shown.map((p, i) => div().id(`${id}-${p.key}`).h_full().w(pct((p.v / (total || 1)) * 100)).bg(p.color)
        .when(i > 0, (el) => el.border_l(2).border_color(t.surface)).tooltip(`${p.label}: ${fmt(p.v)} (${Math.round((p.v / (total || 1)) * 100)}%)`))))
    .child(h_flex().gap(14).flex_wrap().children(parts.map((p) => h_flex().gap(6).items_center().text_size(11.5).text_color(t.muted)
      .child(div().size(9).rounded(2).bg(p.color)).child(`${p.label} ${fmt(p.v)}`))));
}

function seg(id, label, on, onClick) {
  const t = theme();
  return div().id(id).h(26).px(10).flex().items_center().rounded(6).text_size(12).cursor_pointer()
    .bg(on ? t.selected : t.surface).border(1).border_color(on ? t.input : t.border).text_color(on ? t.foreground : t.muted).on_click(onClick).child(label);
}

function tile(id, label, big, sub, note, tip) {
  const t = theme();
  return v_flex().id(id).flex_1().min_w(190).gap(6).p(16).rounded(12).bg(t.surface).border(1).border_color(t.border)
    .child(h_flex().gap(6).items_center().child(div().text_size(11).font_semibold().text_color(t.muted).child(label.toUpperCase())).when(Boolean(tip), (el) => el.child(help(`${id}-help`, tip))))
    .child(div().font_family("JetBrains Mono").text_size(28).child(big))
    .when(Boolean(sub), (el) => el.child(div().text_size(12).text_color(t.dim).line_height(1.4).child(sub)))
    .when(Boolean(note), (el) => el.child(div().text_size(11.5).text_color(t.blocked).child(note)));
}

const tableRow = (cells, widths, opts = {}) => {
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
    if (now == null || before == null || !before) return "";
    const d = (now - before) / before;
    const good = lowerIsBetter ? d < 0 : d > 0;
    return `${d > 0 ? "▲" : "▼"} ${Math.abs(Math.round(d * 100))}% ${good ? "better" : "worse"} than the ${M.periodDays} days before`;
  };
  // Compare like with like: only the days that have token data (the ledger can start after the period does).
  const covered = M.trend.filter((b) => (b.apiEq || 0) > 0);
  const paidCovered = covered.reduce((a, b) => a + (b.total || 0), 0), apiCovered = covered.reduce((a, b) => a + (b.apiEq || 0), 0);
  const value = apiCovered > 0 && paidCovered > 0 ? apiCovered / paidCovered : null;
  return h_flex().gap(14).flex_wrap()
    .child(tile("roi-u", "Cost per accepted PR", c.U == null ? "—" : money(c.U), c.U == null ? "No accepted PRs yet" : delta(c.U, prev.U, true),
      c.total <= 0 ? "Set your plans in Cost inputs" : null,
      "Everything agent work cost you in the period (plans, overages, compute, your time, enablement) divided by the PRs that were accepted first time and held. Lower is better."))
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
  const xs = M.trend, P = [], A = [];
  for (const b of xs) { paid += b.total || 0; api += b.apiEq || 0; P.push(paid); A.push(api); }
  const any = api > 0 || paid > 0;
  return frame("roi-val", "What you paid vs. API prices", null, [["Paid", PALETTE[3], "line"], ["Same tokens at API prices", PALETTE[0], "line"]],
    any && xs.length > 1 ? lineChart("roi-val-l", xs, [{ name: "Paid", values: P, color: PALETTE[3] }, { name: "At API prices", values: A, color: PALETTE[0] }], { fmt: money, xLabel: bucketLabel })
      : muted("Set your plans in Cost inputs to compare."), null,
    "Cumulative over the period. API prices are the published per-token rates for Claude and OpenAI models (built in; override in config.json).");
}

function costByLineChart(M) {
  const names = { lic: "Plans", tok: "Overages", hum: "Your time", cmp: "Compute", ena: "Enablement" };
  const keys = ["lic", "tok", "hum", "cmp", "ena"];
  const cols = M.trend.map((b) => ({ label: bucketLabel(b), segs: keys.map((k, i) => ({ v: b.costs?.[k] || 0, color: PALETTE[i], name: names[k] })) }));
  const any = cols.some((c) => c.segs.some((x) => x.v > 0));
  return frame("roi-cbl", "Cost by line", null, keys.map((k, i) => [names[k], PALETTE[i], "box"]),
    any ? stackedBars("roi-cbl-b", cols, money) : muted("Set your plans in Cost inputs."), null,
    "Plans: your subscriptions, spread over time. Overages: months you entered. Your time: Questions, merges and prompts × minutes, plus oversight hours. Enablement: tooling PRs spread over their life.");
}

function outcomeBar(M) {
  const c = M.cur;
  const parts = OUTCOME.map(([k, label, color]) => ({ key: k, label, v: c.counts[k], color }));
  return frame("roi-out", `${c.O} task PRs opened`, null, null,
    c.O ? stackBar("roi-out-bar", parts, (v) => String(v)) : muted("No task PRs in this period."), null,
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


function headline(M) {
  const c = M.cur, P = `P = ${M.periodDays} days`;
  const noCost = c.total <= 0;
  return h_flex().gap(14).flex_wrap()
    .child(tile("roi-u", "Unit cost · U", c.U == null ? "—" : money(c.U),
      c.U == null ? (c.decided ? "No attempt was accepted, so U is undefined." : `No decided attempts in ${P} yet.`) : `TCAD ÷ A per accepted outcome, ${P}. Previous ${M.periodDays} days: ${money(M.prev.U)}.`,
      noCost ? "TCAD is $0: set cost inputs." : null))
    .child(tile("roi-n", "Net contribution · N", M.N == null ? "—" : money(M.N),
      M.U0 == null ? "Needs a baseline unit cost U₀ and how it was derived (Cost inputs)." : `Cost avoidance (not cash): A × (U₀ ${money(M.U0)} − U), ${P}.`))
    .child(tile("roi-a", "Accepted outcomes · A", c.A == null ? "—" : compact(c.A),
      `A = O × R = ${c.O} × ${rate(c.R)}, ${P}. ${c.counts.accepted} accepted so far; R covers ${plural(c.decided, "decided attempt")}.`))
    .child(tile("roi-t", "Total cost · TCAD", money(c.total), `C_tok + C_hum + C_cmp + C_lic + C_ena, ${P}.${M.cur.apiEq != null ? ` API-equivalent tokens: ${money(M.cur.apiEq)} (not in TCAD).` : ""}`));
}

function outcomes(M) {
  const t = theme(), c = M.cur;
  const parts = OUTCOME.map(([k, label, color]) => ({ key: k, label, v: c.counts[k], color }));
  return panel("roi-outcomes", `Outcomes · O = ${c.O} task PRs opened in the last ${M.periodDays} days`,
    c.O ? stackBar("roi-out-bar", parts, (v) => String(v)) : muted("No task PRs opened in this period in your repositories (train PRs, titled [train], are not attempts)."),
    div().text_size(12).text_color(t.dim).line_height(1.45).child(`R is first-pass acceptance: merged (directly or by a train) with no corrective cycle (no Not Ready verdict before merge, no changes requested, never left out of a train for a failure or dropped with a closed train), and still standing ${M.conf.stabilizationDays} days after merge: not reverted (a revert PR or commit naming its number or SHA), no Bug or fix attributing cause to it ("caused by", "introduced by", "regression from", "broke", "culprit" followed by its number or SHA), and no Bug labeled regression linking it. A Bug that only mentions it doesn't count. PRs merged less than ${M.conf.stabilizationDays} days ago are pending and left out of R; so are open ones. A = O × R applies R to every attempt.`),
    verdictNote(c),
    evidenceList(c),
    R.gh.notes?.length ? dimLine(R.gh.notes.join(" · ")) : null);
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

function verdictNote(c) {
  const marker = c.prs.some((p) => (p.verdicts ?? []).some((v) => v.source === "marker"));
  const loose = c.prs.some((p) => (p.verdicts ?? []).some((v) => v.source === "comment"));
  if (!loose) return marker ? null : c.O ? dimLine("No review verdicts found yet; corrective cycles come from changes-requested reviews and trains only.") : null;
  return dimLine(`Some verdicts are best effort: read from "Not Ready" / "Ready" comments because those issues have no review-verdict markers yet.`);
}
// Explanations live behind a small "(?) Details" tooltip instead of paragraphs under each panel.
let DIM = 0;
const dimLine = (text) => h_flex().gap(6).items_center().text_size(11.5).text_color(theme().dim).child(help(`roi-d-${DIM++}`, text)).child("Details");

function costs(M) {
  const t = theme(), c = M.cur, conf = M.conf;
  const parts = COST.map(([k, label, color]) => ({ key: k, label, v: c.costs[k], color }));
  const notes = [];
  if (!conf.licenses?.length) notes.push("no licenses set");
  if (c.direct.humBasis == null) notes.push("C_hum needs your loaded rate");
  if (!(conf.computeMonthly > 0)) notes.push("no compute cost set");
  const h = c.direct.human;
  const KIND = { question: "Questions answered", merge: "task PRs merged", train: "trains merged", alert: "prompts answered" };
  const hum = c.direct.humBasis === "monthly" ? `${conf.humanHoursMonthly} hours a month × ${money(conf.loadedRate)}/h (an older sampled setting; clear it in config.json to count events)`
    : h ? `${h.hours.toFixed(1)} h × ${money(h.rate)}/h: ${h.rows.filter((r) => r.count).map((r) => `${r.count} ${KIND[r.kind] ?? r.kind} × ${r.minutes} min`).join(", ") || "no events yet"}${h.weeklyHours ? `, + ${h.weeklyHours.toFixed(1)} h oversight` : ""}` : "not set";
  const ov = c.direct.overages ?? { byProvider: {} };
  const ovText = Object.keys(ov.byProvider).length ? `overages in P: ${Object.entries(ov.byProvider).map(([k, v]) => `${k} ${money(v)}`).join(", ")}` : "no overages in P";
  const rows = [
    ["C_tok", money(c.costs.tok), `${ovText}; tokens on subscriptions are volume: ${compact(c.tokens)} tokens in P`],
    ["C_hum", money(c.costs.hum), hum],
    ["C_cmp", money(c.costs.cmp), `${money(conf.computeMonthly ?? 0)}/month apportioned`],
    ["C_lic", money(c.costs.lic), (conf.licenses ?? []).map((l) => `${l.name} ${money(Number(l.monthly))}/mo`).join(", ") || "none"],
    ["C_ena", money(c.costs.ena), `${plural(c.ena.items.length, "item")} amortized over ${conf.enablementLifeDays} days${c.ena.uncosted ? `; ${c.ena.uncosted} enablement PR(s) without active time can't be costed` : ""}`],
  ];
  return panel("roi-costs", `Cost breakdown · TCAD ${money(c.total)}, last ${M.periodDays} days`,
    c.total > 0 ? stackBar("roi-cost-bar", parts, money) : muted("Nothing to add up yet. Set your plans, overages, compute and loaded rate in Cost inputs."),
    v_flex().children(rows.map(([k, v, note], i) => h_flex().id(`roi-cr-${i}`).gap(10).py(4).items_start().text_size(12.5)
      .child(div().w(60).flex_none().font_family("JetBrains Mono").text_color(t.muted).child(k))
      .child(div().w(100).flex_none().text_right().font_family("JetBrains Mono").child(v))
      .child(div().flex_1().min_w(0).text_size(12).text_color(t.dim).child(note)))),
    dimLine(`Enablement PRs (labels ${conf.enablementLabels.join(", ")}) are costed at the period's cost per agent-active second (${c.activeBasis ?? "no active time yet"}), taken out of the lines they were spent in and amortized over ${conf.enablementLifeDays} days (accrual, §4.9). Register entries (roi.enablement) amortize the same way.`),
    c.apiEq != null ? dimLine(`API-equivalent token cost: ${money(c.apiEq)} at roi.apiEquivalent prices. A shadow figure for comparison, never added to TCAD.${c.unpricedModels.length ? ` No price for: ${c.unpricedModels.slice(0, 4).join(", ")}.` : ""}`) : dimLine("Set roi.apiEquivalent (prices per million tokens) to see what these tokens would cost at API rates."),
    c.direct.premiumRequests ? dimLine(`Copilot premium requests in P: ${compact(c.direct.premiumRequests)} (volume; cash shows only as overages).`) : null,
    notes.length ? div().text_size(12).text_color(t.blocked).child(`Missing: ${notes.join("; ")}.`) : null);
}

// Flow: elapsed time, not effort. Waiting in a queue costs nobody hours, so it never enters TCAD.
function flowPanel(M) {
  const t = theme(), f = M.cur.flow;
  const fmtH = (h) => (h == null ? "—" : h < 48 ? `${h.toFixed(h < 10 ? 1 : 0)} h` : `${(h / 24).toFixed(1)} d`);
  const row = (id, label, sp, note) => h_flex().id(id).gap(10).py(5).items_center().text_size(12.5)
    .child(div().flex_1().min_w(0).child(label))
    .child(div().w(90).flex_none().text_right().font_family("JetBrains Mono").child(fmtH(sp.median)))
    .child(div().w(90).flex_none().text_right().font_family("JetBrains Mono").text_color(t.dim).child(fmtH(sp.p90)))
    .child(div().w(70).flex_none().text_right().text_size(11.5).text_color(t.dim).child(sp.n ? `${sp.n} PRs` : note ?? "none"));
  return panel("roi-flow", `Flow · ${f.merged} task PRs merged, last ${M.periodDays} days`,
    h_flex().gap(10).text_size(11).font_semibold().text_color(t.muted)
      .child(div().flex_1()).child(div().w(90).text_right().child("MEDIAN")).child(div().w(90).text_right().child("90TH PCT")).child(div().w(70)),
    row("roi-fl-1", "Opened → Complete (building and QA)", f.toComplete, "recording"),
    row("roi-fl-2", "Complete → merged (waiting for review and the train)", f.queue, "recording"),
    row("roi-fl-3", "Opened → merged (lead time)", f.lead),
    dimLine("Elapsed time, not effort: an agent waiting on review or the train costs no one hours, so flow never enters TCAD. Complete times come from Director noticing each task reach Complete (recorded from today; GitHub keeps no history of the Status field), so the first two rows fill in as new work moves."));
}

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
  const colors = ["#3FBFA0", "#3987e5", "#199e70", "#c98500"];
  return panel("roi-funnel", `Where PRs fall out · ${rate(F.rolled)} make it through`,
    v_flex().gap(8).children(F.stages.map((s, i) => hbar(`roi-f-${i}`, s.label, s.rate ?? 0, 1, colors[i], s.rate == null ? "no data" : `${rate(s.rate)} · ${s.passed}/${s.reached}`, s.note))),
    dimLine("Stage pass rates multiply: four stages at 95% roll up to 81% (§4.6). Trains are read from train-metadata, else from the train PR's Included PRs table and Left out list; set roi.trainChecks to use check runs instead. A stage with no data is left out of the product."));
}

function agentsPanel(M) {
  const t = theme(), G = M.agents;
  const W = [0, 70, 60, 60, 90, 90];
  return panel("roi-agents", "By harness and model",
    G.rows.length ? v_flex()
      .child(tableRow(["Harness · model", "Attempts", "Decided", "R", "Cost/attempt", "U"], W, { head: true }))
      .children(G.rows.map((r, i) => tableRow([r.key, r.attempts, r.decided, rate(r.R), money(r.perAttempt), money(r.U)], W).id(`roi-ag-${i}`)))
      : muted("No task PRs in this period."),
    G.pairs.length ? v_flex().gap(6).children(G.pairs.map((p, i) => h_flex().id(`roi-pair-${i}`).gap(8).items_center().flex_wrap().text_size(12.5)
      .child(div().text_color(t.muted).child(`${p.from} → ${p.to}:`))
      .child(div().font_family("JetBrains Mono").child(`C₂÷C₁ ${ratio(p.cRatio)} vs R₂÷R₁ ${ratio(p.rRatio)}`))
      .child(chip(p.passes ? "escalation pays" : "escalation doesn't pay", { color: p.passes ? "#3FBFA0" : "#F2705F" }))
      .child(div().text_size(12).text_color(t.dim).child(`ceiling 1÷R₁ = ${ratio(p.ceiling)}`)))) : null,
    dimLine(`Cost per attempt is full cost: TCAD shared among harness · model groups by agent ${G.basis === "tokens" ? "tokens" : "active time"} (pr-metadata, else ledger sessions on the PR's branch; roi.costAttribution switches to ${G.basis === "tokens" ? "active" : "tokens"}). U₂ < U₁ exactly when C₂÷C₁ < R₂÷R₁ (§4.7); groups are compared cheapest first.`));
}

function typesPanel(M) {
  const rows = M.byType;
  return panel("roi-types", "Acceptance by kind of work",
    rows.length ? v_flex().gap(8).children(rows.map((r, i) => hbar(`roi-ty-${i}`, `${r.type} (${r.O})`, r.R ?? 0, 1, PALETTE[i % PALETTE.length], r.R == null ? `no decided · ${r.O} open/pending` : `${rate(r.R)} · ${r.counts.accepted}/${r.decided}`))) : muted("No task PRs in this period."),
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

function rolesChart(M) {
  const rows = M.roleHours;
  const max = Math.max(0, ...rows.map((r) => r.hours));
  return frame("roi-roles", "Agent active hours by role", `Last ${M.periodDays} days (session ledger activeSeconds)`, null,
    rows.length ? v_flex().gap(8).children(rows.slice(0, 10).map((r, i) => hbar(`roi-rl-${i}`, r.role, r.hours, max, PALETTE[0], `${compact(r.hours)} h`))) : muted("No session ledger lines in this period."));
}

function retainedChart(M) {
  const r = M.retained;
  const parts = [{ key: "agent", label: "Agent", v: r.agentLines, color: PALETTE[0] }, { key: "human", label: "Human", v: r.humanLines, color: PALETTE[1] }, { key: "un", label: "Unattributed", v: r.unattributedLines, color: OTHER }];
  const bands = Object.entries(r.bands).sort();
  return frame("roi-ret", "Agent-authored share of retained lines", `Task PRs merged from this period, by git blame against per-commit agent notes (pr-metadata)`, null,
    r.withMeta ? v_flex().gap(10).child(stackBar("roi-ret-bar", parts, (v) => `${compact(v)} lines`))
      .child(div().text_size(12).text_color(theme().dim).child(`Agent share ${rate(r.totalLines ? r.agentLines / r.totalLines : null)} of ${compact(r.totalLines)} retained lines.`))
      : muted(r.merged ? `None of the ${r.merged} merged PRs carry a pr-metadata block yet.` : "No merged task PRs in this period."),
    bands.length ? `Contribution bands: ${bands.map(([b, n]) => `${b} ${n}`).join(" · ")}. A human edit inside an agent's session counts as the agent's.` : null);
}

// ---------- local models (CONTRACT §7) ----------

function localSection(M) {
  const t = theme(), L = M.local, conf = M.conf;
  const anyTokens = L.total.prompt + L.total.output > 0;
  const status = sourceStatus("inference");
  const head = h_flex().gap(10).items_center().pt(6)
    .child(div().text_size(15).font_semibold().child("Local models"))
    .child(div().text_size(12).text_color(t.dim).child(`Last ${M.periodDays} days · ~/.process/state/inference on ${plural(status.machines.length, "machine")}`));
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

  return [head, h_flex().gap(14).flex_wrap().items_stretch().child(usage).child(savings), h_flex().gap(14).flex_wrap().items_stretch().child(share).child(table)];
}

// ---------- status and warnings ----------

function statusLine(M) {
  const t = theme(), g = R.gh, led = sourceStatus("ledger");
  const ghText = g.loading ? "GitHub: reading…" : g.error ? `GitHub: ${g.error}` : g.at ? `GitHub read ${ago(g.at)} (${g.prs.length} PRs, ${g.trains.length} trains)` : "GitHub: waiting";
  const ledText = led.loading ? "ledger: reading…" : `ledger: ${led.machines.reduce((a, m) => a + m.files, 0)} day files on ${plural(led.machines.length, "machine")}`;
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
    wantRoi();
    const P = periodDays();
    const M = roiModel();
    const repos = (cfg().repos ?? []).length;
    const header = v_flex().flex_none().px(28).pt(20).pb(14).gap(10).border_b(1).border_color(t.border)
      .child(h_flex().gap(10).items_center().flex_wrap()
        .child(div().text_size(18).font_semibold().child("ROI"))
        .child(div().text_size(12).text_color(t.dim).child(`Last ${P} days (${shortDate(Date.now() - P * DAY)} – today)`))
        .child(div().flex_1())
        .child(h_flex().gap(6).children(PERIODS.map((d) => seg(`roi-p-${d}`, `${d} days`, P === d, () => { setPick("roi.period", d); R.settingsKey = null; }))))
        .child(button("roi-refresh", "Refresh", () => refreshRoi(), null, { icon: "refresh", h: 28 }))
        .child(button("roi-settings", "Cost inputs…", () => openSettings(), "primary", { icon: "settings", h: 28 })))
      .child(statusLine(M));
    let body;
    if (!repos) body = [panel("roi-norepo", null, muted("Director counts outcomes from your repositories' pull requests. Add one first."), h_flex().child(button("roi-addrepo", "Add a repository", () => openRepos(), "primary")))];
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
      h_flex().gap(14).flex_wrap().items_stretch().child(unitCostChart(M)).child(acceptanceChart(M)),
      h_flex().gap(14).flex_wrap().items_stretch().child(valueChart(M)).child(costByLineChart(M)),
      h_flex().gap(14).flex_wrap().items_stretch().child(tokensChart(M)).child(rolesChart(M)),
      h_flex().gap(14).flex_wrap().items_stretch().child(outcomeBar(M)).child(funnelPanel(M)),
      h_flex().gap(14).flex_wrap().items_stretch().child(flowChart(M)).child(typesPanel(M)),
      ...localSection(M),
      agentsPanel(M),
      retainedChart(M),
      M.U0 != null ? contribution(M) : null,
    ];
    return v_flex().size_full()
      .child(header)
      .child(v_flex().id("roi-body").flex_1().min_h(0).overflow_y_scrollbar().px(28).py(20).gap(14).children(body.filter(Boolean)));
  },
};
