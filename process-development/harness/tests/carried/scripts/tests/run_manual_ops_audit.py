"""Tests for ../manual-ops-audit (manual_ops_audit.py): the search for direct docker and issue-mutation commands in the
skill, agent, role and workflow files, and the validation of the checklist that records every manual instruction.
Each test builds a throwaway git repository in a temporary folder with its own .process/project.json and
.process/project/manual-ops.json and runs the wrapper there as a child process; `gh` is the fake in
fake-gh-manual-ops (reads only), so no test reaches GitHub. Two tests run on this repository itself: `scan` exits 0
and the committed checklist passes. Each TestCase class covers one rule, named in its docstring.

fixtures/manual-ops/inventory-82cc1f546.md is the body of issue #2319 as it stood at 14:04 EST on 2026-11-24 (REST
updated_at 2026-11-24T18:57:30Z, SHA256 86a9d60337b646a3f3c6ae7652a3b323a91b6dba1f1ed94fcfea4e5567d80137): the
39-file, 67-row inventory captured at 82cc1f546. Every "before" checklist run uses that file, never a fresh export.
#2429 changed one line of it, line 15 (the ticking paragraph drops "in order"), so its SHA256 is now
4c208da6aa7ca6ede4b445616189e81a9b1f2145a04152889a339484fb048937.

Usage: python3 -I -B run_manual_ops_audit.py
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

here = os.path.dirname(os.path.abspath(__file__))
CHECKOUT = os.path.realpath(os.path.join(here, "..", "..", ".."))
WRAPPER = os.path.join(here, "..", "manual-ops-audit")
FAKE_GH = os.path.join(here, "fake-gh-manual-ops")
INVENTORY = os.path.join(here, "fixtures", "manual-ops", "inventory-82cc1f546.md")
INVENTORY_SHA256 = "4c208da6aa7ca6ede4b445616189e81a9b1f2145a04152889a339484fb048937"
SLUG = "Org/repo"
FOLDERS = [".claude/skills", ".claude/agents", ".process/roles", ".process/workflows"]
SKILL = ".claude/skills/demo/SKILL.md"
ROLE = ".process/roles/clean.md"
GAP = ".process/workflows/gap.md"
QUIET = "`.process/scripts/manual-ops-audit`"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c",
                           "init.defaultBranch=trunk", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def entry(file, line, command, task=7, op="by-hand", ordinal=1):
    return {"file": file, "line": line, "command": command, "ordinal": ordinal, "task": task, "op": op}


class Result:
    def __init__(self, completed):
        self.code = completed.returncode
        self.out = completed.stdout
        self.err = completed.stderr
        self.lines = completed.stdout.splitlines()


class Repository:
    """A git repository of `files` (path -> text), its project.json naming SLUG and a manual-ops.json holding
    `covered`, committed as one commit; the fake gh answers from `tasks`."""

    def __init__(self, test, files, covered=(), tasks=None):
        self.test = test
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="manual-ops-test-"))
        test.addCleanup(shutil.rmtree, self.root, True)
        self.tasks = tasks or {}
        self.log = os.path.join(self.root, "gh.log")
        self.write(".process/project.json", json.dumps({"repository": {"slug": SLUG}}))
        self.write(".process/project/manual-ops.json", json.dumps({"folders": FOLDERS, "covered": list(covered)}))
        for path, text in files.items():
            self.write(path, text)
        git(self.root, "init", "-q")
        self.commit("first")

    def write(self, path, text, binary=False):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb" if binary else "w", encoding=None if binary else "utf-8") as f:
            f.write(text)

    def commit(self, message):
        git(self.root, "add", "-A", "--", ".")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def run(self, *args, root=None):
        """Run the wrapper in this repository: the arguments, then `--root` unless the test names another."""
        tasks = os.path.join(self.root, "tasks.json")
        with open(tasks, "w", encoding="utf-8") as f:
            json.dump(self.tasks, f)
        env = dict(os.environ, PATH=FAKE_GH + os.pathsep + os.environ["PATH"], FAKE_GH_TASKS=tasks,
                   FAKE_GH_LOG=self.log, FAKE_GH_REPO=SLUG)
        extra = [] if "--root" in args else ["--root", root or self.root]
        return Result(subprocess.run([WRAPPER, *args, *extra], env=env, capture_output=True, text=True,
                                     cwd=tempfile.gettempdir()))

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(line) for line in f]


def task(body, state="OPEN", kind="Task"):
    return {"state": state, "issueType": {"name": kind}, "body": body}


class Base(unittest.TestCase):
    def repo(self, files, **kwargs):
        return Repository(self, files, **kwargs)

    def one(self, text, covered=(), name=SKILL, **kwargs):
        return self.repo({name: text}, covered=covered, **kwargs)

    def assertLine(self, result, line):
        self.assertIn(line, result.lines, result.out + result.err)


COMMANDS = [("docker run -d img", "docker run"), ("docker inspect box", "docker inspect"),
            ("docker compose up", "docker compose"), ("docker-compose up", "docker-compose"),
            ("docker ps", "docker ps"), ("gh issue create --title x", "gh issue create"),
            ("gh issue edit 5 --body x", "gh issue edit"), ("gh issue comment 5 --body x", "gh issue comment"),
            ("gh issue close 5", "gh issue close"), ("gh issue reopen 5", "gh issue reopen"),
            ("gh project item-edit --id x", "gh project item-edit"), ("gh project item-add 2", "gh project item-add"),
            ("gh label create bug", "gh label create"),
            ("gh api -X POST repos/o/r/issues", "gh api"), ("gh api --method PATCH repos/o/r/issues/5", "gh api"),
            ("gh api repos/o/r/issues -f title=x", "gh api"), ("gh api repos/o/r/issues --input body.json", "gh api"),
            ("gh api graphql -f query='mutation { x }'", "gh api")]
READS = ["gh issue view 5", "gh issue list --state all", "gh api repos/o/r/issues/5", "gh api -X GET repos/o/r/issues",
         "gh api --method GET repos/o/r/issues -f state=open", "gh pr view 5", "docker is mentioned, not run"]


class DirectCommands(Base):
    """Criterion 4: each direct docker and issue-mutation command is found, NOT COVERED until an entry covers it."""

    def test_each_command_is_not_covered_then_covered(self):
        for text, command in COMMANDS:
            with self.subTest(command=text):
                repo = self.one("Run `%s` now.\n" % text)
                result = repo.run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: %s NOT COVERED" % (SKILL, command))
                covered = self.one("Run `%s` now.\n" % text, covered=[entry(SKILL, 1, command, 7)])
                result = covered.run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertLine(result, "%s:1: %s covered by #7" % (SKILL, command))

    def test_reads_are_not_listed(self):
        for text in READS:
            with self.subTest(command=text):
                result = self.one("Run `%s` now.\n" % text).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertNotIn("NOT COVERED", result.out)
                self.assertIn("0 occurrences", result.out)

    def test_a_command_split_across_lines_is_found_at_its_first_line(self):
        text = "Intro line.\n\nChange it with gh issue\ncreate by hand.\n\n```\ngh issue \\\n  edit 5\n```\n"
        result = self.one(text).run("scan")
        self.assertEqual(result.code, 1, result.out)
        self.assertLine(result, "%s:3: gh issue create NOT COVERED" % SKILL)
        self.assertLine(result, "%s:7: gh issue edit NOT COVERED" % SKILL)

    def test_a_backslash_continued_gh_api_keeps_its_flags(self):
        result = self.one("```\ngh api repos/o/r/issues \\\n  -X POST\n```\n").run("scan")
        self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)

    def test_an_uncontinued_newline_in_a_fence_ends_the_command(self):
        for text, line in (("```\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n```\n", 2),
                           ("```\ncurl -X GET https://example.invalid\ngh api repos/o/r/issues -f title=new\n```\n", 3),
                           ("```\necho x\ngh api repos/o/r/issues --method PATCH\ngh api repos/o/r/issues/5\n```\n", 3)):
            with self.subTest(text=text):
                result = self.one(text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh api NOT COVERED" % (SKILL, line))
                self.assertIn("1 occurrences", result.out)

    def test_flags_on_the_next_fenced_line_do_not_belong_to_the_command_before_it(self):
        for text in ("```\ngh api repos/o/r/issues\n-f title=new\n```\n",
                     "```\ngh api repos/o/r/issues/5\n-X PATCH\n```\n"):
            with self.subTest(text=text):
                result = self.one(text).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_each_method_and_body_flag_form_as_an_option_token_is_a_write(self):
        for flags in ("-XPATCH", "-X PATCH", "-X 'PATCH'", "--method=PATCH", "--method PATCH", "-f title=x", "-ftitle=x",
                      "-F title=x", "-Ftitle=x", "--field title=x", "--field=title=x", "--raw-field title=x",
                      "--raw-field=title=x", "--input body.json", "--input=body.json", "-X GET -XPOST",
                      "--jq .t -f title=x", "-f title='use -X GET here'", "-f title=it's"):
            with self.subTest(flags=flags):
                result = self.one("Run `gh api repos/o/r/issues/5 %s` now.\n" % flags).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: gh api NOT COVERED" % SKILL)

    def test_flag_like_text_inside_an_argument_value_is_not_an_option(self):
        for flags in ("--jq '.title + \" -f x\"'", "--jq '.t + \" -F x\"'", "--jq '.t + \" --field x\"'",
                      "--jq '.t + \" --raw-field x\"'", "--jq '.t + \" --input x\"'", "--jq '.t + \" -X PATCH\"'",
                      "--jq '.t + \" -XPATCH\"'", "--jq '.t + \" --method=PATCH\"'", "--jq '.t + \" --method PATCH\"'",
                      "-H 'X-Note: -f x'", "-H 'X-Note: -X PATCH'", "--jq .mutation", "--jq '.mutation | length'",
                      "-X GET -H 'X-Note: -f x'", "--method GET --jq '.t + \" -f x\"'", "--jq -f", "-q -X"):
            with self.subTest(flags=flags):
                result = self.one("Run `gh api repos/o/r/issues/5 %s` now.\n" % flags).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_a_get_method_option_keeps_a_read_a_read_and_a_graphql_mutation_stays_a_write(self):
        for text, code in (("gh api -X GET repos/o/r/issues -f state=open", 0), ("gh api -XGET repos/o/r/issues -f a=b", 0),
                           ("gh api --method=GET repos/o/r/issues -F a=b", 0),
                           ("gh api graphql -X GET -f query='mutation { x }'", 1),
                           ("gh api graphql --raw-field=\"query=mutation { x }\"", 1),
                           ("gh api graphql -f query='query { viewer { login } }'", 1)):
            with self.subTest(command=text):
                result = self.one("Run `%s` now.\n" % text).run("scan")
                self.assertEqual(result.code, code, result.out + result.err)

    def test_the_word_mutation_in_a_field_other_than_query_is_not_a_graphql_mutation(self):
        for flags in ("-X GET -f title='a mutation here'", "-X GET -F body=mutation", "--method GET --field note=mutation",
                      "-X GET --raw-field='querying=mutation { x }'", "-XGET -f mutation=1"):
            with self.subTest(flags=flags):
                result = self.one("Run `gh api repos/o/r/issues %s` now.\n" % flags).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_a_mutation_in_a_query_field_is_a_write_even_with_a_get_method(self):
        for flags in ("-X GET -f query='mutation { x }'", "-X GET -F query='mutation { x }'",
                      "--method GET --field query='mutation { x }'", "-XGET --raw-field=query='mutation { x }'"):
            with self.subTest(flags=flags):
                result = self.one("Run `gh api graphql %s` now.\n" % flags).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: gh api NOT COVERED" % SKILL)

    def test_a_newline_inside_an_open_quote_does_not_end_the_command(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text, line in ((SKILL, "```\ngh api repos/o/r/issues/5 --jq '\n.title | length\n' -X PATCH -f title=new\n```\n", 2),
                                 (sh, "gh api repos/o/r/issues/5 --jq '\n.title | length\n' -X PATCH -f title=new\n", 1),
                                 (SKILL, '```\ngh api repos/o/r/issues/5 --jq "\n.title | length\n" -X PATCH\n```\n', 2),
                                 (sh, 'echo x\ngh api repos/o/r/issues/5 --jq "\n.t\n" -f title=new\ncurl -X GET u\n', 2),
                                 (SKILL, "```\ngh api repos/o/r/issues/5 -f title='a\n\nb' \\\n  -X GET\n```\n", 0),
                                 (SKILL, "```\ngh api repos/o/r/issues -f body='a\nb\nc'\ncurl -X GET u\n```\n", 2)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1 if line else 0, result.out + result.err)
                if line:
                    self.assertLine(result, "%s:%d: gh api NOT COVERED" % (name, line))
                    self.assertIn("1 occurrences", result.out)

    def test_a_multiline_quoted_read_stays_a_read(self):
        for text in ("```\ngh api repos/o/r/issues/5 --jq '\n.title | length\n'\n```\n",
                     "```\ngh api repos/o/r/issues/5 --jq '\n.title\n' -X GET -f x=1\n```\n"):
            with self.subTest(text=text):
                result = self.one(text).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_an_unclosed_quote_does_not_swallow_the_rest_of_the_block_or_file(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text, line in ((SKILL, "```\necho 'oops\ngh issue edit 5\n```\n", 3),
                                 (SKILL, '```\necho "oops\ngh issue edit 5\n```\n', 3),
                                 (SKILL, "```\necho it's\ngh issue edit 5\n```\n", 3),
                                 (sh, "echo 'oops\ngh issue edit 5\n", 2),
                                 (sh, 'echo "oops\ngh issue edit 5\n', 2),
                                 (sh, "# don't do this\ngh issue edit 5\n# it's\n", 2),
                                 (SKILL, "The user's note\ngh issue edit 5 for the user's other note.\n", 2)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh issue edit NOT COVERED" % (name, line))

    def test_a_line_ending_in_an_escaped_backslash_is_not_continued(self):
        sh = ".claude/skills/demo/two.sh"
        for text in (r"""gh api repos/o/r/issues -f title=new \\
