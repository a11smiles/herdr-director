// The window chrome: the left rail, the top bar and the status bar.
import { div } from "gpui-kit";
import { h_flex, v_flex, InputState, Input, Popup } from "gpui-base";
import { theme, window, agents, machines, openOverlay, setShared, shared } from "herdr";
import { icon, glyph, button, ghColor, windowName, resetShort } from "../lib/ui.js";
import { S, requests, allItems, cfg, workSessions, forceGithubSync } from "../lib/store.js";
import { VIEWS, currentView, go } from "../lib/nav.js";
import { jumpResults, JUMP_MIN } from "../lib/jump.js";
import { failures } from "../lib/automations.js";
import { sameStatus } from "../lib/status.js";

const askedCount = () => allItems().filter((it) => it.type === cfg().types.question && sameStatus(it.status, cfg().statuses.question.asked)).length;

export const rail = {
  render() {
    const t = theme(), view = currentView();
    const fails = failures();
    const badges = { alerts: requests().length + fails.length, questions: askedCount(), automations: new Set(fails.map((f) => f.a.id)).size };
    const item = (id, label) => {
      const on = view === id, n = badges[id] ?? 0;
      return div().id(`rail-${id}`).relative().size(44).flex().items_center().justify_center().rounded(10)
        .cursor_pointer().tooltip(label).accessibility_label(n ? `${label}, ${n} waiting` : label)
        .text_color(on ? t.foreground : t.dim).bg(on ? t.selected : t.chrome)
        .hover((s) => s.bg(t.hover).text_color(t.foreground))
        .on_click(() => go(id))
        .child(icon(id, 20))
        .when(on, (el) => el.child(div().absolute().left(3).top(19).w(3).h(6).rounded(2).bg(t.accent)))
        .when(n > 0, (el) => el.child(div().absolute().top(5).right(4).min_w(16).h(16).px(4).rounded(8)
          .bg(id === "alerts" ? t.blocked : id === "automations" ? "#F2705F" : ghColor("YELLOW")).text_color("#1A1300").text_size(10).font_semibold()
          .flex().items_center().justify_center().child(String(n))));
    };
    return v_flex().size_full().items_center().gap(6).py(10)
      .children(VIEWS.map(([id, label]) => item(id, label)))
      .child(div().flex_1())
      .child(div().id("rail-settings").size(44).flex().items_center().justify_center().rounded(10).cursor_pointer()
        .tooltip("Director settings").text_color(t.dim).hover((s) => s.bg(t.hover).text_color(t.foreground))
        .on_click(() => openOverlay({ mod: "director", props: { view: "settings" }, kind: "dialog", width: 860, height: 780 }))
        .child(icon("settings", 20)));
  },
};

export const topbar = {
  init() {
    this.search = InputState.new({ placeholder: "Jump to a session, issue or machine" });
    this.open = false; this.sel = 0;
    this.search.on("change", (_e, cx) => {
      setShared("director.query", this.search.value());
      this.open = this.search.value().trim().length >= JUMP_MIN; this.sel = 0; cx.notify();
    });
    this.search.on("focus", (_e, cx) => { this.open = this.search.value().trim().length >= JUMP_MIN; cx.notify(); });
    this.search.on("submit", (_e, cx) => { const r = jumpResults(this.search.value())[this.sel] ?? null; if (r) this.jump(r, cx); });
  },
  jump(r, cx) {
    this.open = false; this.sel = 0;
    this.search.set_value(""); setShared("director.query", "");
    r.open();
    cx?.notify();
  },
  // Up and Down move through the results; Escape closes them.
  key(e, cx) {
    if (!this.open) return;
    const n = jumpResults(this.search.value()).length;
    if (e.keystroke === "down" && n) { this.sel = (this.sel + 1) % n; cx.stop_propagation(); cx.notify(); }
    else if (e.keystroke === "up" && n) { this.sel = (this.sel - 1 + n) % n; cx.stop_propagation(); cx.notify(); }
    else if (e.keystroke === "escape") { this.open = false; cx.stop_propagation(); cx.notify(); }
  },
  results() {
    const t = theme(), q = this.search.value().trim();
    const list = jumpResults(q), sel = Math.min(this.sel, Math.max(0, list.length - 1));
    // Drawn by a Popup, in a layer above the window, so the 46px top bar doesn't clip it.
    return v_flex().id("jump-list").w(520).mt(4).p(6).gap(2).rounded(10).bg(t.popover).border(1).border_color(t.input).shadow_lg()
      .on_mouse_down_out((_e, cx) => { this.open = false; cx.notify(); })
      .children(list.length ? list.map((r, i) => h_flex().id(`jump-${i}`).gap(10).items_center().px(8).py(6).rounded(6).cursor_pointer()
        .bg(i === sel ? t.selected : t.popover).hover((s) => s.bg(t.hover))
        .on_click((_e, cx) => this.jump(r, cx))
        .child(div().w(64).flex_none().text_size(11).text_color(t.dim).child(r.kind))
        .child(v_flex().flex_1().min_w(0).gap(1)
          .child(div().text_size(13).text_color(t.foreground).truncate().child(r.label))
          .when(Boolean(r.sub), (el) => el.child(div().text_size(11.5).text_color(t.dim).truncate().child(r.sub)))))
        : [div().px(8).py(6).text_size(12.5).text_color(t.muted).child(`Nothing matches "${q}".`)]);
  },
  render() {
    const t = theme(), w = window();
    const lights = w?.platform === "macos" && !w?.fullscreen;
    const stop = (_e, cx) => cx.stop_propagation();
    return h_flex().size_full().items_center().gap(12).pr(12).pl(lights ? 84 : 14)
      .child(h_flex().gap(9).items_center().flex_none().w(200)
        .child(h_flex().gap(3).items_center()
          .child(div().size(7).rounded_full().border(1).border_color(t.foreground))
          .child(div().size(7).rounded_full().border(1).border_color(t.foreground))
          .child(div().size(7).rounded_full().bg(t.accent)))
        .child(div().font_family("JetBrains Mono").text_size(15).font_semibold().text_color(t.foreground).child("herdr")))
      .child(h_flex().flex_1().justify_center().min_w(0)
        .child(Popup.new("jump", h_flex().id("search").w_full().max_w(520).h(30).px(10).gap(8).items_center().rounded(8)
          .bg(t.surface).border(1).border_color(this.open ? t.accent : t.border).text_color(t.dim).on_mouse_down("left", stop)
          .on_click((_e, cx) => { if (!this.open && this.search.value().trim().length >= JUMP_MIN) { this.open = true; cx.notify(); } })
          .on_key_down((e, cx) => this.key(e, cx))
          .child(icon("search", 14))
          .child(div().flex_1().min_w(0).text_size(12.5).child(Input.new(this.search))))
          .w_full().max_w(520).anchor("top_left")
          .when(this.open, (el) => el.content(this.results()))))
      .child(button("new-session", "New session", () => openOverlay({ mod: "director", props: { view: "new-session" }, kind: "dialog", width: 560, height: 600 }), "primary", { icon: "plus" }));
  },
};

