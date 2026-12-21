import json
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.promotion import read_record


from launched import past_interpreter  # noqa: E402


class TrainDescriptionTests(unittest.TestCase):
    def test_promotion_uses_only_the_record_from_the_observed_pr_description(self):
        digest = "a" * 64
        observed = dict(pr=493, body=digest)
        payload = dict(train="train/scheduled", included=[dict(pr=440)])
        with patch("kit.runtime.promotion.subprocess.run") as run:
            run.return_value = CompletedProcess([], 0, json.dumps(payload), f"description sha256 {digest};")
            self.assertEqual(read_record(dict(root="/glory"), observed), payload)
            self.assertEqual(past_interpreter(run.call_args.args[0])[1:], ["read", "493", "--json"])
            self.assertEqual(run.call_args.kwargs["env"]["PROCESS_PROJECT_ROOT"], "/glory")
            for evidence in ("", "description sha256 " + "b"*64 + ";"):
                with self.subTest(evidence=evidence):
                    run.return_value = CompletedProcess([], 0, json.dumps(payload), evidence)
                    with self.assertRaisesRegex(Refused, "description changed"):
                        read_record(dict(root="/glory"), observed)
