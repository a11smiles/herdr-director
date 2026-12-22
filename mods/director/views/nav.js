// The navigation panel: what it lists depends on the view the rail picked.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, shared, machines, terminals } from "herdr";
import { glyph, rollUp, pill, icon, STATUS_LABEL, ago, duration, button, chip } from "../lib/ui.js";
import { S, cfg, trackedProjects, pickedProject, sessionList, requests, requestWhere, allItems, projectKey, statusColor, machineName, isPlainTerminal, sessionLabel, sessionMeta, historyList } from "../lib/store.js";
import { currentView, openSession, pick, setPick, openRepos } from "../lib/nav.js";
import { automations, ownAutomations, builtInAutomations, lastResult, failures } from "../lib/automations.js";
import { autoStatus, autoGlyph, nextRun } from "./automations.js";
import { describe } from "../lib/cron.js";
import { awaitingCount, isListed } from "../lib/questions.js";
import { sameStatus } from "../lib/status.js";

function header(title, right) {
  const t = theme();
  return h_flex().h(44).px(14).items_center().justify_between().flex_none()
    .child(div().text_size(11).font_semibold().text_color(t.muted).child(title.toUpperCase()))
    .when(Boolean(right), (el) => el.child(div().text_size(12).text_color(t.dim).child(right)));
}

function row(id, on, onClick, ...kids) {
  const t = theme();
  return h_flex().id(id).w_full().min_h(44).px(8).py(7).gap(10).items_start().rounded(8).cursor_pointer()
    .bg(on ? t.selected : t.surface).hover((s) => s.bg(on ? t.selected : t.hover))
    .on_click(onClick).children(kids.flat(Infinity).filter(Boolean));
}

export const lines = (title, ...subs) => {
  const t = theme();
  return v_flex().flex_1().min_w(0).gap(2)
    .child(div().text_size(13).text_color(t.foreground).truncate().child(title))
    .children(subs.filter(Boolean).map((s) => (typeof s === "string" ? div().text_size(11.5).text_color(t.dim).truncate().child(s) : s)));
};

const filterPill = (id, label, on, onClick) => {
  const t = theme();
  return div().id(id).h(26).px(10).flex().items_center().rounded_full().text_size(12).cursor_pointer()
    .border(1).border_color(on ? t.foreground : t.input).bg(on ? t.foreground : t.surface)
    .text_color(on ? t.canvas : t.muted).on_click(onClick).child(label);
};

function sessionsNav(self) {
  const t = theme();
  const filter = pick("nav.filter", "all"), q = (shared("director.query") ?? "").toLowerCase();
  const all = sessionList(), terms = all.filter(isPlainTerminal).length, showTerms = Boolean(pick("nav.terms", false));
  let list = showTerms ? all : all.filter((s) => !isPlainTerminal(s));
  const blocked = list.filter((s) => s.status === "blocked").length;
  if (filter === "blocked") list = list.filter((s) => s.status === "blocked");
  if (q) list = list.filter((s) => `#${s.issue} ${s.title} ${s.space.name}`.toLowerCase().includes(q));
  const groups = [...new Set(list.map((s) => s.group))];
  self.folded ??= new Set();
  return v_flex().size_full()
    .child(header("Sessions", `${all.length - terms} live`))
    .child(h_flex().px(14).pb(10).gap(6)
      .child(filterPill("f-all", "All", filter === "all", () => setPick("nav.filter", "all")))
      .child(filterPill("f-blocked", `Blocked · ${blocked}`, filter === "blocked", () => setPick("nav.filter", "blocked")))
      .when(terms > 0, (el) => el.child(filterPill("f-terms", `Terminals · ${terms}`, showTerms, () => setPick("nav.terms", !showTerms)))))
    .child(v_flex().id("sessions-scroll").flex_1().min_h(0).overflow_y_scrollbar().px(8).pb(12).gap(2)
      .children(groups.map((g) => {
        const items = list.filter((s) => s.group === g), open = !self.folded.has(g);
        return v_flex().gap(1)
          .child(h_flex().id(`grp-${g}`).h(30).px(6).gap(6).items_center().cursor_pointer()
            .on_click((_e, cx) => { open ? self.folded.add(g) : self.folded.delete(g); cx.notify(); })
            .child(icon(open ? "chevron-down" : "chevron-right", 12, t.muted))
            .child(div().font_family("JetBrains Mono").text_size(12).font_semibold().text_color(t.foreground).child(g))
            .child(glyph(rollUp(items.map((s) => s.status)), 8))
            .child(div().flex_1())
            .child(div().text_size(11).text_color(t.dim).child(String(items.length))))
          .when(open, (el) => el.children(items.map((s) => row(`s-${s.id}`, s.space.active, () => openSession(s.id),
            div().mt(4).child(glyph(s.status)),
            lines(s.automation ? h_flex().gap(6).items_center().child(div().flex_1().min_w(0).truncate().child(sessionLabel(s))).child(chip("automation", { h: 18 })) : sessionLabel(s),
              sessionMeta(s),
              s.status === "blocked" ? div().text_size(11.5).text_color(t.blocked).child("Waiting on you") : STATUS_LABEL[s.status])))));
      }))
      .when(list.length === 0, (el) => el.child(div().p(10).text_size(12.5).text_color(t.muted).child(filter === "blocked" ? "No session is blocked." : "No sessions. Start one from New session."))));
}

