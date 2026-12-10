# Optional project values in Claude hooks

The hooks read `.process/project.json` from `CLAUDE_PROJECT_DIR`, or from the repository containing the hook when the variable is unset or empty. They accept a missing file as an empty configuration. Present files must be regular, readable, strict UTF-8 JSON objects within the existing 1 MiB bound.

| Key | Hook behavior | When omitted |
| --- | --- | --- |
| `state.file` | State context and registry reminders read this path. | Skip state reads and reminders; retain independent coaching and DIRECTIVE context. |
| `tracker.openStatuses` | Developer dispatch accepts exact members of this string list. An empty list accepts no status. | Skip task parsing and the board query, silently. |
| `scripts.state` | State-command advice uses this display value, abbreviated to its basename in existing short reminders. | Omit the command advice. |
| `scripts.openPr` | PR refusal advice names this display value. | Keep the refusal without the optional command suggestion. |
| `scripts.newIssue` | Issue-creation refusal advice names this display value. | Keep the refusal without the optional command suggestion. |
| `scripts.editIssue` | Issue-edit refusal advice names this display value. | Keep the refusal without the optional command suggestion. |
| `scripts.setStatus` | Status-edit refusal advice (project field mutations, `gh project item-edit`) names this display value. | Keep the refusal without the optional command suggestion. |

Project data supplies the four configured defaults. Hook code supplies no compatibility default. Present wrong types, including null and malformed parents, differ from omission: blocking consumers refuse with a named key, while nonblocking consumers emit one context line and exit 0. Script values are never executed by these hooks. Existing event-log matching, closed statuses, start command, and coaching configuration remain unchanged.

The source wrappers keep successful empty core output silent. Interpreter/core failure is nonblocking and produces one generic note. The registry wrapper still rejects malformed or multiline core output, and preserves broken-pipe behavior.

## Focused checks

Run from this folder with `python3 -I -B` and `/usr/bin/python3 -I -B`:

- `run_project_keys.py`: configured/omitted/invalid keys, minimal data, file/root inputs, display-only values and wrapper results.
- `run_project_schema.py`: discovers consumed keys, validates documentation, detects deleted definitions and newly consumed undocumented keys. The existing `commitCheck.branch` consumed by the kit hook is documented too, without changing its runtime behavior.
- `run_session_state.py`, `run_registry_reminder.py`, `run_dispatch_status.py`, `run_command_guard.py`: existing configured regressions, with explicit project fixture values.
- `run_hookio.py BootstrapTests ProjectDirTests OpenRegularTests`: affected shared-library behavior; the unrelated broad sweep is outside this focused task.
- `run_kit_hooks.py`: preserve the companion adapter behavior when testing installed source or its supported `--source` artifact argument.

The approved launcher expectation updates preserve all previous cases and output/exit assertions: only generic failure text and intentional empty-success outcomes change. New absence tests are separate from configured behavior. No tests select production behavior through test-only branches.

## Shared-file edits (for the integration PR)

No hook stubs or settings change. Existing stubs already resolve the source adapter paths. The task adds two runner wrappers, `.claude/hooks/tests/run_project_keys.py` and `run_project_schema.py` (byte-identical copies of the existing thin wrapper), and declares both in `.claude/scripts/preflight.py`'s `RUNNER_INPUTS`. Integration #1773/#1774 owns any pointer edits and `check-mirrors`; #2034's settings proposal stays separate.
