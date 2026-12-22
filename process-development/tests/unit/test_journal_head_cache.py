"""A read of a journal head this process already holds costs no parse, no copy of the whole state, and no program started.

The broker's selection pass read the 5 MB journal about a thousand times; each read asked a program for the head and parsed the
state again (60 ms alone, a second under the other threads), so the pass never finished and seats stayed empty. The parsed state of a
commit id is immutable history: it is kept per (commit id, signers digest), the last two heads only. A reader that writes gets a
private copy, a reader that only looks gets a view that refuses every change, and the head is still asked for on every read."""
from pathlib import Path
import json
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from kit.runtime.authority import Authority
from kit.runtime.journal import Journal, SignedJournal
from kit.runtime.receipts import ObservedHead

BIG = 100000


class HeadCacheTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.key = self.root / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        (self.root / "trust").write_text("process-journal " + self.key.with_suffix(".pub").read_text())
        self.remote = self.root / "r.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.remote)], check=True)
        self.rival, self.serving = self.process("rival"), self.process("serving")
        state = dict(project="fixture", version=1, owner=None, n=0,
                     actions={f"a{i}": {"stage": "x" * 40, "list": [i, {"deep": [i]}]} for i in range(3000)})
        self.rival.append(None, state)

    def process(self, name):
        return SignedJournal(Journal(self.root / (name + "-cache"), str(self.remote)), "fixture",
                             Authority(self.root / "trust"), self.key, ObservedHead(self.root / "head"))

    def write_elsewhere(self, n):
        tip, state = self.rival.read()
        state["n"] = n
        return self.rival.append(tip, state)

    def counting(self):
        parsed, started = [], []
        real, popen = json.loads, subprocess.Popen
        def loads(text, *args, **kwargs):
            if len(text) > BIG:
                parsed.append(len(text))
            return real(text, *args, **kwargs)
        class Counting(popen):
            def __init__(self, *args, **kwargs):
                started.append(args[0][4:] if args and isinstance(args[0], list) else args)
                super().__init__(*args, **kwargs)
        for target in (patch.object(json, "loads", loads), patch.object(subprocess, "Popen", Counting)):
            target.start()
            self.addCleanup(target.stop)
        return parsed, started

    def test_a_repeat_read_of_an_unchanged_head_parses_nothing_and_starts_no_program(self):
        self.serving.read()
        parsed, started = self.counting()
        for _ in range(3):
            self.serving.read()
        self.assertEqual((parsed, started), ([], []))

    def test_a_head_another_process_appended_is_seen_by_the_next_read_and_the_one_before_is_not_served(self):
        self.serving.read()
        head = self.write_elsewhere(1)
        self.assertEqual(self.serving.view()[0], head)
        self.assertEqual(self.serving.read()[1]["n"], 1)
        self.assertEqual(self.serving.view()[1]["n"], 1)

    def test_a_head_that_only_the_packed_refs_name_is_found_without_a_program(self):
        self.serving.read()
        head = self.write_elsewhere(2)
        subprocess.run(["git", "--git-dir", str(self.remote), "pack-refs", "--all", "--prune"], check=True)
        self.assertFalse(list((self.remote / "refs" / "heads").glob("process-state")))
        _, started = self.counting()
        self.assertEqual(self.serving.view()[0], head)
        self.assertEqual([s for s in started if "ls-remote" in s], [])

    def test_a_change_made_deep_inside_a_returned_state_never_reaches_any_later_read_on_any_thread(self):
        self.serving.read()
        failures = []
        def scribble():
            try:
                for _ in range(5):
                    _, state = self.serving.read()
                    state["actions"]["a1"]["list"][1]["deep"].append("scribble")
                    state["actions"].pop("a2")
                    state["extra"] = 1
            except Exception as error:
                failures.append(error)
        threads = [threading.Thread(target=scribble) for _ in range(4)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        _, clean = self.serving.read()
        self.assertEqual((failures, clean["actions"]["a1"]["list"][1]["deep"], "a2" in clean["actions"], "extra" in clean),
                         ([], [1], True, False))

    def test_a_view_refuses_every_change_to_what_it_shows_and_never_to_a_copy_of_it(self):
        _, shown = self.serving.view()
        for change in (lambda: shown.__setitem__("x", 1), lambda: shown["actions"].pop("a1"),
                       lambda: shown["actions"]["a1"]["list"].append(1), lambda: shown["actions"]["a1"].update(z=1)):
            with self.assertRaises(TypeError):
                change()
        import copy
        mine = copy.deepcopy(shown)
        mine["actions"]["a1"]["list"].append(1)
        self.assertEqual((json.dumps(shown, sort_keys=True), type(mine["actions"]) is dict),
                         (json.dumps(self.serving.read()[1], sort_keys=True), True))

    def test_a_changed_signers_file_forces_a_full_verification_of_the_same_head(self):
        self.serving.read()
        verified = []
        real = self.serving.authority.verify
        def counting(*args):
            verified.append(1)
            return real(*args)
        self.serving.authority.verify = counting
        self.serving.read()
        (self.root / "trust").write_text((self.root / "trust").read_text() + "\n")
        self.serving.read()
        self.assertEqual(len(verified), 1)

    def test_a_head_that_fails_verification_is_refused_and_never_served_from_what_was_kept(self):
        good, _ = self.serving.read()
        evil = Journal(self.root / "evil", str(self.remote))
        evil.read()
        bad = evil.append(good, {"event": {"state": {"project": "fixture", "n": 99}}, "signature": "x"})
        for _ in range(2):
            with self.assertRaises(Exception):
                self.serving.view()
            with self.assertRaises(Exception):
                self.serving.read()
        subprocess.run(["git", "--git-dir", str(self.remote), "update-ref", "refs/heads/process-state", good, bad], check=True)
        self.assertEqual(self.serving.read()[0], good)

    def test_readers_and_a_writer_on_many_threads_each_see_a_whole_head(self):
        self.serving.read()
        seen, failures = [], []
        def read():
            try:
                for _ in range(15):
                    head, state = self.serving.read()
                    seen.append((head, state["n"], len(state["actions"])))
            except Exception as error:
                failures.append(error)
        threads = [threading.Thread(target=read) for _ in range(4)]
        for thread in threads: thread.start()
        heads = {self.write_elsewhere(n): n for n in (1, 2, 3)}
        for thread in threads: thread.join()
        self.assertEqual(failures, [])
        self.assertTrue(all(heads.get(head, 0) == n and size == 3000 for head, n, size in seen if head in heads or n == 0))

    def test_only_the_last_two_heads_are_kept(self):
        for n in range(1, 5):
            self.write_elsewhere(n)
            self.serving.read()
        self.assertEqual(len(self.serving._heads), 2)

    def test_after_this_processes_own_write_the_next_read_fetches_and_verifies_nothing(self):
        tip, state = self.serving.read()
        state["n"] = 7
        head = self.serving.append(tip, state)
        parsed, started = self.counting()
        verified = []
        real = self.serving.authority.verify
        self.serving.authority.verify = lambda *args: verified.append(1) or real(*args)
        self.assertEqual(self.serving.read(), (head, state))
        self.assertEqual((parsed, started, verified), ([], [], []))


if __name__ == "__main__":
    unittest.main()
