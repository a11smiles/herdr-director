"""The process opens one pull request that brings the kit's hosted validator to the default branch, when the project lets it."""
import contextlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kit.runtime import defects, hosted_validator, validator_update

RELEASE, EARLIER = "a" * 64, "b" * 64
PROJECT = dict(prMetadata=dict(riskRules=[dict(paths=[".github/**"], domains=["ci-cd"], minLevel="R3")]))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def kit_files(root, strict=True):
    return {root / ".github/process-validator/pr-metadata.py": b"new rules\nline two\n",
            root / ".github/workflows/trusted-train.yml": b"workflow\n", root / ".github/process-validator/agent_logs.py": b"same\n"}


class Hosted:
    """A bare origin with a default branch that holds an older validator, a checkout of it, and the pull requests."""
    def __init__(self, folder):
        self.origin, self.root = Path(folder) / "origin.git", Path(folder) / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.root)], check=True, capture_output=True)
        for name, text in ((".github/process-validator/pr-metadata.py", "old rules\n"),
                           (".github/process-validator/agent_logs.py", "same\n"), ("app.txt", "app\n")):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
        git(self.root, "push", "-q", "origin", "HEAD:main")
        self.base = git(self.root, "rev-parse", "HEAD")
        self.binding = dict(slug="o/r", branch="main", root=str(self.root), project=PROJECT)
        self.pulls, self.calls, self.fenced = [], [], 0

    def read(self, args):
        self.calls.append(args)
        if args == ["api", "user"]:
            return dict(login="writer", id=7)
        fields = dict(item.split("=", 1) for item in args if "=" in item and not item.startswith("repos/"))
        if args[2] == "GET":
            return [dict(row, head=dict(row["head"], sha=self.tip(row["head"]["ref"]))) for row in self.pulls if row["state"] == "open"]
        if args[2] == "POST" and args[3].endswith("/pulls"):
            self.pulls.append(dict(number=50 + len(self.pulls), state="open", title=fields["title"], body=fields["body"],
                                   user=dict(login="writer"), head=dict(ref=fields["head"], repo=dict(full_name="o/r"))))
        elif args[2] == "PATCH":
            next(row for row in self.pulls if args[3].endswith(f"/{row['number']}")).update(fields)
        return {}

    def tip(self, branch):
        return git(self.origin, "rev-parse", "-q", "--verify", "refs/heads/" + branch)

    def fence(self):
        self.fenced += 1

    def writes(self):
        return [call[2:4] for call in self.calls if len(call) > 2 and call[2] in ("POST", "PATCH")]

    def checkout(self, binding):
        return contextlib.nullcontext(self.binding)


