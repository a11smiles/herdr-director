"""What the process leaves behind is removed once nothing uses it, and nothing else is touched."""
import json
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kit.runtime import temp_cleanup as tc

NOW = 2_000_000_000
BEGUN, LATER = "Thu Jan 1 00:00:00 2015", "Fri Jan 1 00:00:00 2100"


def aged(path, seconds):
    for entry in [*Path(path).iterdir(), Path(path)]:
        os.utime(entry, (NOW - seconds, NOW - seconds), follow_symlinks=False)


class Case(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve() / "T"
        self.root.mkdir()
        self.archive = self.root.parent / "state/recovered-conversations"

    def folder(self, name, idle, *, files=("data",)):
        folder = self.root / name
        folder.mkdir()
        for file in files:
            (folder / file).parent.mkdir(parents=True, exist_ok=True)
            (folder / file).write_text("x")
        aged(folder, idle)
        return folder

    def sweep(self, live=None, docker=(set(), "", {}), dry=False):
        removed, kept = tc.sweep_temp(self.root, self.archive, now=NOW, dry=dry, live=live or {}, docker=docker, measure=lambda path: 7)
        return [name for name, _ in removed], dict(kept)


class TempFolderTests(Case):
    def test_only_our_unused_folders_go_and_a_folder_in_use_or_recently_changed_stays(self):
        self.folder("process-build-p41-dead", 31 * 60)
        self.folder("process-build-p42-alive", 5 * 3600)
        self.folder("process-build-p41-recent", 29 * 60)
        self.folder("process-review-legacy", 2 * 3600 + 60)
        self.folder("process-review-young", 2 * 3600 - 60)
        self.folder("process-assess-named", 9 * 3600)
        self.folder("process-build-mounted", 9 * 3600)
        self.folder("multipli-local-web-state-1", 9 * 3600)
        self.folder("tmpabc123", 9 * 3600)
        (self.root / "process-build-link").symlink_to(self.root / "tmpabc123")
        (self.root / "process-build-file").write_text("x")
        live = {42: (BEGUN, "python broker"), 43: (BEGUN, "codex --cd " + str(self.root / "process-assess-named"))}
        docker = (set(), str(self.root / "process-build-mounted") + "/tree\n", {})
        would, _ = self.sweep(live, docker, dry=True)
        self.assertEqual(would, ["process-build-p41-dead", "process-review-legacy"])
        self.assertTrue((self.root / "process-build-p41-dead").exists())
        removed, kept = self.sweep(live, docker)
        self.assertEqual(removed, ["process-build-p41-dead", "process-review-legacy"])
        self.assertEqual(kept, {"process-build-p42-alive": "its maker is running", "process-build-p41-recent": "changed 29 minutes ago",
                                "process-review-young": "changed 119 minutes ago", "process-build-link": "a link",
                                "process-assess-named": "a live process or container uses it",
                                "process-build-mounted": "a live process or container uses it",
                                "process-build-file": "not a folder of this user"})
        self.assertEqual(sorted(entry.name for entry in self.root.iterdir()),
                         ["multipli-local-web-state-1", "process-assess-named", "process-build-file", "process-build-link",
                          "process-build-mounted", "process-build-p41-recent", "process-build-p42-alive", "process-review-young", "tmpabc123"])
        # a process that took the maker's id after the folder was made is not its maker
        self.assertIn("process-build-p42-alive", self.sweep({42: (LATER, "python other")})[0])
        # the record folder an earlier version left in the temporary folder goes with the first pass
        (self.root / "process-owners").mkdir()
        self.sweep(dry=True)
        self.assertTrue((self.root / "process-owners").exists())
        self.sweep()
        self.assertFalse((self.root / "process-owners").exists())

    def test_the_tree_of_a_test_run_under_way_is_never_taken(self):
        hour = 3600
        deep = self.folder("process-tests-deep", 5 * hour, files=("kit/x", "home/.process/state/journal"))
        os.utime(deep / "home/.process/state/journal", (NOW - 600, NOW - 600))
        os.utime(deep / "home/.process/state", (NOW - 600, NOW - 600))
        self.folder("process-tests-p41-young", hour - 60)
        self.folder("process-tests-p41-ended", hour + 60)
        self.folder("process-tests-used", 9 * hour)
        self.folder("process-tests-idle", 2 * hour + 60)
        live = {43: (BEGUN, "python -m unittest discover -s tests/unit HOME=" + str(self.root / "process-tests-used/home") + " TMPDIR=/x/pt-1")}
        removed, kept = self.sweep(live)
        self.assertEqual(removed, ["process-tests-idle", "process-tests-p41-ended"])
        self.assertEqual(kept, {"process-tests-deep": "changed 10 minutes ago", "process-tests-p41-young": "changed 59 minutes ago",
                                "process-tests-used": "a live process or container uses it"})

    def test_a_worker_home_keeps_its_transcript_and_stays_while_its_container_runs(self):
        home = self.folder("process-hosted-one", 3 * 3600, files=("cid", ".claude/projects/-tmp-session/abc.jsonl", ".claude/plugins/big"))
        (home / "cid").write_text("c1\n")
        aged(home, 3 * 3600)
        (home / "locked").mkdir(mode=0o500)
        self.assertEqual(self.sweep(docker=({"c1"}, "", {}))[1], {"process-hosted-one": "its worker container is running"})
        self.assertEqual(self.sweep()[0], ["process-hosted-one"])
        self.assertFalse(home.exists())
        self.assertEqual((self.archive / "process-hosted-one/projects/-tmp-session/abc.jsonl").read_text(), "x")
        # a home whose transcript cannot be moved is not removed
        other = self.folder("process-hosted-two", 3 * 3600, files=(".claude/projects/p/s.jsonl",))
        with patch.object(tc.shutil, "move", side_effect=PermissionError("no")):
            removed, kept = self.sweep()
        # The reason names the fault with its place, never the exception's bare name.
        self.assertEqual((removed, list(kept)), ([], ["process-hosted-two"]))
        self.assertRegex(kept["process-hosted-two"],
                         r"^its transcripts could not be moved \(PermissionError at temp_cleanup\.py:\d+ in keep_conversations\)$")
        self.assertTrue((other / ".claude/projects/p/s.jsonl").exists())
        self.assertEqual(tc.keep_conversations(self.folder("process-hosted-three", 1), self.archive), 0)

    def test_a_kit_snapshot_made_before_records_is_kept_for_the_live_kit_process_that_started_with_it(self):
        snapshot = self.folder("herdr-runtime-old", 9 * 3600)
        begun = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(snapshot.lstat().st_birthtime
                                                                    if hasattr(snapshot.lstat(), "st_birthtime") else snapshot.lstat().st_ctime))
        kit = str(Path.home() / ".process") + "/bin/process-broker serve"
        self.assertEqual(self.sweep({7: (begun, kit)})[1], {"herdr-runtime-old": "a live kit process started when it was made"})
        self.assertEqual(self.sweep({7: (begun, "python unrelated")})[0], ["herdr-runtime-old"])


