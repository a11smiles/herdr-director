// Tests for lib/choices.js (the answer buttons' keys). Run: node tests/unit/choices.test.mjs
import assert from "node:assert/strict";
import { parseChoices } from "../../mods/director/lib/choices.js";

let pass = 0, fail = 0;
async function test(name, f) { try { await f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }
const keys = (screen) => parseChoices(screen)?.options.map((o) => o.keys);

await test("a 'type a number, then press Enter' prompt: each button types the number and presses Enter", () => {
  const screen = `#2337: criterion 8 conflicts with ruling 11(a)

  1. Apply ruling 11(a): proceed with plan v4 as written
  2. The business analyst amends criterion 8 so the train-merge citation is added at Done

Type a number or your own answer, then press Enter.`;
  assert.deepEqual(keys(screen), [["1", "enter"], ["2", "enter"]]);
});

await test("a numbered menu that acts on the digit alone gets no extra Enter", () => {
  const screen = ` Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again
   3. No, and tell Claude what to do differently (esc)

 Esc to cancel`;
  assert.deepEqual(keys(screen), [["1"], ["2"], ["3"]]);
});

await test("a marked list moves with arrows and ends with Enter", () => {
  const screen = ` Select one
 ❯ Alpha
   Beta
   Gamma
 Enter to select · ↑/↓ to navigate`;
  assert.deepEqual(keys(screen), [["enter"], ["down", "enter"], ["down", "down", "enter"]]);
});

await test("a screen with no prompt gives nothing", () => {
  assert.equal(parseChoices("just some output\nmore output"), null);
});

console.log(`\n${pass} passed, ${fail} failed`);
if (fail) process.exit(1);
