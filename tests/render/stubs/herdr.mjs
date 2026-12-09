// Stand-in for "herdr": no app, no network. checking() is true, so the mod skips side effects.
const sh = new Map();
export const theme = () => new Proxy({}, { get: () => "#123456" });
export let PROPS = {};
export const props = () => PROPS;
export const setProps = (p) => { PROPS = p; };
export const shared = (k) => sh.get(k);
export const setShared = (k, v) => { sh.set(k, v); return null; };
export const openOverlay = () => "ov"; export const closeOverlay = () => null; export const run = () => null; export const notify = () => null;
export const exec = async (...a) => (globalThis.__exec ? globalThis.__exec(...a) : { code: 0, stdout: "", stderr: "" }); export const hc = exec;
export const readTextFile = async (...a) => (globalThis.__read ? globalThis.__read(...a) : null); export const writeTextFile = async () => null;
export const machines = () => globalThis.__machines ?? [{ name: null, layout: "ready" }]; export const home = () => "/Users/x"; export const appHome = () => "/Users/x/.config/herdr-app";
export const checking = () => true;
export const sessionData = { spaces: [], agents: [], terminals: [] };
export const spaces = () => sessionData.spaces;
export const agents = () => sessionData.agents;
export const terminals = () => sessionData.terminals;
export const knownAgents = async () => []; export const settings = () => ({}); export const pickFolder = async () => null;
export const window = () => ({}); export const focused = () => null;
