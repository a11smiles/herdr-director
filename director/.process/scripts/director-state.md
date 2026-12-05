# Director state

`director-state resume` returns the owning broker's recovery brief. Read it after context loss or a handoff. The signed journal identifies the active Director, current epoch, assignments, stage budgets and unresolved actions. The Herdr receipt identifies the terminal. The broker reconciles pending deliveries before reserving more work.

`director-state check --state <file>` validates a historical v1 Director projection. `director-state record --state <file> --phase before --id <id> --task <number> --action <action>` appends a local observation. Complete the pair with `--phase after --id <id> --result <text>`. Concurrent writers use a private lock. The state file is validated and replaced atomically with owner-only permissions. Broker authority and stage counters are stored in the signed journal.

`director-state decide --observed <file> [--at <timestamp>]` evaluates the registered project's resource rules against measured open PR count, load, memory and API budget. A favorable observation still requires broker admission.

`stalls` and `stall-watch` return the resident broker's current report. Historical callback arguments on recovery and watch commands can be read from old runbooks. The broker derives the actual next action from the current project receipt. See the [Director guide](../guide/director.md) for issue selection, recovery, missing acknowledgments and owner escalation.
