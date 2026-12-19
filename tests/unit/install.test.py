# Tests for scripts/install.sh: copies what differs into a Herdr home and saves lib/store.js last.
# Run: python3 -I tests/unit/install.test.py
import hashlib, json, os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRIPT = os.path.join(REPO, "scripts", "install.sh")


def run(home, script=SCRIPT):
    env = dict(os.environ, HERDR_APP_HOME=home)
    return subprocess.run(["sh", script, "--no-check"], env=env, capture_output=True, text=True, timeout=120)


def verify(director):
    return subprocess.run(["python3", "-I", os.path.join(REPO, "scripts", "verify-process-bundle.py"), director],
                          capture_output=True, text=True, timeout=60)


class Install(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_installs_the_mod_and_the_director_folder(self):
        r = run(self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        for rel in ("mods/director/main.js", "mods/director/lib/store.js", "mods/director/lib/ghsync.js", "director/bin/director-ask"):
            with open(os.path.join(REPO, rel), "rb") as a, open(os.path.join(self.home, rel), "rb") as b:
                self.assertEqual(a.read(), b.read(), rel)

    def test_store_js_is_saved_last(self):
        r = run(self.home)
        self.assertTrue(r.stdout.strip().splitlines()[-1].startswith("saved mods/director/lib/store.js last"), r.stdout)
        self.assertNotIn("installed mods/director/lib/store.js", r.stdout)

    def test_a_second_install_copies_nothing_but_still_saves_store_js(self):
        run(self.home)
        store = os.path.join(self.home, "mods/director/lib/store.js")
        os.utime(store, (1, 1))
        before = os.stat(store).st_ino
        r = run(self.home)
        lines = r.stdout.strip().splitlines()
        self.assertEqual([l for l in lines if l.startswith("installed ")], [], "nothing differs")
        self.assertEqual(r.returncode, 0, r.stderr)
        # Saved again means a new file put in its place (a new inode) whose time is no longer the one set above.
        self.assertNotEqual(os.stat(store).st_ino, before, "store.js saved again")
        self.assertGreater(os.stat(store).st_mtime_ns, 1_000_000_000, "store.js saved again")

    def test_only_a_changed_file_is_copied(self):
        run(self.home)
        with open(os.path.join(self.home, "mods/director/lib/ghsync.js"), "a") as f:
            f.write("// local edit\n")
        r = run(self.home)
        self.assertIn("installed mods/director/lib/ghsync.js", r.stdout)
        self.assertEqual(len([l for l in r.stdout.splitlines() if l.startswith("installed ")]), 1)

    def test_a_mod_file_the_release_dropped_is_removed_and_store_js_is_still_last(self):
        run(self.home)
        stale = os.path.join(self.home, "mods/director/views/dropped-view.js")
        os.makedirs(os.path.dirname(stale), exist_ok=True)
        os.makedirs(os.path.join(self.home, "mods/director/old-dir"))
        open(os.path.join(self.home, "mods/director/old-dir/x.js"), "w").close()
        open(stale, "w").close()
        r = run(self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(stale))
        self.assertFalse(os.path.exists(os.path.join(self.home, "mods/director/old-dir")), "an emptied folder goes too")
        self.assertIn("removed mods/director/views/dropped-view.js (no longer shipped)", r.stdout)
        self.assertTrue(r.stdout.strip().splitlines()[-1].startswith("saved mods/director/lib/store.js last"), r.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.home, "mods/director/views")), "shipped folders stay")

    def test_a_dropped_director_script_goes_but_user_data_and_other_trees_stay(self):
        run(self.home)
        d = os.path.join(self.home, "director")
        keep = [os.path.join(d, "config.json"), os.path.join(d, "cache/github/o__r.json"), os.path.join(self.home, "mods/other-mod/main.js")]
        for k in keep:
            os.makedirs(os.path.dirname(k), exist_ok=True)
            open(k, "w").write("data")
        stale = os.path.join(d, "bin/old-helper")
        open(stale, "w").write("x")
        r = run(self.home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(stale))
        self.assertIn("removed director/bin/old-helper (no longer shipped)", r.stdout)
        for k in keep:
            self.assertEqual(open(k).read(), "data", k)
        self.assertTrue(os.path.exists(os.path.join(d, "bin/director-ask")))

    def test_skips_python_caches(self):
        run(self.home)
        self.assertFalse(os.path.exists(os.path.join(self.home, "director/bin/__pycache__")))


