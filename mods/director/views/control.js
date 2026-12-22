// The control panel: one stat per session, grouped by project, beside the machine and usage meters.
// A stat is like Grafana's Stat panel: a big value (the session's agent count) over a background
// graph, here one vertical bar per agent showing how much of its context it has used.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, machines } from "herdr";
import { glyph, rollUp, heading, chip, STATUS_LABEL } from "../lib/ui.js";
import { workSessions, waitingTasks, ctxOf, sessionLabel, sessionMeta } from "../lib/store.js";
import { waitOn, waitAge, waitSummary, sortWaiting } from "../lib/waiting.js";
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

// Which projects have their Waiting section open; kept for the session, in memory only.
const waitOpen = new Set();

/** One dense line for a Task the process has under work that has no session: no ring, no card. It is no session and
 *  never counts as one. Rows waiting on the owner use the accent the panel uses for things needing the owner. */
function waitingRow(w) {
  const t = theme(), mine = w.who === "owner", c = mine ? t.blocked : t.dim;
  return h_flex().id(`cp-wait-${w.repo}-${w.issue}`).gap(8).h(20).flex_none().items_center().text_size(11.5).text_color(mine ? t.blocked : t.muted)
    .tooltip(w.reason || w.text)
    .child(div().w(44).flex_none().font_family("JetBrains Mono").text_color(c).child(`#${w.issue}`))
    .child(div().flex_1().min_w(0).truncate().child(w.title || "(untitled)"))
    .child(div().flex_none().text_color(c).child(`waiting on ${waitOn(w.who)}`))
    .child(div().w(30).flex_none().text_color(c).child(waitAge(w.since)));
}

/** The one compact section under a project's sessions: "Waiting · N" and why, closed until clicked. */
function waitingSection(g, waits) {
  const t = theme(), open = waitOpen.has(g);
  return v_flex().id(`cp-waiting-${g}`).gap(4)
    .child(h_flex().id(`cp-waiting-hdr-${g}`).gap(8).h(22).items_center().cursor_pointer().text_size(11.5).text_color(t.muted)
      .on_click((_e, cx) => { if (waitOpen.has(g)) waitOpen.delete(g); else waitOpen.add(g); cx.notify(); })
      .child(div().w(10).flex_none().text_color(t.dim).child(open ? "▾" : "▸"))
      .child(div().font_semibold().child(`Waiting · ${waits.length}`))
      .child(div().flex_1().min_w(0).truncate().text_color(t.dim).child(waitSummary(waits))))
    .children(open ? [v_flex().id(`cp-waiting-list-${g}`).gap(2).pl(18).max_h(240).min_h(0).overflow_y_scroll().children(sortWaiting(waits).map(waitingRow))] : []);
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
      const items = ss.filter((s) => s.group === g), waits = ws.filter((w) => w.group === g), n = Math.max(1, Math.min(items.length, cols));
      // Never wider than the pane, whatever width was last measured: the stats inside wrap to what is there.
      return v_flex().id(`cp-grp-${g}`).flex_none().w(n * STAT_W + (n - 1) * GAP + GROUP_PAD * 2 + 2).max_w_full().gap(10).p(GROUP_PAD).rounded(14).border(1).border_color(t.border)
        .child(h_flex().gap(6).items_center()
          .child(div().font_family("JetBrains Mono").text_size(12).font_semibold().text_color(t.foreground).child(g))
          .child(glyph(rollUp(items.map((s) => s.status)), 8))
          .child(div().flex_1())
          .child(div().text_size(11).text_color(t.dim).child(`${items.length} session${items.length === 1 ? "" : "s"}`)))
        .children(items.length ? [h_flex().flex_wrap().gap(GAP).children(items.map(stat))] : [])
        .children(waits.length ? [waitingSection(g, waits)] : []);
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
        ? h_flex().w_full().min_w_0().flex_wrap().gap(16).items_start().children(groups.map(box))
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