export const status = {
  render() {
    const t = theme();
    const ms = machines(), up = ms.filter((m) => m.layout !== "unavailable").length;
    const ss = workSessions(), ag = agents();
    const blocked = requests().length;
    const usage = S.usage.filter((u) => !u.identity && !u.error && !u.missing && !u.stale).slice(0, 4);
    const synced = S.last.github ? Math.round((Date.now() - S.last.github) / 60000) : null;
    const err = Object.values(S.projectErrors).find(Boolean);
    const item = (...kids) => h_flex().gap(6).items_center().flex_none().children(kids.filter(Boolean));
    return h_flex().size_full().px(12).gap(16).items_center().border_t(1).border_color(t.border)
      .text_size(11.5).text_color(t.muted).overflow_hidden()
      .child(item(div().size(7).rounded_full().bg(t.working), `${up} machine${up === 1 ? "" : "s"} connected`))
      .child(item(`${ss.length} sessions · ${ag.length} agents`))
      .when(blocked > 0, (el) => el.child(item(glyph("blocked", 8), div().text_color(t.blocked).child(`${blocked} blocked on you`))))
      .child(div().flex_1())
      // One provider after another, split by a thin bar in the meter-track gray.
      .children(usage.flatMap((u, i) => [i > 0 ? div().flex_none().text_color(t.input).child("|") : null, item(
        div().child(u.window && !u.quota ? `${u.name} ${windowName(u.window)}` : u.name),
        (u.metered && !u.budget) || u.unlimited ? null : div().w(40).h(4).rounded(2).bg(t.input).child(div().h_full().rounded(2).w(`${Math.min(100, Math.round(u.pct))}%`).bg(u.pct >= 85 ? "#F2705F" : u.pct >= 70 ? t.blocked : t.working)),
        div().font_family("JetBrains Mono").child(u.metered ? `$${u.spend.toFixed(2)}${u.budget ? ` / $${u.budget}` : " this month"}` : u.unlimited ? "unlimited" : `${Math.round(100 - u.pct)}% left${u.resetAt ? ` · resets ${resetShort(u.resetAt)}` : ""}`))]).filter(Boolean))
      .child(item(err ? div().text_color("#F2705F").child("GitHub error") : synced === null ? "GitHub not synced" : `GitHub synced ${synced}m ago`,
        div().id("github-resync").size(18).flex_none().flex().items_center().justify_center().rounded(4)
          .when(S.syncing, (el) => el.opacity(0.45))
          .when(!S.syncing, (el) => el.cursor_pointer().hover((st) => st.bg(t.hover).text_color(t.foreground)).on_click(() => { forceGithubSync(); }))
          .tooltip(S.syncing ? "Syncing with GitHub…" : "Sync with GitHub now (clears a stuck sync)")
          .accessibility_label("Sync with GitHub now")
          .child(icon("refresh", 12))));
  },
};
