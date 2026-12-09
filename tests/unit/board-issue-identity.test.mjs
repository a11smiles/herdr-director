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
