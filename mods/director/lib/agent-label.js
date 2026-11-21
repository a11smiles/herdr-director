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
