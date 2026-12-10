from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier
import unittest

from kit.runtime.dispatch import acknowledge, new_state, reserve, settle
from kit.runtime.journal import Conflict, Journal


class RacingReviewerTests(unittest.TestCase):
    def test_two_hosts_compete_for_last_slot(self):
        with tempfile.TemporaryDirectory() as area:
            root = Path(area)
            remote = root / "project.git"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            state = new_state("fixture")
            state["epoch"] = 1
            for i in range(4):
                token = reserve(state, 10, "plan", str(i), 1)["id"]
                acknowledge(state, token, 1, "terminal" + str(i))
                settle(state, token, 1, "revision-required")
            authority = Journal(root / "seed", str(remote))
            authority.append(None, state)
            barrier = Barrier(2)

            def compete(name):
                client = Journal(root / name, str(remote))
                base, snapshot = client.read()
                action = reserve(snapshot, 10, "plan", name, 1)
                barrier.wait(timeout=10)
                try:
                    client.append(base, snapshot)
                except Conflict:
                    return
                # Destination receipt in this disposable fixture.
                (root / ("delivery-" + name)).write_text(action["id"])

            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(compete, ["first", "second"]))
            self.assertEqual(len(list(root.glob("delivery-*"))), 1)
            self.assertEqual(len(authority.read()[1]["stages"]["10/plan"]), 5)
