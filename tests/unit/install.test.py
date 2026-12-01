# Tests for scripts/install.sh: copies what differs into a Herdr home and saves lib/store.js last.
# Run: python3 -I tests/unit/install.test.py
import os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
SCRIPT = os.path.join(REPO, "scripts", "install.sh")


def run(home):
    env = dict(os.environ, HERDR_APP_HOME=home)
    return subprocess.run(["sh", SCRIPT, "--no-check"], env=env, capture_output=True, text=True, timeout=60)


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

    def test_skips_python_caches(self):
        run(self.home)
        self.assertFalse(os.path.exists(os.path.join(self.home, "director/bin/__pycache__")))


if __name__ == "__main__":
    unittest.main()