curl -X GET https://example.invalid
""", r"""gh api repos/o/r/issues -f title=new \\\\
curl -X GET https://example.invalid
"""):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: gh api NOT COVERED" % sh)
                self.assertIn("1 occurrences", result.out)

    def test_a_line_ending_in_an_odd_number_of_backslashes_is_continued(self):
        sh = ".claude/skills/demo/odd.sh"
        for text in (r"""gh api repos/o/r/issues/5 \\\
  -X PATCH
""", r"""gh api repos/o/r/issues/5 \
  -X PATCH
""", r"""gh api repos/o/r/issues/5 \\\\\
  -X PATCH
"""):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: gh api NOT COVERED" % sh)
                self.assertIn("1 occurrences", result.out)

    def test_each_command_of_the_probe_script_is_reported_at_its_own_line(self):
        sh = ".claude/skills/demo/run.sh"
        text = r"""echo start \\
gh issue create --title one
echo 'it\
' && gh issue create --title two
gh issue \
  create --title three
gh \
issue \
create --title four
echo done # comment \
gh issue create --title five
"""
        result = self.one(text, name=sh).run("scan")
        self.assertEqual(result.code, 1, result.out + result.err)
        for line in (2, 4, 5, 7):
            self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (sh, line))
        self.assertIn("5 occurrences", result.out)

    def test_each_command_of_the_probe_skill_is_reported_at_its_own_line(self):
        text = r"""# Demo

