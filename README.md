# Director

A layout, a theme and one mod for herdr-app. Together they turn the window into the Director design:
- a rail, a navigation panel and a content area;
- sessions (one herdr space each) with agent tabs, Plan, Spec, Worktree, Changes, Servers and PR;
- a Control panel: a stat per session, grouped by project, with a bar per agent for its context use (green under 45%, yellow from 45% to under 60%, red from 60%), beside the machine and plan usage meters;
- Automations: agent prompts or scripts that run on a schedule, each in a fresh worktree;
- a GitHub Projects board, Questions, Project management (graphs, dependencies, roadmap), Alerts, Machines and History.

Everything runs on herdr-app and herdr-core. GitHub goes through your own `gh` login.

## Install the shared process

The Director development clone owns the shared source under `.process/` and the maintainer harness under `process-development/` (release tooling, qualification and the project-adoption rehearsals; see `docs/testing.md`). Everything is developed and tested in this repository; `~/.process` is only the installed deployment, written by `director-process-update` from a signed release and never edited by hand (see `docs/release.md`). The Director release supplies the signed process bundle under `director/.process/` in the installed Herdr profile (normally `~/.config/herdr-app`). Deploy the theme, layouts, mod and helpers together. Keep project configuration in each project's `.process/project.json`.

Agent Instructions → **Update** verifies the bundled process against the trusted publisher and installs its files directly in `~/.process/` on the selected machine. Claude, Codex and Copilot receive managed instructions for that installation. Each project uses `~/.process/bin/process` and supplies its own project configuration.

In **Repositories**, choose **Install project process** beside the clone on the desired machine. Director installs `.process/project.json`, `.github/workflows/trusted-train.yml`, and the three Python files under `.github/process-validator/`. A new configuration uses the repository's default branch, the `train/` prefix, an open-PR limit of three, and the machine's stage assignments. Running Install again fills in missing files and preserves existing settings. If a validator file has local changes, Install identifies the conflicting path. The workflow runs after the installation changes reach the default branch.

For recovery, pause new work and reinstall a trusted compatible bundle using the same Update action. Preserve the journal and machine state. Reconcile outstanding deliveries before enabling dispatch or the train. The installed `~/.process/guide/installation.md` covers machine registration, trust prerequisites and project-specific harness assignments.

```
layouts/director.json        the layout (rail · nav · content stack · status bar)
themes/director.json         the Director theme (picked automatically by the layout)
mods/director/               the mod: one copy per block, props.view picks what it draws
  main.js              view router
  lib/store.js         data: config, gh queries, sessions, alerts, plan records, usage, snapshots
  lib/ui.js, lib/nav.js
  views/*.js           chrome, nav, dashboard, control, session, board, questions, pm, more, dialogs
  icons/*.svg
director/config.json         your settings (projects, statuses, editor, answer keys, usage meters)
director/bin/                helpers for agents (context meter, plan steps, Codex usage) and the automation runner
tests/                       unit tests and the render test: node tests/run.mjs (not part of the mod; not installed)
```

## Install

