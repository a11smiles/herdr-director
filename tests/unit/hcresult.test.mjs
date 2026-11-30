// Tests for lib/hcresult.js. Run: node tests/unit/hcresult.test.mjs
import assert from "node:assert/strict";
import { hcOk, replyArgs } from "../../mods/director/lib/hcresult.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }

await test("a command that worked gives its output", () => {
  assert.equal(hcOk({ code: 0, stdout: "{\"started\":false}", stderr: "" }), "{\"started\":false}");
});
await test("a refused send (what hc printed for a blocked terminal) throws hc's message", () => {
  const r = { code: 9, stdout: "{\"error\":{\"hint\":\"typing would answer its dialog\",\"kind\":\"blocked\",\"message\":\"t2c1 is blocked (question)\"}}", stderr: "" };
  assert.throws(() => hcOk(r), /t2c1 is blocked \(question\)/);
});
await test("a JSON error on stderr is read too", () => {
  assert.throws(() => hcOk({ code: 3, stdout: "", stderr: "{\"error\":{\"message\":\"no terminal t9\"}}" }), /no terminal t9/);
});
await test("plain-text failure throws its last line", () => {
  assert.throws(() => hcOk({ code: 1, stdout: "", stderr: "warming up\nconnection refused\n" }), /^Error: connection refused$/);
});
await test("a typed reply is forced into the blocked prompt and submitted", () => {
  assert.deepEqual(replyArgs("t1sg", "use the 2024 reference"), ["send", "--force", "t1sg", "use the 2024 reference"]);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
