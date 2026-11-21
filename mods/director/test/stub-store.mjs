export const T = { graphql: null, items: [], requests: [] };
export const S = { config: { repos: [{ repo: "o/r" }] }, configText: "{}" };
export const cfg = () => ({ repos: [{ repo: "o/r" }], types: { bug: "Bug", question: "Question" }, statuses: { work: ["Complete"] }, roi: {} });
export const bump = () => {};
export const graphql = (q) => T.graphql(q);
export const expandPath = async (_m, p) => p.replace(/^~/, "/home/test");
export const editConfig = async () => {};
export const allItems = () => T.items;
export const requests = () => T.requests;