class SignedBundle(unittest.TestCase):
    """The signed process bundle is installed as one verified unit, never file by file."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.copy = tempfile.mkdtemp()
        ignore = shutil.ignore_patterns("__pycache__")
        for part in ("scripts", "mods", "director"):
            shutil.copytree(os.path.join(REPO, part), os.path.join(self.copy, part), ignore=ignore)
        self.script = os.path.join(self.copy, "scripts", "install.sh")

    def tearDown(self):
        shutil.rmtree(self.home)
        shutil.rmtree(self.copy)

    def test_the_bundle_manifest_and_signature_install_together_and_verify(self):
        r = run(self.home, self.script)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(verify(os.path.join(self.home, "director")).returncode, 0)
        self.assertIn("installed director/.process with its manifest and signature (verified)", r.stdout)
        self.assertNotIn("installed director/.process/", r.stdout, "never file by file")
        self.assertEqual(os.listdir(os.path.join(self.home, "director")).count("process-release.sig"), 1)

    def test_a_file_the_new_release_dropped_does_not_stay_behind(self):
        run(self.home, self.script)
        stale = os.path.join(self.home, "director", ".process", "stale-from-an-old-release.py")
        with open(stale, "w") as f:
            f.write("x")
        self.assertNotEqual(verify(os.path.join(self.home, "director")).returncode, 0, "the extra file breaks the match")
        r = run(self.home, self.script)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(stale))
        self.assertEqual(verify(os.path.join(self.home, "director")).returncode, 0)

    def test_a_bundle_that_does_not_match_its_signature_installs_nothing(self):
        run(self.home, self.script)
        target = os.path.join(self.copy, "director", ".process", "release-manifest.json")
        with open(target, "a") as f:
            f.write(" ")
        with open(os.path.join(self.copy, "mods", "director", "lib", "ghsync.js"), "a") as f:
            f.write("// new\n")
        r = run(self.home, self.script)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing installed", r.stderr)
        self.assertEqual(verify(os.path.join(self.home, "director")).returncode, 0, "the installed bundle is untouched")
        with open(os.path.join(self.home, "mods", "director", "lib", "ghsync.js"), "rb") as a, \
                open(os.path.join(REPO, "mods", "director", "lib", "ghsync.js"), "rb") as b:
            self.assertEqual(a.read(), b.read(), "no mod file was installed either")

    def test_reinstalling_the_same_release_is_a_no_op_that_still_saves_store_js_last(self):
        first = run(self.home, self.script)
        self.assertEqual(first.returncode, 0, first.stderr)
        r = run(self.home, self.script)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.strip().splitlines()
        self.assertIn("director/.process is already this release (verified)", lines)
        self.assertEqual([l for l in lines if l.startswith("installed ")], [], "nothing is copied again")
        self.assertTrue(lines[-1].startswith("saved mods/director/lib/store.js last"), lines[-1])

    def test_a_tampered_bundle_installs_nothing_at_all_into_a_fresh_home(self):
        target = os.path.join(self.copy, "director", ".process", "bin", "process")
        with open(target, "a") as f:
            f.write("\n# tampered\n")
        r = run(self.home, self.script)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nothing installed", r.stderr)
        self.assertEqual(os.listdir(self.home), [], "neither the mod nor the director folder was written")
        self.assertNotIn("saved mods/director/lib/store.js", r.stdout)

    def test_a_changed_bundle_file_is_refused(self):
        target = os.path.join(self.copy, "director", ".process", "bin", "process")
        with open(target, "a") as f:
            f.write("\n# tampered\n")
        r = run(self.home, self.script)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.home, "director")), "nothing was copied")


class Releases(unittest.TestCase):
    """Installs of synthetic, neutral releases signed with a throwaway key: two homes on one machine, an update
    while a program runs from the installed bundle, and rolling back to the previous release."""

    @classmethod
    def setUpClass(cls):
        cls.base = tempfile.mkdtemp()
        cls.key = os.path.join(cls.base, "key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", cls.key], check=True)
        with open(cls.key + ".pub") as f:
            cls.signers = "publisher " + f.read()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base)

    def setUp(self):
        self.work = tempfile.mkdtemp(dir=self.base)

    def release(self, name, files, signed_files=None):
        """Build a repository layout whose signed bundle holds `files`; `signed_files` is what the signature covers."""
        root = os.path.join(self.work, name)
        os.makedirs(os.path.join(root, "scripts"))
        shutil.copy(SCRIPT, os.path.join(root, "scripts", "install.sh"))
        shutil.copy(os.path.join(REPO, "scripts", "verify-process-bundle.py"), os.path.join(root, "scripts"))
        for rel, text in (("main.js", "// mod " + name + "\n"), ("lib/store.js", "// store " + name + "\n")):
            os.makedirs(os.path.dirname(os.path.join(root, "mods/director", rel)), exist_ok=True)
            with open(os.path.join(root, "mods/director", rel), "w") as f:
                f.write(text)
        bundle = os.path.join(root, "director", ".process")
        manifest = {}
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(bundle, rel)), exist_ok=True)
            with open(os.path.join(bundle, rel), "w") as f:
                f.write(text)
            os.chmod(os.path.join(bundle, rel), 0o644)
        for rel, text in (files if signed_files is None else signed_files).items():
            manifest[rel] = {"sha256": hashlib.sha256(text.encode()).hexdigest(), "mode": 0o644}
        raw = json.dumps({"files": manifest}).encode()
        with open(os.path.join(bundle, "release-manifest.json"), "wb") as f:
            f.write(raw)
        event = json.dumps({"namespace": "process-release", "digest": hashlib.sha256(raw).hexdigest()},
                           separators=(",", ":"), sort_keys=True).encode()
        sig = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", self.key, "-n", "herdr-process-event-v1"],
                             input=event, capture_output=True, check=True, timeout=30).stdout
        with open(os.path.join(root, "director", "process-release.sig"), "wb") as f:
            f.write(sig)
        with open(os.path.join(root, "director", "process-release.allowed-signers"), "w") as f:
            f.write(self.signers)
        return os.path.join(root, "scripts", "install.sh")

    def installed(self, home, rel):
        with open(os.path.join(home, "director", ".process", rel)) as f:
            return f.read()

    def test_two_homes_on_one_machine_hold_their_own_release_and_do_not_disturb_each_other(self):
        old = self.release("old", {"bin/tool": "old\n", "only-old": "x"})
        new = self.release("new", {"bin/tool": "new\n"})
        first, second = os.path.join(self.work, "h1"), os.path.join(self.work, "h2")
        self.assertEqual(run(first, old).returncode, 0)
        self.assertEqual(run(second, old).returncode, 0)
        self.assertEqual(run(second, new).returncode, 0)
        self.assertEqual(self.installed(first, "bin/tool"), "old\n")
        self.assertEqual(self.installed(second, "bin/tool"), "new\n")
        self.assertTrue(os.path.exists(os.path.join(first, "director/.process/only-old")))
        for home in (first, second):
            self.assertEqual(verify(os.path.join(home, "director")).returncode, 0)

    def test_an_update_while_a_program_runs_from_the_installed_bundle_leaves_it_running_on_its_release(self):
        old = self.release("old", {"bin/tool": "old release\n"})
        new = self.release("new", {"bin/tool": "new release\n"})
        home = os.path.join(self.work, "home")
        self.assertEqual(run(home, old).returncode, 0)
        code = ("import sys; f = open(sys.argv[1]); print('ready', flush=True); sys.stdin.readline(); "
                "print(f.read(), end='', flush=True)")
        child = subprocess.Popen(["python3", "-I", "-c", code, os.path.join(home, "director/.process/bin/tool")],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            self.assertEqual(run(home, new).returncode, 0)
            out, _ = child.communicate("go\n", timeout=30)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        self.assertEqual(out, "old release\n", "the running program kept reading its own release")
        self.assertEqual(self.installed(home, "bin/tool"), "new release\n")
        self.assertEqual(verify(os.path.join(home, "director")).returncode, 0)

    def test_rolling_back_restores_the_previous_release_and_drops_what_only_the_newer_one_had(self):
        old = self.release("old", {"bin/tool": "old\n"})
        new = self.release("new", {"bin/tool": "new\n", "only-new": "y"})
        home = os.path.join(self.work, "home")
        for script in (old, new):
            self.assertEqual(run(home, script).returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(home, "director/.process/only-new")))
        r = run(home, old)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installed(home, "bin/tool"), "old\n")
        self.assertFalse(os.path.exists(os.path.join(home, "director/.process/only-new")))
        self.assertEqual(verify(os.path.join(home, "director")).returncode, 0)
        self.assertEqual([n for n in os.listdir(os.path.join(home, "director")) if "install-" in n], [])

    def test_a_rollback_target_that_fails_verification_leaves_the_current_release_installed(self):
        new = self.release("new", {"bin/tool": "new\n"})
        broken = self.release("broken", {"bin/tool": "old\n"}, signed_files={"bin/tool": "something else\n"})
        home = os.path.join(self.work, "home")
        self.assertEqual(run(home, new).returncode, 0)
        r = run(home, broken)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.installed(home, "bin/tool"), "new\n")
        self.assertEqual(verify(os.path.join(home, "director")).returncode, 0)


if __name__ == "__main__":
    unittest.main()
