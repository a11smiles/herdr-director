export const T = { files: {}, writes: [] };
export const shared = (key) => T.shared?.get(key);
export const setShared = (key, value) => (T.shared ??= new Map()).set(key, value);
export const run = (command, args) => (T.commands ??= []).push([command, args]);
export const openOverlay = (options) => { T.overlay = options; };
export const readTextFile = async (p, o) => (T.read ? T.read(p, o) : T.files[p] ?? null);
export const writeTextFile = async (p, text) => { if (T.writeError) throw T.writeError; T.files[p] = text; T.writes.push(p); return null; };
export const machines = () => T.machines ?? [{ name: null, layout: "ready" }];
export const terminals = () => T.terminals ?? [];
export const home = () => "/home/test";
export const appHome = () => T.appHome ?? "/home/test/.config/herdr-app";
export const exec = async (...args) => T.exec ? T.exec(...args) : ({ code: 0, stdout: '{"items":[]}', stderr: "" });
export const checking = () => T.checking ?? true; // true: no build.log writes from tests unless one sets T.checking = false and T.appHome
