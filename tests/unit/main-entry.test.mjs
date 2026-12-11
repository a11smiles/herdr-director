// The mod's entry point: one class, many copies; props().view picks which view a copy draws.
import { register } from "node:module";
process.removeAllListeners("warning");
register("../render/hooks.mjs", import.meta.url);
const { test } = await import("node:test");
const assert = (await import("node:assert/strict")).default;
const H = await import("../render/stubs/herdr.mjs");
const { default: Director } = await import("../../mods/director/main.js");
const cx = { spawn() {}, notify() {}, timer: { every() {} } };

test("a copy with no view draws the dashboard, and binds the view's helper methods to itself", () => {
  H.setProps({});
  const d = new Director();
  d.init({}, cx);
  assert.equal(d.view, "dashboard");
  assert.equal(typeof d.v.render, "function");
  H.setProps({ view: "more" });
  const copy = new Director();
  copy.init({}, cx);
  assert.equal(copy.v, undefined, "an unknown name has no view");
});

test("a view's own init runs on the copy, and the status copy starts the loops (a no-op while checking)", () => {
  H.setProps({ view: "history" });
  const h = new Director();
  h.init({}, cx);
  assert.equal(h.hist.key, null, "history's init ran with this copy as `this`");
  H.setProps({ view: "status" });
  const s = new Director();
  assert.doesNotThrow(() => s.init({}, cx));
  assert.equal(s.view, "status");
});

test("an unknown view says so instead of throwing", () => {
  H.setProps({ view: "nonesuch" });
  const d = new Director();
  d.init({}, cx);
  const out = d.render(cx);
  assert.ok(out, "something is drawn");
  H.setProps({ view: "menu" });
  const m = new Director();
  m.init({}, cx);
  assert.ok(m.render(cx));
  H.setProps({});
});
