// Tests for lib/instructions.js. Run: node tests/unit/instructions.test.mjs
import assert from "node:assert/strict";
import { AGENT_INSTRUCTIONS as T } from "../../mods/director/lib/instructions.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

await test("one marked block, so installing again replaces all of it", () => {
  assert.equal(T.split("<!-- director:sessions -->").length, 2);
  assert.ok(T.endsWith("<!-- /director:sessions -->"));
});
await test("it still tells agents how to start a session in Herdr", () => {
  assert.match(T, /## Starting agent sessions in herdr/);
  assert.match(T, /director-session --cwd/);
});
await test("it tells agents to ask the person through Alerts with director-ask", () => {
  assert.match(T, /## Herdr: asking the person/);
  assert.match(T, /hc run --bg --outlive-parent --name ask-<short-id> -- \\\n\s+python3 -B ~\/\.config\/herdr-app\/director\/bin\/director-ask <short-id>/);
  assert.match(T, /ANSWER <short-id>: <answer> \(received by HH:MM:SS\)/);
  assert.match(T, /hc rm ask-<short-id>/);
  assert.match(T, /Direct human questions through Herdr Alerts/);
  assert.doesNotMatch(T, /\bPane\b/);
});
await test("an agent answered in its own terminal ends the question itself (Director can't tell typing from other input)", () => {
  assert.match(T, /answers you in your own terminal instead, end the question yourself:\n\s+`hc kill ask-<short-id>; hc rm ask-<short-id>`/);
});
await test("Director itself never ends a question: no turn-based sweep is left in the loops", async () => {
  const { readFileSync, existsSync } = await import("node:fs");
  const store = readFileSync(new URL("../../mods/director/lib/store.js", import.meta.url), "utf8");
  assert.doesNotMatch(store, /sweepAsks|clearAnsweredAsks|askclear/);
  assert.ok(!existsSync(new URL("../../mods/director/lib/askclear.js", import.meta.url)));
});
await test("the sessions section comes before the asking section, both inside the block", () => {
  assert.ok(T.indexOf("## Starting agent sessions") < T.indexOf("## Herdr: asking the person"));
  assert.ok(T.indexOf("## Herdr: asking the person") < T.indexOf("<!-- /director:sessions -->"));
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
