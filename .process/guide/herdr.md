# Working in Herdr

The Director mod provides Dashboard, Control, Sessions, History, PM, Board, ROI, Compliance, Questions, Alerts, Automations and Machines. Agent Instructions installs or updates the shared process. Managed terminals have read-only copies of the installed terminal and desktop manuals beside this guide as `hc.md` and `herdr-app.md`. Read the relevant section when you need a capability.

Identify your project, role, machine, owning terminal and dispatch receipt from the managed brief. Read `hc --skill` for the installed terminal API and `herdr-app --skill` for the desktop API. These commands describe the installed version. A terminal address can include a machine prefix.

For mod or layout changes, consult the installed app home’s AGENTS.md, herdr.d.ts and gpui-kit.d.ts. Herdr regenerates these references on startup. Run `herdr-app check <mod folder>` on the assembled mod and exercise the changed interaction in a disposable app profile. The check covers initial rendering. Buttons, remote execution and later asynchronous states need separate verification.

Your project has one Director in the sessions sidebar. The trusted broker uses the installed Director mod’s director-session helper for that session. Helpers belong to their owning session. To request a worker, submit the assigned criterion and effect through the broker. A session visible in the sidebar still counts towards capacity when idle. Herdr supports Claude, Codex and Copilot; the launch receipt identifies the actual harness.

Each project can work on three distinct issues at once by default. Override the limit with `director.settings.sessionCap` in that project's `.process/project.json`. Each issue has one sidebar session. Each assigned agent gets a separate tab named for its role and issue number, such as `qa-analyst-413`. All agents working on that issue share one slot. The Director runs separately. Other projects have independent limits.

Use the task's permitted observations to inspect terminal state, read output or wait for an event. The Director layout provides Plan, Spec, Worktree, Changes, Servers and PR views. Publish progress against the existing plan step. Control displays resource use. Board, Questions and project graphs show tracker state. Automations owns scheduled jobs. Machines identifies connected hosts. History records completed work. The app’s Alerts view holds human decisions. Report a worker blocker to the owning Director with its concrete evidence. The Director routes implementation disputes to the governor and product questions to the backlog. It refers a qualifying human decision to one durable Alert and consumes the reply once.

A context reset uses the project binding and the durable receipt. Read the pending action before requesting work. A repeated prompt or a timer firing does not authorize a new stage turn.
