// A stand-in for the app's element builders: it accepts only methods the app has (read from the mod's own
// gpui-kit.d.ts), records each element's calls and children, and notes what the real engine would reject or
// show wrongly: unknown methods, NaN or "undefined" in text and sizes, empty children, a tooltip that isn't a
// string, click handlers and tooltips on elements without an id.
import { readFileSync } from "node:fs";
const DTS = readFileSync(new URL("../../mods/director/gpui-kit.d.ts", import.meta.url), "utf8");
const METHODS = new Set([...DTS.matchAll(/^\s+([a-z_][a-zA-Z0-9_]*)\s*[<(]/gm)].map((m) => m[1]));
export const problems = [];
export let count = 0;
export const reset = () => { problems.length = 0; count = 0; };
const NEEDS_ID = new Set(["on_click", "tooltip", "on_mouse_down", "hover_tooltip"]);
export function el(kind) {
  count++;
  const st = { kind, id: null, calls: [], kids: [] };
  const check = (name, args) => {
    for (const a of args) if (typeof a === "number" && !Number.isFinite(a)) problems.push(`${kind}.${name}(NaN/Inf)`);
    for (const a of args) if (typeof a === "string" && /NaN|Infinity|undefined/.test(a) && name !== "child") problems.push(`${kind}.${name}("${a}")`);
  };
  const p = new Proxy(st, { get(_t, name) {
    if (name === "__st") return st;
    if (name === "then") return undefined;
    if (name === "when") return (c, f) => (c ? f(p) : p);
    if (name === "child") return (c) => { if (c == null || c === "" || c === false) problems.push(`${kind}.child(${JSON.stringify(c)})`); if (typeof c === "string" && /NaN|undefined|Infinity/.test(c)) problems.push(`text "${c}"`); st.kids.push(c); return p; };
    if (name === "children") return (cs) => { if (!Array.isArray(cs)) problems.push("children(non-array)"); for (const c of cs) { if (c == null || c === "" || c === false) problems.push(`${kind}.children has ${JSON.stringify(c)}`); if (typeof c === "string" && /NaN|undefined/.test(c)) problems.push(`text "${c}"`); } st.kids.push(...cs); return p; };
    if (name === "id") return (i) => { st.id = i; return p; };
    if (name === "hover") return (f) => { f(el("hover-style")); return p; };
    if (typeof name !== "string") return undefined;
    if (!METHODS.has(name)) { problems.push(`unknown method ${name}`); return () => p; }
    return (...args) => { check(name, args); if (NEEDS_ID.has(name) && !st.id) problems.push(`${name} without id`); if (name === "tooltip" && (typeof args[0] !== "string" || /NaN|undefined/.test(args[0]))) problems.push(`tooltip ${JSON.stringify(args[0])}`); st.calls.push([name, args]); return p; };
  } });
  return p;
}
export const ids = new Map();
export function walk(node, fn) {
  if (!node || typeof node !== "object" || !node.__st) return;
  fn(node.__st);
  for (const k of node.__st.kids) walk(k, fn);
  for (const [n, a] of node.__st.calls) if (n === "content") walk(a[0], fn); // a Popup's list
}