```sh
echo start \\
gh issue create --title six
```

Run `gh issue \
create --title seven` by hand.

```bash
gh issue create \
  --title eight
```
"""
        result = self.one(text).run("scan")
        self.assertEqual(result.code, 1, result.out + result.err)
        for line in (5, 8, 12):
            self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (SKILL, line))
        self.assertIn("3 occurrences", result.out)

    def test_the_probe_script_with_ansi_c_quoting_is_read_line_by_line(self):
        sh = ".claude/skills/demo/dq.sh"
        text = r"""gh api repos/o/r/issues -f "title=new\
" -f body=x
gh api repos/o/r/issues/5 --jq ".title \
| length"
echo $'it\'s' \
gh api repos/o/r/issues -f title=ansi
gh api repos/o/r/issues \
  -f title=a \
  # -X GET
gh api repos/o/r/issues/7 \
  --jq '.x' \
  -X GET
"""
        result = self.one(text, name=sh).run("scan")
        self.assertEqual(result.code, 1, result.out + result.err)
        for line in (1, 5, 7):
            self.assertLine(result, "%s:%d: gh api NOT COVERED" % (sh, line))
        self.assertIn("3 occurrences", result.out)

    def test_a_comment_on_a_continued_line_does_not_hide_the_write(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text, line in ((sh, "gh api repos/o/r/issues \\\n  -f title=a \\\n  # -X GET\n", 1),
                                 (SKILL, "```sh\ngh api repos/o/r/issues \\\n  -f title=a \\\n  # -X GET\n```\n", 2),
                                 (sh, "echo $'it\\'s' \\\ngh issue create --title x\ngh api repos/o/r/issues \\\n  -f t=a \\\n  # -X GET\n", 3)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh api NOT COVERED" % (name, line))

    def test_a_comment_line_ends_the_command_and_a_real_get_stays_a_read(self):
        sh = ".claude/skills/demo/run.sh"
        for text in ("gh api repos/o/r/issues \\\n  # -X GET \\\n  -f title=a\n",
                     "gh api repos/o/r/issues/7 \\\n  --jq '.x' \\\n  -X GET\n"):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_an_escaped_quote_does_not_close_ansi_c_quoting(self):
        sh = ".claude/skills/demo/run.sh"
        for text, line in (("echo $'it\\'s' \\\ngh issue create --title x\n", 1),
                           ("echo $'a' \\\ngh issue create --title x\n", 1),
                           ("echo $'a\\\\' \\\ngh issue create --title x\n", 1),
                           ('echo "$\'a" \\\ngh issue create --title x\n', 1),
                           ("echo $'a\\\nb' && gh issue create --title x\n", 2),
                           ("echo $'a \\' b' && gh issue create --title x\n", 1)):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (sh, line))
                self.assertIn("1 occurrences", result.out)

    def test_a_backslash_at_the_end_of_a_comment_does_not_continue_the_line(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text, line in ((sh, "echo done # comment \\\ngh issue create --title five\n", 2),
                                 (sh, "# note \\\ngh issue create --title five\n", 2),
                                 (sh, "echo start\necho done # comment \\\ngh issue create --title five\n", 3),
                                 (SKILL, "```sh\necho done # comment \\\ngh issue create --title five\n```\n", 3),
                                 (SKILL, "```\n# note \\\ngh issue create --title five\n```\n", 3)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (name, line))
                self.assertIn("1 occurrences", result.out)

    def test_a_hash_that_is_not_a_comment_leaves_the_continuation_in_force(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text, line in ((sh, "echo a#b \\\ngh issue create --title five\n", 1),
                                 (sh, 'echo "a # b" \\\ngh issue create --title five\n', 1),
                                 (sh, "echo 'a # b' \\\ngh issue create --title five\n", 1),
                                 (sh, "echo a \\# b \\\ngh issue create --title five\n", 1),
                                 (SKILL, "```sh\necho a#b \\\ngh issue create --title five\n```\n", 2),
                                 (SKILL, "Run it with #5 \\\ngh issue create --title five by hand.\n", 1)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (name, line))
                self.assertIn("1 occurrences", result.out)

    def test_a_backslash_at_the_end_of_a_line_inside_single_quotes_is_literal(self):
        sh = ".claude/skills/demo/run.sh"
        for text, line in ((r"""echo 'it\
' && gh issue create --title two
""", 2), (r"""echo 'a\\
b\
' && gh issue create --title two
""", 3), (r"""echo "it\
" && gh issue create --title two
""", 1)):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh issue create NOT COVERED" % (sh, line))

    def test_an_escaped_quote_does_not_close_or_open_a_quote(self):
        sh = ".claude/skills/demo/run.sh"
        for text, line in (('gh api repos/o/r/issues/5 --jq "\\"\n.t" -X PATCH -f title=new\n', 1),
                           ("gh api repos/o/r/issues -f title=new \\'\ncurl -X GET x'\n", 1)):
            with self.subTest(text=text):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh api NOT COVERED" % (sh, line))
                self.assertIn("1 occurrences", result.out)

    def test_a_quote_left_open_at_the_end_of_a_file_joins_nothing(self):
        sh = ".claude/skills/demo/run.sh"
        for quote in ("'", '"'):
            text = "echo %soops\ngh api repos/o/r/issues -f t=1\ncurl -X GET u\n" % quote
            with self.subTest(quote=quote):
                result = self.one(text, name=sh).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:2: gh api NOT COVERED" % sh)
                self.assertIn("1 occurrences", result.out)

    def test_an_apostrophe_in_a_comment_does_not_open_a_quote(self):
        sh = ".claude/skills/demo/run.sh"
        for name, text in ((sh, "# don't do this\ngh api repos/o/r/issues -f t=1\ncurl -X GET u\n# it's done\n"),
                           (SKILL, "```\necho x # don't\ngh api repos/o/r/issues -f t=1\ncurl -X GET u\n# it's done\n```\n")):
            with self.subTest(name=name):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertIn("1 occurrences", result.out)

    def test_a_quote_left_open_in_a_fence_does_not_run_past_its_closing_fence(self):
        text = "```\necho 'a\n```\n\nChange it with gh issue\ncreate b' by hand.\n\nChange again with gh issue\nedit 5.\n"
        result = self.one(text).run("scan")
        self.assertEqual(result.code, 1, result.out + result.err)
        self.assertLine(result, "%s:5: gh issue create NOT COVERED" % SKILL)
        self.assertLine(result, "%s:8: gh issue edit NOT COVERED" % SKILL)

    def test_a_background_ampersand_ends_the_command(self):
        for text, code in (("gh api repos/o/r/issues -f title=new & curl -X GET https://example.invalid", 1),
                           ("gh api repos/o/r/issues/5 & curl -f x", 0),
                           ("gh api repos/o/r/issues/5 &curl -X PATCH", 0)):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, code, result.out + result.err)
                if code:
                    self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)
                    self.assertIn("1 occurrences", result.out)

    def test_quoted_escaped_and_redirect_ampersands_do_not_end_the_command(self):
        for text in ("gh api repos/o/r/issues/5 --jq '.a & .b' -X PATCH", 'gh api repos/o/r/issues/5 --jq ".a & .b" -X PATCH',
                     "gh api repos/o/r/issues/5 --jq .a\\&b -X PATCH", "gh api repos/o/r/issues/5 2>&1 -X PATCH",
                     "gh api repos/o/r/issues/5 >&2 -X PATCH", "gh api repos/o/r/issues/5 &>/dev/null -X PATCH",
                     "gh api repos/o/r/issues/5 <&0 -f title=x", "gh api repos/o/r/issues/5 -X PATCH && echo done"):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)

    def test_a_tilde_fence_ends_each_command_at_a_newline(self):
        for text, line in (("~~~\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n~~~\n", 2),
                           ("~~~~\n~~~\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n~~~~\n", 3),
                           ("~~~\n```\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n~~~\n", 3),
                           ("````\n```\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n````\n", 3),
                           ("```\n~~~\ngh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n```\n", 3)):
            with self.subTest(text=text):
                result = self.one(text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:%d: gh api NOT COVERED" % (SKILL, line))
                self.assertIn("1 occurrences", result.out)

    def test_a_closing_fence_must_match_and_prose_wraps_again_after_it(self):
        text = "~~~\necho x\n~~~\nChange it with gh issue\ncreate by hand.\n\n```\ngh api repos/o/r/issues/5\n~~~ x\n```\n"
        result = self.one(text).run("scan")
        self.assertEqual(result.code, 1, result.out + result.err)
        self.assertLine(result, "%s:4: gh issue create NOT COVERED" % SKILL)
        self.assertIn("1 occurrences", result.out)

    def test_each_line_of_a_script_file_is_a_command_but_prose_still_wraps(self):
        write = "gh api repos/o/r/issues -f title=new\ncurl -X GET https://example.invalid\n"
        for name, text, code, line in ((".claude/skills/demo/run.sh", write, 1, 1),
                                       (".claude/skills/demo/run.sh", "gh api repos/o/r/issues \\\n  -X POST\n", 1, 1),
                                       (".claude/skills/demo/run.sh", "gh issue\ncreate 5\n", 0, 0),
                                       (".claude/skills/demo/run.sh", "echo x\n\ngh api repos/o/r/issues -f t=1\n", 1, 3),
                                       (".claude/skills/demo/notes.txt", write, 1, 1),
                                       (".claude/skills/demo/SKILL.md", "Change it with gh issue\ncreate by hand.\n", 1, 1)):
            with self.subTest(name=name, text=text):
                result = self.one(text, name=name).run("scan")
                self.assertEqual(result.code, code, result.out + result.err)
                if code:
                    self.assertIn("%s:%d: " % (name, line), result.out)

    def test_an_unquoted_comment_is_not_read_as_options(self):
        for text, code in (("gh api repos/o/r/issues -f title=new # unlike -X GET this writes", 1),
                           ("gh api repos/o/r/issues/5 # -X PATCH", 0),
                           ("gh api repos/o/r/issues/5 #-f x", 0),
                           ("gh api repos/o/r/issues/5 -X GET # -f x", 0)):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, code, result.out + result.err)
                if code:
                    self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)

    def test_an_ansi_c_quoted_header_before_the_mutation_flags_keeps_them(self):
        for text in ("gh api repos/o/r/issues/5 -H $'X-Note: it\\'s' -X PATCH",
                     "gh api repos/o/r/issues/5 -H $'X-Note: it\\'s | x' -X PATCH",
                     "gh api repos/o/r/issues/5 -H $'a; b && c' -X PATCH",
                     "gh api repos/o/r/issues/5 -H $'X: \\\\' -X PATCH",
                     "gh api repos/o/r/issues -H $'X-Note: it\\'s' -f title=new"):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)
                self.assertIn("1 occurrences", result.out)

    def test_an_ansi_c_quoted_value_hides_the_flags_inside_it(self):
        for text in ("gh api repos/o/r/issues/5 -H $'X: \\' -f x\\''",
                     "gh api repos/o/r/issues/5 --jq $'.t + \" -X PATCH\"'",
                     "gh api repos/o/r/issues/5 --jq $'.t \\' | -X PATCH'",
                     "gh api repos/o/r/issues/5 -H $'X: -f x' -X GET",
                     "gh api repos/o/r/issues/5 -H $'it\\'s' -X GET -f x=1"):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_a_plain_single_quoted_value_with_a_backslash_closes_at_its_quote(self):
        for text, code in (("gh api repos/o/r/issues/5 -H 'a\\' -X PATCH", 1),
                           ("gh api repos/o/r/issues/5 -H 'a\\' -X GET -f x=1", 0),
                           ("gh api repos/o/r/issues/5 -H $x -X PATCH", 1),
                           ("gh api repos/o/r/issues/5 -H $'a | b' -X PATCH", 1)):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, code, result.out + result.err)

    def test_a_hash_inside_quotes_a_word_or_after_a_backslash_is_not_a_comment(self):
        for text in ("gh api repos/o/r/issues/5 --jq '.a # b' -X PATCH", 'gh api repos/o/r/issues/5 --jq ".a # b" -X PATCH',
                     "gh api repos/o/r/issues/5#frag -X PATCH", "gh api repos/o/r/issues/5 \\# -X PATCH",
                     "gh api repos/o/r/issues -f title='a # b'"):
            with self.subTest(command=text):
                result = self.one("```\n%s\n```\n" % text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:2: gh api NOT COVERED" % SKILL)

    def test_a_quoted_pipe_or_separator_before_the_mutation_flags_does_not_end_the_command(self):
        for text in ("gh api repos/o/r/issues/5 --jq '.title | length' -X PATCH -f title=new",
                     'gh api repos/o/r/issues/5 --jq ".title | length" -X PATCH',
                     "gh api repos/o/r/issues/5 --jq '.a; .b && .c' -f title=new",
                     'gh api repos/o/r/issues/5 --jq ".t \\" | x" -X PATCH',
                     "gh api repos/o/r/issues/5 --jq .a\\|b -X PATCH"):
            with self.subTest(command=text):
                result = self.one("Run `%s` now.\n" % text).run("scan")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertLine(result, "%s:1: gh api NOT COVERED" % SKILL)

    def test_a_quoted_pipe_does_not_turn_a_read_into_a_write(self):
        for text in ("gh api repos/o/r/issues/5 --jq '.title | length'",
                     "gh api repos/o/r/issues/5 --jq '.a | .b' | grep -f x"):
            with self.subTest(command=text):
                result = self.one("Run `%s` now.\n" % text).run("scan")
                self.assertEqual(result.code, 0, result.out + result.err)
                self.assertIn("0 occurrences", result.out)

    def test_an_unclosed_quote_is_an_apostrophe_not_a_quote(self):
        result = self.one("Run gh api repos/o/r/issues/5, the user's issue | grep -f x\n").run("scan")
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_every_tracked_file_of_any_extension_is_scanned(self):
        repo = self.repo({".claude/skills/demo/run.sh": "docker run img\n", ".process/roles/a.txt": "gh issue edit 1\n",
                          ".process/workflows/other.md": "fine\n"})
        repo.write(".process/roles/untracked.md", "docker run x\n")
        repo.write("docs/outside.md", "docker run y\n")
        result = repo.run("scan")
        self.assertLine(result, ".claude/skills/demo/run.sh:1: docker run NOT COVERED")
        self.assertLine(result, ".process/roles/a.txt:1: gh issue edit NOT COVERED")
        self.assertNotIn("untracked.md", result.out)
        self.assertNotIn("outside.md", result.out)
        self.assertIn("3 files scanned", result.out)

    def test_a_file_that_is_not_text_is_reported_and_counted(self):
        repo = self.one("fine\n")
        repo.write(".claude/skills/demo/blob.bin", b"\xff\xfe docker run \x00", binary=True)
        repo.commit("binary")
        result = repo.run("scan")
        self.assertLine(result, ".claude/skills/demo/blob.bin: binary, not scanned")
        self.assertIn("1 binary not scanned", result.out)
        self.assertEqual(result.code, 0, result.out)


class Binding(Base):
    """Coverage is bound to each command occurrence (file, line, command, ordinal), never to a paragraph."""

    def test_one_entry_never_covers_a_second_command_in_the_paragraph(self):
        repo = self.one("Run `docker run img`, then `gh issue edit 5`.\n", covered=[entry(SKILL, 1, "docker run")])
        result = repo.run("scan")
        self.assertEqual(result.code, 1, result.out)
        self.assertLine(result, "%s:1: docker run covered by #7" % SKILL)
        self.assertLine(result, "%s:1: gh issue edit NOT COVERED" % SKILL)

    def test_one_entry_covers_one_of_two_identical_commands_on_different_lines(self):
        repo = self.one("`docker run a`\n\n`docker run a`\n", covered=[entry(SKILL, 1, "docker run")])
        result = repo.run("scan")
        self.assertEqual(result.code, 1, result.out)
        self.assertLine(result, "%s:1: docker run covered by #7" % SKILL)
        self.assertLine(result, "%s:3: docker run NOT COVERED" % SKILL)

    def test_two_identical_commands_on_one_line_need_ordinals_one_and_two(self):
        text = "`docker run a` or `docker run b`\n"
        one = self.one(text, covered=[entry(SKILL, 1, "docker run", ordinal=1)]).run("scan")
        self.assertEqual(one.code, 1, one.out)
        self.assertLine(one, "%s:1: docker run [2] NOT COVERED" % SKILL)
        both = self.one(text, covered=[entry(SKILL, 1, "docker run", ordinal=1),
                                       entry(SKILL, 1, "docker run", ordinal=2, task=8)]).run("scan")
        self.assertEqual(both.code, 0, both.out)
        self.assertLine(both, "%s:1: docker run [2] covered by #8" % SKILL)

    def test_an_entry_for_another_command_does_not_cover_it(self):
        result = self.one("`docker run a`\n", covered=[entry(SKILL, 1, "docker inspect")]).run("scan")
        self.assertEqual(result.code, 1, result.out)
        self.assertLine(result, "%s:1: docker run NOT COVERED" % SKILL)

    def test_an_entry_matching_no_occurrence_is_stale(self):
        result = self.one("fine\n", covered=[entry(SKILL, 4, "docker run", task=9)]).run("scan")
        self.assertEqual(result.code, 1, result.out)
        self.assertLine(result, "stale: %s:4: docker run [1] (task #9) matches no occurrence" % SKILL)
        self.assertIn("1 stale", result.out)


class Configuration(Base):
    """Bad configuration and a root that isn't a git work tree exit 2 naming the problem."""

    def test_an_entry_without_a_task_exits_2(self):
        bad = entry(SKILL, 1, "docker run")
        del bad["task"]
        result = self.one("`docker run a`\n", covered=[bad]).run("scan")
        self.assertEqual(result.code, 2, result.out + result.err)
        self.assertIn("manual-ops.json", result.err)

    def test_each_malformed_entry_exits_2(self):
        for change in ({"task": 0}, {"task": "7"}, {"line": 0}, {"op": "Not A Slug"}, {"ordinal": 0}, {"extra": 1}):
            with self.subTest(change=change):
                result = self.one("`docker run a`\n", covered=[dict(entry(SKILL, 1, "docker run"), **change)]).run("scan")
                self.assertEqual(result.code, 2, result.out + result.err)

    def test_a_missing_or_unreadable_config_exits_2(self):
        repo = self.one("fine\n")
        os.remove(os.path.join(repo.root, ".process", "project", "manual-ops.json"))
        self.assertEqual(repo.run("scan").code, 2)
        repo.write(".process/project/manual-ops.json", "{not json")
        self.assertEqual(repo.run("scan").code, 2)

    def test_a_root_that_is_not_a_git_work_tree_exits_2(self):
        repo = self.one("fine\n")
        plain = os.path.join(repo.root, "..", "plain-%d" % os.getpid())
        shutil.copytree(repo.root, plain, ignore=shutil.ignore_patterns(".git"))
        self.addCleanup(shutil.rmtree, plain, True)
        for args in (("scan",), ("checklist", os.path.join(repo.root, "none.md"))):
            result = repo.run(*args, root=os.path.realpath(plain))
            self.assertEqual(result.code, 2, result.out + result.err)
            self.assertIn("plain-", result.err)

    def test_usage_errors_exit_2(self):
        repo = self.one("fine\n")
        for args in ((), ("bogus",), ("scan", "extra"), ("checklist",), ("scan", "--nope")):
            with self.subTest(args=args):
                self.assertEqual(repo.run(*args).code, 2)


