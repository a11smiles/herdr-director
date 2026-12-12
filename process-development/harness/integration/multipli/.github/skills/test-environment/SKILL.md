---
name: test-environment
description: "Run a command in the multipli test environment for the train or the daily merge: one command leases a SQL pool, sets every variable the tests need, chooses free ports and runs your command. Use whenever a test, build or check needs that environment."
---

# Test environment

Follow [test-environment](../../../.process/project/test-environment.md) for the
variables, the ports, the printed block and the exit codes.

Run what you need through the one command, and nothing else sets up the
environment:

```
.process/project/test-environment <train|daily-merge> [--task <label>] <command>...
```

- It sets every variable the tests need and chooses free ports itself. Set
  nothing and choose nothing before it, and do not copy values from its output
  into another command.
- It deploys the pool's SQL Server containers itself, so you run no docker. It
  creates or starts them, waits until both answer SQL and prints its block only
  then. A container it can't make ready ends the run with its own code, and it
  removes what it made that never answered.
- It prints one fixed block before your command's own output, then runs your
  command.
- For the train or daily-merge matrix, run it through the same command:
  `.process/project/test-environment <mode> --task <n> bash .process/scripts/qa-matrix.sh <args>`.
- A nonzero exit names its cause on stderr, one line, and each cause has its own
  code (see the page above). Report the cause as printed; do not retry with
  other settings.