const BOARD_NOTE = "Columns, statuses and colors come from each project's fields in GitHub.";
const TRACKED_NOTE = "Only repositories with a GitHub project are tracked: the ones that run the process. The figures are for the selected one alone.";

function projectPicker(title, key, note = BOARD_NOTE) {
  const t = theme();
  const ps = trackedProjects();
  const picked = pickedProject(key), sel = picked ? projectKey(picked) : null;
  return v_flex().size_full().child(header(title))
    .child(v_flex().px(8).gap(2).children(ps.map((p) => {
      const k = projectKey(p), data = S.projects[k];
      return row(`p-${k}`, sel === k, () => setPick(key, k),
        div().mt(2).child(icon("board", 14, t.muted)),
        lines(p.repo.split("/")[1], data ? `${data.title} · ${data.items.length} items` : S.projectErrors[k] ? "Can't load: see Director settings" : "Loading…"));
    })))
    .child(h_flex().px(8).pt(8).child(h_flex().id(`${key}-add`).w_full().h(34).px(10).gap(8).items_center().rounded(8).cursor_pointer()
      .text_size(12.5).text_color(t.muted).hover((s) => s.bg(t.hover).text_color(t.foreground)).on_click(() => openRepos())
      .child(icon("plus", 14)).child(ps.length ? "Repositories" : "Add a repository")))
    .child(div().px(16).pt(10).text_size(11.5).text_color(t.dim).child(note));
}

function questionsNav() {
  const t = theme(), q = cfg().statuses.question;
  const c = cfg(), items = allItems();
  const open = items.filter((it) => isListed(it, c));
  const filt = pick("q.filter", "open"), proj = pick("q.project", "all");
  const statusRow = (k, label) => row(`qs-${k}`, filt === k, () => setPick("q.filter", k),
    h_flex().flex_1().items_center().child(k === "open" ? div().text_size(13).child(label) : pill(label, statusColor(open.find((x) => sameStatus(x.status, k))?.project, k), true)),
    div().text_size(11.5).text_color(t.dim).child(String(k === "open" ? awaitingCount(items, c) : open.filter((x) => sameStatus(x.status, k)).length)));
  return v_flex().size_full()
    .child(header("Questions", `${awaitingCount(items, c)} awaiting you`))
    .child(v_flex().px(8).gap(2).child(statusRow("open", "Awaiting you")).child(statusRow(q.answered, q.answered)))
    .child(header("Project"))
    .child(v_flex().px(8).gap(2).children([["all", "All projects"], ...cfg().projects.map((p) => [p.repo, p.repo.split("/")[1]])].map(([k, label]) =>
      row(`qp-${k}`, proj === k, () => setPick("q.project", k), lines(label), div().text_size(11.5).text_color(t.dim).child(String(awaitingCount(items, c, k === "all" ? null : k)))))));
}