class SnapshotFolderTests(Case):
    def test_a_code_snapshot_goes_only_when_its_maker_has_ended_and_no_live_process_names_it(self):
        """The snapshots live under the kit's state folder, where nothing but this sweep removes one."""
        def snapshot(name, pid, started):
            made = self.folder(name, 3600, files=("kit/runtime/x.py",))
            (made / tc.MARKER).write_text(json.dumps(dict(pid=pid, started=started, made=NOW - 3600)))
            aged(made, 3600)
            return made
        snapshot("aaaa-p11-00000001", 11, BEGUN)      # its broker still runs
        snapshot("bbbb-p12-00000002", 12, BEGUN)      # its process ended
        snapshot("cccc-p13-00000003", 13, BEGUN)      # its process ended and another took its id later
        snapshot("dddd-p14-00000004", 14, BEGUN)      # ended, but a live process was started from it
        just = snapshot("eeee-p15-00000005", 15, BEGUN)
        aged(just, 60)                                 # ended a minute ago
        live = {11: (BEGUN, "python process-broker serve"), 13: (LATER, "python unrelated"),
                20: (BEGUN, f"python {self.root}/dddd-p14-00000004/kit/scripts/tool")}
        removed, kept = tc.sweep_snapshots(self.root, now=NOW, live=live, measure=lambda path: 7)
        self.assertEqual([name for name, _ in removed], ["bbbb-p12-00000002", "cccc-p13-00000003"])
        self.assertEqual(dict(kept), {"aaaa-p11-00000001": "its maker is running", "eeee-p15-00000005": "changed 1 minutes ago",
                                      "dddd-p14-00000004": "a live process or container uses it"})
        self.assertFalse((self.root / "bbbb-p12-00000002").exists())
        self.assertTrue((self.root / "aaaa-p11-00000001/kit/runtime/x.py").is_file())
        self.assertEqual(tc.sweep_snapshots(self.root / "absent", now=NOW, live=live), ([], []))


