// Shared by the views-*-branches tests (not a test itself): loads the render stand-ins, draws a view, finds text and
// ids in the tree, and fires click handlers with a fresh cx each. Import it before anything from mods/director.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
export const { problems, reset, walk } = await import("../render/el.mjs");
export const H = await import("../render/stubs/herdr.mjs");
export const store = await import("../../mods/director/lib/store.js");

export const now = Date.now();
export const DAY = 864e5;
export const mkcx = () => ({ notify() {}, spawn(f) { return Promise.resolve().then(() => f(mkcx())).catch(() => {}); }, stop_propagation() {}, open_url() {}, focus() {}, blur() {} });
export const textOf = (tree) => { const out = []; walk(tree, (st) => { for (const k of st.kids) if (typeof k === "string") out.push(k); }); return out.join(" | "); };
export const idsOf = (tree) => { const out = []; walk(tree, (st) => { if (st.id) out.push(st.id); }); return out; };
/** The handler of the element with this id (throws when there is none). */
export function handler(tree, id, name = "on_click") {
  let found = null;
  walk(tree, (st) => { if (st.id === id) for (const [n, a] of st.calls) if (n === name) found = a[0]; });
  if (!found) throw new Error(`no ${name} on #${id}`);
  return found;
}
export const click = (tree, id, e = {}) => handler(tree, id)(e, mkcx());
/** Fires every click handler in the tree; returns the ids clicked. Errors a handler throws are collected in `errors`. */
export function clickAll(tree, errors = []) {
  const hs = [];
  walk(tree, (st) => { for (const [n, a] of st.calls) if (n === "on_click") hs.push([st.id, a[0]]); });
  for (const [id, fn] of hs) { try { const r = fn({}, mkcx()); r?.catch?.(() => {}); } catch (e) { errors.push(`${id}: ${e.message}`); } }
  return hs.map(([id]) => id);
}
/** Draws a view object (init, then render) and returns { tree, self }. */
export function draw(view, props = {}, shared = {}) {
  reset(); H.setProps(props);
  for (const [k, v] of Object.entries(shared)) H.setShared(`director.${k}`, v);
  const self = Object.create(null);
  for (const [k, f] of Object.entries(view)) if (typeof f === "function" && k !== "init" && k !== "render") self[k] = f.bind(self);
  const cx = mkcx();
  view.init?.call(self, cx);
  return { tree: view.render.call(self, cx), self, cx };
}
export const settle = (ms = 5) => new Promise((r) => setTimeout(r, ms));
