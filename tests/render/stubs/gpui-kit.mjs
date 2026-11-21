// Stand-in for "gpui-kit": layout builders and form states.
import { el } from "../el.mjs";
export const div = () => el("div");
export const svg = () => el("svg");
const pbf = () => { const b = new Proxy({}, { get(_t, n) { if (n === "build") return () => ({ path: true }); return (...a) => { for (const x of a) if (typeof x === "string" && /NaN|undefined/.test(x)) throw new Error(`path arg ${x}`); return b; }; } }); return b; };
export const PathBuilder = { stroke: () => pbf(), fill: () => pbf() };
export class View {}
globalThis.window = { paint_path: () => el("path") };
