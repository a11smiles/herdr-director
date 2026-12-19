// The dashboard: counts, system, who's waiting on you, open questions, status, usage.
import { dateOnly, addDays, rangeLabel } from "../lib/dates.js";
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, agents, machines } from "herdr";
import { glyph, panel, pill, bar, page, ghColor, pctColor, STATUS_LABEL, chip, shortDate, clock, resetText, ago, gpuDetail } from "../lib/ui.js";
import { S, cfg, sessionList, requests, allItems, ctxOf, statusColor, machineName, machineRealName, workSessions, sessionLabel } from "../lib/store.js";
import { serversOn, statusOf } from "../lib/inference.js";
import { go, openSession, setPick } from "../lib/nav.js";
import { sameStatus, statusIn } from "../lib/status.js";

const GiB = 1024 ** 3;

function tile(id, label, big, sub, accent) {
  const t = theme();
  return v_flex().id(id).flex_1().min_w(200).gap(8).p(16).rounded(12).bg(t.surface).border(1).border_color(accent ? "#4A3A18" : t.border)
    .child(div().text_size(11).font_semibold().text_color(accent ? t.blocked : t.muted).child(label.toUpperCase()))
    .child(div().font_family("JetBrains Mono").text_size(30).text_color(accent ? t.blocked : t.foreground).child(String(big)))
    .child(sub);
}

function meter(label, pct, value) {
  const t = theme();
  return h_flex().gap(10).items_center().text_size(12)
    .child(div().w(44).flex_none().text_color(t.muted).child(label))
    .child(div().flex_1().child(bar(pct, pctColor(pct))))
    .child(div().w(130).flex_none().font_family("JetBrains Mono").text_color(pct >= 85 ? "#F2705F" : t.foreground).text_right().child(value));
}

function iterationsOf(items) {
  const order = [];
  for (const it of items) if (it.iteration && !order.find((o) => o.title === it.iteration.title)) order.push(it.iteration);
  const now = Date.now();
  const rank = (i) => { const s = dateOnly(i.startDate), e = addDays(s, i.duration); return now >= s && now < e ? 0 : s > now ? 1 : 2; };
  return order.sort((a, b) => rank(a) - rank(b) || (rank(a) === 2 ? dateOnly(b.startDate) - dateOnly(a.startDate) : dateOnly(a.startDate) - dateOnly(b.startDate)))
    .map((i) => ({ ...i, tag: ["Current", "Next", "Previous"][rank(i)] }));
}
export { iterationsOf };

const fmtRange = rangeLabel;
export { fmtRange };

const USAGE_WINDOW = { "5h": "5-hour window", "7d": "weekly window" }; // the rows say what the window is; the reset says when

/** One machine's card: name, OS, session count and its CPU / RAM / GPU / disk meters. */
export function machineCard(m, ss = workSessions()) {
  const t = theme();
  const st = S.machineStats[m.name ?? ""] ?? {};
  const n = ss.filter((s) => (s.machine ?? null) === (m.name ?? null)).length;
  return v_flex().w_full().gap(8).p(14).rounded(10).bg(t.canvas).border(1).border_color(t.border)
    .child(h_flex().gap(8).items_center()
      .child(div().font_family("JetBrains Mono").font_semibold().child(machineName(m.name)))
      .when(machineName(m.name) !== machineRealName(m.name), (el) => el.child(div().text_size(12).text_color(t.dim).child(machineRealName(m.name))))
      .child(div().text_size(12).text_color(t.dim).child(st.os ? `${st.os} · ${st.cpus} CPUs` : m.layout))
      .child(div().flex_1())
      .child(div().text_size(12).text_color(t.dim).child(`${n} session${n === 1 ? "" : "s"}`)))
    .when(Boolean(st.cpus), (el) => el
      .child(meter("CPU", st.cpu, `${Math.round(st.cpu)}% of ${st.cpus} cores`))
      .child(meter("RAM", st.mem, `${(st.memUsed / GiB).toFixed(1)} / ${(st.memTotal / GiB).toFixed(0)} GB`))
      .when(st.gpu != null, (e2) => e2.child(meter("GPU", st.gpu, gpuDetail(st))))
      .when(st.disk != null, (e2) => e2.child(meter("Disk", st.disk, `${st.disk}% of home`))))
    // Every reachable machine has the row, "none" when it runs no local model, so cards of different machines have the
    // same lines and sit level with each other.
    .when(m.layout !== "unavailable", (el) => el.child(h_flex().gap(6).flex_wrap().items_center()
      .child(div().w(44).flex_none().text_size(12).text_color(t.muted).child("Models"))
      .children(serversOn(m.name ?? null).length === 0 ? [div().text_size(12).text_color(t.dim).child("none")] : serversOn(m.name ?? null).map((s) => {
        const x = statusOf(s);
        const word = !x ? "not applied" : !x.loaded ? (x.inHours ? "stopped" : "off hours") : x.health === "ok" ? (x.busy ? `busy ${x.busy}/${x.slots}` : "ready") : x.health ?? "down";
        const color = x?.health === "ok" ? "#3FBFA0" : x?.loaded ? "#E8A33D" : t.dim;
        return h_flex().gap(5).items_center().px(7).h(20).rounded(5).bg(t.raised).text_size(11.5)
          .child(div().size(6).rounded_full().bg(color)).child(div().child(`${s.alias ?? s.id} · ${word}`));
      }))))
    .when(Boolean(st.error) || m.layout === "unavailable", (el) => el.child(div().text_size(12).text_color(t.muted).child(m.layout === "unavailable" ? "Not reachable right now" : st.error)));
}

