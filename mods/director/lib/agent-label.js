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

/**
 * The name Director shows for an agent. The app's agent data has no name of its own (only the program, "Claude Code"),
 * so the name hc gave the terminal (hc run --name architect-2348) comes from the terminals list; sub-agents already
 * used it, agents with a place of their own did not, so every one of them read "Claude Code".
 * a: an agents() entry. t: that address's terminals() entry, or undefined.
 */
export function agentNameFrom(a, t) {
  const own = t?.name && t.name !== a.address ? t.name : null;
  return own || a.pane_name || a.program?.name || a.app || a.address;
}
