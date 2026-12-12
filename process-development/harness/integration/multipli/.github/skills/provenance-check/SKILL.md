---
name: provenance-check
description: "Run the provenance scripts on a pull request and report their output. Used by the reviewer and by the train loops."
---

# Provenance check

The rules for using the report are in the
[reviewer role](/run/process-kit/roles/reviewer.md) (Each review, Provenance)
and, for a train pull request, in
[train provenance](/run/process-kit/workflows/train-provenance.md). This
skill only says what to run and when; it holds no rule of its own.

1. From a checkout that holds the head under review, run
   `.process/scripts/provenance-check --pr <n>`. Always. Keep its full output
   and its exit code.
2. When `PROVENANCE_LLM_URL` is set and `.process/scripts/provenance-locate`
   exists, run `.process/scripts/provenance-locate --pr <n>`. Otherwise skip
   this step and write `NOT-RUN` in the report, with the reason: the variable
   is unset, or the script is not yet available.
3. Hand both outputs, or `NOT-RUN`, to the role's Provenance step.

Do by hand nothing that a script here does.

## Sources

- #2351 criterion 1; the product owner, received by 16:45:53 EST on 2026-11-20:
  "checking provenance, validation of implementation, QA, etc. require agents
  (not scripts)". Executable processes run only through skills that call
  scripts (#2318).
