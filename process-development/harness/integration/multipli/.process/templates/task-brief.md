# Common task brief

The common part every task brief carries; the Director appends it to each launch
brief. The installed kit’s [Director guide](/run/process-kit/guide/director.md) describes the
Director’s responsibilities.

- **Start every test runner through `test-slot`**, for example
  invoke the installed kit’s `scripts/test-slot` with `python3 -I -B <runner>`.
  The machine runs 3 test
  suites at once and none while the 1-minute load is above 30; `test-slot`
  says when it is waiting and starts when a slot is free. The kit's own entry
  points (`run-checks.sh` and the heavy-run wrapper) already start through it.
- **Every status file carries `elapsed <m> min`**: the working minutes used,
  not counting waits, for example `working on the fix, elapsed 42 min`. The
  watcher's `OVERBUDGET` event reads the last such phrase and compares it with
  the budget at each 100% (then 200%, and so on).
- **The watcher reads your status file's first line.** `ROUNDS` fires for each
  fix round from 3 on (write `round <n>` in the first line), `STALL` when no
  terminal of your space has worked for 10 minutes and the line doesn't start
  with `DONE`, `WAITING` or `BLOCKED`, and a first line starting `DONE` or
  `BLOCKED` is reported once.
- **Every open Herdr session counts toward capacity**, including idle sessions.
  Report a blocked action to the owning Director with its receipt. The broker
  reconciles the existing assignment and applies the configured machine and
  project session limits before admitting another.
