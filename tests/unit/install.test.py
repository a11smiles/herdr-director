# Tests for scripts/install.sh: copies what differs into a Herdr home and saves lib/store.js last.
# Run: python3 -I tests/unit/install.test.py
import os, shutil, subprocess, tempfile, unittest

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
        r = run(self.home)
        lines = r.stdout.strip().splitlines()
        self.assertEqual([l for l in lines if l.startswith("installed ")], [], "nothing differs")
        self.assertGreater(os.stat(store).st_mtime, 1, "store.js saved again")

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


if __name__ == "__main__":
    unittest.main()
