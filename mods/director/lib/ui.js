// Shared look for every Director view: status glyphs, project-colored pills, chips, buttons, panels.
import { div, svg } from "gpui-kit";
import { h_flex, v_flex, Popup } from "gpui-base";
import { theme, shared, setShared } from "herdr";

export const icon = (name, size = 16, color) => {
  const el = svg(`mods/director/icons/${name}.svg`).size(size).flex_none();
  return color ? el.text_color(color) : el;
};

// herdr's four agent states, told apart by shape as well as color.
export function glyph(status, size = 10) {
  const t = theme();
  const s = status === "error" ? "blocked" : status;
  if (s === "working") return div().size(size).flex_none().rounded_full().bg(t.working);
  if (s === "blocked") return div().size(size).flex_none().rounded_full().border(2).border_color(t.blocked);
  if (s === "done") return div().size(size - 1).flex_none().rounded(2).bg(t.done);
  return div().size(size - 2).flex_none().rounded_full().bg(t.idle);
}

export const STATUS_LABEL = { working: "Working", blocked: "Blocked", idle: "Idle", done: "Done" };
const RANK = { blocked: 0, done: 1, working: 2, idle: 3 };
/** herdr's roll-up: blocked > done > working > idle. */
export const rollUp = (list) => list.filter(Boolean).reduce((a, b) => (RANK[b] < RANK[a] ? b : a), "idle");

// GitHub Projects option colors, dark-mode pill ink.
const GH = {
  GRAY: "#9198A1", BLUE: "#58A6FF", GREEN: "#3FB950", YELLOW: "#D29922",
  ORANGE: "#DB6D28", RED: "#F85149", PINK: "#DB61A2", PURPLE: "#AB7DF8",
};
export const ghColor = (name) => GH[(name || "GRAY").toUpperCase()] ?? GH.GRAY;

export function pill(text, colorName, small) {
  const c = ghColor(colorName);
  return h_flex().flex_none().h(small ? 20 : 22).px(small ? 7 : 9).items_center().rounded_full()
    .border(1).border_color(`${c}73`).bg(`${c}26`).text_color(c).text_size(small ? 11.5 : 12).font_medium().child(text);
}

export function chip(text, opts = {}) {
  const t = theme();
  return h_flex().flex_none().h(opts.h ?? 22).px(8).gap(6).items_center().rounded(6)
    .bg(t.raised).border(1).border_color(opts.border ?? t.border).text_size(11.5)
    .text_color(opts.color ?? t.muted)
    .when(Boolean(opts.mono), (el) => el.font_family("JetBrains Mono"))
    .child(text);
}

const stop = (_e, cx) => cx.stop_propagation();

/** kind: "primary" | "ghost" | "danger" | undefined (plain). */
export function button(id, label, onClick, kind, opts = {}) {
  const t = theme();
  const solid = kind === "primary";
  const danger = kind === "danger";
  const off = Boolean(opts.disabled);
  return h_flex().id(id).flex_none().h(opts.h ?? 30).px(12).gap(6).items_center().rounded(7)
    .text_size(12.5).font_medium()
    .bg(solid ? t.accent : danger ? "#1E1311" : t.raised)
    .text_color(solid ? t.accent_foreground : danger ? "#F7A69B" : t.foreground)
    .border(1).border_color(solid ? t.accent : danger ? "#5A2A23" : t.input)
    .when(off, (el) => el.opacity(0.45))
    .when(!off, (el) => el.cursor_pointer().hover((s) => s.opacity(0.9)).on_mouse_down("left", stop).on_click((e, cx) => onClick(e, cx)))
    .when(Boolean(opts.icon), (el) => el.child(icon(opts.icon, 14)))
    .child(label);
}

export function iconButton(id, name, tooltip, onClick) {
  const t = theme();
  return div().id(id).size(28).flex_none().flex().items_center().justify_center().rounded(6)
    .text_color(t.dim).cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground))
    .tooltip(tooltip).on_mouse_down("left", stop).on_click((e, cx) => onClick(e, cx)).child(icon(name, 15));
}

export const heading = (text) => div().text_size(11).font_semibold().text_color(theme().muted).child(text.toUpperCase());

export function panel(id, title, ...children) {
  const t = theme();
  return v_flex().id(id).gap(12).p(16).rounded(12).bg(t.surface).border(1).border_color(t.border).min_w(0)
    .when(Boolean(title), (el) => el.child(heading(title)))
    .children(children.flat(Infinity).filter(Boolean));
}

export const muted = (text, size = 12.5) => div().text_size(size).text_color(theme().muted).child(text);
export const dim = (text, size = 12) => div().text_size(size).text_color(theme().dim).child(text);
export const mono = (text, size = 12) => div().font_family("JetBrains Mono").text_size(size).child(text);

export function empty(text) {
  const t = theme();
  return v_flex().flex_1().items_center().justify_center().gap(8).p(24)
    .child(glyph("idle")).child(div().text_size(13).text_color(t.muted).child(text));
}

export function bar(pct, color, h = 6) {
  const t = theme();
  return div().relative().w_full().h(h).rounded(h / 2).bg(t.input).overflow_hidden()
    .child(div().absolute().top(0).left(0).h_full().w(`${Math.max(0, Math.min(100, pct))}%`).rounded(h / 2).bg(color));
}

/** Most screens scroll vertically inside a padded page. */
export function page(id, ...children) {
  return v_flex().id(id).size_full().overflow_y_scrollbar().px(28).py(24).gap(18).children(children.flat(Infinity).filter(Boolean));
}

