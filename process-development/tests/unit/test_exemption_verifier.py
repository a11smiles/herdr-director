"""The delivery exemption verifier is resolved inside the checkout and its reports are strictly parsed."""
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from kit.runtime import exemptions
from kit.runtime.exemptions import Refused, review_exemptions, screen_train, verifier_path

HEAD = "a" * 40


class VerifierPathTests(unittest.TestCase):
    def test_declared_verifiers_resolve_inside_the_checkout_or_the_installed_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".claude/scripts").mkdir(parents=True)
            (root / ".claude/scripts/record-exemption.sh").write_text("x")
            (root / "ok").write_text("x")
            (root.parent / "outside-verifier").write_text("x")
            self.addCleanup((root.parent / "outside-verifier").unlink)
            (root / "link").symlink_to("../outside-verifier")

            def binding(**train):
                return dict(root=str(root), project=dict(train=train))
            self.assertIsNone(verifier_path(binding()))
            self.assertEqual(verifier_path(binding(exemptionVerifier="ok")), root / "ok")
            self.assertEqual(verifier_path(binding(exemptionCheck=".claude/scripts/delivery_check.py")),
                             root / ".claude/scripts/record-exemption.sh")
            installed = verifier_path(binding(exemptionVerifier="@process"))
            self.assertEqual(installed.name, "record-exemption.sh")
            for bad, message in (("/abs/x", "missing or invalid project"), ("../x", "missing or invalid project"),
                                 ("", "missing or invalid project"), (7, "missing or invalid project"),
                                 ("link", "escaped the default-branch checkout")):
                with self.subTest(bad=bad), self.assertRaisesRegex(Refused, message):
                    verifier_path(binding(exemptionVerifier=bad))
            with self.assertRaises(FileNotFoundError):
                verifier_path(binding(exemptionVerifier="missing"))


class ReviewExemptionInputTests(unittest.TestCase):
    def test_projects_without_a_verifier_are_exempt_and_inexact_heads_are_refused(self):
        self.assertEqual(review_exemptions(dict(root="/", project={}), 1, HEAD), dict(required=False))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "v").write_text("x")
            binding = dict(root=tmp, project=dict(train=dict(exemptionVerifier="v")))
            for pr, head in ((0, HEAD), ("1", HEAD), (True, HEAD), (1, "abc")):
                with self.subTest(pr=pr), self.assertRaisesRegex(Refused, "exact PR head"):
                    review_exemptions(binding, pr, head)


class ScreenTrainReportTests(unittest.TestCase):
    def test_incomplete_or_inconsistent_reports_are_refused_and_empty_trains_join_nothing(self):
        prs = [dict(pr=2, head=HEAD), dict(pr=3, head="b" * 40)]
        self.assertEqual(screen_train(dict(root="/", project={}), "t", prs, 0), dict(joined=prs, report=None))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "v").write_text("x")
            binding = dict(root=tmp, project=dict(train=dict(exemptionVerifier="v")))

            def run_with(code, lines, write=True):
                def run(command, **kw):
                    if write:
                        Path(command[command.index("--report") + 1]).write_text("report")
                    self.assertEqual(kw["pass_fds"], (9,))
                    return SimpleNamespace(returncode=code, stdout="\n".join(lines) + "\n")
                return run
            include = "verify-train: include: #2@" + HEAD
            cases = (
                (run_with(1, [include, "verify-train: 1 joined, 1 dropped, 0 errors"]), "incomplete \\(exit 1\\)"),
                (run_with(2, [include]), "incomplete"),
                (run_with(2, [include, "verify-train: 1 joined, 1 dropped, 0 errors"], write=False), "incomplete"),
                (run_with(2, ["noise", "verify-train: 1 joined, 1 dropped, 0 errors"]), "missing verified train include list"),
                (run_with(2, ["verify-train: include: #3@" + HEAD, "verify-train: 1 joined, 1 dropped, 0 errors"]), "moved or unselected"),
                (run_with(2, ["verify-train: include: bogus", "verify-train: 1 joined, 1 dropped, 0 errors"]), "moved or unselected"),
                (run_with(2, [include + " #2@" + HEAD, "verify-train: 2 joined, 0 dropped, 0 errors"]), "totals disagree"),
                (run_with(2, [include, "verify-train: 1 joined, 0 dropped, 0 errors"]), "totals disagree"),
                (run_with(0, [include, "verify-train: 1 joined, 1 dropped, 0 errors"]), "totals disagree"),
            )
            for run, message in cases:
                with self.subTest(message=message), self.assertRaisesRegex(Refused, message):
                    screen_train(binding, "t", prs, 9, run=run)
            none = screen_train(binding, "t", prs, 9, run=run_with(2, ["verify-train: include: none", "verify-train: 0 joined, 2 dropped, 0 errors"]))
            self.assertEqual(none, dict(joined=[], report="report"))


if __name__ == "__main__":
    unittest.main()