1. Copy the four folders into `~/.config/herdr-app/`, keeping their paths: `layouts/director.json`, `themes/director.json`, `mods/director/` and `director/`.
   After that, `scripts/install.sh` updates `mods/director/` and `director/` from this repository: it checks the mod, copies only what changed, and saves `lib/store.js` last, so Herdr starts the mod afresh instead of keeping the old copy in memory (a reload that skips `store.js` does, and enough of them run the mods' shared 256 MiB engine out of memory). The signed process bundle (`director/.process`, its manifest, `process-release.sig` and the allowed signers) is verified first, staged, verified again and swapped in as one unit, so the installed bundle always matches its signature; if verification fails, nothing is installed.
2. Check the mod: `herdr-app check ~/.config/herdr-app/mods/director`
3. Switch to the layout: `herdr-app do layout.switch --name director` (or pick **director** in the layout menu).
4. Add your repositories: Board → **Repositories** (also Director settings → Repositories…).
   - **Pick the repository** from the ones `gh` can see, or type `owner/name`.
   - **Say where it lives** on each machine (new clones default to your projects folder, set per machine in Director settings; **Browse…** picks a folder on this computer): the clone folder (Director clones it there with `gh`, or `git` over https, if it isn't cloned yet) and the worktree folder (default `<clone>/.worktrees`, kept out of git with `.git/info/exclude`). Set it up on other machines from the same dialog.
   - **Choose its GitHub project** (optional) from the projects linked to the repository, or by owner and number.
   - None of this is needed to start a session: **New session** works with no repository, issue or project, starting in the folder you pick (your projects folder by default).
   - `gh auth status` must show a login with the `project` scope: `gh auth refresh -s project`.
5. Coming from "herdr HQ"? Director copies `~/.config/herdr-app/hq/config.json` to `director/config.json` on first run and turns its projects into repositories (set up their clones in Repositories). Then remove `mods/hq`, `layouts/hq.json`, `themes/hq.json` and `hq/`, and point Claude Code's `statusLine` at `director/bin/claude-statusline`.

Director writes `director/config.json` itself as you add repositories. Everything else in it (statuses, editor, answer keys, usage meters) has working defaults; `director/config.example.json` shows every setting, and Director settings → Edit config opens yours.

Fonts: the layout asks for JetBrains Mono (terminals) and Geist (UI). herdr falls back to its defaults if either font is missing.

## Wiring agents in (optional)

**Context meter (Claude Code).** In `~/.claude/settings.json`:

```json
{ "statusLine": { "type": "command", "command": "~/.config/herdr-app/director/bin/claude-statusline" } }
```

- It writes `director/context/<terminal>.json` for the terminal Claude runs in.
- On Pro and Max plans, it also writes `director/usage/claude.json` with your 5-hour and weekly usage, which the Claude usage meter reads.
- Other harnesses show `ctx —` until something writes that file. The format is `{"pct": 42, "at": <ms>}`.
- Only agents on this computer get a meter, because the file is written on the machine the agent runs on.

**Plan steps.** `director-plan` reports steps to herdr as OSC 7501 child records (`plan/1`, `plan/2`, …). The Plan view reads them from herdr-core.

- For Claude Code's todo list, add a PostToolUse hook:

  ```json
  { "hooks": { "PostToolUse": [ { "matcher": "TodoWrite", "hooks": [ { "type": "command", "command": "~/.config/herdr-app/director/bin/director-plan claude-todos" } ] } ] } }
  ```

- From any script or agent: `director-plan step 2 working "Write the migration"` and `director-plan clear`.

Both helpers need `python3` and do nothing outside herdr (no `HC_TERMINAL_ID`).

## Usage meters

The dashboard's Plan usage panel and the status bar show what `usage` in director/config.json lists.

- **Copilot** (metered): spend is this month's Copilot usage on your account. The budget comes from GitHub's budgets API. That API only exists for organizations and enterprises, so Director looks in each org and enterprise you belong to. It uses a budget scoped to you if there is one, else the org's or enterprise's Copilot budget. Reading budgets needs admin or billing-manager access there, and enterprise budgets need a `gh` token with `manage_billing:enterprise`. When none is visible, Director shows spend alone and says why. A `"budget"` in config.json overrides the lookup.
- **Claude** (Pro or Max): set `director/bin/claude-statusline` as Claude Code's status line (above). After your next Claude reply, it writes your 5-hour and weekly usage to `director/usage/claude.json`. Claude Code only sends these figures to Pro and Max plans, not API-key use.
- **Codex**: `director/bin/codex-usage` reads the 5-hour and weekly limits from Codex's own session files in `~/.codex/sessions`. There's nothing to set up: numbers appear after your next Codex reply. Codex records them when you sign in with a ChatGPT plan; with an API key there may be none.

Until a source has data, its row says what it's waiting for.

## Automations

Automations run an agent prompt or a bash script on a schedule, in one of your repositories.

- **Add one** in Automations → **New automation**: a name, the repository, what it runs (Claude Code, Codex or Copilot CLI with a prompt, or a script), permissions, and a schedule (every N minutes or hours, daily, weekdays, weekly, a cron expression, or once). **Save and activate** turns it on; **Save** keeps it paused.
- **Each run** is a herdr session in a fresh worktree on its own branch (`auto/<name>-<time>`), from the repository's default branch. The agent runs once (`claude -p`, `codex exec`, `copilot -p`) and the session ends with it. Claude runs use the repository's Claude identity.
- **Model and reasoning**: set both per automation (pick a suggestion or type any model name the agent takes; levels such as low, medium, high). They're passed as flags: Claude `--model` and `--effort`, Codex `-m` and `-c model_reasoning_effort`, Copilot `--model` and `--reasoning-effort`. Left empty, a run uses the agent's own default: the model it last used, or its config file's (Codex: `~/.codex/config.toml`). That's how an unattended loop ends up on the most expensive model your last session picked, so pin the model for loops that only run scripts. A name the runner can't use is recorded as a failed run.
- **Permissions**: *Skip prompts* (the default) runs the agent with `--dangerously-skip-permissions` (Codex: `--dangerously-bypass-approvals-and-sandbox`, Copilot: `--allow-all`), since no one is there to approve anything. The worktree keeps its edits off your checkout, but not its commands. *Normal* keeps the agent's own permissions, so anything that needs approval is refused.
- **When it ends**, Director archives the run: its last screen, exit code and the agent's session. The session closes and the worktree is removed unless the run changed something. The branch stays, so **Resume where it left off** puts the worktree back and resumes the agent there. Each automation keeps its last 20 runs. Runs don't appear in History.
- **A failed run** (non-zero exit) shows in Alerts and badges Automations until you open it.
- **The scheduler**: herdr has none, so Director installs one job that runs `director/bin/director-automation tick` every minute: launchd on macOS (`~/Library/LaunchAgents/dev.herdr.director.automations.plist`), cron on Linux, Task Scheduler on Windows (`Director Automations`). It starts whatever is due, with the app open or not. A run missed while the computer was asleep or off runs once when it's back (within a day). If an automation's last run is still going, the next one is skipped. The job is removed when you delete your last automation.
- Automations run on this computer only, and need `python3`.

## Local inference

Machines → a machine → **Local inference** runs llama.cpp's `llama-server` on that machine, for the
process kit's `delegate` command (bounded reading work handed to local models; see the kit's
`workflows/delegation.md`).

1. On the machine: `brew install llama.cpp`, Remote Login on, Tailscale signed in, and `hc machine add <name>`
   from this computer. A headless Mac needs automatic login, because the servers are LaunchAgents.
2. **Set up helpers** copies `director/bin` there (the inference server and the meter helpers).
3. **Add a model**: the presets are Qwen3 4B and Qwen3 8B for a 16GB mini (8-bit KV cache, so both fit the
   default GPU memory) and Qwen3 Coder 30B-A3B for the Studio, 9pm to 8am only. The first start downloads the
   model. Other models: add a server to `inference.servers` in config.json and press Apply.
4. **Share endpoints with agents** writes `~/.process/machine.json` and each server's key to every reachable
   machine, so agents there can call the servers over Tailscale.

Each machine runs `director/bin/inference-server` itself: one launchd job per server (with an API key), and
one job every 5 minutes that keeps local hours (a busy server gets up to `idleGraceMinutes` past its window)
and appends each server's token use to `~/.process/state/inference/<day>.jsonl`, which the ROI view reads.
Hours keep working when Director is closed. `inference-server --help` lists its commands.

## Claude identities

For when you bill Claude to different customers. An identity is an extra Claude account, kept in its own config folder.

1. Sign it in once: `CLAUDE_CONFIG_DIR=~/.claude-acme claude`, then `/login`.
2. Add it in Director settings → Claude identities (a name and the folder). Director stores it as `identities` in config.json.
3. When you add the identity (or press "Set up Claude"), Director merges two things into that folder's `settings.json`: `statusLine` pointing at `director/bin/claude-statusline` (usage), and the `TodoWrite` PostToolUse hook from the Plan section above (todo list as the plan). It keeps everything else in the file, won't replace a status line you already set (call the helper from yours instead), and won't add the hook twice.
4. Pick it per repository in Repositories (Claude: Default or an identity). Repositories without one use your default Claude.

New sessions and resumed Claude sessions for a repository with an identity run `claude` with `CLAUDE_CONFIG_DIR` set to its folder. Other agents are unchanged. Each identity gets its own meter on the dashboard ("Claude · Acme"); the status bar keeps showing only your default account.

## What to check on first run

- **Answer keys.** The `answerKeys` in config.json are the keys Alerts sends for Allow once, Allow for session and Deny. They are set for Copilot CLI (`y` / `!` / `n`), Claude Code (`1` / `2` / `esc`) and Codex (`y` / `a` / `n`). Harness prompts change between versions, so try one prompt per harness before relying on the buttons. The reply box always works: it types straight into the agent.
- **Copilot spend and budget.** Spend reads your account's billing usage; the budget reads org and enterprise budgets. If either is missing, `gh auth refresh -s user,read:org,manage_billing:enterprise` grants what Director asks for.
- **Charts.**
  - Burn up, burn down, velocity, throughput and bugs are rebuilt from created and closed dates, so they work on day one.
  - Cumulative flow and the "started" side of cycle time come from a daily snapshot that Director writes to `director/snapshots/` while it runs. GitHub keeps no status history.

## How it maps onto herdr

| Director | herdr |
|---|---|
| Session | a space; its branch's number links it to an issue |
| Agent states | herdr's four: working, blocked, idle, done |
| Alerts | blocked agents, with OSC 7501 `kind` / `title` / `msg`; answers via `hc keys` / `hc send` |
| Plan | OSC 7501 child records `plan/*` |
| Sub-agents | terminals whose `parent` is an agent |
| Servers | the space's other live terminals, plus localhost links read from their screens |
| Worktree editor | `pane.split` running `micro` (set `editor` in config) |
| Changes | herdr's own `changes` mod |
| New session | `git worktree add` on the chosen machine, then `space.new` with the agent and first message |
| Machines | `hc` machines, with stats read over `exec … { on }` |

## Releasing and testing

- [docs/release.md](docs/release.md): the release checklist and runbook (manifest, signing, verification, smoke install, rollback, key rotation and recovery, adopting the shared process in a project).
- [docs/project-contract.md](docs/project-contract.md): which tracker and pull-request vocabulary the process fixes and which names and locations a project configures.
- [docs/testing.md](docs/testing.md): the test suites, measuring coverage, hosted-lane constraints and the test-count rule.

## Testing done here

- Every view was rendered against stubs of gpui-kit, gpui-base and herdr. The stubs reject element methods gpui-kit doesn't have, empty children, `.on_click` or `.tooltip` without `.id()`, NaN sizes and malformed paths.
- Every click and input handler was fired once, with full data, empty data and no config: 462 renders, no problems.
- None of this ran inside herdr-app itself, so run `herdr-app check` first. If it reports anything, paste its output to me.
