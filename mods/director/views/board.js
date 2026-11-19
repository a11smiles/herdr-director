// The board: a project's work items in its Status columns (Question items live on their own page).
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, openOverlay } from "herdr";
import { glyph, pill, chip, button, empty, muted, ghColor, dropdown, dropdownCatcher } from "../lib/ui.js";
import { S, cfg, projectKey, sessionList, setStatus, statusColor, toastError, refreshNow, findIssue, typeColor } from "../lib/store.js";
import { pick, setPick, openSession, openRepos } from "../lib/nav.js";
import { fmtRange } from "./dashboard.js";
import { model } from "../lib/models.js";

export function selectedProject(key) {
  const ps = cfg().projects.filter((p) => p.repo && !p.repo.startsWith("OWNER/"));
  const k = pick(key, ps[0] ? projectKey(ps[0]) : null);
  const conf = ps.find((p) => projectKey(p) === k) ?? ps[0] ?? null;
  return { conf, data: conf ? S.projects[projectKey(conf)] ?? null : null, error: conf ? S.projectErrors[projectKey(conf)] : null };
}

export function notReady(conf, data, error) {
  if (!conf) return v_flex().flex_1().items_center().justify_center().gap(12).p(24)
    .child(div().text_size(13).text_color(theme().muted).child("No repository with a GitHub project yet."))
    .child(button("first-project", "Add a repository", () => openRepos(), "primary", { icon: "plus" }));
  if (error) return empty(`Can't load ${projectKey(conf)}: ${error}`);
  if (!data) return empty("Loading the project from GitHub…");
  return null;
}

const filterPill = (id, label, on, onClick, dot) => {
  const t = theme();
  return h_flex().id(id).h(26).px(10).gap(6).items_center().rounded_full().text_size(12).cursor_pointer().flex_none()
    .border(1).border_color(on ? t.foreground : t.input).bg(on ? t.foreground : t.surface)
    .text_color(on ? t.canvas : t.muted).on_click(onClick)
    .when(Boolean(dot), (el) => el.child(div().size(8).rounded_full().border(2).border_color(dot)))
    .child(label);
};

export const board = {
  render() {
    const t = theme();
    const { conf, data, error } = selectedProject("board.project");
    const wait = notReady(conf, data, error);
    if (wait) return wait;
    const c = cfg();
    const M = model("board", projectKey(conf));
    if (!M) return empty("Preparing the board…");
    const options = data.status?.options ?? [];
    const columns = c.statuses.work.filter((n) => options.some((o) => o.name === n));
    const current = M.iterations.find((i) => i.tag === "Current")?.title ?? "all";
    const known = new Set(M.menu.map((x) => x.iter.title));
    const picked = pick("board.iter", current);
    const iterSel = picked === "all" || known.has(picked) ? picked : current;
    const selIter = M.menu.find((x) => x.iter.title === iterSel);
    const iterDropdown = dropdown({
      id: "board-iters", openKey: "board.menu", value: iterSel, width: 260, onPick: (v) => setPick("board.iter", v),
      label: iterSel === "all" ? "All iterations" : `${iterSel}${selIter?.iter.tag ? ` · ${selIter.iter.tag}` : ""}`,
      options: [
        { value: "all", label: "All", sub: "Every iteration, and work with none" },
        ...M.menu.map((x) => ({ value: x.iter.title, label: x.iter.title,
          sub: [x.iter.tag, fmtRange(x.iter), x.iter.tag === "Previous" ? `${x.open} not done` : `${x.open} open of ${x.total}`].filter(Boolean).join(" · ") })),
      ],
    });
    const typeSel = pick("board.type", "all");
    const keep = (it) => (iterSel === "all" || it.iteration?.title === iterSel) && (typeSel === "all" || it.type === typeSel);
    const bySession = new Map(sessionList().map((s) => [`${s.repo}#${s.issue}`, s]));
    const sessionFor = (it) => bySession.get(`${it.repo}#${it.number}`);
    const selNum = pick("board.card", null);
    const CAP = 30;

    const card = (it) => {
      const s = sessionFor(it), key = `${it.repo}#${it.number}`, on = key === selNum;
      return v_flex().id(`card-${key}`).gap(7).p(10).rounded(9).cursor_pointer()
        .bg(on ? t.selected : t.raised).border(1).border_color(on ? t.accent : t.border)
        .hover((st) => st.border_color(on ? t.accent : t.input))
        .on_click(() => setPick("board.card", on ? null : key))
        .child(h_flex().gap(6).items_center()
          .child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).child(`#${it.number}`))
          .when(Boolean(it.type), (el) => el.child(pill(it.type, typeColor(it.repo, it.type), true)))
          .child(div().flex_1())
          .when(it.estimate != null, (el) => el.child(div().font_family("JetBrains Mono").text_size(11).text_color(t.dim).child(`${it.estimate} pt`)))
          .when(Boolean(s), (el) => el.child(glyph(s.status, 9))))
        .child(div().text_size(13).text_color(t.foreground).child(it.title))
        .when(Boolean(it.parent), (el) => el.child(div().text_size(11.5).text_color(t.dim).truncate().child(`↳ ${it.parent.type ?? ""} #${it.parent.number} ${it.parent.title}`)));
    };

    const column = (name) => {
      const list = (M.byStatus[name] ?? []).filter(keep);
      const color = ghColor(statusColor(data, name));
      return v_flex().w(264).flex_none().h_full().gap(8)
        .child(h_flex().gap(8).items_center().px(4).h(28)
          .child(div().size(9).rounded_full().bg(color))
          .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child(name))
          .child(div().font_family("JetBrains Mono").text_size(11.5).text_color(t.dim).child(String(list.length))))
        .child(v_flex().id(`col-${name}`).flex_1().min_h(0).overflow_y_scrollbar().gap(6).pb(12)
          .children(list.slice(0, CAP).map(card))
          .when(list.length > CAP, (el) => el.child(div().p(8).text_size(12).text_color(t.dim).child(`${list.length - CAP} more. Pick an iteration or type to narrow it.`)))
          .when(list.length === 0, (el) => el.child(div().p(10).rounded(9).border(1).border_dashed().border_color(t.border).text_size(12).text_color(t.dim).child("Nothing here"))));
    };

    const noStatus = Object.entries(M.byStatus).filter(([st]) => !columns.includes(st)).reduce((n, [, l]) => n + l.filter(keep).length, 0);
    const sel = selNum ? (() => { const [r, n] = selNum.split("#"); const it = findIssue(r, Number(n)); return it && keep(it) ? it : null; })() : null;

    return v_flex().relative().size_full()
      .child(v_flex().flex_none().px(24).pt(18).pb(12).gap(10)
        .child(h_flex().gap(10).items_center()
          .child(div().text_size(18).font_semibold().child(data.title))
          .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(conf.repo))
          .child(div().flex_1())
          .child(button("b-refresh", "Refresh", () => refreshNow(), null, { icon: "refresh" }))
          .child(button("b-gh", "Open in GitHub", (_e, cx) => cx.open_url(data.url), null, { icon: "external" })))
        .child(h_flex().gap(6).flex_wrap().items_center()
          .child(div().text_size(12).text_color(t.dim).mr(4).child("Iteration"))
          .child(iterDropdown)
          .child(div().w(16))
          .child(div().text_size(12).text_color(t.dim).mr(4).child("Type"))
          .children(["all", c.types.feature, c.types.requirement, c.types.task, c.types.bug].map((ty) => filterPill(`bt-${ty}`, ty === "all" ? "All" : ty, typeSel === ty, () => setPick("board.type", ty), ty === "all" ? null : ghColor(typeColor(conf.repo, ty)))))
          .when(noStatus > 0, (el) => el.child(div().ml(8).text_size(12).text_color(t.dim).child(`${noStatus} without a status`)))))
      .child(h_flex().flex_1().min_h(0)
        .child(h_flex().id("board-cols").flex_1().min_w(0).h_full().overflow_x_scrollbar().px(24).gap(12).items_start()
          .children(columns.map(column)))
        .when(Boolean(sel), (el) => el.child(detail(sel, data, sessionFor(sel)))))
      .when(Boolean(dropdownCatcher("board.menu")), (el) => el.child(dropdownCatcher("board.menu")));
  },
};