class TaskCoverage(Base):
    """With --gh each covering Task is read, and must be open, a Task, and name the file and `op:<slug>`."""

    def cover(self, tasks):
        return self.one("`docker run a`\n", covered=[entry(SKILL, 1, "docker run", 7, "run-a")], tasks=tasks)

    def test_an_open_task_naming_the_file_and_operation_covers_it(self):
        repo = self.cover({"7": task("Covers %s: op:run-a" % SKILL)})
        result = repo.run("scan", "--gh")
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertEqual(repo.calls(), [["issue", "view", "7", "--repo", SLUG, "--json", "state,issueType,body"]])

    def test_each_wrong_task_fails(self):
        cases = {"body without the identifier": task("Covers %s" % SKILL),
                 "body without the file": task("Covers op:run-a"),
                 "body with another identifier": task("%s op:other-op" % SKILL),
                 "closed Task": task("%s op:run-a" % SKILL, state="CLOSED"),
                 "issue that is not a Task": task("%s op:run-a" % SKILL, kind="Feature"),
                 "missing issue": None}
        for name, record in cases.items():
            with self.subTest(case=name):
                result = self.cover({} if record is None else {"7": record}).run("scan", "--gh")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertIn("task #7", result.out)
        result = self.cover({"7": task("%s" % SKILL)}).run("scan", "--gh")
        self.assertIn("task #7 does not cover op:run-a at %s" % SKILL, result.out)

    def test_an_identifier_that_only_starts_with_the_operation_does_not_cover_it(self):
        for body in ("%s op:run-another" % SKILL, "%s op:run-a-b" % SKILL, "%s op:run-a_b" % SKILL):
            with self.subTest(body=body):
                result = self.cover({"7": task(body)}).run("scan", "--gh")
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertIn("task #7 does not cover op:run-a at %s" % SKILL, result.out)

    def test_the_whole_identifier_covers_it_before_punctuation_or_more_text(self):
        for body in ("%s (op:run-a)." % SKILL, "op:run-another %s op:run-a, done" % SKILL):
            with self.subTest(body=body):
                result = self.cover({"7": task(body)}).run("scan", "--gh")
                self.assertEqual(result.code, 0, result.out + result.err)

    def test_without_gh_no_task_is_read(self):
        repo = self.cover({})
        self.assertEqual(repo.run("scan").code, 0)
        self.assertEqual(repo.calls(), [])


