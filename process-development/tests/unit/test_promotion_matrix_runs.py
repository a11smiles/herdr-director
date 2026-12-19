"""promotion_matrix: executor selection, mounts, container runs and evidence archives."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import promotion_matrix as pm
from kit.runtime.dispatch import Refused

BASE, HEAD, DIGEST = "b" * 40, "a" * 40, "sha256:" + "f" * 64
TRAIN = dict(pr=17, head=HEAD, base=BASE)
EVIDENCE = (f"# QA matrix evidence\n\nPR 17 at head {HEAD}.\nMatrix from base {BASE}.\n\n"
            "## unit\n- Command: make unit\n- Result: PASS\n")


def archive(data):
    return hashlib.sha256(data).hexdigest()


def package(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE if data is None else tarfile.REGTYPE
            info.size = 0 if data is None else len(data)
            tar.addfile(info, io.BytesIO(data or b""))
    return stream.getvalue()


class ExecutorSelectionTests(unittest.TestCase):
    def test_a_registered_native_executor_needs_an_exact_image_digest_and_an_unquoted_mount_path(self):
        self.assertEqual(pm.matrix_image(dict(workerImage="worker")), "worker")
        self.assertEqual(pm.matrix_image(dict(workerImage="w", matrixExecutor=dict(kind="macos", image=DIGEST))), DIGEST)
        for name, executor in (("not a mapping", "macos"), ("other kind", dict(kind="linux", image=DIGEST)),
                               ("no digest", dict(kind="macos", image="latest")), ("short", dict(kind="macos", image="sha256:ab")),
                               ("not text", dict(kind="macos", image=5))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "invalid registered macOS matrix image"):
                pm.matrix_image(dict(workerImage="w", matrixExecutor=executor))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "file"
            path.write_text("x")
            self.assertEqual(pm.mount(path, "/t", True), f"type=bind,source={path.resolve()},target=/t,readonly")
            self.assertTrue(pm.mount(path, "/t", False).endswith("target=/t"))
            for bad in (",", '"', "\n", "\r"):
                unsafe = Path(folder) / f"a{bad}b"
                unsafe.write_text("x")
                with self.subTest(repr(bad)), self.assertRaisesRegex(Refused, "invalid promotion worker mount"):
                    pm.mount(unsafe, "/t", True)


class SnapshotRunTests(unittest.TestCase):
    def setUp(self):
        self.policy = dict(matrix=[dict(id="unit", command=["make", "unit"]), dict(id="codeql", command=["gh", "pr", "checks", "<pr number>"])])
        self.runs = []
        self.result = (0, b"container log")
        self.tar = package([("evidence.md", EVIDENCE.encode()), ("unit.log", b"ok"), ("sub", None)])
        stacks = (patch.object(pm, "git", side_effect=lambda *a: json.dumps(self.policy)),
                  patch.object(pm.subprocess, "run", side_effect=self.bundle),
                  patch.object(pm, "worker_argv", side_effect=lambda image, command, matrix=False: ["docker", "run", image]),
                  patch.object(pm, "export_worker_payload", side_effect=lambda src, dest: (Path(dest).mkdir(), Path(dest))[1]),
                  patch.object(pm, "run_container", side_effect=self.container))
        for stack in stacks:
            stack.start()
            self.addCleanup(stack.stop)

    def bundle(self, argv, **kwargs):
        Path(argv[argv.index("create") + 1]).touch()

    def container(self, argv, image, command, *, wait_timeout):
        self.runs.append(command)
        target = next(a for a in argv if "target=/result.tar" in a)
        Path(target.split("source=")[1].split(",")[0]).write_bytes(self.tar)
        return self.result

    def snapshot(self, binding=None, train=TRAIN, image="worker", rows=("unit",), **options):
        return pm.snapshot_matrix(binding or dict(branch="main", slug="o/r"), ".", train, image, list(rows), archive, **options)

    def test_a_measured_container_run_returns_archived_evidence_for_exactly_the_selected_rows(self):
        found = self.snapshot()
        self.assertEqual((found["pr"], found["base"], found["head"], found["rows"], found["exit"]), (17, BASE, HEAD, {"unit": "PASS"}, 0))
        self.assertEqual(found["files"]["evidence.md"], archive(EVIDENCE.encode()))
        self.assertEqual(found["log"], archive(b"container log"))
        self.assertEqual(self.runs[-1][-2:], ["train", "unit"])
        self.assertEqual(self.runs[-1][4:6], ["refs/remotes/origin/main", "refs/pull/17/head"])
        text = EVIDENCE.replace(f"PR 17 at head {HEAD}.\nMatrix from base {BASE}.", f"Commit {BASE}.")
        self.tar = package([("evidence.md", text.encode())])
        baseline = self.snapshot(baseline=True)
        self.assertEqual((baseline["head"], baseline["rows"], self.runs[-1][-2]), (BASE, {"unit": "PASS"}, "baseline"))
        self.tar = package([("evidence.md", EVIDENCE.replace(HEAD, "c" * 40).encode())])
        probe = self.snapshot(prefix="c" * 40)
        self.assertEqual((probe["head"], self.runs[-1][-2]), ("c" * 40, "probe"))

    def test_unusable_runs_and_unselectable_requests_are_refused_before_any_evidence_is_accepted(self):
        native = dict(branch="main", slug="o/r", matrixExecutor=dict(kind="macos", image=DIGEST))
        with self.assertRaisesRegex(Refused, "registered native matrix image"):
            self.snapshot(native, image="other")
        with self.assertRaisesRegex(Refused, "commissioned isolated executor"):
            self.snapshot(dict(native, slug=""), image=DIGEST)
        for options, rows in ((dict(baseline=True, prefix="c" * 40), ["unit"]), (dict(prefix="c" * 40), ["unit", "codeql"])):
            with self.subTest(options), self.assertRaisesRegex(Refused, "exactly one matrix row"):
                self.snapshot(rows=rows, **options)
        with self.assertRaisesRegex(Refused, "require the actual PR head"):
            self.snapshot(rows=["codeql"], prefix="c" * 40)
        receipt = lambda output: dict(pr=17, base=BASE, head=HEAD, exit=0, output=output)
        with patch.object(pm, "scanning_receipt", return_value=receipt("Analyze (python)\tfail\t1m\n")), \
                self.assertRaisesRegex(Refused, "hosted scanning checks at " + HEAD):
            self.snapshot(rows=["codeql"])
        self.assertEqual(self.runs, [])
        self.result = (7, b"boom")
        with self.assertRaisesRegex(Refused, r"could not measure the train \(exit 7, log " + archive(b"boom") + r"\): boom$"):
            self.snapshot()
        self.result = (0, b"")
        self.tar = package([("evidence.md", EVIDENCE.replace("- Result: PASS", "- Result: PASS\n- Result: FAIL").encode())])
        with self.assertRaisesRegex(Refused, "one `- Result"):
            self.snapshot()
        self.tar = package([("evidence.md", EVIDENCE.replace(BASE, "c" * 40).encode())])
        with self.assertRaisesRegex(Refused, "does not cover the expected PR, base, head and rows"):
            self.snapshot()


class EvidenceArchiveTests(unittest.TestCase):
    def test_only_regular_unique_relative_files_enter_the_archive_and_the_report_is_required(self):
        def read(files):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "result.tar"
                path.write_bytes(package(files))
                return pm.archive_evidence(path, archive)
        stored, text = read([(".", None), ("./evidence.md", b"report"), ("dir", None), ("dir/a.log", b"a")])
        self.assertEqual((text, sorted(stored)), ("report", ["dir/a.log", "evidence.md"]))
        for name, files, message in (("no report", [("a.log", b"a")], "result is missing"),
                                     ("absolute", [("/etc/x", b"x")], "invalid promotion evidence path"),
                                     ("duplicate", [("evidence.md", b"1"), ("evidence.md", b"2")], "invalid promotion evidence path"),
                                     ("dotted", [("a/./b", b"x")], "invalid promotion evidence path")):
            with self.subTest(name), self.assertRaisesRegex(Refused, message):
                read(files)
