import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { S, findIssue, setStatus } = await import("../../mods/director/lib/store.js");

test("an issue selected by repository and number carries the board that owns its status", (t) => {
  const prior = S.projects;
  t.after(() => { S.projects = prior; });
  const first = { items: [{ repo: "one/app", number: 1 }] };
  const second = { items: [{ repo: "two/app", number: 1 }] };
  S.projects = { first, second };
  const selected = findIssue("two/app", 1);
  assert.equal(selected, second.items[0]);
  assert.equal(selected.project, second);
  assert.equal(findIssue("three/app", 1), null);
});

test("an unavailable board status leaves the issue and board revision intact", async () => {
  const project = { ver: 4, status: { options: [{ name: "Todo" }] } };
  const issue = { project, status: "Todo" };
  await assert.rejects(setStatus(issue, "Ready"), /No "Ready" option/);
  assert.equal(issue.status, "Todo");
  assert.equal(project.ver, 4);
});

test("a status change is shown only after GitHub confirms the selected board item", async (t) => {
  t.after(() => { delete globalThis.__exec; });
  const issue = { itemId: "item-413", status: "Todo" };
  issue.project = { id: "glory", items: [issue], ver: 4,
    status: { id: "status-field", options: [{ id: "ready", name: "Ready" }] } };
  for (const id of [null, "item-412", "item-413"]) {
    const data = { updateProjectV2ItemFieldValue: { projectV2Item: id ? { id } : null } };
    globalThis.__exec = async () => ({ code: 0, stdout: JSON.stringify({ data }) });
    if (id === issue.itemId) {
      await setStatus(issue, "Ready");
      assert.deepEqual([issue.status, issue.project.ver], ["Ready", 5]);
    } else {
      await assert.rejects(setStatus(issue, "Ready"), /confirm/i);
      assert.deepEqual([issue.status, issue.project.ver], ["Todo", 4]);
    }
  }
});