class Trees(Base):
    """The recorded before and after runs: the tool reads detached worktrees of two commits; an export is refused."""

    def test_scan_gives_different_results_on_the_before_and_after_commits(self):
        repo = self.one("Run `docker run img` by hand.\n")
        before = git(repo.root, "rev-parse", "HEAD")
        repo.write(SKILL, "Run it through the demo skill's script.\n")
        after = repo.commit("fix")
        scratch = tempfile.mkdtemp(prefix="manual-ops-trees-")
        self.addCleanup(shutil.rmtree, scratch, True)
        for name, sha in (("before", before), ("after", after)):
            git(repo.root, "worktree", "add", "--detach", os.path.join(scratch, name), sha)
        old = repo.run("scan", root=os.path.join(scratch, "before"))
        self.assertEqual(old.code, 1, old.out + old.err)
        self.assertLine(old, "%s:1: docker run NOT COVERED" % SKILL)
        new = repo.run("scan", root=os.path.join(scratch, "after"))
        self.assertEqual(new.code, 0, new.out + new.err)
        self.assertIn("0 occurrences", new.out)


def checklist_tree(test, **kwargs):
    files = {SKILL: "# Demo\n\nCall `.claude/scripts/tool.sh` from the `demo` skill.\n",
             ROLE: "# Clean\n\nNothing by hand.\n",
             GAP: "# Gap\n\nChoose the port yourself.\n\nRun `docker inspect box` first.\n",
             ".claude/scripts/tool.sh": "#!/usr/bin/env bash\n"}
    covered = [entry(GAP, 5, "docker inspect", 9, "inspect-box")]
    tasks = {"8": task("%s op:choose-port" % GAP), "9": task("%s op:inspect-box" % GAP)}
    return Repository(test, files, covered=covered, tasks=tasks)