function detail(it, data, session) {
  const t = theme(), c = cfg();
  const move = (name) => () => setStatus({ ...it, project: data }, name).catch((e) => toastError("Couldn't change status", e));
  return v_flex().id("board-detail").w(320).flex_none().h_full().overflow_y_scrollbar().gap(14).p(18).bg(t.surface).border_l(1).border_color(t.border)
    .child(h_flex().gap(8).items_center()
      .child(div().font_family("JetBrains Mono").text_size(12).text_color(t.dim).child(`#${it.number}`))
      .when(Boolean(it.type), (el) => el.child(pill(it.type, typeColor(it.repo, it.type), true)))
      .child(div().flex_1())
      .child(div().id("bd-close").cursor_pointer().text_color(t.dim).hover((s) => s.text_color(t.foreground)).on_click(() => setPick("board.card", null)).child("✕")))
    .child(div().text_size(16).font_semibold().child(it.title))
    .when(Boolean(it.parent), (el) => el.child(muted(`Part of ${it.parent.type ?? "issue"} #${it.parent.number} · ${it.parent.title}`)))
    .child(v_flex().gap(6)
      .child(div().text_size(11).font_semibold().text_color(t.muted).child("STATUS"))
      .child(h_flex().gap(6).flex_wrap().children(c.statuses.work.filter((n) => data.status?.options?.some((o) => o.name === n)).map((n) =>
        div().id(`mv-${n}`).cursor_pointer().opacity(n === it.status ? 1 : 0.55).hover((s) => s.opacity(1)).on_click(move(n)).child(pill(n, statusColor(data, n), true))))))
    .child(v_flex().gap(4).text_size(12.5).text_color(t.muted)
      .when(Boolean(it.iteration), (el) => el.child(`Iteration: ${it.iteration.title}`))
      .when(it.estimate != null, (el) => el.child(`Estimate: ${it.estimate}`))
      .when(Boolean(it.start || it.target), (el) => el.child(`Dates: ${it.start ?? "?"} → ${it.target ?? "?"}`))
      .when(it.labels.length > 0, (el) => el.child(h_flex().gap(4).flex_wrap().pt(4).children(it.labels.map((l) => chip(l.name, { h: 20 }))))))
    .child(v_flex().gap(8).pt(6)
      .child(session
        ? button("bd-open", "Open session", () => openSession(session.id), "primary", { icon: "sessions" })
        : button("bd-start", "Start a session", () => openOverlay({ mod: "director", props: { view: "new-session", repo: it.repo, issue: it.number }, kind: "dialog", width: 560, height: 600 }), "primary", { icon: "plus" }))
      .child(button("bd-gh", "Open on GitHub", (_e, cx) => cx.open_url(it.url), null, { icon: "external" })));
}
