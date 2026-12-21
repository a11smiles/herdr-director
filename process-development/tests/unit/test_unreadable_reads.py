import json
import subprocess
import unittest
from unittest import mock


def reply(text, code=0):
    return subprocess.CompletedProcess(["x"], code, text, "")


class HerdrReadersNameAnUnusableAnswer(unittest.TestCase):
    """A listing that is empty, truncated, HTML, null, a list or an object without its keys is Unreadable, never a KeyError."""
    BAD = ["", "null", '{"terminals": [{"addr', "<html></html>", '[{"unrelated": true}]', '{"message": "Server Error"}',
           '{"terminals": [{}]}', '{"terminals": "3"}']

    def test_a_listing_of_the_launch_receipt_is_unreadable_for_every_unusable_answer(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import launch_info
        for body in self.BAD:
            with self.subTest(body=body):
                with self.assertRaises(Unreadable):
                    launch_info("a" * 64, "t1", "/x", lambda *a, **k: reply(body))

    def test_a_terminal_without_its_address_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import verify_director_session
        for body in self.BAD:
            with self.subTest(body=body):
                with self.assertRaises(Unreadable):
                    verify_director_session("t1", "/x", lambda *a, **k: reply(body))

    def test_a_command_that_fails_to_run_is_unreadable_and_names_no_error_type(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.herdr import find_director
        def broken(*a, **k):
            raise subprocess.TimeoutExpired(["hc"], 15)
        with self.assertRaises(Unreadable) as caught:
            find_director("b" * 64, "/x", broken)
        self.assertNotIn("TimeoutExpired", str(caught.exception))


class TrackerReadIsUnreadableWhenTheTransportFails(unittest.TestCase):
    def test_a_failed_or_unusable_gh_answer_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.tracker import query
        for run in (lambda *a, **k: reply("", 1), lambda *a, **k: reply(""), lambda *a, **k: reply("null"),
                    lambda *a, **k: reply("<html>"), mock.Mock(side_effect=RuntimeError("x"))):
            with mock.patch("subprocess.run", run), self.assertRaises(Unreadable):
                query(["api", "x"])

    def test_a_good_answer_is_returned(self):
        from kit.runtime.tracker import query
        with mock.patch("subprocess.run", lambda *a, **k: reply(json.dumps({"a": 1}))):
            self.assertEqual(query(["api", "x"]), {"a": 1})

    def test_a_board_page_without_its_shape_is_unreadable(self):
        from kit.runtime.dispatch import Unreadable
        from kit.runtime.tracker import project_items
        binding = dict(project=dict(tracker=dict(kind="github-project", number=1, owner="o", statusField="Status")), slug="o/r")
        with self.assertRaises(Unreadable):
            project_items(binding, "q", lambda args: {"id": "P"} if args[0] == "project" else {"data": {}})


class AFailedReadIsSaidLateAndOnceAndCountsNothing(unittest.TestCase):
    def test_a_fault_is_said_only_after_it_has_lasted_and_not_again_until_its_words_change(self):
        from kit.runtime.read_faults import clear, note
        owner, said, now = type("O", (), {})(), [], [0]
        def tick(error, at):
            now[0] = at
            return note(owner, "Lead service of #7", error, clock=lambda: now[0], out=said.append)
        self.assertFalse(tick(OSError("x"), 0))
        self.assertFalse(tick(OSError("x"), 200))
        self.assertTrue(tick(OSError("x"), 400))
        self.assertFalse(tick(OSError("x"), 900))
        self.assertTrue(tick(OSError("x"), 2300))
        self.assertEqual(len(said), 2)
        self.assertIn("fault:", said[0])
        clear(owner, "Lead service of #7")
        self.assertFalse(tick(OSError("x"), 2400))

    def test_a_lead_whose_wake_fails_is_retried_and_the_leads_after_it_are_served(self):
        from kit.runtime import issue_team
        channel = type("C", (), {})()
        channel.cfg = {}
        calls = []
        def wake(channel, area, state, lead):
            calls.append(lead["id"])
            raise subprocess.CalledProcessError(1, ["hc"])
        with mock.patch.object(issue_team, "reconcile_lead_exit", lambda *a, **k: False), \
                mock.patch.object(issue_team, "action_area", lambda *a: "/x"), \
                mock.patch.object(issue_team, "service_request", lambda *a: None), \
                mock.patch.object(issue_team, "wake_architect", wake), \
                mock.patch.object(issue_team, "_idle_check", lambda *a: None):
            for key in ("a", "b"):
                issue_team.service_lead(channel, {}, {"id": key, "issue": 7, "status": "acknowledged"})
        self.assertEqual(calls, ["a", "b"])