/** The Plan usage meters: one row per usage source in config.json. */
export function usageRows() {
  const t = theme();
  return S.usage.length ? S.usage.map((u) => u.error ? div().text_size(12).text_color(t.muted).child(`${u.name}: ${u.error}`) :
    u.stale ? v_flex().gap(2).child(h_flex().gap(8).items_center().child(div().font_semibold().child(u.name))
        .child(div().text_size(12).text_color(t.dim).child(USAGE_WINDOW[u.window] ?? u.window ?? "")).child(div().flex_1())
        .child(div().font_family("JetBrains Mono").text_color(t.dim).child("unknown")))
      .child(div().text_size(12).text_color(t.dim).child(`Last seen on this computer ${ago(u.at)} (${Math.round(u.pct)}% used then); that window has reset since. Use elsewhere (web, IDE, other machines) doesn't show here.${u.detail ? ` · ${u.detail}` : ""}`)) :
    u.missing ? v_flex().gap(2).child(div().font_semibold().child(u.name))
      .child(div().text_size(12).text_color(t.dim).child(u.hint ?? "No usage data yet. See the README's \"Usage meters\" section.")) :
    v_flex().gap(6)
      .child(h_flex().gap(8).items_center().child(div().font_semibold().child(u.name))
        .child(div().text_size(12).text_color(t.dim).child(u.metered ? (u.budget ? "metered · monthly budget" : "metered") : USAGE_WINDOW[u.window] ?? u.window ?? ""))
        .child(div().flex_1())
        .child(div().font_family("JetBrains Mono").text_color(u.pct >= 85 ? "#F2705F" : t.foreground)
          .child(u.metered ? `$${u.spend.toFixed(2)}${u.budget ? ` / $${u.budget}` : " this month"}` : u.unlimited ? "unlimited" : `${Math.round(100 - u.pct)}% left`)))
      .when((!u.metered || Boolean(u.budget)) && !u.unlimited, (el) => el.child(bar(u.pct, pctColor(u.pct), 8)))
      .child(div().text_size(12).text_color(t.dim).child(u.metered ? (u.budget ? `${Math.round(u.pct)}% of budget · ${u.budgetFrom}` : u.budgetNote) : [u.unlimited ? null : `${Math.round(u.pct)}% used`, u.detail, u.resetAt ? resetText(u.resetAt) : null].filter(Boolean).join(" · "))))
    : div().text_size(12.5).text_color(t.muted).child("Add usage sources in Director settings.");
}

