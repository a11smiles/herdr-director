// Exercise the rendered Settings button with its real shell handler in a disposable app home.
import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {register} from "node:module";
register("./hooks.mjs", import.meta.url);
const {walk} = await import("./el.mjs");
const {settingsView} = await import("../../mods/director/views/dialogs.js");
const work = [];
const cx = {notify() {}, spawn(fn) {work.push(Promise.resolve().then(() => fn(cx)));}};
const commands = [];
globalThis.__exec = (program, args, options) => {
  assert.equal(program, "sh");
  assert.equal(options.on, null);
  commands.push(args.at(-1));
  const result = spawnSync(program, args, {encoding:"utf8", timeout:options.timeout});
  return {code:result.status, stdout:result.stdout, stderr:result.stderr};
};
const instance = Object.create(settingsView);
instance.init(cx);
const draw = () => instance.render(cx);
draw();
await Promise.all(work.splice(0));
function clickUpdate() {
  let click;
  walk(draw(), el => {
    if (el.id === "ai-do-here") click = el.calls.find(([name]) => name === "on_click")?.[1][0];
  });
  assert.equal(typeof click, "function");
  click({}, cx);
}
for (let attempt = 0; attempt < 2; attempt++) {
  clickUpdate();
  await Promise.all(work.splice(0));
  const result = instance.ai[""];
  assert.equal(result.error, undefined, result.error);
  assert.deepEqual(result.state, {runtime:process.env.EXPECTED_RELEASE,
    claude:"yes", codex:"yes", copilot:"yes"});
}
assert.deepEqual(commands, ["check", "check", "install", "install", "install", "install"]);
for (const file of [".claude/CLAUDE.md",".codex/AGENTS.md",".copilot/copilot-instructions.md"]) {
  const text = readFileSync(join(process.env.HOME,file),"utf8");
  assert.ok(text.startsWith("Personal settings\n"));
  assert.equal(text.split("<!-- director:sessions -->").length, 2);
}