GOOD = ["- [ ] `%s` (3 lines)" % SKILL,
        "- [ ] `%s:3` - run the tool by hand - script: `.claude/scripts/tool.sh` (skill `demo`)" % SKILL,
        "- [ ] `%s` (3 lines) - no manual step - checked by %s" % (ROLE, QUIET),
        "- [ ] `%s` (5 lines)" % GAP,
        "- [ ] `%s:3` - choose the port by hand - follow-up: #8 `op:choose-port`" % GAP,
        "- [ ] `%s:5` - inspect the container by hand - follow-up: #9 `op:inspect-box`" % GAP]


class ChecklistBase(Base):
    def setUp(self):
        self.repo = checklist_tree(self)

    def check(self, lines, *flags):
        path = os.path.join(self.repo.root, "checklist.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Checklist\n\n- [ ] 1. An acceptance criterion, not a row.\n\n" + "\n".join(lines) + "\n")
        return self.repo.run("checklist", path, *flags)

    def replaced(self, index, text):
        lines = list(GOOD)
        lines[index] = text
        return lines

    def failure(self, result, fragment, row=None):
        self.assertEqual(result.code, 1, result.out + result.err)
        matching = [line for line in result.lines if line.startswith("checklist:") and fragment in line]
        self.assertTrue(matching, "no checklist line with %r in:\n%s" % (fragment, result.out))
        if row is not None:
            self.assertTrue(any(line.startswith("checklist:%d:" % row) for line in matching), result.out)