function alertsNav() {
  const t = theme(), list = requests(), sel = pick("alert", null), fails = failures();
  const selected = String(sel ?? "").startsWith("auto:") ? null : list.find((r) => r.id === sel) ?? list[0];
  return v_flex().size_full().child(header("Alerts", `${list.length + fails.length} waiting on you`))
    .child(v_flex().id("alerts-scroll").flex_1().min_h(0).overflow_y_scrollbar().px(8).gap(2)
      .children(list.map((r) => row(`a-${r.id}`, selected?.id === r.id, () => setPick("alert", r.id),
        div().mt(4).child(glyph("blocked")),
        lines(r.title || (r.kind === "permission" ? "Permission needed" : r.kind === "question" ? "Question" : "Waiting on you"),
          `${r.kind ?? "blocked"} · ${requestWhere(r)} · ${r.agent}`))))
      .children(fails.length ? [div().px(6).pt(10).pb(2).text_size(12).font_semibold().text_color(t.foreground).child("Failed automation runs")] : [])
      .children(fails.map(({ a, r }) => row(`a-auto-${r.id}`, sel === `auto:${r.id}`, () => setPick("alert", `auto:${r.id}`),
        div().mt(4).child(glyph("blocked")),
        lines(a.name, `${r.error ? r.error : `exit ${r.exit ?? "?"}`} · ${ago(r.ended ?? r.started)}`))))
      .when(list.length === 0 && fails.length === 0, (el) => el.child(div().p(10).text_size(12.5).text_color(t.muted).child("No agent is waiting on you."))));
}

function automationsNav() {
  const t = theme(), all = automations(), sel = pick("auto.sel", null) ?? all[0]?.id ?? null;
  const own = ownAutomations(), builtIn = builtInAutomations();
  const repoName = (g) => String(g).split("/")[1] ?? g;
  const groupHead = (g, n) => h_flex().h(30).px(6).gap(6).items_center()
    .child(div().font_family("JetBrains Mono").text_size(12).font_semibold().text_color(t.foreground).child(repoName(g)))
    .child(div().flex_1())
    .child(div().text_size(11).text_color(t.dim).child(String(n)));
  const ownRow = (a) => {
    const [st] = autoStatus(a), nx = nextRun(a);
    return row(`au-${a.id}`, sel === a.id, () => { setPick("auto.sel", a.id); setPick("auto.run", null); },
      div().mt(4).child(glyph(autoGlyph(a))),
      lines(a.name, `${a.kind === "script" ? "script" : a.agent} · ${describe(a.schedule)}`,
        st === "Last run failed" ? div().text_size(11.5).text_color(t.blocked).child(st) : nx ? `${st} · next in ${duration(nx - Date.now())}` : st));
  };
  const builtInRow = (a) => {
    const [st] = autoStatus(a), last = lastResult(a.id);
    return row(`au-${a.id}`, sel === a.id, () => { setPick("auto.sel", a.id); setPick("auto.run", null); },
      div().mt(4).child(glyph(autoGlyph(a))),
      lines(a.name, describe(a.schedule),
        st === "Last run failed" ? div().text_size(11.5).text_color(t.blocked).child(st) : last ? `${last.line} · ${ago(last.r.ended ?? last.r.started)}` : st));
  };
  const section = (rows, rowOf) => [...new Set(rows.map((a) => a.repo))].sort().map((g) => {
    const items = rows.filter((a) => a.repo === g);
    return v_flex().gap(1).child(groupHead(g, items.length)).children(items.map(rowOf));
  });
  return v_flex().size_full()
    .child(header("Automations", `${all.filter((a) => a.active).length} active`))
    .child(h_flex().px(14).pb(10).child(button("auto-new", "New automation", () => { setPick("auto.sel", "new"); setPick("auto.run", null); }, "primary", { icon: "plus", h: 28 })))
    .child(v_flex().id("auto-scroll").flex_1().min_h(0).overflow_y_scrollbar().px(8).pb(12).gap(2)
      .children(section(own, ownRow))
      .when(own.length === 0, (el) => el.child(div().p(10).text_size(12.5).text_color(t.muted).child("No automations of your own yet.")))
      .when(builtIn.length > 0, (el) => el
        .child(div().px(6).pt(12).pb(2).text_size(12).font_semibold().text_color(t.foreground).child("Built in · run by the process"))
        .child(div().px(6).pb(4).text_size(11.5).text_color(t.dim).child("These belong to the process. Set their schedule and run them now; they are not yours to delete."))
        .children(section(builtIn, builtInRow))));
}

