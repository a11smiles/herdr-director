import assert from "node:assert/strict";
import { register } from "node:module";
import { afterEach, test } from "node:test";

register("../render/hooks.mjs", import.meta.url);
const { listGithubProjects, findGithubProject, repoProjects } = await import("../../mods/director/lib/store.js");
afterEach(() => { delete globalThis.__exec; });

function github(data) {
  const calls = [];
  globalThis.__exec = async (program, args) => {
    assert.equal(program, "gh");
    calls.push(args);
    return { code: 0, stdout: JSON.stringify({ data }) };
  };
  return calls;
}

test("project selection keeps user and organization boards distinct and open boards first", async () => {
  const orgBoard = { number: 1, title: "Glory", closed: false, updatedAt: "2026-12-01",
    repositories: { nodes: [{ nameWithOwner: "org/glory" }] } };
  const personal = { number: 1, title: "Archive", closed: true, updatedAt: "2026-12-08" };
  github({ viewer: { login: "operator", projectsV2: { nodes: [personal] },
    organizations: { nodes: [{ login: "org", projectsV2: { nodes: [orgBoard] } }] } } });
  const choices = await listGithubProjects();
  assert.deepEqual(choices.map(({ owner, number, title, repos }) => [owner, number, title, repos]),
    [["org", 1, "Glory", ["org/glory"]], ["operator", 1, "Archive", []]]);
});

test("choosing a board by number looks up that owner's board and reports inaccessible selections", async () => {
  const calls = github({ repositoryOwner: { projectV2: { number: 17, title: "Delivery" } } });
  const board = await findGithubProject("org", "17");
  assert.deepEqual(calls[0].slice(-4), ["-f", "owner=org", "-F", "number=17"]);
  assert.deepEqual([board.owner, board.number, board.title], ["org", 17, "Delivery"]);
  github({ repositoryOwner: { projectV2: null } });
  await assert.rejects(findGithubProject("org", 17), /org\/17/);
});

test("repository setup presents linked boards with the identity of each board owner", async () => {
  const calls = github({ repository: { projectsV2: { nodes: [
    { owner: { login: "shared" }, number: 2, title: "Cross-project" },
    { owner: { login: "org" }, number: 1, title: "Local" },
  ] } } });
  const boards = await repoProjects("org/glory");
  assert.deepEqual(calls[0].slice(-4), ["-f", "owner=org", "-f", "name=glory"]);
  assert.deepEqual(boards.map(p => [p.owner, p.number]), [["shared", 2], ["org", 1]]);
});
