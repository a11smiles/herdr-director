"""director-automation's managed project registration: checkout selection, start hook and schedule rows."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2]
PROGRAM = SOURCE / "director/bin/director-automation"
SLUG = "sample/managed"


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        (self.home / ".process").mkdir(parents=True)
        for name in ("config.json", "runtime"):
            (self.home / ".process" / name).symlink_to(SOURCE / ".process" / name)
        self.app = self.root / "app"
        self.clone = self.root / "checkout"
        (self.clone / ".process").mkdir(parents=True)
        self.binding = self.clone / ".process/project.json"
        self.binding.write_text(json.dumps({"repository": {"slug": SLUG}}))
        for patcher in (patch.dict(os.environ, {"HOME": str(self.home), "HERDR_APP_HOME": str(self.app)}),
                        patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules)):
            patcher.start()
            self.addCleanup(patcher.stop)
        loader = importlib.machinery.SourceFileLoader("director_automation_register", str(PROGRAM))
        self.m = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.m)
        self.write_config({"": {"clone": str(self.clone)}})

    def write_config(self, machines):
        self.m.write_json(os.path.join(self.m.DIR, "config.json"), {"repos": [{"repo": SLUG, "machines": machines}]})

    def registry(self):
        return json.loads((self.app / "director/automations.json").read_text())["items"]


class CloneAndHookTests(Base):
    def test_the_checkout_must_exist_and_belong_to_the_named_project(self):
        m = self.m
        self.assertEqual(m.process_clone(SLUG), str(self.clone))
        self.assertEqual(m.process_clone(SLUG, str(self.clone)), str(self.clone))
        with self.assertRaisesRegex(ValueError, "no registered local checkout"):
            m.process_clone("unregistered/x")
        self.binding.write_text(json.dumps({"repository": {"slug": "other/project"}}))
        with self.assertRaisesRegex(ValueError, "belongs to another project"):
            m.process_clone(SLUG)

    def test_the_start_hook_is_installed_once_and_other_hooks_are_kept(self):
        m = self.m
        settings = self.clone / ".claude/settings.local.json"
        command = 'python3 -B "${HERDR_APP_HOME:-$HOME/.config/herdr-app}/director/bin/director-start" --claude-prompt'
        hook = {"type": "command", "command": command, "timeout": 180}
        other = {"type": "command", "command": "other"}
        m.install_start_hook(str(self.clone))
        self.assertEqual(json.loads(settings.read_text())["hooks"]["UserPromptSubmit"], [{"hooks": [hook]}])
        settings.write_text(json.dumps({"keep": 1, "hooks": {"UserPromptSubmit": [
            {"hooks": [dict(hook, timeout=1), other, dict(hook, timeout=2)]},
            {"matcher": "x", "hooks": [hook]}, {"hooks": [hook]}, {"hooks": []}]}}))
        settings.chmod(0o640)
        m.install_start_hook(str(self.clone))
        saved = json.loads(settings.read_text())
        self.assertEqual(saved["keep"], 1)
        groups = saved["hooks"]["UserPromptSubmit"]
        self.assertEqual(groups[0]["hooks"], [hook, other])
        # the matcher group and the duplicate group give up their copies; the empty group is left alone
        self.assertEqual(groups[1:], [{"hooks": []}])
        self.assertEqual(settings.stat().st_mode & 0o777, 0o640)
        before = settings.stat().st_mtime_ns
        m.install_start_hook(str(self.clone))
        self.assertEqual(settings.stat().st_mtime_ns, before)
        link = self.root / "other-clone"
        link.symlink_to(self.clone)
        (link / ".claude").mkdir(exist_ok=True)
        with self.assertRaisesRegex(ValueError, "escapes the selected project"):
            m.install_start_hook(str(link))


class RegistrationTests(Base):
    def test_every_job_is_registered_once_with_the_checkout_of_the_selected_machine(self):
        m = self.m
        self.registry_file = self.app / "director/automations.json"
        m.write_json(str(self.registry_file), {"items": [{"id": "mine", "name": "keep"}]})
        m.register_process(SLUG, str(self.clone))
        rows = self.registry()
        self.assertEqual(rows[0], {"id": "mine", "name": "keep"})
        jobs = {r["processJob"]: r for r in rows[1:]}
        self.assertEqual(set(jobs), set(m.PROCESS_JOBS))
        self.assertTrue(all(r["checkout"] == str(self.clone) and r["id"] == m.process_job_id(SLUG, r["processJob"]) for r in jobs.values()))
        promotion = jobs["train-promotion"]["schedule"]
        self.assertEqual(promotion["times"], sorted(promotion["times"]))
        self.assertRegex(promotion["cron"], r"^[0-9,]+ [0-9,]+ \* \* \*$")
        jobs["progress"]["active"] = False
        m.write_json(str(self.registry_file), {"items": rows})
        m.register_process(SLUG)
        again = {r["processJob"]: r for r in self.registry()[1:]}
        self.assertFalse(again["progress"]["active"])
        self.assertEqual(len(self.registry()), len(rows))

    def test_conflicting_legacy_schedules_and_ambiguous_rows_are_refused_without_changes(self):
        m = self.m
        legacy = self.clone / ".process/project/schedules.json"
        legacy.parent.mkdir()
        cases = [
            ("[]", {}, "invalid legacy schedules"),
            (json.dumps({"timezone": "UTC"}), {"schedules": {"timezone": "Europe/Paris"}}, "conflicting project schedule settings"),
            (json.dumps({"jobs": {"progress": {"minutes": [1]}}}), {"schedules": {"jobs": {"progress": {"minutes": [2]}}}},
             "conflicting project job schedules"),
        ]
        for text, extra, message in cases:
            with self.subTest(message=message):
                legacy.write_text(text)
                self.binding.write_text(json.dumps({"repository": {"slug": SLUG}, **extra}))
                with self.assertRaisesRegex(ValueError, message):
                    m.register_process(SLUG)
                self.assertFalse((self.app / "director/automations.json").exists())
        legacy.unlink()
        self.binding.write_text(json.dumps({"repository": {"slug": SLUG}}))
        registry = self.app / "director/automations.json"
        m.write_json(str(registry), {"items": [{"id": "x", "repo": SLUG, "processJob": "progress"}]})
        with self.assertRaisesRegex(ValueError, "ambiguous managed automation"):
            m.register_process(SLUG)
        m.write_json(str(registry), {"items": "not a list"})
        with self.assertRaisesRegex(ValueError, "invalid existing automation registry"):
            m.register_process(SLUG)

    def test_legacy_schedules_are_migrated_into_the_project_configuration_and_removed(self):
        m = self.m
        legacy = self.clone / ".process/project/schedules.json"
        legacy.parent.mkdir()
        legacy.write_text(json.dumps({"jobs": {"progress": {"minutes": [7]}}}))
        self.binding.write_text(json.dumps({"repository": {"slug": SLUG}, "review": {"x": 1}, "baselineCompare": {"qaMatrix": ".process/scripts/qa-matrix.sh"}}))
        m.register_process(SLUG)
        self.assertFalse(legacy.exists())
        progress = next(r for r in self.registry() if r["processJob"] == "progress")
        self.assertTrue(progress["schedule"]["cron"].startswith("7 "))


class OwnerScheduleTests(Base):
    """The automation window is the control of a managed job's schedule: an edit of a row is taken by the next tick."""

    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {"PROCESS_SCHEDULE_DIR": str(self.root / "schedules")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.m.register_process(SLUG)
        self.file = str(self.app / "director/automations.json")

    def row(self, job):
        return next(r for r in self.registry() if r["processJob"] == job)

    def owner_edits(self, job, cron):
        rows = self.registry()
        next(r for r in rows if r["processJob"] == job)["schedule"] = {"cron": cron}
        self.m.write_json(self.file, {"items": rows})

    def test_a_new_project_gets_the_default_schedules_and_a_script_that_is_the_real_command(self):
        rows = {r["processJob"]: r for r in self.registry()}
        self.assertEqual(rows["train-promotion"]["schedule"], {"cron": "30 1,13 * * *", "times": ["01:30", "13:30"]})
        self.assertEqual(rows["train-build"]["schedule"], {"cron": "17 * * * *"})
        for job, row in rows.items():
            self.assertEqual(row["scheduleWritten"], row["schedule"])
            self.assertNotIn("exit 3", row["script"])
            lines = row["script"].splitlines()
            self.assertEqual(lines[0], "#!/bin/bash")
            self.assertIn("broker runs this job for the project on this row's schedule", lines[1])
            self.assertTrue(lines[-1].endswith(f"job-tick --project {self.clone} --job {job} --now"), lines[-1])

    def test_an_edit_in_the_window_is_taken_by_the_next_tick_and_survives_registering_again(self):
        self.owner_edits("train-promotion", "0 3,15 * * *")
        self.owner_edits("question-sweep", "10 8-20 * * *")
        with patch("sys.stderr") as said:
            self.m.sync_schedules()
        self.assertEqual(self.row("train-promotion")["schedule"], {"cron": "0 3,15 * * *", "times": ["03:00", "15:00"]})
        self.assertEqual(self.row("question-sweep")["schedule"], {"cron": "10 8-20 * * *"})
        self.assertNotIn("scheduleError", self.row("train-promotion"))
        self.assertIn("kept once more", self.row("train-promotion")["scheduleNote"])
        written = "".join(call.args[0] for call in said.write.call_args_list)
        self.assertIn("Schedule of question-sweep changed by the owner in the automation window: 53 * → 10 8-20", written)
        self.assertIn("Schedule of train-promotion changed by the owner in the automation window: 01:30, 13:30 → 03:00, 15:00", written)
        self.m.register_process(SLUG)
        self.assertEqual(self.row("train-promotion")["schedule"]["times"], ["03:00", "15:00"])
        self.assertEqual(self.row("question-sweep")["schedule"], {"cron": "10 8-20 * * *"})
        self.assertEqual(json.loads(self.binding.read_text()).get("schedules"), None)

    def test_an_invalid_edit_is_not_applied_and_the_row_says_why_and_shows_the_real_schedule_again(self):
        self.owner_edits("train-promotion", "30 * * * *")
        self.m.sync_schedules()
        row = self.row("train-promotion")
        self.assertEqual(row["schedule"], {"cron": "30 1,13 * * *", "times": ["01:30", "13:30"]})
        self.assertIn("a promotion needs explicit times", row["scheduleError"])
        self.m.sync_schedules()
        self.assertEqual(self.row("train-promotion"), row)
        self.owner_edits("train-promotion", "30 2 * * *")
        self.m.sync_schedules()
        self.assertNotIn("scheduleError", self.row("train-promotion"))

    def test_a_managed_row_is_never_started_by_the_windows_own_cron(self):
        m = self.m
        row = self.row("progress")
        row["schedule"] = {"cron": "* * * * *"}
        started = []
        calls = []
        with patch.dict(m.tick.__globals__, automations=lambda: [row], director_window=lambda repo: {"sinceMs": 0, "terminal": "t1"},
                        name_issue_tabs=lambda windows: None, archive_all=lambda windows=None: None,
                        start=lambda *a, **k: started.append(a), sync_schedules=lambda: None,
                        process_tick=lambda a, since: calls.append(a["processJob"]) or []):
            m.tick()
        self.assertEqual((started, calls), ([], ["progress"]))


if __name__ == "__main__":
    unittest.main()
