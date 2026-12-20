// The control panel: one stat per session, grouped by project, beside the machine and usage meters.
// A stat is like Grafana's Stat panel: a big value (the session's agent count) over a background
// graph, here one vertical bar per agent showing how much of its context it has used.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, machines } from "herdr";
import { glyph, rollUp, heading, chip, ago, STATUS_LABEL } from "../lib/ui.js";
import { workSessions, waitingTasks, ctxOf, sessionLabel, sessionMeta } from "../lib/store.js";
import { openSession } from "../lib/nav.js";
import { lines } from "./nav.js";
import { machineCard, usageRows } from "./dashboard.js";

const STAT_W = 280, STAT_H = 172, GAP = 12, GROUP_PAD = 12;

// Context is usually compacted somewhere between 60% and 80%, so red starts at 60%.
// Each range runs up to its upper bound, not including it: under 45 green, 45 to under 60 yellow, 60 and up red.
const CTX = { green: "#3FB950", yellow: "#D29922", red: "#F85149" };
export const ctxColor = (pct) => (pct < 45 ? CTX.green : pct < 60 ? CTX.yellow : CTX.red);

/** One agent's bar: filled to its context use, its name and % at the foot. No reading yet: an empty stub. */
function ctxBar(id, a) {
  const t = theme();
  const c = ctxOf(a.address), pct = c ? Math.max(0, Math.min(100, Math.round(c.pct))) : null;
  // The color comes from the exact reading: 44.6% is still green though it shows as 45%.
  const color = pct == null ? t.input : ctxColor(Number(c.pct));
  return v_flex().id(id).flex_1().min_w(0).h_full()
    .tooltip(`${a.name}: ${pct == null ? "no context reading yet" : `${pct}% of context used`}`)
    .child(div().relative().flex_1().min_h(0).w_full().child(pct == null
      ? div().absolute().bottom(0).left(0).w_full().h(4).rounded_t(3).bg(t.input)
      : div().absolute().bottom(0).left(0).w_full().h(`${pct}%`).rounded_t(4).bg(`${color}33`).border_t(2).border_color(color)))
    // Under the bar, so a short bar's top edge never runs through it.
    .child(div().h(18).flex_none().w_full().px(4).flex().items_center().justify_center().text_size(10).font_family("JetBrains Mono")
      .text_color(pct == null ? t.dim : color).child(div().truncate().child(`${a.name} ${pct == null ? "—" : `${pct}%`}`)));
}

function stat(s) {
  const t = theme();
  const all = [...s.agents, ...s.kids];
  return div().id(`cp-${s.id}`).relative().w(STAT_W).h(STAT_H).flex_none().rounded(12).overflow_hidden().cursor_pointer()
    .bg(t.surface).border(1).border_color(s.status === "blocked" ? "#4A3A18" : t.border).hover((st) => st.border_color(t.input))
    .on_click(() => openSession(s.id))
    // The background graph: one bar per agent, side by side across the stat.
    .child(h_flex().absolute().top(0).left(0).size_full().px(10).gap(6).items_end()
      .children(all.map((a, i) => ctxBar(`cp-${s.id}-bar-${i}`, a))))
    // In front: the session as the Sessions list shows it, then the big value.
    .child(v_flex().relative().size_full().p(12).gap(6)
      .child(h_flex().gap(10).items_start()
        .child(div().mt(4).child(glyph(s.status)))
        .child(lines(s.automation ? h_flex().gap(6).items_center().child(div().flex_1().min_w(0).truncate().child(sessionLabel(s))).child(chip("automation", { h: 18 })) : sessionLabel(s), sessionMeta(s),
          s.status === "blocked" ? div().text_size(11.5).text_color(t.blocked).child("Waiting on you") : STATUS_LABEL[s.status])))
      .child(h_flex().gap(6).items_end().pl(20)
        .child(div().font_family("JetBrains Mono").text_size(34).font_semibold().text_color(t.foreground).child(String(all.length)))
        .child(div().pb(7).text_size(12).text_color(t.muted).child(all.length === 1 ? "agent" : "agents"))));
}

/** A Task the process has under work that has no session now: who it waits on and since when. It is no agent, so it has
 *  no context bars and a hollow ring where a session has its status glyph; it never counts as a running session. */
