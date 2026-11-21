// Stand-in for "gpui-base": div, svg, PathBuilder and View.
import { el } from "../el.mjs";
export const h_flex = () => el("h_flex");
export const v_flex = () => el("v_flex");
const state = (o = {}) => { let v = o.value ?? ""; return { value: () => v, set_value: (x) => { v = x; }, on: () => {} }; };
export const InputState = { new: state };
export const TextareaState = { new: state };
export const Input = { new: () => el("input") };
export const Textarea = { new: () => el("textarea") };
export const Popup = { new: () => el("popup") };
