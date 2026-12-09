import json
import subprocess
import unittest
from unittest.mock import Mock

from kit.runtime.herdr import Refused, find_director


class DirectorLookupTests(unittest.TestCase):
    receipt = "a" * 64

    def lookup(self, rows, terminal_label):
        terminal = {"address": "t1", "state": "live", "cwd": "/repo",
                    "labels": {"herdr.space": "s", "herdr.tab": "t", "process.director": terminal_label}}
        read = Mock(side_effect=[subprocess.CompletedProcess([], 0, json.dumps(data))
                                 for data in ({"terminals": rows}, terminal)])
        return find_director(self.receipt, "/repo", read)

    def test_only_the_terminal_still_holding_the_requested_launch_is_selected(self):
        rows = [{"address": "t1"}]
        self.assertEqual(self.lookup(rows, self.receipt), "t1")
        with self.assertRaises(Refused):
            self.lookup(rows, "b" * 64)

    def test_an_absent_launch_and_an_ambiguous_listing_cannot_select_a_terminal(self):
        self.assertIsNone(self.lookup([], None))
        with self.assertRaises(Refused):
            self.lookup([{"address": "t1"}, {"address": "t2"}], self.receipt)
