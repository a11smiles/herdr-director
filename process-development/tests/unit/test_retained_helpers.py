"""Drive the carried reviewer and Director command doubles across their process boundaries."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


TESTS = Path(__file__).resolve().parents[1]


def contract(name):
    path = TESTS / "contracts" / ("T__carried__scripts__tests__" + name + ".json")
    spec = json.loads(path.read_bytes())
    return TESTS / "carried" / spec["entry"], spec


class RetainedHelperTests(unittest.TestCase):
    def test_reviewer_records_exact_prompts_and_supplies_scripted_receipts(self):
        entry, spec = contract("fake-codex__codex")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue"
            queue.mkdir()
            for index, reply in enumerate(spec["replies"], 1):
                (queue / str(index)).write_text(reply)
            log = root / "calls"
            env = dict(PATH=os.defpath, HOME=directory, FAKE_CODEX_QUEUE=str(queue), FAKE_CODEX_LOG=str(log))
            version = subprocess.check_output([entry, "--version"], env=env, text=True)
            self.assertEqual(version.strip(), spec["version"])
            expected_calls = []
            for number in range(1, 4):
                answer = root / f"reply-{number}"
                args = ["exec", "--json", "-o", str(answer), "-"]
                prompt = f"review round {number}\n"
                if number == 3:
                    env.update(FAKE_CODEX_NOANSWER="1", FAKE_CODEX_EXIT=str(spec["failure"]))
                response = subprocess.run([entry, *args], input=prompt, capture_output=True, text=True, env=env)
                self.assertEqual(json.loads(response.stdout)["thread_id"], f"fake-thread-{number}")
                if number < 3:
                    self.assertEqual(response.returncode, 0, response.stderr)
                    self.assertEqual(answer.read_text(), spec["replies"][number - 1])
                else:
                    self.assertEqual(response.returncode, spec["failure"])
                    self.assertFalse(answer.exists())
                expected_calls.append(dict(args=args, prompt=prompt))
            self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], expected_calls)

    def test_director_double_records_order_and_refuses_only_the_selected_step(self):
        entry, spec = contract("fake-director-plan__director-plan")
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "calls"
            env = dict(PATH=os.defpath, HOME=directory, FAKE_DIRECTOR_PLAN_LOG=str(log),
                       FAKE_DIRECTOR_PLAN_FAIL=spec["refuse"])
            for args in spec["calls"]:
                response = subprocess.run([entry, *args], capture_output=True, text=True, env=env)
                refused = " ".join(args) == spec["refuse"]
                self.assertEqual(response.returncode, int(refused))
                self.assertEqual(response.stdout, "")
                self.assertEqual(response.stderr, "fake director-plan failed at step 2\n" if refused else "")
            self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], spec["calls"])