class HostedFolderTests(Case):
    def test_the_pass_takes_an_ended_workers_folder_from_the_state_folder_and_keeps_its_transcript(self):
        """A hosted worker's folder lives under the kit's state folder, by the rules it had in the temporary folder."""
        hosted = self.root.parent / "state/hosted"
        def turn(name, pid):
            made = hosted / name
            (made / ".claude/projects/p").mkdir(parents=True)
            (made / ".claude/projects/p/a.jsonl").write_text("{}")
            (made / tc.MARKER).write_text(json.dumps(dict(pid=pid, started=BEGUN, made=0)))
            for entry in [*made.iterdir(), made]:
                os.utime(entry, (time.time() - 3600,) * 2)
        turn("process-hosted-ended", 12)
        turn("process-hosted-running", 11)
        (hosted / "not-ours").mkdir()
        cfg = {"witness": str(self.root.parent / "state/witness.json")}
        with patch.object(tc, "processes", return_value={11: (BEGUN, "python hosted_worker.py worker")}), \
                patch.object(tc, "containers", return_value=(set(), "", {})), patch.object(tc, "sweep_containers", return_value=[]):
            result = tc.sweep(cfg, {}, root=self.root, hosted=hosted)
            absent = tc.sweep(cfg, {}, root=self.root, hosted=hosted / "absent")
        self.assertEqual([name for name, _ in result["folders"]], ["process-hosted-ended"])
        self.assertEqual(result["kept"], [("process-hosted-running", "its maker is running")])
        self.assertEqual(sorted(path.name for path in hosted.iterdir()), ["not-ours", "process-hosted-running"])
        self.assertEqual(len(list(self.archive.rglob("*.jsonl"))), 1)
        self.assertEqual((absent["folders"], absent["kept"]), ([], []))


class TurnRecordTests(Case):
    def test_only_day_files_older_than_the_retention_are_removed(self):
        folder = self.root / "hosted-turns"
        folder.mkdir()
        for name in ("2026-12-19.jsonl", "2025-11-01.jsonl", "2025-12-19.jsonl", "notes.txt", "2024-13-45.jsonl"):
            (folder / name).write_text("{}\n")
        now = 1797681600  # 2026-12-19 12:00 UTC
        self.assertEqual(tc.sweep_turn_records(folder, now=now, dry=True), ["2025-11-01.jsonl"])
        self.assertEqual(len(list(folder.iterdir())), 5)
        self.assertEqual(tc.sweep_turn_records(folder, now=now), ["2025-11-01.jsonl"])
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["2024-13-45.jsonl", "2025-12-19.jsonl", "2026-12-19.jsonl", "notes.txt"])
        self.assertEqual(tc.sweep_turn_records(self.root / "absent", now=now), [])

    def test_a_pass_prunes_the_records_it_is_given(self):
        folder = self.root / "hosted-turns"
        folder.mkdir()
        (folder / "2020-01-01.jsonl").write_text("{}\n")
        cfg = {"witness": str(self.root.parent / "state/witness.json")}
        with patch.object(tc, "processes", return_value={}), patch.object(tc, "containers", return_value=(set(), "", {})), \
                patch.object(tc, "sweep_containers", return_value=[]):
            tc.sweep(cfg, {}, root=self.root, records=folder)
        self.assertEqual(list(folder.iterdir()), [])


