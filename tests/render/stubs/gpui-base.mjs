// Stand-in for "gpui-base": div, svg, PathBuilder and View.
import { el } from "../el.mjs";
export const h_flex = () => el("h_flex");
export const v_flex = () => el("v_flex");
// on() keeps its handlers so a test can fire them with emit(event, ...args).
const state = (o = {}) => { let v = o.value ?? ""; const hs = {}; return { value: () => v, set_value: (x) => { v = x; }, on: (ev, f) => { hs[ev] = f; }, emit: (ev, ...a) => hs[ev]?.(...a), focus: () => {} }; };
export const InputState = { new: state };
export const TextareaState = { new: state };
export const Input = { new: () => el("input") };
export const TextView = { new: () => el("text-view"), markdown: () => el("text-view") };
export const Textarea = { new: (state) => {
  const field = el("textarea");
  field.__st.input = state;
  return field;
} };
export const Popup = { new: (_id, trigger) => { const p = el("popup"); if (trigger) p.child(trigger); return p; } }; // keeps the trigger; the list arrives through .content() (walk follows it)
