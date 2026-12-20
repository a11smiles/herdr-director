// Tests for lib/waiting.js: which Tasks the control panel shows as waiting, and what each says. Run: node tests/unit/waiting.test.mjs
import assert from "node:assert/strict";
import { parseUnderWork, liveTasks, waitText, waitingRows } from "../../mods/director/lib/waiting.js";

let pass = 0, fail = 0;
function test(name, f) { try { f(); pass++; console.log(`ok   ${name}`); } catch (e) { fail++; console.log(`FAIL ${name}\n     ${e.message}`); } }
const row = (issue, who, extra = {}) => ({ issue, stage: "plan", place: "parked", who, reason: "why", since: 1000, ...extra });
const session = (issue, names = []) => ({ repo: "O/App", issue, agents: names.map((name) => ({ name })), kids: [] });

test("one reading per project, and a line that is no reading is skipped", () => {
  const out = parseUnderWork(`{"project":"O/App","rows":[{"issue":123}]}\nnot json\n{"rows":[]}\n\n`);
  assert.deepEqual(Object.keys(out), ["o/app"]);
  assert.deepEqual(parseUnderWork(null), {});
});
test("a session stands for its branch's Task and for the Task its agents' names carry", () => {
  const live = liveTasks([session(123), session(null, ["application-architect-456", "qa-analyst-789-2", "primary"])]);
  assert.deepEqual([...live].sort(), ["o/app#123", "o/app#456", "o/app#789"]);
});
test("only a Task with no session is a waiting row, saying who it waits on", () => {
  const under = { "o/app": [row(123, "owner"), row(456, "Question #789"), row(789, "process")] };
  const rows = waitingRows(under, [session(123)], (repo, n) => `title ${n}`);
  assert.deepEqual(rows.map((r) => [r.issue, r.text, r.title, r.group, r.since]),
    [[456, "Waiting on Question #789", "title 456", "App", 1000000], [789, "Waiting on the process", "title 789", "App", 1000000]]);
});
test("each wait reads in plain words", () => {
  assert.deepEqual(["owner", "process", "lead", "Task #5, #6"].map(waitText),
    ["Waiting on you", "Waiting on the process", "Waiting for its lead to start", "Waiting on Task #5, #6"]);
});
console.log(`${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
