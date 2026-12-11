// The top bar's search (typing, keys, jumping), the status bar's variants, the rail's badges, and the small menu popup.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, idsOf, click, handler, clickAll, mkcx, settle } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { rail, topbar, status } = await import("../../mods/director/views/chrome.js");
const { menuView } = await import("../../mods/director/views/menu.js");

const redraw = (v) => topbar.render.call(v.self, mkcx());

test("typing opens the results, Down/Up/Escape move and close them, Enter and a click jump", () => {
  fixture("full");
  const v = draw(topbar);
  const input = v.self.search;
  const key = (keystroke) => { const cx = mkcx(); let stopped = false; cx.stop_propagation = () => { stopped = true; }; v.self.key({ keystroke }, cx); return stopped; };
  assert.equal(key("down"), false, "closed: keys ignored");
  input.set_value("item");
  input.emit("change", {}, mkcx());
  assert.equal(v.self.open, true);
  assert.equal(key("down"), true);
  assert.equal(v.self.sel, 1);
  assert.equal(key("up"), true);
  assert.equal(v.self.sel, 0);
  assert.equal(key("up"), true, "wraps to the last result");
  assert.ok(v.self.sel > 0);
  assert.equal(key("x"), false);
  const list = v.self.results();
  assert.match(textOf(list), /Item/);
  clickAll(list);
  assert.equal(v.self.open, false, "picking a result closes the list");
  input.set_value("item");
  input.emit("change", {}, mkcx());
  assert.equal(key("escape"), true);
  assert.equal(v.self.open, false);
  input.emit("focus", {}, mkcx());
  assert.equal(v.self.open, true);
  input.emit("submit", {}, mkcx());
  assert.equal(v.self.open, false);
  assert.equal(input.value(), "");
  input.set_value("zzzzzz");
  input.emit("submit", {}, mkcx());
  assert.match(textOf(v.self.results()), /Nothing matches "zzzzzz"/);
  input.set_value("a");
  input.emit("focus", {}, mkcx());
  assert.equal(v.self.open, false, "too short to search");
  input.emit("change", {}, mkcx());
  assert.equal(key("escape"), false);
});

test("the search box opens on click only with enough text; macOS lights shift the bar unless fullscreen", () => {
  fixture("full");
  globalThis.__window = { platform: "macos", fullscreen: false };
  const v = draw(topbar);
  let tree = redraw(v);
  assert.ok(tree.__st.calls.some(([n, a]) => n === "pl" && a[0] === 84));
  globalThis.__window = { platform: "macos", fullscreen: true };
  assert.ok(redraw(v).__st.calls.some(([n, a]) => n === "pl" && a[0] === 14));
  delete globalThis.__window;
  tree = redraw(v);
  const open = handler(tree, "search");
  open({}, mkcx());
  assert.equal(v.self.open, false);
  v.self.search.set_value("item");
  open({}, mkcx());
  assert.equal(v.self.open, true);
  handler(v.self.results(), "jump-list", "on_mouse_down_out")({}, mkcx());
  assert.equal(v.self.open, false);
  click(tree, "new-session");
});

test("the status bar counts machines, blocked agents, usage and sync state", () => {
  fixture("full");
  const text = textOf(draw(status).tree);
  assert.match(text, /blocked on you/);
  assert.match(text, /left/);
  assert.match(text, /\$12\.50 \/ \$50/);
  fixture("alt");
  store.S.syncing = true;
  store.S.usage = [{ name: "U", unlimited: true, pct: 0 }, { name: "M", metered: true, spend: 1, budget: null, pct: 0 }, { name: "Q", window: "5h", pct: 72 }];
  let t = textOf(draw(status).tree);
  assert.match(t, /GitHub error/);
  assert.match(t, /unlimited/);
  assert.match(t, /this month/);
  store.S.syncing = false; store.S.projectErrors = {}; store.S.last = {};
  H.sessionData.agents = [];
  t = textOf(draw(status).tree);
  assert.match(t, /GitHub not synced/);
  assert.match(t, /2 machines connected/);
  store.S.last = { github: Date.now() };
  assert.match(textOf(draw(status).tree), /synced 0m ago/);
  click(draw(status).tree, "github-resync");
  assert.equal(typeof handler(draw(rail).tree, "rail-settings"), "function");
});

test("the rail marks the open view and badges alerts, questions and failing automations", () => {
  fixture("full");
  H.setShared("director.view", "alerts");
  const { tree } = draw(rail);
  assert.match(textOf(tree), /\d/);
  const ids = idsOf(tree);
  assert.ok(ids.includes("rail-alerts") && ids.includes("rail-settings"));
  clickAll(tree);
  fixture("bare");
  assert.ok(idsOf(draw(rail).tree).length > 0);
});

test("the menu popup lists options, marks the chosen one, and closes on pick", () => {
  const props = { key: "k", title: "Pick", overlay: "ov", options: [{ value: 1, label: "One", on: true, sub: "first" }, { value: 2, label: "Two" }] };
  let { tree } = draw(menuView, props);
  assert.match(textOf(tree), /PICK/);
  assert.match(textOf(tree), /first/);
  click(tree, "opt-1");
  assert.equal(H.shared("director.k"), 2);
  ({ tree } = draw(menuView, { key: "k", options: [{ value: 3, label: "Three" }] }));
  click(tree, "opt-0");
  assert.equal(H.shared("director.k"), 3);
  ({ tree } = draw(menuView, undefined));
  assert.deepEqual(idsOf(tree), ["menu-list"]);
});
