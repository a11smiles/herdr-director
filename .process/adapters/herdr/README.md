# Herdr sessions

One Director owns each registered project. Use the [Director guide](../../guide/director.md) to start or resume that project. The [Herdr guide](../../guide/herdr.md) describes session ownership, project worker limits, mod views, installed API references, Alerts and receipt recovery. The Agent Instructions Update action installs the process into the user's private runtime.

Inside the owning Director, `herdr-adapter start --repo <checkout> --name issue-<number>-<slug> --session <project-slug-or-director-terminal> --agent <role> --prompt-file <file>` dispatches the registered task. The project journal supplies its stage, role, model and approved scope. The returned `paneId` is the action receipt, and `panelId` is its Herdr terminal when delivery has been confirmed. Those two field names preserve the historical command format. Recovery uses the receipt even when a send was interrupted.

Pass that receipt to `alive --pane <receipt>` or `wait --pane <receipt> --as <cursor>`. The optional `--status-file` is read locally after the terminal exits. To request the next assigned role use `tab --pane <receipt> --role <assigned-role> --prompt-file <file>`. The broker checks the role against the registered stage before delivery. A scheduling request belongs to the project's installed Automations configuration.

Use `close` or `close-tab` with `--pane <receipt> --panel <terminal>` after settlement. The broker verifies ownership, observes the finished terminal, records removal intent, archives that terminal and verifies its disappearance. Repeating the command can recover a lost acknowledgment.
## Director guards

`director-guards sessions` reports live workers belonging to this project, including idle workers. The broker also accounts for unconfirmed reservations when admitting work. `watch` reads the current recovery brief. Stage receipts and acknowledgment deadlines remain with the broker across Director restarts.

`director-guards reap` asks the broker to inspect outstanding worker containers for this project. The broker checks the signed action, finished or absent terminal, image identity, project and action labels, and exact read-only grant mount. A verified stop is recorded in the journal and can be recovered after a lost reply. `supervise` runs one watch and cleanup pass. The resident broker owns continuing supervision. Optional `--events`, `--log` and `--reap-log` destinations receive owner-private JSON lines.
