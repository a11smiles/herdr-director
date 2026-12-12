# Codex provenance check

The project-selected reviewer follows the [installed provenance entry](/run/process-kit/adapters/codex/provenance-check.md)
for the assigned revision. The reviewer role's Provenance entry in
[reviewer.md](../../roles/reviewer.md) is the procedure: follow it and restate
nothing from it.

From a checkout that holds the head under review, run:

1. `.process/scripts/provenance-check --pr <n>`, always. Keep its full output
   and its exit code.
2. `.process/scripts/provenance-locate --pr <n>`, only when
   `PROVENANCE_LLM_URL` is set and that script exists. Otherwise skip it and
   write `NOT-RUN` in the report, with the reason.

For a train pull request, the train procedure in
[train-provenance.md](../../workflows/train-provenance.md) says when to run
them.

## Sources

- #2351; the product owner, received by 16:45:53 EST on 2026-11-20:
  "checking provenance, validation of implementation, QA, etc. require agents
  (not scripts)". This stub only starts the scripts and points to the role.
