// A small dropdown, opened as a popup overlay. props: { key, title, options: [{ value, label, sub, on }] }.
// Picking an option sets shared "director.<key>" to its value and closes the popup.
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, props, setShared, closeOverlay } from "herdr";
import { icon } from "../lib/ui.js";

export const menuView = {
  render() {
    const t = theme(), p = props() ?? {};
    const close = () => { if (p.overlay) closeOverlay(p.overlay); };
    return v_flex().size_full().bg(t.popover).p(6).gap(2)
      .when(Boolean(p.title), (el) => el.child(div().px(8).pt(4).pb(6).text_size(11).font_semibold().text_color(t.muted).child(String(p.title).toUpperCase())))
      .child(v_flex().id("menu-list").flex_1().min_h(0).overflow_y_scrollbar().gap(2)
        .children((p.options ?? []).map((o, i) => h_flex().id(`opt-${i}`).gap(8).items_center().px(8).py(6).rounded(6).cursor_pointer()
          .bg(o.on ? t.selected : t.popover).hover((s) => s.bg(t.hover))
          .on_click(() => { setShared(`director.${p.key}`, o.value); close(); })
          .child(div().w(14).child(o.on ? icon("check", 14, t.accent) : div()))
          .child(v_flex().flex_1().min_w(0).gap(1)
            .child(div().text_size(13).truncate().child(o.label))
            .when(Boolean(o.sub), (el) => el.child(div().text_size(11.5).text_color(t.dim).truncate().child(o.sub)))))));
  },
};