class UpdatePullRequest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.hosted = Hosted(folder.name)
        files = patch.dict(validator_update.changed.__kwdefaults__, files=kit_files)
        files.start()
        self.addCleanup(files.stop)

    def test_the_pull_request_carries_its_head_line_and_one_opened_without_it_is_brought_to_that_form_once(self):
        hosted = self.hosted
        made = validator_update.plan(hosted.binding, hosted.root, hosted.base, RELEASE)
        first = validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
        self.assertEqual(hosted.pulls[0]["body"].splitlines()[:2], ["Lane: High", "Head: " + first["head"]])
        self.assertEqual(validator_update.stamp("Lane: High\n\nx", "a" * 40), validator_update.stamp(validator_update.stamp("Lane: High\n\nx", "b" * 40), "a" * 40))
        hosted.pulls[0]["body"] = made["body"]  # as the process opened it before it wrote the Head line
        before = len(hosted.writes())
        again = validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
        self.assertEqual((again["pr"], again["updated"], len(hosted.writes()) - before), (50, True, 1))
        self.assertEqual(hosted.pulls[0]["body"].splitlines()[:2], ["Lane: High", "Head: " + first["head"]])
        validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
        self.assertEqual(len(hosted.writes()) - before, 1)

    def test_the_plan_is_exactly_the_init_project_files_that_differ_with_the_projects_own_risk_and_lane(self):
        hosted = self.hosted
        made = validator_update.plan(hosted.binding, hosted.root, hosted.base, RELEASE)
        self.assertEqual(sorted(made["files"]), [".github/process-validator/pr-metadata.py", ".github/workflows/trusted-train.yml"])
        self.assertEqual((made["branch"], made["title"], made["risk"], made["lane"], made["stat"][".github/process-validator/pr-metadata.py"]),
                         ("process/validator-" + validator_update.digest(made["files"])[:12], "[process] Update the hosted validator to kit release aaaaaaaaaaaa",
                          "R3", "High", (2, 1)))
        self.assertTrue(made["body"].startswith("Lane: High\n\nProcess validator update."))
        self.assertIn("- `.github/workflows/trusted-train.yml` (+1 -0)", made["body"])
        self.assertIn("Risk floor by the project's risk rules: R3 (ci-cd).", made["body"])
        shown = validator_update.lines(hosted.binding, made)
        self.assertEqual((shown[0], shown[-1]), (f"Update pull request for o/r: branch {made['branch']} on main at {hosted.base[:12]}",
                                                 "2 files changed, 3 insertions(+), 1 deletions(-)"))
        for name, content in made["files"].items():
            (hosted.root / name).parent.mkdir(parents=True, exist_ok=True)
            (hosted.root / name).write_bytes(content)
        self.assertIsNone(validator_update.plan(hosted.binding, hosted.root, hosted.base, RELEASE))
        self.assertIn("no update pull request", validator_update.lines(hosted.binding, None)[0])
        with self.assertRaisesRegex(validator_update.Refused, "release that would be delivered is unknown"):
            validator_update.plan(hosted.binding, hosted.root, hosted.base, None)

    def test_the_update_is_identified_by_its_content_and_a_new_kit_release_with_the_same_files_changes_nothing(self):
        hosted = self.hosted
        earlier = validator_update.plan(hosted.binding, hosted.root, hosted.base, EARLIER)
        first = validator_update.publish(hosted.binding, hosted.root, earlier, read=hosted.read, fence=hosted.fence)
        self.assertEqual((first["pr"], first["opened"], first["updated"], first["closed"], hosted.fenced), (50, True, False, [], 2))
        self.assertEqual(first["branch"], "process/validator-" + validator_update.digest(earlier["files"])[:12])
        self.assertEqual(hosted.tip(first["branch"]), first["head"])
        self.assertEqual(sorted(git(hosted.root, "diff", "--name-only", hosted.base, first["head"]).splitlines()), sorted(earlier["files"]))
        self.assertEqual(git(hosted.root, "show", "-s", "--format=%an <%ae>%n%s%n%b", first["head"]).splitlines(),
                         ["writer <7+writer@users.noreply.github.com>", earlier["title"], "Lane: High"])
        # a newer kit release that delivers the same files, even on a moved default branch: nothing is written at all
        before, rows = len(hosted.writes()), [dict(row) for row in hosted.pulls]
        made = validator_update.plan(hosted.binding, hosted.root, hosted.base, RELEASE)
        self.assertEqual(made["branch"], earlier["branch"])
        again = validator_update.publish(hosted.binding, hosted.root, made, read=hosted.read, fence=hosted.fence)
        self.assertEqual((again["pr"], again["head"], again["opened"], again["updated"], len(hosted.writes()), hosted.pulls, hosted.fenced),
                         (50, first["head"], False, False, before, rows, 2))
        # the default branch moved and a branch of another name delivers the same content: it is adopted, not closed
        (hosted.root / "other.txt").write_text("more\n")
        git(hosted.root, "add", "-A")
        git(hosted.root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "moved")
        git(hosted.root, "push", "-q", "origin", "HEAD:main")
        moved = git(hosted.root, "rev-parse", "HEAD")
        git(hosted.root, "push", "-q", "origin", first["head"] + ":refs/heads/process/validator-cccccccccccc")
        hosted.pulls[0]["head"]["ref"] = "process/validator-cccccccccccc"
        adopted = validator_update.publish(hosted.binding, hosted.root, validator_update.plan(hosted.binding, hosted.root, moved, RELEASE),
                                           read=hosted.read, fence=hosted.fence)
        self.assertEqual((adopted["pr"], adopted["branch"], adopted["opened"], adopted["updated"], adopted["closed"], len(hosted.writes())),
                         (50, "process/validator-cccccccccccc", False, False, [], before))
        # changed content: the same pull request and branch are updated in place, with a new title and body
        kit = dict(kit_files(hosted.root))
        kit[hosted.root / ".github/workflows/trusted-train.yml"] = b"workflow two\n"
        with patch.dict(validator_update.changed.__kwdefaults__, files=lambda root, strict=True: kit):
            changed = validator_update.plan(hosted.binding, hosted.root, moved, RELEASE)
            updated = validator_update.publish(hosted.binding, hosted.root, changed, read=hosted.read, fence=hosted.fence)
        self.assertEqual((updated["pr"], updated["branch"], updated["opened"], updated["updated"], updated["closed"]),
                         (50, "process/validator-cccccccccccc", False, True, []))
        self.assertEqual((len(hosted.pulls), hosted.pulls[0]["title"], hosted.pulls[0]["body"]),
                         (1, changed["title"], validator_update.stamp(changed["body"], updated["head"])))
        self.assertEqual(hosted.tip("process/validator-cccccccccccc"), updated["head"])
        self.assertNotEqual(updated["head"], first["head"])
        self.assertEqual(git(hosted.origin, "rev-parse", "refs/heads/main"), moved, "the default branch is never written")
        # a second open update pull request is closed with the reason; one somebody else opened is not the process's
        hosted.pulls.append(dict(number=60, state="open", user=dict(login="writer"), head=dict(ref="process/validator-dddddddddddd", repo=dict(full_name="o/r"))))
        hosted.pulls.append(dict(number=61, state="open", user=dict(login="someone"), head=dict(ref="process/validator-eeeeeeeeeeee", repo=dict(full_name="o/r"))))
        for name in ("dddddddddddd", "eeeeeeeeeeee"):
            git(hosted.root, "push", "-q", "origin", hosted.base + ":refs/heads/process/validator-" + name)
        with patch.dict(validator_update.changed.__kwdefaults__, files=lambda root, strict=True: kit):
            last = validator_update.publish(hosted.binding, hosted.root, changed, read=hosted.read, fence=hosted.fence)
        self.assertEqual((last["pr"], last["closed"], [row["state"] for row in hosted.pulls]), (50, [60], ["open", "closed", "open"]))
        comment = next(call for call in hosted.calls if call[3:4] == ["repos/o/r/issues/60/comments"])
        self.assertEqual(comment[-1], "body=Superseded by #50: the process keeps one validator update pull request open.")
        with self.assertRaisesRegex(validator_update.Refused, "authenticated GitHub account"):
            validator_update.commit(hosted.root, made, dict(login="bad login", id=7))

    def test_nothing_is_read_or_written_unless_the_project_turned_the_setting_on_and_the_copy_is_on_record_as_older(self):
        hosted = self.hosted
        cfg = dict(witness=str(hosted.root.parent / "head"))
        send = Mock(return_value=dict(pr=50, branch="process/validator-aaaaaaaaaaaa", opened=True, closed=[49]))
        said, seen = [], {}
        def advance(binding):
            return validator_update.advance(cfg, binding, seen, release=RELEASE, read=hosted.read, checkout=hosted.checkout,
                                            fence=hosted.fence, tip=lambda binding: hosted.base, out=said.append, send=send,
                                            clock=lambda: now[0])
        now = [1000]
        on = dict(hosted.binding, project=dict(PROJECT, hostedValidator=dict(processUpdates=True)))
        for name, project in (("absent", PROJECT), ("false", dict(PROJECT, hostedValidator=dict(processUpdates=False))),
                              ("not a flag", dict(PROJECT, hostedValidator=dict(processUpdates="yes"))), ("no section", dict(PROJECT, hostedValidator=True))):
            with self.subTest(name):
                self.assertFalse(validator_update.enabled(dict(project=project)))
        self.assertIsNone(advance(hosted.binding))
        self.assertIsNone(advance(on), "the hosted copy is not on record as older")
        send.assert_not_called()
        record = defects.folder(cfg) / (hosted_validator.KEY + ".json")
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps(dict(key=hosted_validator.KEY, text="older")))
        self.assertIsNone(advance(hosted.binding), "the setting is off")
        self.assertEqual((send.call_count, hosted.calls), (0, []))
        hosted.binding = on
        self.assertEqual(advance(on)["pr"], 50)
        self.assertEqual(said, ["Hosted validator update: PR #50 on process/validator-aaaaaaaaaaaa opened; PR #49 of an earlier release "
                                "closed; it is merged by the project's own review, not by the process"])
        self.assertIsNone(advance(on), "once for a kit release and default-branch head")
        self.assertEqual(send.call_count, 1)
        # a failure is not remembered as done: it is tried again after a wait that doubles up to a cap
        seen.clear()
        send.reset_mock()
        send.side_effect = validator_update.Refused("the validator update branch differs")
        for waited, later in ((300, 1300), (600, 1900), (1200, 3200)):
            with self.assertRaises(validator_update.Refused):
                advance(on)
            calls = send.call_count
            now[0] += waited - 1
            self.assertIsNone(advance(on), "no attempt while it waits")
            self.assertEqual(send.call_count, calls)
            now[0] += 1
        for _ in range(8):
            with self.assertRaises(validator_update.Refused):
                advance(on)
            now[0] += 21600
        self.assertEqual(seen["updateWait"]["until"] - now[0] + 21600, 21600, "the wait is capped at six hours")
        send.side_effect = None
        self.assertEqual(advance(on)["pr"], 50)
        self.assertNotIn("updateWait", seen)
        # the dry run reads the checkout's own copy of the default branch and writes nothing
        def export(binding, root):
            (root / ".github/process-validator").mkdir(parents=True)
            (root / ".github/process-validator/pr-metadata.py").write_text("old rules\n")
            return True
        shown = validator_update.dry_run(on, read=export, tip=lambda binding: hosted.base, release=RELEASE)
        self.assertEqual(shown[-1], "3 files changed, 4 insertions(+), 1 deletions(-)")
        self.assertIn("nothing to compare", validator_update.dry_run(on, read=lambda binding, root: False, release=RELEASE)[0])

    def test_the_owners_broker_configuration_can_turn_the_update_on_and_the_projects_explicit_refusal_wins(self):
        machine = dict(hostedValidator=dict(processUpdates=True))
        def project(value=None):
            return dict(project=PROJECT if value is None else dict(PROJECT, hostedValidator=dict(processUpdates=value)))
        self.assertTrue(validator_update.enabled(project(True)))
        self.assertTrue(validator_update.enabled(project(True), dict(hostedValidator=dict(processUpdates=False))))
        self.assertTrue(validator_update.enabled(project(), machine))
        self.assertFalse(validator_update.enabled(project(False), machine), "the project's explicit false wins")
        self.assertFalse(validator_update.enabled(project()))
        self.assertFalse(validator_update.enabled(project(), {}))
        for odd in ("yes", 1, None, True):
            self.assertFalse(validator_update.enabled(project(), dict(hostedValidator=odd)))
        self.assertFalse(validator_update.enabled(project(), dict(hostedValidator=dict(processUpdates="yes"))))

    def test_the_first_run_on_an_older_default_branch_opens_one_pull_request_and_the_record_names_it(self):
        hosted = self.hosted
        cfg = dict(witness=str(hosted.root.parent / "head"), hostedValidator=dict(processUpdates=True))
        record = defects.folder(cfg) / (hosted_validator.KEY + ".json")
        seen, said = {}, []
        found = hosted_validator.check(cfg, hosted.binding, seen, release=RELEASE, find=lambda binding: ["a.py"],
                                       tip=lambda binding: hosted.base, out=said.append)
        self.assertEqual(found, ["a.py"])
        self.assertIn("(process-broker init-project in a checkout, delivered as a pull request)", said[0])
        result = validator_update.advance(cfg, hosted.binding, seen, release=RELEASE, read=hosted.read, checkout=hosted.checkout,
                                          fence=hosted.fence, tip=lambda binding: hosted.base, out=said.append)
        self.assertEqual((result["pr"], result["opened"], hosted.pulls[0]["head"]["ref"]), (50, True, result["branch"]))
        self.assertRegex(result["branch"], r"^process/validator-[0-9a-f]{12}$")
        self.assertEqual(hosted.pulls[0]["title"], "[process] Update the hosted validator to kit release aaaaaaaaaaaa")
        self.assertEqual(sorted(git(hosted.root, "diff", "--name-only", hosted.base, result["head"]).splitlines()),
                         [".github/process-validator/pr-metadata.py", ".github/workflows/trusted-train.yml"])
        self.assertIn("(pull request #50 opened by the process)", json.loads(record.read_text())["text"])
        # a later pass on a new default-branch head keeps the line worded with the open pull request
        said.clear()
        hosted_validator.check(cfg, hosted.binding, seen, release=RELEASE, find=lambda binding: ["a.py"],
                               tip=lambda binding: "h2", out=said.append)
        self.assertEqual(len(said), 0, "the same words are not said again")
        self.assertIn("pull request #50", json.loads(record.read_text())["text"])

    def test_a_file_that_differs_from_every_kit_release_is_planned_and_marked_for_review_not_refused(self):
        hosted = self.hosted
        (hosted.root / ".github/process-validator/pr-metadata.py").write_text("hand edited\n")
        made = validator_update.plan(hosted.binding, hosted.root, hosted.base, RELEASE)
        self.assertEqual(made["local"], [".github/process-validator/pr-metadata.py"])
        self.assertIn("- `.github/process-validator/pr-metadata.py` (+2 -1)", made["body"])
        self.assertIn("review this change as a possible local edit:\n- `.github/process-validator/pr-metadata.py`", made["body"])
        self.assertEqual(validator_update.local(hosted.root, [".github/workflows/trusted-train.yml"]), [], "a new file is not a local edit")
        self.assertIn("(differs from every kit release)", "\n".join(validator_update.lines(hosted.binding, made)))


if __name__ == "__main__":
    unittest.main()