export function ago(ms) {
  if (!ms) return "";
  const m = Math.floor((Date.now() - ms) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h ago` : `${Math.floor(h / 24)}d ago`;
}

export function duration(ms) {
  const m = Math.max(0, Math.floor(ms / 60000));
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  return h < 24 ? `${h}h ${String(m % 60).padStart(2, "0")}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}

// Dates without Intl: QuickJS's toLocale* ignores locale options and is slow.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** "Nov 18" */
export const shortDate = (ms) => { const d = new Date(ms); return `${MONTHS[d.getMonth()]} ${d.getDate()}`; };
/** "Nov" or "Jan '27" */
export const monthLabel = (ms, withYear) => { const d = new Date(ms); return withYear ? `${MONTHS[d.getMonth()]} '${String(d.getFullYear()).slice(2)}` : MONTHS[d.getMonth()]; };
/** "3:07 PM" */
export const clock = (ms) => { const d = new Date(ms), h = d.getHours(); return `${h % 12 || 12}:${String(d.getMinutes()).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`; };

/** "resets in 2h 14m", or "resets Nov 21" when it's days away. */
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
/** "resets in 3h 20m" today, "resets Mon 12:00 PM" this week, "resets Nov 30" later. */
export const resetText = (ms) => {
  if (!ms) return "";
  const left = ms - Date.now();
  if (left <= 0) return "reset due";
  if (left < 86400000) return `resets in ${duration(left)}`;
  if (left < 7 * 86400000) return `resets ${DAYS[new Date(ms).getDay()]} ${clock(ms)}`;
  return `resets ${shortDate(ms)}`;
};
/** A short reset label for tight spaces: "3h", "Mon", "Nov 30". */
export const resetShort = (ms) => {
  if (!ms) return "";
  const left = ms - Date.now();
  if (left <= 0) return "now";
  if (left < 86400000) return duration(left).split(" ")[0];
  return left < 7 * 86400000 ? DAYS[new Date(ms).getDay()] : shortDate(ms);
};
/** What a usage window is called: "5-hour", "weekly", or its own name. */
export const windowName = (w) => ({ "5h": "5-hour", "7d": "weekly" })[w] ?? w ?? "";

export const pctColor = (p) => (p >= 85 ? "#F2705F" : p >= 70 ? "#E8A33D" : "#3FBFA0");

// ---------- dropdown ----------
// One dropdown for every view. Open/closed is shared state ("director.<openKey>"), so a click redraws
// through herdr. The list is a Popup: painted in a layer above the whole window, under its trigger.
// Pair it with dropdownCatcher(openKey) as the last child of a relative page root, so a click
// anywhere else closes it. options: [{ value, label, sub?, color? }].
// The list scrolls with overflow_y_scroll, not overflow_y_scrollbar: the scrollbar variant wraps
// the element, so a max_h on it never bounds the scrolling area (herdr's own machine-add mod
// bounds its lists the same way).
export function dropdown({ id, openKey, label, labelColor, options, value, onPick, width = 240, listWidth = 360 }) {
  const t = theme();
  const open = Boolean(shared(`director.${openKey}`));
  const trigger = h_flex().id(`${id}-trigger`).w(width).flex_none().h(28).px(10).gap(8).items_center().rounded(7).cursor_pointer()
    .bg(open ? t.selected : t.raised).border(1).border_color(open ? t.accent : t.input).text_size(12.5).hover((s) => s.border_color(t.accent))
    .on_click(() => setShared(`director.${openKey}`, !open))
    .when(Boolean(labelColor), (el) => el.child(div().size(8).flex_none().rounded_full().bg(labelColor)))
    .child(div().flex_1().truncate().child(label))
    .child(icon("chevron-down", 14, t.dim));
  const list = open ? v_flex().id(`${id}-list`).mt(4).w(listWidth).max_h(420).min_h(0).overflow_y_scroll().p(6).gap(2).rounded(10)
    .bg(t.popover).border(1).border_color(t.input)
    .children(options.map((o, i) => {
      const on = o.value === value;
      return h_flex().id(`${id}-opt-${i}`).gap(8).items_center().px(8).py(6).rounded(6).cursor_pointer()
        .bg(on ? t.selected : t.popover).hover((s) => s.bg(t.hover))
        .on_click(() => { setShared(`director.${openKey}`, false); onPick(o.value); })
        .child(div().w(14).flex_none().child(on ? icon("check", 14, t.accent) : div()))
        .when(Boolean(o.color), (el) => el.child(div().size(8).flex_none().rounded_full().bg(o.color)))
        .child(v_flex().flex_1().min_w(0).gap(1)
          .child(div().text_size(13).truncate().child(o.label))
          .when(Boolean(o.sub), (el) => el.child(div().text_size(11.5).text_color(t.dim).truncate().child(o.sub))));
    })) : null;
  return Popup.new(id, trigger).anchor("top_left").when(Boolean(list), (el) => el.content(list));
}

/** Closes the dropdown on a click elsewhere: add as the last child of a relative root. */
export function dropdownCatcher(openKey) {
  return Boolean(shared(`director.${openKey}`))
    ? div().id(`${openKey}-catch`).absolute().top(0).left(0).size_full().on_click(() => setShared(`director.${openKey}`, false))
    : null;
}

// "12% of 40 cores" (usage is clock-weighted, as macmon reports it).
export function gpuDetail(st) {
  const pct = `${Math.round(st.gpu)}%`;
  if (st.gpuInfo?.cores) return `${pct} of ${st.gpuInfo.cores} cores`;
  if (st.gpuInfo?.count > 1) return `${pct} of ${st.gpuInfo.count} GPUs`;
  return pct;
}