class ChecklistForms(ChecklistBase):
    """Criteria 1 and 6: every file has one box, and every row names the file, line, manual step and script or Task."""

    def test_a_complete_checklist_passes(self):
        result = self.check(GOOD, "--gh")
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertIn("checklist: 6 rows, 0 failed", result.out)

    def test_a_file_without_a_box_fails(self):
        self.failure(self.check(GOOD[:2] + GOOD[3:]), "%s has 0 file boxes" % ROLE)

    def test_a_file_with_two_boxes_fails(self):
        self.failure(self.check(GOOD + [GOOD[0]]), "%s has 2 file boxes" % SKILL)

    def test_a_box_for_an_untracked_file_fails(self):
        self.failure(self.check(GOOD + ["- [ ] `.process/roles/ghost.md` (2 lines)"]), ".process/roles/ghost.md is not a tracked file")

    def test_a_wrong_line_count_fails(self):
        self.failure(self.check(self.replaced(0, "- [ ] `%s` (9 lines)" % SKILL)), "holds 3 lines, not 9", 5)

    def test_each_malformed_row_is_rejected(self):
        cases = {
            "no line": "- [ ] `%s` - run the tool - script: `.claude/scripts/tool.sh` (skill `demo`)" % SKILL,
            "line past the end": "- [ ] `%s:99` - run the tool - script: `.claude/scripts/tool.sh` (skill `demo`)" % SKILL,
            "no manual step": "- [ ] `%s:3` - script: `.claude/scripts/tool.sh` (skill `demo`)" % SKILL,
            "neither script nor task": "- [ ] `%s:3` - run the tool by hand" % SKILL,
            "script that does not exist": "- [ ] `%s:3` - run the tool - script: `.claude/scripts/none.sh` (skill `demo`)" % SKILL,
            "line that does not name the script": "- [ ] `%s:1` - run the tool - script: `.claude/scripts/tool.sh` (skill `demo`)" % SKILL,
            "skill that does not exist": "- [ ] `%s:3` - run the tool - script: `.claude/scripts/tool.sh` (skill `nope`)" % SKILL,
            "task zero": "- [ ] `%s:3` - choose the port - follow-up: #0 `op:choose-port`" % GAP,
            "malformed operation": "- [ ] `%s:3` - choose the port - follow-up: #8 `op:Bad_Slug`" % GAP,
            "no operation": "- [ ] `%s:3` - choose the port - follow-up: #8" % GAP}
        for name, row in cases.items():
            with self.subTest(case=name):
                index = 4 if "task" in name or "operation" in name else 1
                result = self.check(self.replaced(index, row))
                self.assertEqual(result.code, 1, result.out + result.err)
                self.assertTrue(any(line.startswith("checklist:%d:" % (index + 5)) for line in result.lines),
                                result.out)
        self.failure(self.check(self.replaced(1, cases["line past the end"])), "line 99 is past the end of %s" % SKILL)
        self.failure(self.check(self.replaced(1, cases["script that does not exist"])), "script .claude/scripts/none.sh does not exist")
        self.failure(self.check(self.replaced(1, cases["line that does not name the script"])), "does not name .claude/scripts/tool.sh")

    def test_a_scan_occurrence_needs_a_follow_up_row_with_its_task_and_operation(self):
        self.failure(self.check(GOOD[:5]), "%s:5 docker inspect has no follow-up row with #9 op:inspect-box" % GAP)
        wrong = self.replaced(5, "- [ ] `%s:5` - inspect - follow-up: #8 `op:inspect-box`" % GAP)
        self.failure(self.check(wrong), "has no follow-up row with #9 op:inspect-box")

    def test_a_no_manual_step_file_with_a_scan_match_or_a_row_fails(self):
        gap = "- [ ] `%s` (5 lines) - no manual step - checked by %s" % (GAP, QUIET)
        self.failure(self.check(self.replaced(3, gap)), "says no manual step but has")
        role = self.replaced(2, "- [ ] `%s` (3 lines)" % ROLE)
        self.failure(self.check(role), "has no instruction row and isn't marked no manual step")

    def test_the_gap_free_form_names_the_audit(self):
        self.failure(self.check(self.replaced(2, "- [ ] `%s` (3 lines) - no manual step - checked by `other.sh`" % ROLE)),
                     "is checked by `.process/scripts/manual-ops-audit`")


WAKE = ".claude/skills/wakeup/SKILL.md"
OTHER = ".claude/skills/other/SKILL.md"
NOTE = ".process/roles/note.md"
EXTRA = ".claude/skills/wakeup/extra.md"
FAKE = ".process/roles/wakeup/SKILL.md"
OWN_FILES = (SKILL, OTHER, WAKE, NOTE, EXTRA, FAKE)


class SkillOwnFile(ChecklistBase):
    """A script row in a skill's own SKILL.md names that skill by being in it; only there."""

    def setUp(self):
        self.repo = Repository(self, {WAKE: "# Wake\n\nRun `.claude/scripts/tool.sh` first.\n",
                                      OTHER: "# Other\n\nRun `.claude/scripts/tool.sh` too.\n",
                                      NOTE: "# Note\n\nRun `.claude/scripts/tool.sh` now.\n",
                                      SKILL: "# Demo\n\nNothing.\n",
                                      EXTRA: "# Extra\n\nRun `.claude/scripts/tool.sh` also.\n",
                                      FAKE: "# Fake\n\nRun `.claude/scripts/tool.sh` here.\n",
                                      ".claude/scripts/tool.sh": "#!/usr/bin/env bash\n"})

    def rows(self, file, skill):
        """A box for each file, the cited file's box open, and one script row in the cited file."""
        lines = ["- [ ] `%s` (3 lines)" % path if path == file else
                 "- [ ] `%s` (3 lines) - no manual step - checked by %s" % (path, QUIET)
                 for path in OWN_FILES]
        return lines + ["- [ ] `%s:3` - run the tool by hand - script: `.claude/scripts/tool.sh` (skill `%s`)" % (file, skill)]

    def test_a_script_row_in_a_skills_own_file_names_that_skill(self):
        result = self.check(self.rows(WAKE, "wakeup"))
        self.assertEqual(result.code, 0, result.out + result.err)
        self.assertIn("7 rows, 0 failed", result.out)

    def test_a_row_naming_a_skill_that_neither_the_text_nor_the_file_names_fails(self):
        for file, skill in ((WAKE, "other"), (OTHER, "wakeup"), (NOTE, "wakeup"), (OTHER, "demo"), (EXTRA, "wakeup"),
                            (FAKE, "wakeup")):
            with self.subTest(file=file, skill=skill):
                self.failure(self.check(self.rows(file, skill)), "does not name the skill %s" % skill)


