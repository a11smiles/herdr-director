# Maintainer harness

This is the maintainer harness for releasing and qualifying the shared process. It is developed here, in this repository, and nowhere else: `~/.process` is only the installed deployment and is never a source or an output of anything below.

| Path | What it is |
|---|---|
| `tests/project_adoption/` | Rehearsals that replay a sample adopting project at a pinned revision against the candidate shared runtime. |
| `tests/unit/`, `tests/unit-from-repo.txt` | The harness's own unit tests. Files listed in `unit-from-repo.txt` are shared unchanged with `process-development/tests/unit` and are taken from there when the harness root is staged. |
| `tests/{carried,contracts,criteria,fixtures,hosted,herdr,integration,provider}/` | Harness-only suites and the contracts and fixtures they check. Staged over `process-development/tests`; where both define a file, the harness's copy is used in the staged root (these are the versions the rehearsals were qualified against; the repository's own lanes keep using `process-development/tests`). |
| `integration/multipli/` | Project-adoption rehearsal fixtures: a sample adopting project's overlay (its roles, hooks, scripts and tests). Shipped shared code never reads it, and it is not part of the signed bundle. |
| `register/`, `audit/` | The release registers and the read-only audit programs. |

Run it with `PROCESS_VETTING_MULTIPLI_CLONE=<checkout of the sample project> python3 process-development/run-tests.py --suite adoption`, or build the root yourself with `python3 process-development/stage-harness.py <new directory>` and run the tools there. Reports, scratch builds and packaged releases go to `PROCESS_VETTING_DIR` (default: the git-ignored `process-development/vetting`).
