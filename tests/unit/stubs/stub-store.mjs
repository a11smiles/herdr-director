import { createSync } from "../../../mods/director/lib/ghsync.js";
export const T = { graphql: null, items: [], requests: [], files: {} };
export const S = { config: { repos: [{ repo: "o/r" }] }, configText: "{}" };
export const cfg = () => T.cfg ?? ({ repos: [{ repo: "o/r" }], projects: [{ repo: "o/r", project: { owner: "o", number: 1 } }], types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"], done: ["Done"] }, roi: {} });
export const bump = () => {};
export const toastError = (...args) => { T.lastError = args; };
export const snapshotsOf = () => T.snaps ?? null;
export const graphql = (q) => T.graphql(q);
export const expandPath = async (_m, p) => T.noHome ? null : p.replace(/^~/, "/home/test");
export const editConfig = async (f) => { if (T.editTarget) f(T.editTarget); };
export const allItems = () => T.items;
export const requests = () => T.requests;
// The real shared-snapshot engine, over the test's fake GitHub and an in-memory disk.
export const GH = createSync({
  graphql: (q) => T.graphql(q),
  exec: async () => ({ code: 0, stdout: '{"items":[]}' }),
  readTextFile: async (p) => T.files[p] ?? null,
  writeTextFile: async (p, text) => { T.files[p] = text; return null; },
  dir: () => "/cache",
});
// The real billing reader, over a fake `gh api` (T.billing: path -> response).
import { createBilling } from "../../../mods/director/lib/ghbilling.js";
T.billing = {};
export const BILL = createBilling({
  gh: async (args) => { const p = args[args.length - 1]; const r = T.billing[p.split("?")[0]] ?? T.billing[p]; if (r === undefined) throw new Error(`HTTP 404: ${p}`); return JSON.stringify(typeof r === "function" ? r(p) : r); },
  readTextFile: async (p) => T.files[p] ?? null,
  writeTextFile: async (p, text) => { T.files[p] = text; return null; },
  dir: () => "/cache/billing",
});
export const repoOwners = () => ["o"];
import { createRuns } from "../../../mods/director/lib/ghruns.js";
export const RUNS = createRuns({ gh: async () => '{"workflow_runs":[],"jobs":[]}', readTextFile: async () => null, writeTextFile: async () => null, dir: () => "/cache/runs" });
export const billedRepos = () => [];
// The project picked in a view's pane: T.picked (a repository), else the first one with a project.
export const pickedProject = () => { const ps = cfg().projects ?? []; return ps.find((p) => p.repo === T.picked) ?? ps[0] ?? null; };
export const identities = () => cfg().identities ?? [];
export const repoEntries = () => cfg().repos ?? [];