class OwnershipTests(Case):
    def test_new_temporary_folders_carry_our_prefix_and_their_maker_and_nothing_is_written_beside_them(self):
        plain = getattr(tempfile.mkdtemp, "plain", tempfile.mkdtemp)
        self.addCleanup(setattr, tempfile, "mkdtemp", tempfile.mkdtemp)
        tempfile.mkdtemp = plain
        with patch.object(tempfile, "tempdir", str(self.root)):
            tc.mark_new_folders()
            marked = tempfile.mkdtemp
            tc.mark_new_folders()
            self.assertIs(tempfile.mkdtemp, marked)
            mine = f"p{os.getpid()}-"
            with tempfile.TemporaryDirectory() as unnamed, tempfile.TemporaryDirectory(prefix="process-build-") as named, \
                    tempfile.TemporaryDirectory(prefix="other-") as foreign, tempfile.TemporaryDirectory(dir=self.root.parent) as placed:
                self.assertTrue(Path(unnamed).name.startswith("process-scratch-" + mine))
                self.assertTrue(Path(named).name.startswith("process-build-" + mine))
                self.assertEqual((os.listdir(unnamed), sorted(os.listdir(self.root))), ([], sorted(Path(each).name for each in (unnamed, named, foreign))))
                self.assertTrue(Path(foreign).name.startswith("other-") and mine not in Path(foreign).name)
                self.assertFalse(Path(placed).name.startswith("process-"))
                info, live = Path(named).lstat(), {os.getpid(): (BEGUN, "python")}
                self.assertEqual([tc.maker_runs(Path(each), info, live) for each in (named, foreign)], [True, None])
                self.assertIs(tc.maker_runs(Path(named), info, {}), False)
                # a folder whose layout is ours holds the record itself
                with patch.object(tc, "started", return_value=BEGUN):
                    tc.claim(foreign)
                self.assertEqual(json.loads((Path(foreign) / tc.MARKER).read_text())["pid"], os.getpid())
                self.assertEqual([tc.maker_runs(Path(foreign), info, each) for each in (live, {os.getpid(): (LATER, "python")}, {})], [True, False, False])
            self.assertEqual(os.listdir(self.root), [])

    def test_a_stop_signal_leaves_through_the_exit_that_removes_the_folder(self):
        # An earlier test may have left the signal held back; here it must arrive.
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM}))
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        before = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(SystemExit) as stopped, patch.object(tc.subprocess, "run", return_value=SimpleNamespace(stdout="")):
            with tempfile.TemporaryDirectory(dir=self.root) as folder, tc.ending_on_signals():
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
        self.assertEqual(stopped.exception.code, 128 + signal.SIGTERM)
        self.assertFalse(os.path.exists(folder))
        self.assertIs(signal.getsignal(signal.SIGTERM), before)