function machinesNav() {
  const t = theme(), ms = machines(), sel = pick("machine", "");
  return v_flex().size_full().child(header("Machines"))
    .child(v_flex().px(8).gap(2).children(ms.map((m) => {
      const key = m.name ?? "", st = S.machineStats[key];
      const up = m.layout !== "unavailable";
      return row(`m-${key || "here"}`, sel === key, () => setPick("machine", key),
        div().mt(4).child(up ? glyph("working") : div().size(10).rounded_full().border(2).border_color(t.unknown)),
        lines(machineName(m.name), up ? (st?.cpus ? `${st.os} · ${st.cpus} CPUs · ${Math.round(st.mem)}% memory` : m.layout) : "unavailable"));
    })));
}

function historyNav() {
  const t = theme(), sel = pick("history", null);
  const list = historyList().slice(0, 80);
  const day = (ms) => { const d = new Date(ms), n = new Date(); const diff = Math.floor((n.setHours(0, 0, 0, 0) - d.setHours(0, 0, 0, 0)) / 86400000); return diff <= 0 ? "Today" : diff === 1 ? "Yesterday" : "Earlier"; };
  const groups = ["Today", "Yesterday", "Earlier"].map((g) => [g, list.filter((x) => day(x.ended ?? 0) === g)]).filter(([, l]) => l.length);
  return v_flex().size_full().child(header("History", `${list.length} past agents`))
    .child(v_flex().id("hist-scroll").flex_1().min_h(0).overflow_y_scrollbar().px(8).gap(2)
      .children(groups.map(([g, l]) => v_flex().gap(2)
        .child(div().px(6).pt(8).pb(2).text_size(12).font_semibold().text_color(t.foreground).child(g))
        .children(l.map((x) => row(`h-${x.id}`, sel === x.id, () => setPick("history", x.id),
          div().mt(4).child(glyph(x.exit ? "blocked" : "idle")),
          lines(x.title || x.name || x.address, [x.program, x.cwd?.split("/").slice(-2).join("/")].filter(Boolean).join(" · "), ago(x.ended)))))))
      .when(list.length === 0, (el) => el.child(div().p(10).text_size(12.5).text_color(t.muted).child("Agents show up here once they finish: quit, exit or close."))));
}

export const nav = {
  render() {
    const view = currentView();
    if (view === "sessions") return sessionsNav(this);
    if (view === "board") return projectPicker("Board", "board.project");
    if (view === "pm") return projectPicker("Project management", "pm.project");
    if (view === "roi") return projectPicker("ROI", "roi.project", TRACKED_NOTE);
    if (view === "compliance") return projectPicker("Compliance", "compliance.project", TRACKED_NOTE);
    if (view === "questions") return questionsNav();
    if (view === "alerts") return alertsNav();
    if (view === "machines") return machinesNav();
    if (view === "automations") return automationsNav();
    if (view === "history") return historyNav();
    return div();
  },
};
