---
name: design-fidelity
description: "Implement or review multipli screens against the backlog issue, shared tokens and components, responsive layouts and accessibility criteria."
---

# Design fidelity and accessibility

Used by the designer (specs), the TypeScript developer (UI code) and the QA analyst
(acceptance evidence).

1. Read the affected issue and its acceptance criteria. Cover the loading, empty,
   error and success states.
2. Map every element to shared tokens and components. Match the typography,
   content widths, spacing, feedback and navigation of the existing screens.
3. Check screenshots at 390, 768, 924, 1024 and 1280px; read the PNGs back with the
   Read tool. Check the tablet side-by-side layouts, long names and emails, wrapping
   content and page overflow. Capture them with
   `.claude/scripts/capture-screens.sh <route> [--state <name>]`, which serves a
   scratch copy of the working tree on a port it chooses, saves the five PNGs, prints
   their paths and stops only its own server. Never use `pkill -f`, and leave the
   tree's `git status` as you found it.
4. Operate every control with the keyboard. Check labels, focus visibility and
   order, focus trapping in dialogs and drawers and where focus returns, tabs,
   errors, captions, reduced motion and 44px touch targets. Measure contrast
   instead of assuming the tokens pass.
   Before handoff, the developer measures contrast for every state the change
   adds, including error, placeholder, disabled and loading text: at least
   4.5:1 for body text and 3:1 for icons and large text. It also proves each
   message is visible, using a bounding-box or hit-test check, not just DOM
   presence. List every measurement in the handoff.
5. Run any existing automated accessibility checks. Report serious and critical
   findings, and any conflict with the exact approved values. Get approval before
   changing the design system.
6. For each discrepancy, record expected and actual behavior, viewport, state and
   reproduction steps. Use synthetic data. Don't publish screenshots externally
   without authorization.

Output: comparison evidence, discrepancies and acceptance status. A matching
screenshot doesn't prove that keyboard, permission or business-rule behavior is correct.
