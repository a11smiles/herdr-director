import assert from "node:assert/strict";
import { register } from "node:module";
import test from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { questions } = await import("../../mods/director/views/questions.js");
const { S, cfg } = await import("../../mods/director/lib/store.js");
const { setPick } = await import("../../mods/director/lib/nav.js");
const { walk } = await import("../render/el.mjs");
const { TextareaState } = await import("gpui-base");

test("external question selection preserves separate drafts without allocating text state during render", async (t) => {
  let rendering = false;
  const create = TextareaState.new;
  t.mock.method(TextareaState, "new", (...args) => {
    assert.equal(rendering, false, "Herdr forbids creating text state during render");
    return create(...args);
  });
  const repos = ["example/one", "example/two"];
  S.config = { ...cfg(), projects: repos.map((repo) => ({ repo })) };
  S.projects = Object.fromEntries(repos.map((repo) => [repo, { items: [
    { repo, number: 7, type: "Question", status: "Asked", title: repo, state: "OPEN", createdAt: Date.now() },
  ] }]));
  const view = Object.create(questions);
  view.init();
  async function select(repo) {
    const key = repo + "#7";
    setPick("q.sel", key);
    S.specs[key] = { loading: true };
    let field;
    const tasks = [];
    const cx = { spawn: (job) => tasks.push(job), notify() {} };
    function render() {
      rendering = true;
      try {
        walk(view.render(cx), (node) => { if (node.kind === "textarea") field = node.input; });
      } finally {
        rendering = false;
      }
    }
    render();
    for (const job of tasks.splice(0)) await job(cx);
    render();
    assert.ok(field);
    return field;
  }
  (await select(repos[0])).set_value("Answer for project one");
  assert.equal((await select(repos[1])).value(), "");
  assert.equal((await select(repos[0])).value(), "Answer for project one");
});
