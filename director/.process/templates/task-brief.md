# Common task brief

The common part every task brief carries; the Director appends it to each launch
brief. The guards named here are described in `.process/roles/director.md`,
section 4.

- **Start every test runner through `test-slot`**, for example
  `.process/scripts/test-slot python3 -I -B <runner>`. The machine runs 3 test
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
- **Parked statuses.** `WAITING` and `BLOCKED: on #<n>` park a task: it isn't
  counted toward the cap of 5 open task sessions (`sessionCap`), and no new
  session starts while the count is at the cap.

Standing product-owner rulings these enforce, word for word: received by
22:46:41 EST on 2026-11-24, one message of three lines, "keep current sessions
running, but let them run down to only 5 concurrent sessions. only start new
sessions when the session count is under 5", "fix your director-side changes
now. open a task under 1734." and "implement the other changes you suggested";
received by 22:48:24 EST on 2026-11-24, "make sure these changes are committed
and PR'ed".
