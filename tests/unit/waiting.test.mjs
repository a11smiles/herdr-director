// Tests for lib/waiting.js: which Tasks the control panel shows as waiting, and what each says. Run: node tests/unit/waiting.test.mjs
import assert from "node:assert/strict";
import { parseUnderWork, liveTasks, waitText, waitingRows, waitOn, sortWaiting, waitSummary, waitAge } from "../../mods/director/lib/waiting.js";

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
test("a project with no session open has no waiting rows", () => {
  const under = { "o/app": [row(456, "process")], "o/other": [row(789, "owner")] };
  assert.deepEqual(waitingRows(under, [session(123)]).map((r) => [r.group, r.issue]), [["App", 456]]);
  assert.deepEqual(waitingRows(under, []), []);
});
test("each wait reads in plain words", () => {
  assert.deepEqual(["owner", "process", "lead", "Task #5, #6"].map(waitText),
    ["Waiting on you", "Waiting on the process", "Waiting for its lead to start", "Waiting on Task #5, #6"]);
});
const w = (issue, who, since) => ({ issue, who, since });
test("rows sort: on you, its lead, Tasks and Questions, the process; oldest first, unknown age last", () => {
  const rows = [w(1, "process", 5), w(2, "Task #9", 3), w(3, "owner", 9), w(4, "owner", 2), w(5, "lead", null), w(6, "lead", 1), w(7, "Question #1", 1), w(8, "owner", null)];
  assert.deepEqual(sortWaiting(rows).map((r) => r.issue), [4, 3, 8, 6, 5, 7, 2, 1]);
});
test("the summary counts each reason and leaves out one nobody has", () => {
  assert.equal(waitSummary([w(1, "owner"), w(2, "owner"), w(3, "owner"), w(4, "process"), w(5, "Task #1"), w(6, "Question #2"), w(7, "lead")]),
    "3 on you · 1 waiting to start · 1 on the process · 2 on other Tasks");
  assert.equal(waitSummary([w(1, "process")]), "1 on the process");
  assert.equal(waitSummary([]), "");
});
test("who a Task waits on, and how long, in short words", () => {
  assert.deepEqual(["owner", "process", "lead", "Task #5"].map(waitOn), ["you", "the process", "its lead to start", "Task #5"]);
  assert.deepEqual([null, 1e6 - 30e3, 1e6 - 5 * 60e3, 1e6 - 2 * 3600e3, 1e6 - 3 * 86400e3].map((x) => waitAge(x, 1e6)), ["", "0m", "5m", "2h", "3d"]);
});
test("the queue shows its position and what each entry waits for; owner waits stay; blocked and process-fix Tasks are not listed", () => {
  const out = parseUnderWork(JSON.stringify({ project: "O/App", rows: [row(1, "process", { position: 2, waitsFor: "hosted checks (CI)" })],
    ownerWait: [row(2, "Question #9")], blocked: [row(3, "Task #5")], processFix: [row(4, "process")] }));
  const rows = waitingRows(out, [session(99)]);
  assert.deepEqual(rows.map((r) => [r.issue, r.who, r.position]), [[1, "process", 2], [2, "owner", null]]);
  assert.match(rows[0].reason, /^Queue position 2, waiting for hosted checks \(CI\)\. why$/);
});
console.log(`${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
