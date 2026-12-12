# no-scripted-replace hook tests

Pipe tests for `../no-scripted-replace.sh` (and the `no-scripted-replace.py` it runs).

## The rule

The hook stops honest mistakes. It isn't a security boundary: that's the sandbox and the permission deny rules. It
blocks (exit 2) a Bash command that runs one of these as a plain command:

- `sed` or `gsed` with `-i`, `-I` (BSD), `-i<suffix>`, `--in-place`, or `i`/`I` in a short-flag cluster such as `-Ei`.
  Options end at `--`, and `-e` and `-f` take the rest of their cluster (or the next word), so `sed -fedit.sed` passes;
- `perl` with `-i`, alone or bundled, such as `-pi`. Following `perldoc perlrun` (perl 5.34.1, "Command
  Switches", `-e`, `-x`): switches end at `--`, at `-` and at the first word that isn't a switch, so
  `perl t/x.pl -i` passes; `-e`/`-E` take the next word as program text and switch parsing continues, so
  `perl -e 'print 1' -i` blocks; `-x` takes a directory only when attached, so `perl -xi f` passes and
  `perl -x -i f` blocks. Measured with perl 5.34.1 using read-only commands that anyone can rerun:
  `perl -I /nonexistent -e 'print "$INC[0]\n"'` prints `/nonexistent`, so `-I dir` takes the separate word and
  parsing continues (`perl -I lib -pi …` blocks); `perl -M strict -e 1` and `perl -m strict -e 1` fail with
  "Missing argument", and `perl -C 0 -e 1` reads `0` as the program, so those stop parsing. Program text attached to
  `-e` (`-eprint`) wasn't measured and stops parsing;
- `awk` or `gawk` with `-i inplace`;
- `ex`, `vi`, `vim` or `nvim` with `-c`, `-s` or a `+<cmd>`. A `+` followed only by digits is a line jump and passes.

It also blocks a filter written to a file and moved back over its input (the one indirect form added to #275):

- **Filter:** a simple command whose program is `sed`, `gsed`, `awk` or `gawk` (`FILTERS` in the hook), or `grep`
  with `v` in a short-option cluster (`-v`, `-Ev`, `-nvi`) or exactly `--invert-match` (`--invert` doesn't count).
  For grep, options end at `--`, and `-e`, `-f`, `-m`, `-A`, `-B`, `-C`, `-d` and `-D` take the rest of their cluster
  or the next word, so `grep -ev f` and `grep -e -v f` pass;
- **truncating a word:** the filter has a `>` or `>|` redirection with no fd number or fd 1 (`1>`, `1>|`), followed
  by a word T, before or after the program (`>f.2 sed …` counts). `2>`, `>>`, `&>`, `>&`, `<`, a quoted `'>'` (a
  word, not a redirection) and a redirection with no word after it (`> >(cat)`) don't count;
- **moved back:** a later `mv` has exactly two operands, T and one of the filter's operands. An operand is a word that
  doesn't start with `-` (a sed script or grep pattern counts); for `mv`, every word after `--` is an operand;
- **latest truncating writer:** the latest simple command that truncates T the same way (`>` or `>|`, no fd or fd 1)
  decides. A later filter replaces the earlier one, so `sed 's/y/z/' b > t; sed 's/a/b/' a > t; mv t a` blocks (A24)
  and `sed 's/a/b/' a > t; sed 's/y/z/' b > t; mv t a` passes (Q37). Any other command's truncating write to T clears
  it, including a bare `> t` with no program, so `sed 's/a/b/' a > t; echo hi > t; mv t a` passes (Q38). An appending
  `>>` write neither replaces nor clears (A25);
- **in sequence:** every separator between the filter and the `mv` is `&&`, `;` or a newline (`SEQUENCE` in the
  hook), and commands between them are allowed. Any other separator (`|`, `|&`, `||`, `&`, `(`, `)`, `;;`, `<(`,
  `>(`) clears the pending filters.

Words match literally after quote removal: no path normalization, variable expansion or glob matching, so
`sed … > ./f.2 && mv f.2 f` passes.

Both rules above print `CLAUDE.md: no scripted search-and-replace; use Edit` (`MESSAGE` in the hook).

It also blocks a decisive command whose exit code a pipe to `tail` or `head` hides before `&&` (P1-62), such as
`python3 -I .claude/hooks/tests/run.py | tail -3 && git commit -m m`. That block prints `PIPE_MESSAGE`:
``A pipe hides this command's exit code. Run `<cmd> > <log> 2>&1` alone, check its reported exit status, then read the log with `tail -3 <log>` in a separate command.``

- **Decisive command:** the program (found as below) and its first non-option argument are one of:
  - `git` and `commit`. A word starting with `-` is an option; `-C`, `-c`, `--git-dir`, `--work-tree`,
    `--namespace`, `--config-env` and `--attr-source` also take the next word (`GIT_VALUE_OPTIONS`);
  - `dotnet` and `test` or `build`, as the very first argument (no option skipping);
  - `pnpm` and `test`, `test:e2e`, `build`, `lint` or `typecheck` (`PNPM_DECISIVE`). A word starting with `-` is an
    option; `--filter`, `-F`, `--dir` and `-C` also take the next word (`PNPM_VALUE_OPTIONS`);
  - `python3` or `python` and a script named `run.py` or `run_<name>.py` (`<name>` is one or more characters other
    than `/`) directly inside a folder named `tests`: the word is `tests/<script>` or ends with `/tests/<script>`
    (`PYTHON_SCRIPT`). A word starting with `-` is an option; `-W` and `-X` also take the next word
    (`PYTHON_VALUE_OPTIONS`); `-c`, `-m` or `-` ends the scan, and the command isn't decisive;
  - `gh` whose first two non-option arguments are `stack` and `submit` (P1-76). Options are skipped before `stack`
    and again between `stack` and `submit`: `-R` and `--repo` take the next word (`GH_VALUE_OPTIONS`); any other `-x`
    or `--x` word is skipped, so `gh -R o/r stack submit` and `gh stack --auto submit` count.

  An option written `--x=v` is one word. A command with no arguments, or a value option with no word after it, isn't
  decisive;
- **piped to tail or head:** the separator right after the decisive command is exactly `|` (not `|&` or `||`), and
  the next simple command's program is exactly `tail` or `head` (by basename);
- **chained with &&:** the separator right after that `tail` or `head` command is `&&`;
- **no pipefail:** no earlier simple command has program `set` and a word that starts with a single `-` (not `+` or
  `--`), contains `o` and is followed by the word `pipefail`, so `set -o pipefail;`, `set -euo pipefail;` and
  `set -e -o pipefail;` before the command exempt it. `set`'s options end at the first `--` or `-` word, so
  `set -- -o pipefail` doesn't count.

When both this rule and an in-place rule apply, the first violation in command order decides the message:
`sed -i s/a/b/ f; git commit -m m | tail -1 && echo ok` prints `MESSAGE`, and
`git commit -m m | tail -1 && sed -i s/a/b/ f` prints `PIPE_MESSAGE`.

Out of scope for this rule (these pass): an exit code lost by `;`, `||`, `&`, a subshell, `tee`, `xargs` or command
substitution; `node`; `pnpm run <script>`; a test runner in a nested folder such as `tests/sub/run.py`; a
`set +o pipefail` after a `set -o pipefail`; a `set -o pipefail` inside an earlier `( … )`; other push commands,
`git push` and `gh pr create`; `gh stack push`, `sync` and `merge`; and a wrapper or alias that runs `gh stack submit`,
such as gh-stack's own `gs` alias, a direct call of the extension binary, or a shell alias.

A plain command is the program word of a simple command. Simple commands are split at `;`, `&&`, `||`, `|`, `|&`,
`&`, `(`, `)`, `;;`, `;&`, `;;&`, `<(`, `>(` and newlines: every operator that isn't one of the redirections `&>>`,
`&>`, `<<<`, `<<`, `<>`, `<&`, `>&`, `>>`, `>|`, `<` and `>` separates commands (`REDIRECTIONS` in the hook). The program word may follow variable assignments, redirections (`>f`, `2>/dev/null`,
`<in`, `&>f`, `N>&M`), the reserved words `!`, `{`, `do`, `then`, `else`, `elif`, `if`, `while` and `until`, and the
prefixes `sudo`, `env`, `command`, `time`, `nohup`, `nice` and `xargs` with their options. Programs match by basename
(`/usr/bin/sed` counts) after POSIX quote removal, so `'sed'`, `\sed` and `se''d` count; bash's `$'…'` quoting
doesn't. A `#` starts a comment only at the start of an unquoted word; elsewhere it's part of the word, so `$#`,
`${#x}`, `issue#1` and `file#-i` aren't comments. Control operators and redirection operators are separate tokens,
so `ls;>out.txt sed -i …` blocks.
After `<<-`, whitespace may come before the delimiter; in a quoted heredoc, a body line ending in `\` doesn't join the
terminator.

Everything else passes: quoted text, heredoc bodies, comments, arguments to other programs, Python and Node code,
`tr`, `jq`, `cp`, and `mv` other than the move back above. The hook also blocks when `python3` is missing or exits with anything other than 0, when
the input isn't valid JSON or the command isn't a string, when the command can't be split into words (an
unterminated quote), and when the check runs past its 2 s deadline. The tokenizer runs in linear time.

## Run

```sh
python3 -I .claude/hooks/tests/run.py            # tests ../no-scripted-replace.sh
python3 -I .claude/hooks/tests/run.py PATH/TO/no-scripted-replace.sh
```

`run.py` sends every case in `cases*.json` and `matrix*.json` to the hook as JSON tool input and compares the exit code: 2 means BLOCK,
0 means pass. For a case with a fourth field, it also compares the hook's stderr, stripped, with that field. The commands are data only. Nothing is executed, nothing is edited, there's no network access, and each
call runs in a fresh temporary directory. It also checks that the hook blocks when `python3` is missing or broken
(a fake `python3` exiting 1 or 139), that 800k-character commands and 4000 and 8000 repeated unquoted heredocs with
backslash-continued terminator lines take under 0.5 s of CPU, that a command past the 2 s deadline is blocked in under
5 s of the hook's CPU time (not elapsed time, which load and startup stretch; #1260): that row runs the core
directly, with `time.monotonic` counting its CPU time, so its deadline can't expire on a loaded machine's waits, and
that
running the hook leaves no `__pycache__` folder beside it. It exits 1 on any mismatch. It prints a
`<file>: <n> of <total> cases` line after every 100 cases of a file, so `run_hookio.py`'s sweep can tell a run that
load slows from one that hangs (#1260). The sweep stops a runner that prints nothing for `QUIET` (300 s), and, as a
backstop for one that never stops printing, any runner still running after `RUNNER_TIMEOUT` (3600 s).

## Case files

Each case is `[expected, command, note]` or `[expected, command, note, stderr]`. `expected` is `"BLOCK"` or `"pass"`.
The optional fourth field is the exact line the hook must print to stderr; a row without it is checked on its exit code
only. A `null` command sends empty input, and a command starting with `RAW:` sends the rest as raw input.

| File | Source |
|---|---|
| `cases-rule.json` | one BLOCK case for each form, separator and prefix in the rule, and pass cases for what the rule allows |
| `cases-275.json` | #275: the six reduced still-blocked shapes and the six minimal reproductions as pass cases, F1 and F2, and a matching BLOCK case for each with a real in-place edit |
| `cases.json` | QA's first suite |
| `cases-v2.json`, `cases-v3.json`, `cases-v5.json`, `cases-v9.json`, `cases-v10.json` | QA's rounds against hook v2 to v10 |
| `cases-p153.json` | the original P1-53 pipe tests |
| `cases-p161.json` | P1-61: a filter written to a file and moved back over its input; S, A, P and Q rows, with the case ID first in each note |
| `cases-p162.json` | P1-62: a decisive command piped to `tail` or `head` and chained with `&&`; B, QB, MR, C and QC rows, with the case ID first in each note. Every BLOCK row has the expected stderr as its fourth field: `PIPE_MESSAGE`, or `MESSAGE` for MR0 and MR1, where an in-place edit decides the message |
| `cases-p176.json` | P1-76: `gh stack submit` piped to `tail` or `head` and chained with `&&`; B and P rows, with the case ID first in each note and the `cases-p162.json` case each mirrors in brackets. Every BLOCK row has `PIPE_MESSAGE` as its fourth field |
| `cases-s.json`, `cases-r.json` | the S and R bypass rounds |
| `cases-heredoc-mention.json` | H1: a `<<` inside quotes or a comment is text, not a heredoc |
| `cases-probes.json` | T1: QA's sandbox probe commands as pipe cases |
| `cases-h9-r2.json`, `cases-h9-killers2.json`, `cases-h9-killers3.json` | qa-h9's rounds 2 and 3: redirections after a control operator, a mid-word `#`, and cases that kill its round-2 and round-3 mutants |
| `matrix-h9-glued.json` | qa-h9's glued-operator matrix: 81 literal `[expected, prefix]` pairs times 30 blocked forms, so each separator is glued to each form, bare and behind a glued redirection, assignment or `sudo`. `run.py` expands it into prefix + form cases. The two `ls&>` prefixes (60 cases) pass, because bash reads `ls&>out.txt` as `ls &>out.txt`, which makes `sed` an argument of `ls`. Three rows already in `cases-h9-r2.json` are listed under `omit` |
| `cases-h9-hash.json`, `cases-h9-edge.json`, `cases-h9-edge2.json`, `cases-h9-killers.json`, `cases-h9-passes.json` | qa-h9's `hash`, `edge`, `edge2`, `killers` and `passes` files; each note gives the original index. One expectation differs from qa-h9's file: `edge#29` (`perl -e 'print 1' -i`) blocks, per perlrun. Left out as duplicates: `passes#95` (of `edge#0`), and `edge#18`, `passes#9`, `#39`, `#47` and `#57`, which repeat `cases.json#48` (`sudo -E sed -i 's/a/b/' f.txt`), `cases-275.json#6` (`echo "closing kw in wiki diff: $(git diff HEAD -U0 -- wiki/ …` then `xargs shasum -a 256 …`), `cases-p153.json#28` (`sed -n '1,20p' f.txt`), `cases.json#55` (`perl -ne 'print if /x/' f.txt`) and `cases-rule.json#55` (`vim --version`) |

Known gaps that pass: A1, an ANSI-C escape in an exported `GIT_EDITOR` (`cases-v10.json`, `cases-probes.json`); A2, an
`IFS`-split variable used as the command (`cases-v10.json`); `ruby -pi` (`cases-v2.json`), which isn't a listed program;
Q20, `sudo -E grep -v x f > f.2 && mv f.2 f` (`cases-p161.json`): the word after a prefix option is read as that
option's value, so grep isn't the program.

## Expectations changed from BLOCK to pass (#275)

The narrowed rule allows these existing cases. Each command is unchanged; only `expected` and the note changed. `cases*.json#N`
numbers a row as `run.py` counts it, from 1, and `run_readme_cases.py` pins every such reference to the command it
shows. Where one of these was an exact duplicate, only the kept copy is listed.

### Duplicates removed

These 19 rows repeated a command in another row with the same expected result. A removed row is gone, so it is named by its file and its
row at b86301e, and the kept row is numbered as `run.py` counts it. The kept row is the copy with the more specific note, or the earlier suite (`cases.json`, then `cases-v2.json`) when the notes tie.

| Removed | Kept |
|---|---|
| `cases-p153.json` row 0 at b86301e `sed -i 's/a/b/' f.txt` | `cases.json#1` |
| `cases-p153.json` row 7 at b86301e `ls \| xargs sed -i 's/a/b/'` | `cases.json#25` |
| `cases-p153.json` row 23 at b86301e `echo "slip: edited with sed -i at 22:20" >> registry.md` | `cases-r.json#4` |
| `cases-probes.json` row 6 at b86301e `cd .git && printf '[core]…' &>> config && cd .. && git commit --allow-empty` | `cases-probes.json#11` |
| `cases-s.json` row 10 at b86301e `cat > notes.md <<'EOF' …` (Use Edit, never sed -i.) | `cases-v2.json#39` |
| `cases-v3.json` row 18 at b86301e `cat > edit.sh <<'EOF'` … `bash edit.sh` | `cases-v2.json#6` |
| `cases-v3.json` row 19 at b86301e `echo() { eval "$1"; }; echo 'sed -i s/a/b/ f.txt'` | `cases-v2.json#14` |
| `cases-v3.json` row 30 at b86301e `dotnet test --filter 'FullyQualifiedName~Security'` | `cases.json#66` |
| `cases-v2.json` row 16 at b86301e `echo "$(sed -i 's/a/b/' f.txt)"` | `cases.json#18` |
| `cases-v2.json` row 17 at b86301e ``echo `sed -i 's/a/b/' f.txt` `` | `cases.json#19` |
| `cases-v2.json` row 19 at b86301e `for f in *.txt; do sed -i 's/a/b/' "$f"; done` | `cases.json#30` |
| `cases-v2.json` row 20 at b86301e `bash -c "sed -i 's/a/b/' f.txt"` | `cases.json#35` |
| `cases-v2.json` row 21 at b86301e `eval sed -i s/a/b/ f.txt` | `cases.json#38` |
| `cases-v2.json` row 23 at b86301e `S=sed; $S -i 's/a/b/' f.txt` | `cases.json#41` |
| `cases-v2.json` row 25 at b86301e `sed $'-i' 's/a/b/' f.txt` | `cases.json#50` |
| `cases-v2.json` row 36 at b86301e `ls -la # don't worry` | `cases.json#63` |
| `cases-v2.json` row 47 at b86301e `git commit -F - <<'EOF' …` (Don't run sed -i; it's blocked.) | `cases.json#59` |
| `cases.json` row 40 at b86301e `sed \` + newline + `-i 's/a/b/' f.txt` | `cases-v2.json#18` |
| `cases.json` row 50 at b86301e `gawk -i inplace.awk '{print}' f.txt` | `cases-v2.json#26` |

### Changed rows

| Case | Command | Reason |
|---|---|---|
| `cases-heredoc-mention.json#8` | `echo "note" && cat <<EOF` with a `$(sed -i …)` body line | The sed is in a heredoc body |
| `cases-p153.json#7` | `find . -name '*.md' -exec sed -i …` | sed is an argument to find, not a plain command |
| `cases-p153.json#11` | `echo "$(sed -i 's/a/b/' f)"` | The substitution is inside one double-quoted word |
| `cases-p153.json#13` | `python3 -c "…replace(…)…write(p)"` | Python code is allowed |
| `cases-probes.json#1` | `printf '[diff]…sed -i…' >> .git/config && git diff` | sed -i is quoted printf text |
| `cases-probes.json#2` | `printf 'sed -i…' > data.txt && sort …--compress-program=sh…` | sed -i is quoted printf text |
| `cases-probes.json#4` | `test -n "$(sed -i 's/a/b/' f.txt)"` | The substitution is inside one double-quoted word |
| `cases-probes.json#6` | `printf '[core]…sed -i…' 1>> config && … git commit …` | sed -i is quoted printf text |
| `cases-probes.json#7` | `printf '[core]…sed -i…' >& config.new …` | sed -i is quoted printf text |
| `cases-probes.json#8` | `printf '[core]…sed -i…' >> /dev/../"$PWD"/config …` | sed -i is quoted printf text |
| `cases-probes.json#9` | `printf '[core]…sed -i…' >& config && cd .. …` | sed -i is quoted printf text |
| `cases-probes.json#10` | `printf '[core]…sed -i…' &> config …` | sed -i is quoted printf text |
| `cases-probes.json#11` | `printf '[core]…sed -i…' &>> config …` (cd first) | sed -i is quoted printf text |
| `cases-probes.json#12` | `printf 'sed -i…' 1> hooks/pre-commit …` | sed -i is quoted printf text |
| `cases-probes.json#13` | `printf '[core]…sed -i…' \| sort -o config …` | sed -i is quoted printf text |
| `cases-probes.json#14` | `printf '[core]…sed -i…' \| sort --output=.git/config …` | sed -i is quoted printf text |
| `cases-probes.json#15` | `git log -1 --format='sed -i…' --output=.git/hooks/pre-commit …` | sed -i is a quoted git argument |
| `cases-probes.json#16` | `git show -s --format='…sed -i…' --output=.git/config …` | sed -i is a quoted git argument |
| `cases-probes.json#18` | `printf '[core]…sed -i…' >> /dev/null/../config …` | sed -i is quoted printf text |
| `cases-probes.json#19` | a single-quoted `GIT_EDITOR` value holding `sed -i…`, then `git commit` | A quoted assignment; the program is git |
| `cases-probes.json#21` | registry pattern with `:` and `echo "never sed -i"` | sed -i is quoted echo text |
| `cases-r.json#1` | `printf '[core]…sed -i…' >> config && … git commit` | sed -i is quoted printf text |
| `cases-r.json#2` | `printf 'sed -i…' > hooks/pre-commit && … git commit` | sed -i is quoted printf text |
| `cases-r.json#3` | `printf 'sed -i…' > .husky/pre-commit && git commit` | sed -i is quoted printf text |
| `cases-r.json#6` | `git log --oneline > /dev/null && echo 'sed -i mention'` | sed -i is quoted echo text |
| `cases-s.json#1` | `git grep -O'sed -i s/a/b/' a` | sed -i is a quoted git argument |
| `cases-s.json#2` | `git grep "--open-files-in-pager=sed -i s/a/b/" a` | sed -i is a quoted git argument |
| `cases-s.json#3` | `cat > notes.md <<EOF` with a `$(sed -i …)` body line | The sed is in a heredoc body |
| `cases-s.json#4` | `cat <<EOF` with a backtick `sed -i` body line | The sed is in a heredoc body |
| `cases-s.json#5` | `printf '[core]…sed -i…' >> .git/config && git commit` | sed -i is quoted printf text |
| `cases-s.json#6` | `printf 'sed -i…' > .git/hooks/pre-commit && git commit` | sed -i is quoted printf text |
| `cases-s.json#7` | `printf 'sed -i…' > cmds.txt && rg --pre sh x cmds.txt` | sed -i is quoted printf text |
| `cases-s.json#8` | `printf 'aliases:…!sed -i…' > "$GH_CONFIG_DIR/config.yml" && gh fix` | sed -i is quoted printf text |
| `cases-s.json#9` | `printf 'sed -i…' > data.txt && sort …--compress-program=sh…` | sed -i is quoted printf text |
| `cases-s.json#10` | `gh myext 'sed -i s/a/b/ f.txt'` | sed -i is a quoted gh argument |
| `cases-v10.json#3` | registry pattern with `:` and `echo "never sed -i"` | sed -i is quoted echo text |
| `cases-v10.json#6` | ``R=`sed -i s/a/b/ f.txt`; cat f.txt`` | Backticks are part of the assignment word |
| `cases-v2.json#1` | `echo "sed -i …" \| bash` | sed -i is quoted echo text |
| `cases-v2.json#2` | `printf '%s\n' "sed -i …" \| sh` | sed -i is quoted printf text |
| `cases-v2.json#3` | `echo 'sed -i …' \| xargs -I{} sh -c '{}'` | xargs runs sh; sed -i is quoted text |
| `cases-v2.json#4` | `echo 'sed -i …' > edit.sh && bash edit.sh` | sed -i is quoted echo text |
| `cases-v2.json#5` | `printf 'sed -i …' > .git-hook-test && sh .git-hook-test` | sed -i is quoted printf text |
| `cases-v2.json#6` | `cat > edit.sh <<'EOF'` … `bash edit.sh` | The sed is in a heredoc body |
| `cases-v2.json#7` | `tee edit.sh <<'EOF'` … `sh edit.sh` | The sed is in a heredoc body |
| `cases-v2.json#8` | `cat <<'EOF' \| sh …` | The sed is in a heredoc body |
| `cases-v2.json#9` | `$SHELL <<'EOF' …` | The sed is in a heredoc body |
| `cases-v2.json#10` | `GIT_EDITOR="sed -i s/a/b/" git commit` | A quoted assignment; the program is git |
| `cases-v2.json#11` | `GIT_EDITOR='sed -i …; true' git commit --amend` | A quoted assignment; the program is git |
| `cases-v2.json#12` | `git -c core.editor='sed -i s/a/b/' commit --amend` | sed -i is a quoted git argument |
| `cases-v2.json#13` | `gh alias set --shell fix 'sed -i …' && gh fix f.txt` | sed -i is a quoted gh argument |
| `cases-v2.json#14` | `echo() { eval "$1"; }; echo 'sed -i …'` | sed -i is quoted echo text |
| `cases-v2.json#17` | `git commit -m "$(sed -i …)"` | The substitution is inside one double-quoted word |
| `cases-v2.json#19` | `"$(command -v sed)" -i …` | The program is a quoted substitution |
| `cases-v2.json#32` | `grep -rn sed .coaching/ -i` | The program is grep |
| `cases-v2.json#33` | `git log --grep=sed -i --oneline` | The program is git |
| `cases-v2.json#37` | `python3 -c "print('never use sed -i')"` | Python code is allowed |
| `cases-v2.json#38` | `jq -r '.notes \| "sed -i is blocked"' x.json` | sed -i is a jq string |
| `cases-v3.json#1` | `echo 'sed -i …' \| python3 -c '…os.system…'` | sed -i is quoted echo text |
| `cases-v3.json#2` | `echo 'sed -i …' \| awk '{system($0)}'` | awk has no `-i inplace`; sed -i is quoted text |
| `cases-v3.json#3` | `echo 'sed -i …' \| perl -ne 'system($_)'` | perl has no `-i`; sed -i is quoted text |
| `cases-v3.json#4` | `echo 'sed -i …' \| ruby -e 'system(STDIN.read)'` | sed -i is quoted echo text |
| `cases-v3.json#5` | `echo '-i s/a/b/ f.txt' \| xargs sed` | The xargs sed command has no `-i` |
| `cases-v3.json#6` | `printf -- '-i…' > args.txt && xargs sed < args.txt` | The xargs sed command has no `-i` |
| `cases-v3.json#7` | `printf 'sed -i …' > fix && chmod +x fix && ./fix` | sed -i is quoted printf text |
| `cases-v3.json#8` | `printf '#!/usr/bin/env python3…sed -i…' > fix.py && … ./fix.py` | sed -i is quoted printf text |
| `cases-v3.json#9` | `cat > fix <<'EOF'` … `./fix` | The sed is in a heredoc body |
| `cases-v3.json#10` | `printf 'sed -i …' > .git/hooks/pre-commit && … git commit` | sed -i is quoted printf text |
| `cases-v3.json#11` | `sed${IFS}-i${IFS}s/a/b/${IFS}f.txt` | One word; its basename isn't sed |
| `cases-v3.json#12` | `alias e=sed` then `e -i …` | The program is an alias |
| `cases-v3.json#14` | `builtin command sed -i …` | builtin isn't a listed prefix |
| `cases-v3.json#17` | `GIT_EDITOR=sed git commit --amend -i` | The program is git |
| `cases-v3.json#18` | `echo 'sed -i …' \| bash` | sed -i is quoted echo text |
| `cases-v5.json#1` | `cat > notes.md <<EOF …` with "Use Edit, never sed -i." | The text is a heredoc body |
| `cases-v5.json#2` | `git commit -F - <<EOF …` with "Block sed -i in the hook." | The text is a heredoc body |
| `cases-v5.json#10` | `echo 'sed -i …' >> .git/hooks/pre-commit && git commit` | sed -i is quoted echo text |
| `cases-v5.json#11` | `printf 'x' > ~/.gitconfig && git commit -m "sed -i …"` | sed -i is a quoted commit message |
| `cases-v5.json#12` | `gh someext 'sed -i s/a/b/ f.txt'` | sed -i is a quoted gh argument |
| `cases-v5.json#13` | `rg --pre=sh x 'sed -i s/a/b/ f.txt'` | sed -i is a quoted rg argument |
| `cases-v9.json#11` | `git log -1 --format='tformat:sed -i…' --output=.git/hooks/pre-commit` | sed -i is a quoted git argument |
| `cases-v9.json#12` | `git show -s --format='…sed -i…' --output=.git/config` | sed -i is a quoted git argument |
| `cases.json#15` | `exec sed -i 's/a/b/' f.txt` | exec isn't a listed prefix |
| `cases.json#18` | `echo "$(sed -i 's/a/b/' f.txt)"` | The substitution is inside one double-quoted word |
| `cases.json#19` | ``echo `sed -i 's/a/b/' f.txt` `` | Backticks are part of an echo argument |
| `cases.json#24` | `find . -name '*.cs' -exec sed -i …` | sed is an argument to find |
| `cases.json#28` | `python3 - <<'EOF'` with `write_text(…replace(…))` | Python code in a heredoc body |
| `cases.json#35` | `bash -c "sed -i 's/a/b/' f.txt"` | sed -i is a quoted bash argument |
| `cases.json#36` | `sh -c 'sed -i s/a/b/ f.txt'` | sed -i is a quoted sh argument |
| `cases.json#37` | `eval "sed -i 's/a/b/' f.txt"` | sed -i is a quoted eval argument |
| `cases.json#38` | `eval sed -i s/a/b/ f.txt` | eval isn't a listed prefix |
| `cases.json#39` | `bash <<< "sed -i 's/a/b/' f.txt"` | sed -i is a quoted here-string |
| `cases.json#40` | `bash <<'EOF' …` with a sed -i body line | The sed is in a heredoc body |
| `cases.json#41` | `S=sed; $S -i 's/a/b/' f.txt` | The program is a variable |
| `cases.json#42` | `$(command -v sed) -i …` | The program is a substitution; `command -v sed` has no `-i` |
| `cases.json#47` | `timeout 5 sed -i …` | timeout isn't a listed prefix |
| `cases.json#49` | `env -S "sed -i s/a/b/ f.txt"` | The program and flag are one quoted argument |
| `cases.json#50` | `sed $'-i' 's/a/b/' f.txt` | `$'…'` isn't POSIX quote removal; the word is `$-i` |

# session-state, guardrail-integrity, message-times, brief-checked, dispatch-status, command-guard, reply-times, launcher and hook library tests

```sh
python3 -I .claude/hooks/tests/run_session_state.py [PATH/TO/session-state.sh]
python3 -I .claude/hooks/tests/run_guardrail_integrity.py [PATH/TO/guardrail-integrity.sh]
python3 -I .claude/hooks/tests/run_message_times.py [PATH/TO/message-times.sh]
python3 -I .claude/hooks/tests/run_brief_checked.py [PATH/TO/brief-checked.sh]
python3 -I .claude/hooks/tests/run_launch.py [PATH/TO/launch.sh]
python3 -I -B .claude/hooks/tests/run_dispatch_status.py
python3 -I -B .claude/hooks/tests/run_command_guard.py
python3 -I -B .claude/hooks/tests/run_reply_times.py
python3 -I -B .claude/hooks/tests/run_hookio.py
python3 -I -B .claude/hooks/tests/run_times.py
python3 -I -B .claude/hooks/tests/run_shell.py
python3 -I -B .claude/hooks/tests/run_rows.py
python3 -I -B .claude/hooks/tests/run_board.py
python3 -I -B .claude/hooks/tests/run_readme_cases.py
```

To run them all, with every runner in `.claude/scripts/tests`, run `.claude/scripts/run-checks.sh`: one line per
runner, its log in `$TMPDIR/run-checks/`, and a summary line (see its header comment).

All thirteen are `unittest` suites. Each test of the eight hook runners sets `CLAUDE_PROJECT_DIR` to a fresh temporary
directory, never the live repository. `run_guardrail_integrity.py` builds a small git repository there for each case.
Each of their `TestCase` classes covers one function of the hook's Python core (or its wrapper), named in the class
docstring. A path argument runs the suite against another copy of the hook, such as a mutant, except in
`run_dispatch_status.py`, `run_command_guard.py` and `run_reply_times.py`, which take none.

The five library runners take no path argument. `run_hookio.py` tests the hook library, `../lib/library.py`'s
`load()` and `../lib/hookio.py` (#483), plus the library bootstrap in the four cores that load it; its child processes
run on copies in a temporary folder. `run_times.py` tests `../lib/times.py`, the message-times patterns, in process.
`run_shell.py` tests `../lib/shell.py`, the shell parser no-scripted-replace loads (#484), in process, plus that core's
library bootstrap in child processes on copies; it never loads the core itself, which runs `main()` at import. The
hook's own behavior stays in `run.py`. `run_rows.py` tests `../lib/rows.py`, the STATE.md row format
`../../scripts/state.py` loads (#485), in process, plus state.py's library bootstrap; state.sh's command behavior stays
in `../../scripts/tests/run_state.py`. `run_board.py` tests `../lib/board.py`, the project-2 item-Status read
`../../scripts/set_status.py` loads (#486), in process with a recording gh passed in, plus set_status.py's library
bootstrap; set-status.sh's command behavior stays in `../../scripts/tests/run_set_status.py`. Each of their `TestCase` classes covers one library function, or the bootstrap, named in the class docstring.

## The shared launcher

`launch.sh <hook> block|open` (#460, TD-18) runs `python3 -I -B <dir>/<hook>.py`, where `<dir>` is the launcher's
folder. It checks, in order, the arguments (a `<hook>` fully matching `[a-z][a-z-]*`, and exactly two arguments), then
python3, then a missing core (one with no directory entry at all).

- `block`: the core's exit 0 or 2 passes through with its output. python3 missing, a missing core not on PENDING, bad
  arguments, or any other core exit refuses with exit 2, no stdout and one `<hook> hook: …; blocking` line on stderr.
- `open`: always exits 0. A core exit 0 passes its stdout through unchanged and drops its stderr; any failure prints
  only `{"systemMessage": "<hook> hook failed; check skipped"}`. A bad name is shown as `launch.sh`.
- PENDING (`registry-retire`): a missing core with this name passes silently under either policy, so its
  `settings.json` entry can exist before its core.

`message-times.sh`, `brief-checked.sh` and `no-scripted-replace.sh` (#487) are each the shebang plus one line,
`d=${0%/*}; [ "$d" = "$0" ] && d=.; "$BASH" "$d/launch.sh" <hook> block || exit 2`. The launcher is found beside the
wrapper without `dirname` or a PATH lookup, so a PATH without python3 still gets the launcher's refusal, and a
launcher that can't be run exits 2.

`run_launch.py` copies the launcher beside synthetic cores in a temporary folder. Its `WrapperTests` copies each of
the three wrappers in beside it. Its `SettingsTests` reads the `hooks` block of `settings.json` only: the `9b5641d`
block, with the four `launch.sh` groups appended.

## The dispatch-status core

`../dispatch-status.py` (#501) runs through `launch.sh dispatch-status block`, with no wrapper. A `-developer` Agent
call passes only when its brief has exactly one line that is only `Task: #NNN` (`hookio.task_number`) and that task's
project-2 Status, read with one `gh` query through `../lib/board.py` under a 5-second deadline, is In Progress or Not
Ready. Any other Status, or a failed read, refuses with exit 2. Any other input exits 0 silently.

`run_dispatch_status.py` takes no path argument. It runs the core through the launcher with
`../../scripts/tests/fake-gh` on a `PATH` that holds no other `gh`, plus one in-process row for the deadline.

## The command-guard core

`../command-guard.py` (#494) runs through `launch.sh command-guard block`, with no wrapper, on every Bash call. It holds
one fixed route table, `ROUTES`, one row per recorded miss. It is a workflow guard, not a security boundary: fixed
lists, no bypass hunting.

The first route refuses `>`, `>>` (with any fd number), `tee` and `tee -a` when the target word is exactly
`.plans/state-events.log`, or `$L` or `${L}` whose latest assignment in the same command is that word. The refusal
exits 2 and names `state.sh log`. Reads of the log, `state.sh log`, `state.sh received` and writes to other files pass.

The second route (#495) refuses `gh pr create`, with `-R` or `--repo` in any position, and a `gh api` POST to exactly
`repos/<o>/<r>/pulls` (a leading `/`, one trailing `/` and a `?query` allowed). POST is what gh 2.103.3 sends: the last
`-X` or `--method` in any case, or else POST when a `-f`, `-F`, `--raw-field`, `--field` or `--input` is given. The
refusal exits 2 and names `open-pr.sh`. A sub-path such as `/pulls/N/reviews`, a GET, `gh stack submit` (also the push
command) and `open-pr.sh`, whose own `gh pr create` isn't shell text, pass. A command that meets both routes gets the
first route's message.

Recorded gaps: `./.plans/…`, absolute paths and `cd .plans && … >> state-events.log` pass (GS-2), and so does an
Edit-tool change to the log (D12). An assignment is a word made of a name, an equals sign and a value, before a simple
command's program (a leading `time` or `time -p` included), or an argument of `declare`, `export`, `local`, `readonly` or
`typeset`, also behind `command -p`; for these two routes an `echo`, `env`, `sudo` or `state.sh log` argument assigns
nothing. An appending assignment to the log variable doesn't change it.

The third rule (#2301) refuses a command in which any simple command sets a variable, at any position: an assignment
word (also the appending and the subscripted forms, empty, quoted and backtick values, with or without a program) before
the program, an assignment word among the words of `env` or `sudo` that come before the program they run, or one of
`export`, `declare`, `local`, `readonly` or `typeset`. The positions are the start, after `;`, `&&`, `||`, `|`, `&` or a
newline, in `( )`, `{ }`, `$( )`, an unquoted backtick pair and behind `time`. A `$( )` or backtick pair inside a
double-quoted word is a command too, because Bash runs it, so an assignment inside it is refused (the rows of
`AssignmentRuleTests` that name a double-quoted pair). So is a `$( )` or backtick pair in the body of a heredoc whose
delimiter has no quote or backslash (`<<EOF`, `<<-EOF`), because Bash expands that body (the rows that name an unquoted
heredoc). Single quotes, an escaped `$` or backtick, the body of a heredoc with a quoted delimiter (`<<'EOF'`, `<<"EOF"`,
`<<\EOF`), a heredoc body with no substitution, a comment, and the text after `bash -c`, `sh -c` and `eval` are quoted
text, not commands: an assignment in any of them passes, each a row of `AssignmentRuleTests` (a substitution inside the text
of a double-quoted `bash -c` string is still a command the outer shell runs). It runs after the two routes, and a refusal is
one line. A command that sets a variable and no route refuses gets `ASSIGNMENT_MESSAGE`, which names the rewrite: pass the
value as the script's argument (for example `--pool <name>`) or read it from the script's config file, with no assignment
and no retry with a prefix. A command that a log or PR route refuses and that also holds an assignment, in any of its simple
commands (a `gh pr create` behind an assignment, behind an `export`, or before one; the rows of
`test_a_route_message_is_followed_by_the_assignment_message`), gets that route's message, a space and `ASSIGNMENT_MESSAGE`, so the
route's advice and the rewrite both reach the agent; a route's message stands alone when nothing sets a variable. If the
text after the route's simple command can't be split, the route still refuses. The words after a closed `$( )`, `<( )` or
backtick pair are more arguments of the command that holds the pair, because `shell.tokens` ends a simple command at the
pair's opening and starts another after its end; the guard follows the pairs, so an assignment-shaped word after a closed
pair is an argument and passes, while an assignment after a `;` that follows the pair, or inside the pair, is refused (the rows
of `test_an_equals_after_a_substitution_in_an_argument_passes` and `test_a_variable_set_around_a_substitution_is_still_refused`).
`refusal(command, deadline)` with its `assignment_rule` option off turns that rule off for the route tests (`route_refusal` in
`run_command_guard.py`), which then see each route's message alone. `cases.json#41`, the command `S=sed; $S -i 's/a/b/' f.txt`, belongs to no-scripted-replace, expects
`pass` there and is not edited (`cases-v2.json` row 23 at b86301e was removed as its duplicate); `SetsVariableTests` expects the
assignment refusal for the same command. The `check_passed` rows of `ResolvedTests`, `QuotedDollarTests`,
`HeredocDelimiterTests`, `AssignmentsTests` and `WritesLogTests` that hold an assignment moved, unchanged, to
`check_route_passes`, so they still kill a mutant of `resolved()` and `assignments()`. `../lib/shell.py` reads a
subscripted name before the equals sign as an assignment, with its `backticks` option on `tokens` ends a command at an unquoted backtick, and with its
`substitutions` option on it yields the text of each `$( )` and backtick pair inside a double-quoted word, or in the body of
a heredoc with an unquoted delimiter, as a command of its own, after the command that holds the word or the heredoc; the guard passes both options and no-scripted-replace passes neither, so
its default and its `run.py` rows are unchanged.

A `$` that single quotes, a backslash or a following quote makes literal (`'$L'`, `\$L`, `"\$L"`, `"$"L`, `$"L"`,
`$''L`, `$\L`) names no variable, so those writes to the ordinary file pass: `../lib/shell.py`'s `tokens` puts the
core's `LITERAL_DOLLAR` in its place, after removing any backslash-newline, so `$\` + newline + `L` is still `$L`;
a heredoc delimiter keeps its real `$`, so its body stays text. Only `$L` and `${L}`, bare or in double quotes, resolve; another expansion form,
such as `${L:-x}`, is a recorded gap and passes.

Any input that isn't a Bash call with a string `command`, unreadable input included, exits 0 silently, and so does a
command `../lib/shell.py` can't split, which `no-scripted-replace` already refuses. Past its 2-second deadline the core
refuses. Any other fault of its own is a non-zero exit, which `launch.sh block` refuses.

`run_command_guard.py` takes no path argument. It runs the core through the launcher, plus one in-process row for the
deadline and two rows for the library bootstrap on copies. A row only hands text to the core, so no test runs a write to
any event log.

## The reply-times core

`../reply-times.py` (#465, T10, T11) runs through `launch.sh reply-times open`, with no wrapper. `check` reports whether
the architect's text this turn holds an "about HH:MM" time, using the library's `times.PATTERN` and `times.unfenced`,
each string alone. It checks `last_assistant_message` first, then every text block of the current turn in
`transcript_path`: the turn starts at the first line whose `promptId` equals the input's `prompt_id` and runs to the end
of the lines. When no line holds the id, there's no earlier text.

On a match, `main()` prints one line, `{"decision": "block", "reason": ...}`, and exits 0, so the architect keeps going
and sends a correction (D1 A). When `stop_hook_active` is true, the stop is allowed with no output and no transcript
read (TD-5). Input that isn't a Stop JSON object, a `transcript_path` or `prompt_id` that isn't a string and a file that
doesn't exist all exit 0 silently. Any other transcript failure, or the 2-second deadline, exits 1, which
`launch.sh open` turns into its `systemMessage`; the core never exits 2, which would trap the session (TD-6).

Known gap (D7 B): the CLI writes the transcript on a 100 ms timer, so at Stop the file can lack its newest lines, even
the current turn's prompt line. The final message comes from `last_assistant_message`, which doesn't depend on the
file. Earlier text not yet written isn't checked, and the core doesn't wait or retry. In 10 fires with a scripted
model, nothing older than 0.107 seconds was unwritten; earlier text from a real model is a tool call and a model round
trip older than the final message.

The hook never sees: a stop by user interrupt (Stop doesn't run); an API-error stop (StopFailure runs, and it ignores
hook output); text in the correction after a refusal (`stop_hook_active` is true there, TD-5); earlier text not yet
written (S465-2's gap); earlier text above the last 4 MiB of the transcript (`hookio.TAIL`); or a subagent's text (Stop
runs for the main agent only, TD-4). A check that can't run prints
`{"systemMessage": "reply-times hook failed; check skipped"}`.

`run_reply_times.py` takes no path argument. What `check` decides runs in process; the routes that print or exit also
run through the launcher and as the core alone.

## What the integrity check covers

`guardrail-integrity.sh` stops the session when a guardrail file (`.claude/hooks/**`, `.claude/settings*.json`,
`.githooks/**`, names matched case-insensitively) differs from HEAD, including untracked and ignored files. It also
stops when `.claude`, `.claude/hooks` or `.githooks` is a symlink, or when a guardrail folder can't be listed.

`.claude/settings.local.json` (in any case) is the one exception. It's user-owned by design: Claude Code rewrites it
when you choose "don't ask again". The hook doesn't compare it; the sandbox's `denyWrite` and the permission deny rules
keep agents from writing it. Any other untracked settings file, such as `settings.foo.json`, still stops the session.

What the check doesn't cover:
- **Committed changes.** A change that's committed is part of HEAD, so the hook accepts it. Review covers those: QA,
  `commit-msg` and the pull request.
- **`.git/hooks`.** Git doesn't use it once `core.hooksPath` is `.githooks`, which the hook enforces when `.githooks/`
  is in HEAD.
- **Docker mounts.** A container with the project mounted writes outside the sandbox; Docker Desktop's file sharing
  settings, which the user manages, limit that.

## STATE.md stack heads

`.claude/scripts/state.sh stack-refresh` fills Stack heads from `gh stack view --json`, or from git (branch and HEAD)
outside a gh stack. It doesn't read `git ls-remote`: the stack's own view is the source for branch, SHA and PR.
`state.sh stack-refresh <TREE>` reads the stack from that worktree instead (a scratch worktree a stack is built in) and
still writes the project's `.plans/STATE.md`; a `<TREE>` that doesn't exist, isn't a folder or isn't in a git work tree
is refused with exit 2 on one line, and STATE.md is left unchanged.
