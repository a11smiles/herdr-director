// A blocked terminal that belongs to no Herdr space (a director-ask opened from a service or a detached shell) is
// still an Alert: listed, counted, drawn, and answered by its address.
import { test } from "node:test";
import assert from "node:assert/strict";
import { H, store, draw, textOf, click, settle } from "./views-harness.mjs";
import { fixture } from "./views-fixture.mjs";
const { alerts } = await import("../../mods/director/views/more.js");
const { status } = await import("../../mods/director/views/chrome.js");
const { dashboard } = await import("../../mods/director/views/dashboard.js");
const nav = await import("../../mods/director/views/nav.js");
const { failures } = await import("../../mods/director/lib/automations.js");
const rails = await import("../../mods/director/views/chrome.js");

const ask = (over = {}) => ({ address: "t56q", state: "live", status: "blocked", name: "ask-validator2", program: { name: "director-ask" },
  report: { kind: "question", title: "Ship it?", msg: "Validator wants a decision" }, labels: {}, ...over });
const setup = (...extra) => { fixture("full"); H.sessionData.terminals.push(...extra); store.S.reqScreen = { ...store.S.reqScreen, t56q: "Ship it?\n 1. Yes\n 2. No\nEsc to cancel" }; };
const ids = () => store.requests().map((r) => r.id);

test("a blocked terminal in no session is an Alert, once, with no session", () => {
  setup(ask());
  const base = store.requests().filter((r) => r.address !== "t56q").length;
  assert.equal(ids().filter((i) => i === "t56q").length, 1);
  const r = store.requests().find((x) => x.address === "t56q");
  assert.equal(r.session, null);
  assert.equal(r.title, "Ship it?");
  assert.equal(store.requestWhere(r), "No session");
  assert.equal(store.requests().length, base + 1);
});

test("its project is derived from its folder", () => {
  setup(ask({ cwd: "/c/app/.wt/feat" }));
  const r = store.requests().find((x) => x.address === "t56q");
  assert.equal(r.repo, "o/app");
  assert.equal(store.requestWhere(r), "app");
});

test("a terminal that is not blocked or not live is no Alert, and a session's one is not doubled", () => {
  setup(ask({ status: "idle" }), ask({ address: "t57", state: "dead" }), ask({ address: "t58", state: "exited" }));
  assert.ok(!ids().includes("t56q") && !ids().includes("t57") && !ids().includes("t58"));
  assert.equal(ids().filter((i) => i === "t1").length, 1);
  setup(ask({ address: "t1" }));
  assert.equal(ids().filter((i) => i === "t1").length, 1);
});

test("the badge, status bar, dashboard and alerts list count it", () => {
  setup();
  const before = store.requests().length;
  setup(ask());
  const n = before + 1, fails = failures().length;
  assert.equal(store.requests().length, n);
  const { rail } = rails;
  H.setShared("director.view", "alerts");
  assert.ok(textOf(rail.render()).split(" | ").includes(String(n + fails)), textOf(rail.render()));
  assert.match(textOf(draw(status).tree), new RegExp(`${n} blocked on you`));
  assert.match(textOf(draw(dashboard).tree), new RegExp(`BLOCKED ON YOU \\| ${n} \\|`));
  const list = textOf(draw(nav.nav).tree);
  assert.match(list, new RegExp(`${n + fails} waiting on you`));
  assert.match(list, /question · No session · ask-validator2/);
});

test("its page shows what it says and its screen, and its answer goes to its address", async () => {
  setup(ask());
  const sent = [];
  globalThis.__exec = async (...a) => { sent.push(a.flat()); return { code: 0, stdout: "", stderr: "" }; };
  const { tree, self } = draw(alerts, {}, { alert: "t56q" });
  const text = textOf(tree);
  assert.match(text, /Ship it\?/);
  assert.match(text, /Validator wants a decision/);
  assert.match(text, /ask-validator2/);
  assert.match(text, /No session/);
  click(tree, "al-c0");
  self.reply.set_value("because");
  click(tree, "al-send");
  click(tree, "al-focus");
  await settle(20);
  delete globalThis.__exec;
  assert.ok(sent.some((a) => a[0] === "keys" && a[1] === "t56q" && a.includes("1")), JSON.stringify(sent));
  assert.ok(sent.some((a) => a.includes("t56q") && a.join(" ").includes("because")));
  assert.ok(H.sessionData.commands.some((c) => c[0] === "pane.focus" && c[1].terminal === "t56q"));
  assert.equal(textOf(tree).includes("Open the session"), false);
});