class StateTests(Case):
    def area(self, ident, *, age=3600, packs=(), verified=()):
        area = self.root / ("p-" + ident)
        (area / "checkout/src").mkdir(parents=True)
        (area / "outbox").mkdir()
        (area / "grant").mkdir()
        (area / "outbox/settle.json").write_text("{}")
        for head in packs:
            (area / "outbox" / (head + ".pack")).write_text("pack")
        for head in verified:
            (area / ("verified-" + head + ".git")).mkdir()
        os.utime(area, (NOW - age, NOW - age))
        return area

    def test_a_finished_turn_loses_its_working_tree_and_read_packs_and_keeps_its_records(self):
        ids = {name: (letter * 64) for name, letter in dict(done="a", fresh="b", open="c", cut="d", needed="e", unknown="f", stale="9", used="8").items()}
        for name, ident in ids.items():
            self.area(ident, age=2 * 86400 if name == "stale" else 3600, packs=("h1", "h2", "h3"), verified=("h1",))
        settled = dict(status="settled", disposition="approved", settledAt=NOW - 3600, head="h2")
        state = dict(tasks={"5": dict(interruptedWorker=ids["needed"], active=None)}, actions={
            ids["done"]: settled, ids["fresh"]: dict(settled, settledAt=NOW - 60), ids["open"]: dict(status="acknowledged"),
            ids["cut"]: dict(settled, disposition="interrupted", settledAt=NOW - 6 * 86400), ids["needed"]: settled, ids["used"]: settled})
        mounts = str(self.root / ("p-" + ids["used"])) + "/checkout"
        would = tc.sweep_turns(self.root, "p-", state, now=NOW, dry=True, mounts=mounts, measure=lambda path: 3)
        self.assertEqual(would, [(ids["stale"], 12), (ids["done"], 9)])
        self.assertTrue((self.root / ("p-" + ids["done"]) / "checkout").exists())
        self.assertEqual(tc.sweep_turns(self.root, "p-", state, now=NOW, mounts=mounts, measure=lambda path: 3), would)
        done = self.root / ("p-" + ids["done"])
        # the pack of the delivered head not yet read into verified commits stays, with the grant and the signed reports
        self.assertEqual(sorted(str(path.relative_to(done)) for path in done.rglob("*")),
                         ["grant", "outbox", "outbox/h2.pack", "outbox/settle.json", "verified-h1.git"])
        for name in ("fresh", "open", "cut", "needed", "unknown", "used"):
            self.assertTrue((self.root / ("p-" + ids[name]) / "checkout/src").is_dir(), name)
        self.assertEqual(tc.sweep_turns(self.root, "p-", state, now=NOW, measure=lambda path: 3), [(ids["used"], 9)])
        self.assertEqual(tc.sweep_turns(self.root / "absent", "p-", state), [])

    def test_a_turn_that_delivered_no_head_keeps_its_tree_until_its_commits_were_looked_at(self):
        ident = "7" * 64
        area = self.area(ident)
        turn = dict(id=ident, issue=5, stage="development", status="settled", disposition="referred-to-owner", settledAt=NOW - 3600)
        state = dict(tasks={"5": dict(active=None)}, actions={ident: turn}, stages={"5/development": [ident]})
        self.assertEqual(tc.sweep_turns(self.root, "p-", state, now=NOW, measure=lambda path: 3), [])
        self.assertTrue((area / "checkout/src").is_dir(), "its commits are neither delivered nor kept yet")
        turn["workChecked"] = True
        self.assertEqual(tc.sweep_turns(self.root, "p-", state, now=NOW, measure=lambda path: 3), [(ident, 3)])
        self.assertFalse((area / "checkout").exists())

    def test_a_turn_that_left_commits_nobody_has_keeps_its_tree_for_a_week(self):
        start, other = "1" * 40, "2" * 40
        rows = dict(same=("3" * 64, "ref: refs/heads/issue-5\n", start, 3600), moved=("4" * 64, "ref: refs/heads/issue-5\n", other, 3600),
                    packed=("5" * 64, "ref: refs/heads/packed\n", None, 3600), detached=("6" * 64, other + "\n", None, 3600),
                    week=("a" * 64, "ref: refs/heads/issue-5\n", other, 8 * 86400))
        actions = {}
        for name, (ident, head, branch, age) in rows.items():
            store = self.area(ident, age=age) / "checkout/.git"
            (store / "refs/heads").mkdir(parents=True)
            (store / "HEAD").write_text(head)
            if branch:
                (store / "refs/heads/issue-5").write_text(branch + "\n")
            (store / "packed-refs").write_text("# pack-refs with: peeled\n" + start + " refs/heads/packed\n")
            actions[ident] = dict(id=ident, issue=5, stage="development", status="settled", disposition="referred-to-owner",
                                  repairPr=9, inputHead=start, settledAt=NOW - age)
        state = dict(tasks={}, actions=actions)
        removed = [ident for ident, _ in tc.sweep_turns(self.root, "p-", state, now=NOW, measure=lambda path: 3)]
        self.assertEqual(removed, sorted(rows[name][0] for name in ("same", "packed", "week")))
        for name in ("moved", "detached"):
            self.assertTrue((self.root / ("p-" + rows[name][0]) / "checkout/.git/HEAD").is_file(), name)
        # once its commits were looked at and kept, or it delivered a head, the tree goes like any other
        actions[rows["moved"][0]]["workChecked"] = True
        actions[rows["detached"][0]]["head"] = other
        self.assertEqual(len(tc.sweep_turns(self.root, "p-", state, now=NOW, measure=lambda path: 3)), 2)

    def containers(self, rows):
        def at(age):
            return "0001-01-01T00:00:00Z" if age is None else time.strftime("%Y-%m-%dT%H:%M:%S.000000000Z", time.gmtime(NOW - age))
        listing = "@@process-row@@".join("\t".join((name, status, labels, at(made) + " " + at(ended), "".join(mount + "\n" for mount in mounts)))
                                         for name, status, labels, made, ended, mounts in rows)
        calls = []
        def run(argv, **more):
            calls.append(argv[1:])
            out = {"ps": " ".join(row[0] for row in rows), "inspect": listing, "volume": "v1\n" if argv[2] == "ls" else ""}.get(argv[1], "")
            return SimpleNamespace(returncode=0, stdout=out)
        return run, calls

    def test_only_exited_containers_and_volumes_of_this_broker_are_removed(self):
        workers = self.root.parent / "state/workers"
        build = str(self.root / "process-build-x/tree")
        kit, mine, theirs = '{"process.kit":"1"}', '{"process.kit":"1","process.worker.project":"o/r"}', '{"process.kit":"1","process.project":"other/project"}'
        day, pass_, minute = 86400, 11 * 60, 60
        run, calls = self.containers((
            ("c-run", "running", kit, day, None, [str(self.root / "process-hosted-live")]),
            ("c-label", "exited", kit, day, 31 * 60, []),
            ("c-label-new", "exited", kit, day, 29 * 60, []),
            ("c-build", "exited", "{}", day, pass_, ["/private" + build if build.startswith("/var/") else build]),
            ("c-turn", "exited", "null", day, pass_, [str(workers / "p-aaa/checkout")]),
            ("c-turn-new", "exited", "null", day, minute, [str(workers / "p-bbb/checkout")]),
            ("c-made", "created", kit, 2 * minute, None, [str(workers / "p-ccc/checkout")]),
            ("c-made-old", "created", kit, 31 * 60, None, [str(workers / "p-ddd/checkout")]),
            ("c-mine", "exited", mine, day, pass_, ["/elsewhere/checkout"]),
            ("c-test-run", "exited", kit, day, day, ["/private/tmp/run/pt-abc/process-scratch-p7-x/checkout"]),
            ("c-theirs", "exited", theirs, day, day, []),
            ("c-sql", "exited", '{"multipli.fixture":"repos"}', day, day, ["/Users/x/data"]),
            ("c-other", "exited", "{}", day, day, [str(self.root / "multipli-local-web-state-1")])))
        with patch.object(tc.shutil, "which", return_value="docker"):
            running, mounts, exited = tc.containers(run=run)
            self.assertEqual((running, "process-hosted-live" in mounts, len(exited)), ({"c-run"}, True, 12))
            del calls[:]
            ours = ["c-build", "c-label", "c-made-old", "c-mine", "c-turn"]
            self.assertEqual(tc.sweep_containers([self.root, workers], project="o/r", dry=True, docker=(running, mounts, exited), run=run, now=NOW),
                             ours + ["v1"])
            self.assertEqual([call[0] for call in calls], ["volume"])
            tc.sweep_containers([self.root, workers], project="o/r", docker=(running, mounts, exited), run=run, now=NOW)
            self.assertIn(["rm", "-v", *ours], calls)
            self.assertIn(["volume", "rm", "v1"], calls)
            # only an unused volume that names this broker's project is asked for
            self.assertEqual(calls[-2], ["volume", "ls", "-q", "--filter", "dangling=true", "--filter", "label=process.kit=1",
                                         "--filter", "label=process.project=o/r"])
            del calls[:]
            # a sweep that knows no project takes no volume, and no container that only names one
            self.assertEqual(tc.sweep_containers([self.root, workers], docker=(running, mounts, exited), run=run, now=NOW),
                             ["c-build", "c-label", "c-made-old", "c-turn"])
            self.assertEqual([call[0] for call in calls], ["rm"])

    def test_the_broker_sweeps_at_start_and_every_ten_minutes_and_logs_only_what_it_removed(self):
        clock, passes = [100.0], []
        result = dict(folders=[("process-hosted-a", 1048576), ("process-build-b", 524288)], kept=[], turns=[("t", 524288)], containers=["c1"])
        def run(cfg, state):
            passes.append(state)
            return result if len(passes) == 1 else dict(folders=[], kept=[("x", "why")], turns=[], containers=[])
        home = self.root.parent / "home/.process"
        (home / "state").mkdir(parents=True)
        cfg = dict(witness=str(home / "state/projects/p/head"))
        sweeper = tc.Sweeper(cfg, SimpleNamespace(read=lambda: ("tip", "state")), clock=lambda: clock[0], run=run)
        with patch.object(tc, "installed_home", return_value=home), patch("sys.stderr") as log:
            for moment in (100.0, 101.0, 699.0, 700.0, 1299.0):
                clock[0] = moment
                sweeper.poll()
                sweeper.close()
            written = "".join(call.args[0] for call in log.write.call_args_list)
        self.assertEqual(passes, ["state", "state"])
        self.assertEqual(written, "Cleaned 3 folders (2.0 GB) and 1 exited worker containers or volumes\n")
        self.assertIsNone(tc.summary(dict(folders=[], kept=[], turns=[], containers=[])))
        # a pass that fails says so and the broker goes on
        sweeper = tc.Sweeper(cfg, SimpleNamespace(read=lambda: 1 / 0), clock=lambda: 0.0, run=run)
        with patch.object(tc, "installed_home", return_value=home), patch("sys.stderr") as log:
            sweeper.poll()
            sweeper.close()
        self.assertIn("Cleanup pending: ZeroDivisionError", "".join(call.args[0] for call in log.write.call_args_list))
        # a rehearsal or test broker, whose state is outside the account's process home, never sweeps
        del passes[:]
        sweeper = tc.Sweeper(dict(witness="/private/tmp/rehearsal/home/.process/state/projects/p/head"), SimpleNamespace(read=lambda: ("tip", "state")),
                             clock=lambda: 0.0, run=run)
        with patch.object(tc, "installed_home", return_value=home):
            sweeper.poll()
            sweeper.close()
        self.assertEqual(passes, [])


if __name__ == "__main__":
    unittest.main()
