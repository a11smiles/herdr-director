// The label of an agent tab in a session's tab strip (the Control panel and the session header).
//
// The first agent of a session is its primary one and reads "primary · <program>" (for example "primary ·
// Claude Code"). When that terminal was given a name of its own (hc run --name architect-2348), its name is what
// tells sessions apart, so it reads "primary · architect-2348". Every other agent reads its own name.

/** a: { name, program: { name }, app }. i: its index among the session's agents. */
export function agentTabLabel(a, i) {
  if (i !== 0) return a.name;
  const program = a.program?.name ?? "";
  const own = a.name && a.name !== program && a.name !== a.app && a.name !== a.address;
  return `primary · ${own ? a.name : program}`;
}

/** The agent definition's name a session was started with (`claude --agent tooling-developer`), or null. */
export function agentDefinitionName(t) {
  const argv = Array.isArray(t?.argv) ? t.argv : [];
  const i = argv.indexOf("--agent");
  const v = i >= 0 ? argv[i + 1] : null;
  return typeof v === "string" && /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(v) ? v : null;
}

/**
 * The subagent a process-launched terminal is: its launch gives it the tab ID `agent-<role>-<issue>-<action>` (a
 * second session of a role adds its kind, `agent-<role>-filing-<issue>-<action>`), so its name is `<role>-<issue>`.
 * The terminal's own name is only an ID for a terminal launched by an older process release. Null for any other.
 */
export function processAgentName(t) {
  const tab = String(t?.labels?.["herdr.tab"] ?? "").split("/").pop();
  const found = t?.labels?.["process.action"] ? /^agent-(.+)-(\d+)-[0-9a-f]{64}$/.exec(tab) : null;
  return found ? `${found[1]}-${found[2]}` : null;
}

/**
 * The name Director shows for an agent. The app's agent data has no name of its own (only the program, "Claude Code"),
 * so every agent read "Claude Code". Its own name comes first from the agent definition it was started as
 * (--agent application-architect, qa-analyst, tooling-developer: the names in .claude/agents), exactly as defined;
 * An assigned role terminal keeps its issue number and optional instance number.
 * a: an agents() entry. t: that address's terminals() entry, or undefined.
 */
export function agentNameFrom(a, t) {
  const assigned = processAgentName(t);
  if (assigned) return assigned;
  const named = t?.name && t.name !== a.address ? t.name : null;
  const role = agentDefinitionName(t);
  if (role && named?.startsWith(role + "-") && /^\d+(?:-\d+)?$/.test(named.slice(role.length + 1))) return named;
  return role || named || a.pane_name || a.program?.name || a.app || a.address;
}
