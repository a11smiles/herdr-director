# Instruction checks

`check-instructions.sh [repository-root]` checks the Copilot pointer, required
definitions, instruction word limits, rendered CommonMark relative links,
recurring schedules, and optional project portability terms. It defaults to the
repository containing the script and reports failures as `file:line: message`.

Use Python 3.9 or newer with `requirements-instructions.txt` installed in an
isolated environment. For example, from the repository root:

```sh
python3 -m venv /tmp/instruction-checks
/tmp/instruction-checks/bin/python -m pip install --no-cache-dir --require-hashes -r .process/scripts/requirements-instructions.txt
/tmp/instruction-checks/bin/python -I -B .process/scripts/check_instructions.py
/tmp/instruction-checks/bin/python -I -B .process/scripts/tests/run_check_instructions.py
```

Under `run-checks.sh`, whose `python3` lacks the parser, the test runner
prepares a cached environment in `$TMPDIR/check-instructions-venv/` with
`instruction_env.py`: `python3 -m venv`, then `pip install --no-cache-dir
--require-hashes -r requirements-instructions.txt`, the workflow's own command.
It then runs itself again under that interpreter. Its folder is keyed by the pin
file and the interpreter, and is reused once an install succeeds. A missing or
relative `TMPDIR`, or a failed install, exits 1, naming the step; no test is
skipped. Only a private cache is trusted: both folders are made with mode 0o700,
and a linked folder, one another user owns, or one with group or other write
permission is refused, as is a linked lock file, even when a ready mark exists.

The pinned CommonMark parser decides which text renders as links. Undefined
reference labels and code examples are literal text. Local fragments must match
rendered headings, explicit HTML anchors, or valid source line anchors.

Schedule checks reject operational cadence directives, concrete cron
declarations, and active Python scheduling calls. They permit receipt timestamps,
capability descriptions, placeholder expressions, and passive Python fixture
data. Portability terms match without case distinctions; `project.json`, the
`project/` directory and the paths in the optional `portability.exclude` list
are excluded. Each exclusion is a repository path under `.process/` naming an
existing file, or an existing folder written with a trailing slash; list only
deliberate fixtures and records, and fix the text of any other file. Missing
optional terms produce an explicit skip; malformed or stale configuration fails.

A file holding a NUL byte in its first 8,000 bytes that isn't valid UTF-8, such
as an archive, is not text, so no text check reads it. Valid UTF-8 text with a
NUL byte is still checked, and other undecodable files still fail.