function waitingStat(w) {
  const t = theme();
  return div().id(`cp-wait-${w.repo}-${w.issue}`).relative().w(STAT_W).h(STAT_H).flex_none().rounded(12).overflow_hidden()
    .border(1).border_color(t.border).tooltip(w.reason || w.text)
    .child(v_flex().size_full().p(12).gap(6)
      .child(h_flex().gap(10).items_start()
        .child(div().mt(4).size(8).flex_none().rounded_full().border(1).border_color(t.dim))
        .child(lines(`#${w.issue}${w.title ? ` ${w.title}` : ""}`, w.since ? `${w.text} · ${ago(w.since)}` : w.text, w.who === "lead" ? "Starting" : "No session right now")))
      .child(div().pl(20).mt(4).text_size(11.5).text_color(t.dim).overflow_hidden().max_h(72).child(w.reason)));
}

export const control = {
  render() {
    const t = theme();
    const ss = workSessions();
    const ws = waitingTasks();
    const groups = [...new Set([...ss.map((s) => s.group), ...ws.map((w) => w.group)])];
    // Each project is a box just wide enough for its stats (wrapping at the pane's width), and the
    // boxes flow side by side, so a project with one session doesn't take a whole row.
    const inner = Math.max(STAT_W, (this.cpW ?? 1000) - 48 - GROUP_PAD * 2 - 2);
    const cols = Math.max(1, Math.floor((inner + GAP) / (STAT_W + GAP)));
    const box = (g) => {
      const items = ss.filter((s) => s.group === g), waits = ws.filter((w) => w.group === g), n = Math.min(items.length + waits.length, cols);
      return v_flex().id(`cp-grp-${g}`).flex_none().w(n * STAT_W + (n - 1) * GAP + GROUP_PAD * 2 + 2).gap(10).p(GROUP_PAD).rounded(14).border(1).border_color(t.border)
        .child(h_flex().gap(6).items_center()
          .child(div().font_family("JetBrains Mono").text_size(12).font_semibold().text_color(t.foreground).child(g))
          .child(glyph(rollUp(items.map((s) => s.status)), 8))
          .child(div().flex_1())
          .child(div().text_size(11).text_color(t.dim).child(`${items.length} session${items.length === 1 ? "" : "s"}${waits.length ? ` · ${waits.length} waiting` : ""}`)))
        .child(h_flex().flex_wrap().gap(GAP).children([...items.map(stat), ...waits.map(waitingStat)]));
    };
    return v_flex().id("control").size_full().overflow_y_scrollbar().px(24).py(20).gap(14)
      .on_size_change((size, cx) => { if (Math.abs((this.cpW ?? 0) - size.width) > 4) { this.cpW = size.width; cx.notify(); } })
      .child(h_flex().gap(12).items_end()
        .child(v_flex().gap(4).child(div().text_size(22).font_semibold().child("Control panel"))
          .child(div().text_size(13).text_color(t.muted).child("Every session by project, with each agent's context use behind it.")))
        .child(div().flex_1())
        .child(h_flex().gap(12).text_size(11.5).text_color(t.muted)
          .children([["Under 45%", CTX.green], ["45–60%", CTX.yellow], ["60%+", CTX.red]].map(([l, c]) =>
            h_flex().gap(5).items_center().child(div().w(8).h(10).rounded(2).bg(`${c}55`).border_t(2).border_color(c)).child(l)))))
      .child(ss.length || ws.length
        ? h_flex().flex_wrap().gap(16).items_start().children(groups.map(box))
        : div().text_size(12.5).text_color(t.muted).child("No sessions. Start one from New session."));
  },
};

const side = (id, title, ...kids) => v_flex().id(id).size_full().overflow_y_scrollbar().p(16).gap(12)
  .child(heading(title)).children(kids.flat(Infinity).filter(Boolean));

/** Top of the meter pane: the dashboard's machine cards. */
export const controlMachines = {
  render() {
    const ss = workSessions();
    return side("cp-machines", "System", machines().map((m) => machineCard(m, ss)));
  },
};

/** Bottom of the meter pane: the dashboard's plan usage meters. */
export const controlUsage = {
  render() {
    return side("cp-usage", "Plan usage", v_flex().gap(14).children([usageRows()].flat()));
  },
};