class NonCommandGaps(ChecklistBase):
    """Criteria 3 and 6: a port-choice or variable-setting gap is a row with a Task and identifier, checked with --gh."""

    def setUp(self):
        super().setUp()
        self.repo.write(GAP, "# Gap\n\nChoose the port yourself.\n\nSet the variable PORT first.\n\nRun `docker inspect box` first.\n")
        self.repo.commit("gap")
        self.repo.tasks.update({"8": task("%s op:choose-port" % GAP), "10": task("%s op:set-variable" % GAP)})
        self.repo.write(".process/project/manual-ops.json", json.dumps(
            {"folders": FOLDERS, "covered": [entry(GAP, 7, "docker inspect", 9, "inspect-box")]}))
        self.repo.commit("config")
        self.rows = GOOD[:3] + ["- [ ] `%s` (7 lines)" % GAP,
                                "- [ ] `%s:3` - choose the port by hand - follow-up: #8 `op:choose-port`" % GAP,
                                "- [ ] `%s:5` - set the variable by hand - follow-up: #10 `op:set-variable`" % GAP,
                                "- [ ] `%s:7` - inspect the container - follow-up: #9 `op:inspect-box`" % GAP]

    def test_rows_with_a_task_naming_the_file_and_identifier_pass(self):
        result = self.check(self.rows, "--gh")
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_a_task_that_does_not_name_the_identifier_fails(self):
        self.repo.tasks["8"] = task("%s" % GAP)
        self.failure(self.check(self.rows, "--gh"), "task #8 does not cover op:choose-port at %s" % GAP)

    def test_a_task_that_does_not_name_the_file_fails(self):
        self.repo.tasks["10"] = task("op:set-variable")
        self.failure(self.check(self.rows, "--gh"), "task #10 does not cover op:set-variable at %s" % GAP)

    def test_a_closed_task_or_a_non_task_fails(self):
        self.repo.tasks["8"] = task("%s op:choose-port" % GAP, state="CLOSED")
        self.repo.tasks["10"] = task("%s op:set-variable" % GAP, kind="Bug")
        result = self.check(self.rows, "--gh")
        self.failure(result, "task #8 does not cover")
        self.failure(result, "task #10 does not cover")

    def test_a_task_naming_only_a_longer_identifier_fails(self):
        self.repo.tasks["8"] = task("%s op:choose-port-twice" % GAP)
        self.failure(self.check(self.rows, "--gh"), "task #8 does not cover op:choose-port at %s" % GAP)

    def test_a_row_without_a_well_formed_identifier_fails(self):
        for row in ("- [ ] `%s:3` - choose the port - follow-up: #8" % GAP,
                    "- [ ] `%s:3` - choose the port - follow-up: #8 `op:Choose Port`" % GAP):
            with self.subTest(row=row):
                rows = list(self.rows)
                rows[4] = row
                self.failure(self.check(rows, "--gh"), "malformed")


class CheckedBoxes(ChecklistBase):
    """Criterion 5: a checked box needs `merged: <sha>`, and with --train that commit must be an ancestor of the ref."""

    def setUp(self):
        super().setUp()
        git(self.repo.root, "branch", "train")
        git(self.repo.root, "checkout", "-q", "train")
        self.repo.write("notes/merged.txt", "merged\n")
        self.merged = self.repo.commit("merged on the train")
        git(self.repo.root, "checkout", "-q", "trunk")
        self.repo.write("notes/other.txt", "other\n")
        self.unmerged = self.repo.commit("only on trunk")

    def ticked(self, index, tail=""):
        lines = list(GOOD)
        lines[index] = lines[index].replace("- [ ]", "- [x]") + tail
        return lines

    def test_an_unchecked_box_needs_no_merge_link(self):
        self.assertEqual(self.check(GOOD, "--train", "train").code, 0)

    def test_a_checked_box_without_a_merge_link_fails(self):
        for index in (0, 1, 2):
            with self.subTest(row=GOOD[index]):
                result = self.check(self.ticked(index))
                self.failure(result, "checked without a merged change")
                self.failure(self.check(self.ticked(index), "--train", "train"),
                             "checked without a merged change on train")

    def test_a_gap_free_file_box_ticked_with_no_link_fails(self):
        self.failure(self.check(self.ticked(2), "--train", "train"), "checked without a merged change on train", 7)

    def test_a_sha_that_is_not_an_ancestor_of_the_train_fails(self):
        result = self.check(self.ticked(2, " - merged: %s" % self.unmerged), "--train", "train")
        self.failure(result, "checked without a merged change on train", 7)

    def test_an_unknown_sha_fails_and_a_short_one_is_no_link(self):
        for sha in ("0" * 40, self.merged[:12]):
            with self.subTest(sha=sha):
                self.failure(self.check(self.ticked(2, " - merged: %s" % sha), "--train", "train"),
                             "checked without a merged change on train")

    def test_a_sha_that_is_an_ancestor_of_the_train_passes(self):
        result = self.check(self.ticked(2, " - merged: %s" % self.merged), "--train", "train")
        self.assertEqual(result.code, 0, result.out + result.err)

    def test_a_checked_script_row_follows_the_same_rule(self):
        self.failure(self.check(self.ticked(1, " - merged: %s" % self.unmerged), "--train", "train"),
                     "checked without a merged change on train", 6)
        self.assertEqual(self.check(self.ticked(1, " - merged: %s" % self.merged), "--train", "train").code, 0)


def assert_scan_is_clean(test, result):
    """The assertions of the real-tree scan: exit 0, nothing uncovered or stale, a well-formed count line."""
    test.assertEqual(result.returncode, 0, result.stdout + result.stderr)
    lines = result.stdout.splitlines() or [""]
    test.assertFalse(any("NOT COVERED" in line or line.startswith("stale:") for line in lines), result.stdout)
    test.assertRegex(lines[-1], r"^\d+ files scanned, 0 binary not scanned, \d+ occurrences, \d+ covered, "
                                r"0 not covered, 0 stale$")


class RealTree(Base):
    """This repository: the search returns only covered entries, and the committed checklist passes."""

    def test_the_real_tree_assertions_hold_for_a_tree_with_no_occurrences(self):
        result = self.one("Nothing by hand.\n").run("scan")
        assert_scan_is_clean(self, subprocess.CompletedProcess([], result.code, result.out, result.err))
        self.assertIn("0 occurrences, 0 covered", result.out)

    def test_scan_exits_0_with_every_occurrence_covered(self):
        assert_scan_is_clean(self, subprocess.run([WRAPPER, "scan", "--root", CHECKOUT], capture_output=True, text=True))

    def test_the_committed_checklist_passes(self):
        path = os.path.join(CHECKOUT, ".process", "project", "manual-ops-checklist.md")
        result = subprocess.run([WRAPPER, "checklist", path, "--root", CHECKOUT], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex((result.stdout.splitlines() or [""])[-1], r"^checklist: [1-9]\d* rows, 0 failed$")

    def test_the_preserved_inventory_is_byte_for_byte_and_fails_the_checklist(self):
        with open(INVENTORY, "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), INVENTORY_SHA256)
        result = subprocess.run([WRAPPER, "checklist", INVENTORY, "--root", CHECKOUT], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r"checklist:\d+: malformed row")


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + sys.argv[1:], verbosity=1)
