// Moving around Director: the rail picks a view (a child of the "content" stack), the session bar
// picks a session mode (a child of the "session-panel" stack, or none for Agents).
import { run, shared, setShared, openOverlay } from "herdr";

export const VIEWS = [
  ["dashboard", "Dashboard"], ["pm", "Project management"], ["sessions", "Sessions"], ["history", "History"],
  ["board", "Board"], ["questions", "Questions"], ["alerts", "Alerts"], ["machines", "Machines"],
];

export const currentView = () => shared("director.view") ?? "dashboard";

export function go(view) {
  setShared("director.view", view);
  run("layout.select", { stack: "content", child: view });
  run(view === "dashboard" ? "layout.hide" : "layout.show", { id: "nav" });
}

export const currentMode = () => shared("director.mode") ?? "agents";

export function setMode(mode) {
  setShared("director.mode", mode);
  if (mode === "agents") run("layout.hide", { id: "session-panel" });
  else {
    run("layout.select", { stack: "session-panel", child: mode });
    run("layout.show", { id: "session-panel" });
  }
}

export function openSession(id, mode) {
  run("space.select", { id });
  go("sessions");
  if (mode) setMode(mode);
}

/** The Projects dialog (add or remove the GitHub projects Director tracks). */
/** The Repositories dialog. start: { step: "folder" | "project", repo, machine } to jump to one repo. */
export const openRepos = (start) => openOverlay({ mod: "director", props: { view: "repos", start: start ?? null }, kind: "dialog", width: 680, height: 700 });

export const pick = (key, fallback) => shared(`director.${key}`) ?? fallback;
export const setPick = (key, value) => setShared(`director.${key}`, value);
