import { createSync } from "../lib/ghsync.js";
export const T = { graphql: null, items: [], requests: [], files: {} };
export const S = { config: { repos: [{ repo: "o/r" }] }, configText: "{}" };
export const cfg = () => ({ repos: [{ repo: "o/r" }], types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"] }, roi: {} });
export const bump = () => {};
export const graphql = (q) => T.graphql(q);
export const expandPath = async (_m, p) => p.replace(/^~/, "/home/test");
export const editConfig = async () => {};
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
