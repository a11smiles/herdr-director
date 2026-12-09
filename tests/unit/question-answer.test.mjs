import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { questions } = await import("../../mods/director/views/questions.js");
const { S, cfg } = await import("../../mods/director/lib/store.js");
const { setPick } = await import("../../mods/director/lib/nav.js");
const { walk } = await import("../render/el.mjs");

test("an unsent answer belongs to the selected repository and issue", () => {
  const repos = ["example/one", "example/two"];
  S.config = { ...cfg(), projects: repos.map((repo) => ({ repo })) };
  S.projects = Object.fromEntries(repos.map((repo) => [repo, { items: [
    { repo, number: 7, type: "Question", status: "Asked", title: repo, state: "OPEN", createdAt: Date.now() },
  ] }]));
  const view = Object.create(questions);
  view.init();
  function select(repo) {
    const key = repo + "#7";
    setPick("q.sel", key);
    S.specs[key] = { loading: true };
    let field;
    walk(view.render({}), (node) => { if (node.kind === "textarea") field = node.input; });
    assert.ok(field);
    return field;
  }
  select(repos[0]).set_value("Answer for project one");
  assert.equal(select(repos[1]).value(), "");
  assert.equal(select(repos[0]).value(), "Answer for project one");
});
