import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock,patch

from kit.runtime.dispatch import Refused
from kit.runtime.promotion_matrix import START, archive_evidence, measured_rows, snapshot_matrix


class PromotionEvidenceTests(unittest.TestCase):
    def test_an_uncommissioned_native_matrix_never_runs_in_the_linux_container(self):
        with self.subTest("uncommissioned executor"):
            binding = dict(branch="main", matrixExecutor={"kind":"macos","image":"sha256:"+"a"*64})
            train = dict(pr=17, head="b"*40, base="c"*40)
            with patch("kit.runtime.promotion_matrix.run_container") as linux:
                with self.assertRaisesRegex(Refused, "commissioned isolated executor"):
                    snapshot_matrix(binding, ".", train, binding["matrixExecutor"]["image"], ["gate"], None)
                linux.assert_not_called()
        with self.subTest("startup failure keeps the worker log"):
            image = "sha256:" + "f" * 64
            binding = dict(branch="main", slug="example/repo", matrixExecutor=dict(kind="macos", image=image))
            train = dict(pr=17, head="a" * 40, base="b" * 40)
            archive = Mock(return_value="archived-log")
            def create_bundle(argv, **kwargs):
                Path(argv[argv.index("create") + 1]).touch()
            with patch("kit.runtime.promotion_matrix.git", return_value="{}"), \
                    patch("kit.runtime.promotion_matrix.subprocess.run", side_effect=create_bundle), \
                    patch("kit.runtime.promotion_matrix.run_native_matrix", return_value=(1, b"startup failed")), \
                    self.assertRaisesRegex(Refused, "exit 1, log archived-log"):
                snapshot_matrix(binding, ".", train, image, ["gate"], archive)
            archive.assert_called_once_with(b"startup failed")

    def test_native_image_copy_can_span_multiple_windows_while_bytes_arrive(self):
        from kit.runtime.promotion_matrix import copy_native_archive
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "archive"
            process = Mock()
            def wait(timeout):
                if not destination.exists():
                    destination.write_bytes(b"archive in transit")
                    raise subprocess.TimeoutExpired("docker cp", timeout)
                return 0
            process.wait.side_effect = wait
            created = subprocess.CompletedProcess([], 0, "a" * 64, "")
            with patch("kit.runtime.promotion_matrix.subprocess.run", return_value=created), \
                    patch("kit.runtime.promotion_matrix.subprocess.Popen") as launch:
                launch.return_value.__enter__.return_value = process
                copy_native_archive("sha256:" + "1" * 64, destination)
            self.assertEqual(process.wait.call_count, 2)

    def test_stalled_native_image_copy_releases_its_container(self):
        from kit.runtime.promotion_matrix import copy_native_archive
        with tempfile.TemporaryDirectory() as directory:
            process = Mock()
            process.wait.side_effect = subprocess.TimeoutExpired("docker cp", 600)
            created = subprocess.CompletedProcess([], 0, "a" * 64, "")
            with patch("kit.runtime.promotion_matrix.subprocess.run", return_value=created) as docker, \
                    patch("kit.runtime.promotion_matrix.subprocess.Popen") as launch, \
                    self.assertRaisesRegex(Refused, "stalled"):
                launch.return_value.__enter__.return_value = process
                copy_native_archive("sha256:" + "1" * 64, Path(directory) / "archive")
            process.kill.assert_called_once()
            self.assertEqual(docker.call_args.args[0][:2], ["docker", "rm"])

    def test_admitted_package_manager_creates_its_operation_lock_in_the_private_job(self):
        import os
        import runpy
        from kit.runtime.promotion_matrix import native_matrix_exec
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            real = runpy.run_path(str(Path(__file__).resolve().parents[2] / "kit/scripts/test_slot.py"))
            real.update(LOCK_DIR=str(root), open_folder=lambda _: os.open(root, os.O_RDONLY),
                        native_info=lambda: None, inside_a_held_slot=lambda *args: True)
            cache = root / "inputs"
            for name in ("store", "cache"):
                (cache / name).mkdir(parents=True)
            job = root / "job"
            (job / "tools").mkdir(parents=True)
            developer = root / "CommandLineTools"
            git = developer / "usr/bin/git"
            git.parent.mkdir(parents=True)
            git.touch(mode=0o755)
            def selected(command, **kwargs):
                return str(developer if command[0] == "/usr/bin/xcode-select" else root)
            with patch("kit.runtime.promotion_matrix.runpy.run_path", return_value=real), \
                    patch("kit.runtime.promotion_matrix.commissioned_dependencies", return_value=cache), \
                    patch("kit.runtime.promotion_matrix.subprocess.run"), \
                    patch("kit.runtime.promotion_matrix.subprocess.check_output", side_effect=selected), \
                    patch.dict(os.environ, {"TEST_SLOT_HELD":"slot-1", "DOCKER_HOST":"protected"}, clear=True), \
                    patch("os.chdir"), patch("os.execve") as launch:
                native_matrix_exec(job, ("example/app","sha256:" + "a" * 64), [])
            environment = launch.call_args.args[2]
            self.assertEqual(environment["DEVELOPER_DIR"], str(developer))
            self.assertEqual((job / "tools/git").resolve(), git)
            self.assertEqual(environment["XDG_RUNTIME_DIR"], str(job / "exectmp"))
            self.assertNotIn("DOCKER_HOST", environment)

    def test_first_matrix_use_installs_inputs_from_its_exact_image_once(self):
        from kit.runtime.promotion_matrix import commissioned_dependencies
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"HOME": directory}):
            image = "sha256:" + "3" * 64
            def supply(identity, destination):
                self.assertEqual(identity, image)
                with tarfile.open(destination, "w:gz") as source:
                    for name in ("nuget/pkg", "wheels/parser", "cache/index", "store/content"):
                        entry = tarfile.TarInfo(name)
                        entry.size = 2
                        source.addfile(entry, io.BytesIO(b"ok"))
            with patch("kit.runtime.promotion_matrix.copy_native_archive", side_effect=supply) as fetch:
                cache = commissioned_dependencies("example/app", image)
                self.assertEqual((cache / "nuget/pkg").read_bytes(), b"ok")
                self.assertEqual(commissioned_dependencies("example/app", image), cache)
                fetch.assert_called_once()

    def test_incomplete_native_inputs_leave_no_published_installation(self):
        from kit.runtime.promotion_matrix import commissioned_dependencies
        image = "sha256:" + "4" * 64
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"HOME": directory}):
            def incomplete(identity, destination):
                with tarfile.open(destination, "w:gz") as package:
                    file = tarfile.TarInfo("cache/index")
                    file.size = 1
                    package.addfile(file, io.BytesIO(b"x"))
            with patch("kit.runtime.promotion_matrix.copy_native_archive", side_effect=incomplete), \
                    self.assertRaisesRegex(Refused, "commissioned isolated executor"):
                commissioned_dependencies("example/app", image)
            self.assertFalse(any(Path(directory).rglob(image[7:])))

    def test_native_measurement_requires_dependencies_for_the_project_and_image(self):
        from kit.runtime.promotion_matrix import commissioned_dependencies
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"HOME": directory}):
            image = "sha256:" + "1" * 64
            project = "example/app"
            root = Path(directory).resolve() / ".process/state/projects" / hashlib.sha256(project.encode()).hexdigest()
            cache = root / "matrix-dependencies" / image[7:]
            for folder in ("store", "cache", "nuget", "wheels"):
                (cache / folder).mkdir(parents=True)
            self.assertEqual(commissioned_dependencies(project, image), cache)
            with patch("kit.runtime.promotion_matrix.copy_native_archive",
                       side_effect=Refused("no commissioned isolated executor image")) as missing:
                for slug, identity in ((project, "sha256:" + "2" * 64), ("example/other", image)):
                    with self.assertRaisesRegex(Refused, "commissioned isolated executor"):
                        commissioned_dependencies(slug, identity)
                self.assertEqual(missing.call_count, 2)

    def test_native_matrix_requires_the_host_issued_runner_record_before_starting(self):
        from kit.runtime.promotion_matrix import native_matrix_exec
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True), \
                patch("os.execve") as execute:
            with self.assertRaisesRegex(Refused, "issued test slot"):
                native_matrix_exec(Path(directory), (), [])
            execute.assert_not_called()

    def test_tool_folders_follow_the_prefixes_this_machine_has_on_mac_and_linux_layouts(self):
        from kit.runtime import promotion_matrix as matrix
        layouts = {"apple silicon": ({"/opt/homebrew/Cellar"}, ["/opt/homebrew/bin"], "/usr/local/share/dotnet"),
                   "intel": ({"/usr/local/Cellar", "/usr/local/share/dotnet"}, ["/usr/local/bin"], "/usr/local/share/dotnet"),
                   "linux": ({"/usr/share/dotnet"}, [], "/usr/share/dotnet")}
        for name, (present, brews, dotnet) in layouts.items():
            with self.subTest(layout=name), patch("os.path.isdir", side_effect=lambda path: path in present):
                self.assertEqual(matrix.package_prefixes(), [folder[:-len("/Cellar")] for folder in present if folder.endswith("/Cellar")])
                self.assertEqual(matrix.dotnet_root(), dotnet)
                found = matrix.tool_path("/job/tools").split(":")
                self.assertEqual(found, ["/job/tools", *brews, dotnet, "/usr/bin", "/bin", "/usr/sbin"])
                self.assertEqual(("/opt/homebrew/bin" in matrix.tool_path()), "/opt/homebrew/Cellar" in present)
                profile = matrix.native_sandbox(Path("/j"), Path("/s"), Path("/x"), ())[2]
                self.assertEqual("/opt/homebrew/lib" in profile, "/opt/homebrew/Cellar" in present)
                self.assertEqual("openssl[.]cnf" in profile, bool(brews))

    def test_native_matrix_can_read_only_its_issued_slot_and_write_only_inside_job(self):
        from kit.runtime.promotion_matrix import native_sandbox, run_native_matrix
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            job = root / "job"
            job.mkdir()
            kit = job / "process"
            kit.mkdir()
            bundle = job / "input.bundle"
            slot = root / "0.runner"
            secret = root / "private"
            script = kit / "script"
            for path in (bundle, slot, secret, script):
                path.write_text("unchanged")
            command = native_sandbox(job, slot, root / "xcrun_db", ())
            if sys.platform != "darwin":
                with self.assertRaisesRegex(Refused, "requires macOS"):
                    run_native_matrix(job, root, {}, [])
                self.assertEqual(command[:2], ["/usr/bin/sandbox-exec", "-p"])
                self.assertIn("(deny default)", command[2])
                return
            for path, action, allowed in (
                (slot, "cat", True), (slot, "touch", False),
                (secret, "cat", False), (bundle, "touch", False),
                (script, "touch", False), (job / "output", "touch", True),
            ):
                with self.subTest(path=path.name, action=action):
                    tool = "/bin/cat" if action == "cat" else "/usr/bin/touch"
                    result = subprocess.run([*command, tool, path], capture_output=True)
                    self.assertEqual(result.returncode == 0, allowed, result.stderr)

    def test_native_fixture_probe_uses_the_base_lease_and_measures_the_pull_head(self):
        import os
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "source"
            project = repo / ".process/project"
            project.mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()

            def commit(message):
                git("add", ".")
                git("-c", "user.name=fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", message)
                return git("rev-parse", "HEAD")

            git("init", "-qb", "main", "--template=")
            lease = project / "test-environment"
            lease.write_text(
                '#!/bin/sh\nset -eu\n[ "$1" = daily-merge ] && [ "$2" = --task ] && [ "$3" = 8 ] || exit 2\n'
                'shift 3\nexport TEST_PRIVATE_POOL=leased\n"$@"\n'
                'git -C "$(dirname "$0")" rev-parse HEAD > "$PROCESS_MATRIX_JOB_ROOT/released"\n'
                'exit "$TEST_RELEASE_EXIT"\n')
            lease.chmod(0o755)
            (project / "fixture.py").write_text(
                'import json, os, sys\nfrom pathlib import Path\n'
                'assert os.environ["TEST_PRIVATE_POOL"] == "leased"\n'
                'if sys.argv[1] == "provision":\n'
                '    out = Path(sys.argv[sys.argv.index("--output") + 1])\n'
                '    out.mkdir(mode=0o700, exist_ok=True)\n'
                '    with os.fdopen(os.open(out/"environment.json", os.O_CREAT|os.O_EXCL|os.O_WRONLY, 0o600), "w") as f:\n'
                '        json.dump({"TEST_PRIVATE_ROW": "ready"}, f)\n')
            policy = {"director": {"settings": {"memoryFloorGiB": 0}},
                      "matrix": [{"id": "sql", "command": ["sh", "check.sh"]},
                                 {"id": "version", "command": ["git", "rev-parse", "HEAD"]}],
                      "matrixFixture": {"rows": ["sql"], "projectScript": "project/fixture.py"},
                      "testEnvironment": {"supervisor": ".process/project/test-environment"}}
            (project.parent / "project.json").write_text(json.dumps(policy))
            (repo / "check.sh").write_text(
                'set -eu\n[ "$TEST_PRIVATE_ROW" = ready ]\ngit rev-parse HEAD\nexit "$TEST_ROW_EXIT"\n')
            base = commit("fixture and lease")
            lease.write_text("#!/bin/sh\nexit 73\n")
            head = commit("candidate lease must never control the supervisor")
            git("update-ref", "refs/remotes/origin/main", base)
            git("update-ref", "refs/pull/8/head", head)
            for label, mode, rows, row_exit, cleanup_exit, expected in (
                    ("passed row", "probe", ["sql"], 0, 0, 0),
                    ("failed row", "probe", ["sql"], 7, 0, 1),
                    ("failed cleanup", "probe", ["sql"], 0, 32, 2),
                    ("ordinary row", "probe", ["version"], 0, 32, 0),
                    ("base comparison", "baseline", ["sql"], 0, 0, 0),
                    ("full train", "train", ["sql", "version"], 0, 0, 0)):
                with self.subTest(label=label):
                    job = Path(tmp) / label
                    job.mkdir()
                    git("bundle", "create", str(job/"input.bundle"), "refs/remotes/origin/main", "refs/pull/8/head")
                    shutil.copytree(scripts, job/"process/scripts")
                    env = dict(os.environ, PROCESS_MATRIX_JOB_ROOT=str(job),
                               TEST_ROW_EXIT=str(row_exit), TEST_RELEASE_EXIT=str(cleanup_exit))
                    run = subprocess.run(["sh", "-c", START, "promotion", "refs/remotes/origin/main",
                                          "refs/pull/8/head", "main", base, head, "8", mode, ",".join(rows)],
                                         cwd=job, env=env, capture_output=True, text=True, timeout=45)
                    self.assertEqual(run.returncode, expected, run.stderr)
                    if "sql" in rows:
                        self.assertEqual((job/"released").read_text().strip(), base)
                    else:
                        self.assertFalse((job/"released").exists())
                    if expected == 2:
                        self.assertFalse((job/"result.tar").exists())
                        continue
                    blobs = {}
                    def archive(data):
                        digest = hashlib.sha256(data).hexdigest()
                        blobs[digest] = data
                        return digest
                    files, evidence = archive_evidence(job/"result.tar", archive)
                    results = measured_rows(evidence, dict(pr=8, base=base, head=head), rows,
                                            baseline=mode == "baseline")
                    self.assertEqual(results, {row: "FAIL" if row_exit else "PASS" for row in rows})
                    for row in rows:
                        self.assertEqual(blobs[files[row+".log"]].decode().strip(), base if mode == "baseline" else head)
                    self.assertNotIn("fixture/environment.json", files)

    def test_offline_probe_uses_the_captured_repository_at_its_installed_location(self):
        import os
        scripts = Path(__file__).resolve().parents[2]/"kit/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/"captured source"
            source.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",source,*args],text=True).strip()
            git("init","-qb","main","--template=")
            policy = source/".process/project.json"
            policy.parent.mkdir()
            (source/"check.sh").write_text(
                'set -eu\n'
                'if [ -n "${PROCESS_MATRIX_JOB_ROOT:-}" ]; then\n'
                '  cmp "$HOME/.process/scripts/qa-matrix.sh" "$PROCESS_MATRIX_JOB_ROOT/process/scripts/qa-matrix.sh"\n'
                '  printf "%s" "$HOME" > "$PROCESS_MATRIX_JOB_ROOT/observed-home"\n'
                'fi\n'
                'mkdir -p ../fixture\ntouch ../fixture/round.json\ngit rev-parse HEAD\n')
            policy.write_text(json.dumps({"matrix":[{"id":"check","command":["sh","check.sh"]},
                                                    {"id":"scan","command":["gh","pr","checks","<pr number>"]}]}))
            git("add",".")
            git("-c","user.name=fixture","-c","user.email=fixture@localhost","commit","-qm","base")
            base = git("rev-parse","HEAD")
            git("-c","user.name=fixture","-c","user.email=fixture@localhost","commit","--allow-empty","-qm","train")
            head = git("rev-parse","HEAD")
            git("update-ref","refs/remotes/origin/main",base)
            git("update-ref","refs/pull/8/head",head)
            installed = root/"process/scripts"
            shutil.copytree(scripts,installed)
            env = dict(os.environ,PROCESS_PROJECT_ROOT=str(source),TMPDIR=tmp)
            result = subprocess.run([installed/"qa-matrix.sh","--offline-probe","main",base,head,"8","check"],
                                    env=env,cwd=source,capture_output=True,text=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stderr)
            folder = root/"qa-matrix"/("pr-8-"+head)
            self.assertEqual((folder/"check.log").read_text().strip(),head)
            self.assertIn("Matrix from base "+base+".",(folder/"evidence.md").read_text())
            job = root/"isolated job"
            job.mkdir()
            git("bundle","create",str(job/"input.bundle"),"refs/remotes/origin/main","refs/pull/8/head")
            shutil.copytree(installed,job/"process/scripts")
            command = ["sh","-c",START,"promotion","refs/remotes/origin/main","refs/pull/8/head",
                       "main",base,head,"8","probe","check"]
            caller_home = root / "caller home"
            caller_home.mkdir()
            run = subprocess.run(command,cwd=job,env=dict(env,HOME=str(caller_home),PROCESS_MATRIX_JOB_ROOT=str(job)),
                                 capture_output=True,text=True,timeout=45)
            self.assertEqual(run.returncode,0,run.stderr)
            observed_home = Path((job/"observed-home").read_text())
            self.assertTrue(observed_home.resolve().is_relative_to(job.resolve()))
            self.assertEqual(list(caller_home.iterdir()), [])
            files,evidence = archive_evidence(job/"result.tar",lambda data:hashlib.sha256(data).hexdigest())
            self.assertTrue((job/"tmp/qa-matrix"/("pr-8-"+head)/"fixture/round.json").is_file())
            self.assertNotIn("fixture/round.json",files)
            self.assertEqual(measured_rows(evidence,dict(pr=8,head=head,base=base),["check"]),{"check":"PASS"})
            # Use the registered path through snapshot_matrix, including its supervisor selection.
            native = dict(kind="macos", image="sha256:" + "1" * 64)
            binding = dict(slug="example/app", branch="main", matrixExecutor=native)
            def native_result(directory, dependencies, policy, args):
                self.assertEqual(dependencies, ("example/app", native["image"]))
                self.assertEqual(args[-2:], ["probe", "check"])
                self.assertEqual(policy["matrix"][0]["id"], "check")
                shutil.copyfile(job / "result.tar", directory / "result.tar")
                return 0, b"captured worker output"
            with patch("kit.runtime.promotion_matrix.commissioned_dependencies",
                       side_effect=AssertionError("expensive preparation started outside the machine slot")), \
                    patch("kit.runtime.promotion_matrix.run_native_matrix", side_effect=native_result) as worker:
                measured = snapshot_matrix(binding,source,dict(pr=8,base=base,head=head),native["image"],
                                           ["check"],lambda data:hashlib.sha256(data).hexdigest(),prefix=head)
                self.assertEqual(measured["rows"], {"check":"PASS"})
                worker.assert_called_once()
            scan_output = "Analyze (python)\tpass\t2s\n"
            captured = root/"process-scanning.json"
            captured.write_text(json.dumps(dict(pr=8,base=base,head=head,exit=0,output=scan_output)))
            for label,expected in (("matching",0),("moved",2)):
                scratch = root/label
                scratch.mkdir()
                if label == "moved":
                    captured.write_text(json.dumps(dict(pr=8,base=head,head=head,exit=0,output=scan_output)))
                result = subprocess.run([installed/"qa-matrix.sh","--offline-probe","main",base,head,"8","scan"],
                                        env=dict(env,TMPDIR=str(scratch)),cwd=source,capture_output=True,text=True,timeout=45)
                self.assertEqual(result.returncode,expected,result.stderr+result.stdout)
                if label == "matching":
                    log = scratch/"qa-matrix"/("pr-8-"+head)/"scan.log"
                    self.assertEqual(log.read_text(),scan_output)
                else:
                    self.assertIn("hosted scanning receipt differs",result.stderr)

    def test_offline_train_and_probe_pass_fixture_options_to_native_supervisor(self):
        scripts = Path(__file__).resolve().parents[2]/"kit/scripts"
        with tempfile.TemporaryDirectory() as tmp:
            copied = Path(tmp)/"scripts"
            shutil.copytree(scripts,copied)
            (copied/"heavy-lock.py").write_text(
                'import json\ndef supervised(args,env,path):\n'
                '    print(json.dumps([args,json.loads(env["PROCESS_MATRIX_PROMOTION"]),'
                'json.loads(env["QA_MATRIX_ADAPTER_OPTIONS"])]))\n    return 0\n')
            base,head = "a"*40,"b"*40
            pairs = [["--pool","pool-1"],["--worker-metadata","/private/w.json"],
                     ["--repository-metadata","/private/r.json"]]
            for mode,selection in [("--offline-train",[]),("--offline-probe",["sql"])]:
                with self.subTest(mode=mode):
                    args = [mode,"main",base,head,"12",*selection,*[word for pair in pairs for word in pair]]
                    result = subprocess.run([copied/"qa-matrix.sh",*args],
                                            text=True,capture_output=True,timeout=10)
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertEqual(json.loads(result.stdout),[["12"],["main",base,head,*selection],pairs])

    def test_hosted_matrix_receipt_requires_the_same_pr_head_before_and_after_reading_checks(self):
        from kit.runtime.promotion_matrix import scanning_receipt
        train=dict(pr=12,base="b"*40,head="a"*40)
        identity=dict(headRefOid=train["head"],baseRefOid=train["base"],headRepository=dict(nameWithOwner="example/repo"))
        output="Analyze (python)\tpass\t1m\n"
        observed=Mock(returncode=0,stdout=output)
        read=Mock(side_effect=[identity,identity])
        result=scanning_receipt("example/repo",train,read=read,run=Mock(return_value=observed))
        self.assertEqual((result["pr"],result["head"],result["base"],result["output"]),(12,train["head"],train["base"],output))
        with self.assertRaises(Refused):
            scanning_receipt("example/repo",train,read=Mock(side_effect=[identity,dict(identity,headRefOid="f"*40)]),
                             run=Mock(return_value=observed))

    def test_matrix_bounds_scratch_swap_and_the_disk_evidence_file(self):
        class Inspected(Exception):
            pass

        def create_bundle(argv, **kwargs):
            Path(argv[argv.index("create") + 1]).touch()

        def inspect(argv, image, command, *, wait_timeout=3600):
            self.assertEqual(wait_timeout,7200)
            self.assertIn("--tmpfs=/var/tmp:rw,exec,nosuid,nodev,mode=1777,size=3221225472", argv)
            self.assertIn("--ulimit=fsize=2147483648:2147483648", argv)
            self.assertIn("--memory-swap=5g", argv)
            self.assertNotIn("type=volume,destination=/var/tmp",argv)
            self.assertIn("--memory=3g", argv)
            self.assertIn("--pids-limit=256", argv)
            self.assertIn("--cpus=1", argv)
            self.assertIn("--network=none", argv)
            self.assertNotIn("--tmpfs=/work:rw,exec,nosuid,nodev,mode=1777", argv)
            raise Inspected

        train = dict(pr=17, head="a"*40, base="b"*40)
        policy = dict(prMetadata=dict(requiredChecks=[dict(name="browser-*",source="qa-row",kind="e2e")]))
        for row in ("gate","browser-chromium"):
            with self.subTest(row=row), patch("kit.runtime.promotion_matrix.subprocess.run", side_effect=create_bundle), \
                    patch("kit.runtime.promotion_matrix.git", return_value=json.dumps(policy)) as read, \
                    patch("kit.runtime.promotion_matrix.run_container", side_effect=inspect), self.assertRaises(Inspected):
                snapshot_matrix({"branch":"main"}, ".", train, "sha256:"+"f"*64, [row], None)
            read.assert_called_once_with(".", "show", train["base"]+":.process/project.json")

    def test_wrong_base_or_omitted_row_invalidates_evidence(self):
        train = dict(pr=17,head="a"*40,base="b"*40)
        text = f'# QA matrix evidence\n\nPR 17 at head {train["head"]}.\nMatrix from base {train["base"]}.\n\n## unit\n- Result: PASS\n'
        self.assertEqual(measured_rows(text,train,["unit"]),{"unit":"PASS"})
        for changed,rows in [(dict(train,base="c"*40),["unit"]),(train,["unit","sql"])]:
            with self.assertRaises(Refused):
                measured_rows(text,changed,rows)

    def test_archive_rejects_links_and_traversal_without_extracting(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"result.tar"
            for name,kind in [("../outside",tarfile.REGTYPE),("link",tarfile.SYMTYPE)]:
                with tarfile.open(target,"w") as file:
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    file.addfile(info,io.BytesIO())
                with self.assertRaises(Refused):
                    archive_evidence(target,lambda data:hashlib.sha256(data).hexdigest())