export const dashboard = {
  render() {
    const t = theme();
    const ss = workSessions(), ag = agents(), reqs = requests();
    const count = (st) => ss.filter((s) => s.status === st).length;
    const ms = machines();
    const qt = cfg().types.question, qs = cfg().statuses.question;
    const openQ = allItems().filter((it) => it.type === qt && it.state === "OPEN" && !sameStatus(it.status, qs.resolved));

    const tiles = h_flex().gap(12).flex_wrap()
      .child(tile("t-sessions", "Sessions", ss.length, h_flex().gap(10).flex_wrap().text_size(12).text_color(t.muted)
        .children(["working", "blocked", "idle", "done"].map((st) => h_flex().gap(5).items_center().child(glyph(st, 9)).child(`${count(st)} ${st}`)))))
      .child(tile("t-agents", "Agents", ag.length + ss.reduce((n, s) => n + s.kids.length, 0), div().text_size(12).text_color(t.muted).child("Primary and sub-agents across all sessions")))
      .child(tile("t-requests", "Blocked on you", reqs.length, div().text_size(12).text_color(t.muted).child(
        reqs.length ? [...new Set(reqs.map((r) => r.kind ?? "unspecified"))].map((k) => `${reqs.filter((r) => (r.kind ?? "unspecified") === k).length} ${k}`).join(" · ") : "Nothing waiting"), true))
      .child(tile("t-machines", "Machines", `${ms.filter((m) => m.layout !== "unavailable").length}/${ms.length}`, div().text_size(12).text_color(t.muted).child("connected")));

    // Machines in two equal columns on a wide window (side by side, then the next pair below), one full-width
    // column on a narrow one. Each card sits in a flex_1 div with the 12px gap the rows below use, so the columns
    // line up with them; an odd one out gets an empty half beside it, so its card stays half width.
    const inner = (this.dashW ?? 1200) - 56 - 34;
    const cols = inner >= 700 ? 2 : 1;
    const machineRows = Array.from({ length: Math.ceil(ms.length / cols) }, (_x, i) => ms.slice(i * cols, (i + 1) * cols));
    const machineCards = v_flex().w_full().gap(12).children(machineRows.map((row, i) => h_flex().id(`sys-row-${i}`).gap(12).items_stretch().children([
      // Cards in a row stretch to the tallest one (flex_1 inside a column wrapper).
      ...row.map((m) => v_flex().flex_1().min_w(0).child(machineCard(m, ss).flex_1())),
      ...(row.length < cols ? [div().flex_1().min_w(0)] : []),
    ])));
    const system = panel("p-system", "System", machineCards);

    const waiting = panel("p-waiting", null,
      h_flex().justify_between().items_center().child(div().text_size(11).font_semibold().text_color(t.muted).child("AGENTS WAITING ON YOU"))
        .child(div().id("all-alerts").text_size(12).text_color(t.dim).cursor_pointer().on_click(() => go("alerts")).child("All alerts →")),
      reqs.length ? reqs.slice(0, 6).map((r) => h_flex().id(`w-${r.id}`).gap(12).items_center().p(10).rounded(9).bg(t.raised).border(1).border_color(t.border).cursor_pointer()
        .hover((s) => s.border_color(t.input)).on_click(() => { setPick("alert", r.id); go("alerts"); })
        .child(glyph("blocked"))
        .child(v_flex().flex_1().min_w(0).gap(2).child(div().truncate().child(r.title || `${r.agent} needs you`))
          .child(div().text_size(12).text_color(t.dim).truncate().child(`${r.kind ?? "blocked"} · ${sessionLabel(r.session)} · ${r.agent}`)))
        .child(chip("Respond"))) : div().text_size(12.5).text_color(t.muted).child("No agent is waiting on you."));

    // Only Asked questions (the Questions page has the Answered ones too), at most 15: the oldest
    // iteration first, oldest question first within it, then those in no iteration. Filling
    // the 15 in that order means an iteration with more than 15 shows only its first 15.
    const QCAP = 15;
    const askedQ = openQ.filter((q) => sameStatus(q.status, qs.asked));
    const iterStart = (q) => (q.iteration ? dateOnly(q.iteration.startDate) || 0 : Infinity);
    const shownQ = [...askedQ].sort((a, b) => iterStart(a) - iterStart(b) || (a.iteration?.title ?? "").localeCompare(b.iteration?.title ?? "")
      || a.createdAt - b.createdAt || a.number - b.number).slice(0, QCAP);
    const iterList = iterationsOf(shownQ).sort((a, b) => dateOnly(a.startDate) - dateOnly(b.startDate));
    const groups = iterList.map((it) => [it, shownQ.filter((q) => q.iteration?.title === it.title)]).filter(([, l]) => l.length);
    const noIter = shownQ.filter((q) => !q.iteration);
    const questions = panel("p-questions", null,
      h_flex().justify_between().items_center().child(div().text_size(11).font_semibold().text_color(t.muted).child("OPEN QUESTIONS"))
        .child(div().id("all-q").text_size(12).text_color(t.dim).cursor_pointer().on_click(() => go("questions")).child("All questions →")),
      [...groups, ...(noIter.length ? [[{ title: "No iteration", tag: "" }, noIter]] : [])].map(([it, list]) => v_flex().gap(6)
        .child(h_flex().gap(8).items_center()
          .child(div().text_size(12).font_semibold().text_color(t.foreground).child(it.title))
          .child(div().text_size(12).text_color(t.dim).child(it.startDate ? `${fmtRange(it)} · ${it.tag}` : ""))
          .child(div().flex_1()).child(div().text_size(11).text_color(t.dim).child(String(list.length))))
        .children(list.map((q) => h_flex().id(`q-${q.itemId}`).gap(10).items_center().p(9).rounded(9).bg(t.raised).border(1).border_color(t.border).cursor_pointer()
          .on_click(() => { setPick("q.sel", `${q.repo}#${q.number}`); go("questions"); })
          .child(pill(q.status, statusColor(q.project, q.status), true))
          .child(v_flex().flex_1().min_w(0).gap(2).child(div().truncate().child(q.title))
            .child(div().text_size(12).text_color(t.dim).child(`${q.repo.split("/")[1]}#${q.number}`)))))),
      askedQ.length > shownQ.length ? div().id("more-q").text_size(12).text_color(t.dim).cursor_pointer().on_click(() => go("questions"))
        .child(`${askedQ.length - shownQ.length} more ${qs.asked.toLowerCase()} (${askedQ.length} in all) → All questions`) : null,
      askedQ.length ? null : div().text_size(12.5).text_color(t.muted).child(`No ${qs.asked.toLowerCase()} questions.`));

    const work = cfg().statuses.work;
    const inflight = ss.map((s) => s.item?.status).filter(Boolean);
    const maxN = Math.max(1, ...work.map((w) => inflight.filter((x) => sameStatus(x, w)).length));
    const statusPanel = panel("p-status", "In-flight issues by status",
      work.filter((w) => statusIn(inflight, w)).map((w) => {
        const n = inflight.filter((x) => sameStatus(x, w)).length;
        const first = ss.find((s) => sameStatus(s.item?.status, w))?.item, proj = first?.project;
        w = first?.status ?? w; // the project's own spelling
        return h_flex().gap(10).items_center().text_size(12.5)
          .child(div().w(120).flex_none().child(pill(w, statusColor(proj, w), true)))
          .child(div().flex_1().child(bar((n / maxN) * 100, ghColor(statusColor(proj, w)), 10)))
          .child(div().w(24).text_right().font_family("JetBrains Mono").child(String(n)));
      }),
      inflight.length ? null : div().text_size(12.5).text_color(t.muted).child("No session is on a tracked issue yet."));

    const ctxRows = ss.flatMap((s) => s.agents.map((a) => ({ s, a, c: ctxOf(a.address) }))).filter((x) => x.c).sort((a, b) => b.c.pct - a.c.pct).slice(0, 4);
    const usagePanel = panel("p-usage", "Plan usage",
      usageRows(),
      ctxRows.length ? v_flex().gap(6).pt(8).border_t(1).border_color(t.border)
        .child(div().text_size(11).font_semibold().text_color(t.muted).child("HIGHEST CONTEXT USE"))
        .children(ctxRows.map(({ s, a, c }) => h_flex().id(`ctx-${a.address}`).gap(10).items_center().text_size(12.5).cursor_pointer()
          .on_click(() => openSession(s.id))
          .child(div().flex_1().truncate().child(`${sessionLabel(s)} · ${a.name}`))
          .child(div().w(80).child(bar(c.pct, pctColor(c.pct))))
          .child(div().w(40).text_right().font_family("JetBrains Mono").child(`${Math.round(c.pct)}%`)))) : null);

    const recent = ss.map((s) => ({ s, at: Math.max(...s.space.tabs.map((tb) => tb.changed_at ?? 0)) })).filter((x) => x.at > 0).sort((a, b) => b.at - a.at).slice(0, 7);
    const activity = panel("p-activity", "Recent activity", recent.map(({ s, at }) => h_flex().id(`act-${s.id}`).gap(10).items_center().text_size(12.5).cursor_pointer()
      .on_click(() => openSession(s.id))
      .child(div().w(52).flex_none().font_family("JetBrains Mono").text_color(t.dim).child(clock(at)))
      .child(glyph(s.status, 9))
      .child(div().truncate().child(`${sessionLabel(s)} · ${STATUS_LABEL[s.status] ?? s.status}`))),
      recent.length ? null : div().text_size(12.5).text_color(t.muted).child("Nothing yet."));

    const row = (...kids) => h_flex().gap(12).flex_wrap().items_start().children(kids.map((k) => div().flex_1().min_w(380).child(k)));
    return page("dashboard",
      v_flex().gap(4).child(div().text_size(22).font_semibold().child("Herd overview"))
        .child(div().text_size(13).text_color(t.muted).child("Everything your agents are doing, across every connected machine.")),
      tiles, system, row(waiting, questions), row(statusPanel, usagePanel, activity))
      .on_size_change((size, cx) => { if (Math.abs((this.dashW ?? 0) - size.width) > 4) { this.dashW = size.width; cx.notify(); } });
  },
};
