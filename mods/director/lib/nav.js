// Moving around Director: the rail picks a view (a child of the "content" stack), the session bar
// picks a session mode (a child of the "session-panel" stack, or none for Agents).
import { run, shared, setShared, openOverlay } from "herdr";

export const VIEWS = [
  ["dashboard", "Dashboard"], ["control", "Control panel"], ["sessions", "Sessions"], ["history", "History"],
  ["pm", "Project management"], ["board", "Board"], ["roi", "ROI"], ["compliance", "Compliance"], ["questions", "Questions"], ["alerts", "Alerts"],
  ["automations", "Automations"], ["machines", "Machines"],
];

// Views that use the whole width: no navigation panel beside them. (ROI and Compliance have one: the project pane.)
const FULL_WIDTH = new Set(["dashboard", "control"]);

export const currentView = () => shared("director.view") ?? "dashboard";

export function go(view) {
  setShared("director.view", view);
  run("layout.select", { stack: "content", child: view });
  run(FULL_WIDTH.has(view) ? "layout.hide" : "layout.show", { id: "nav" });
}

export const currentMode = () => shared("director.mode") || "agents";

// The session bar switches the whole session area: Agents (the agent's terminal) or one panel.
export function setMode(mode) {
  const selected = mode || "agents";
  setShared("director.mode", selected);
  run("layout.select", { stack: "session-body", child: selected });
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
