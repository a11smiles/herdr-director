from concurrent.futures import Future
import unittest
from unittest.mock import Mock

from kit.runtime.director_channel import DirectorChannel


class ResumeSourceReadbackTests(unittest.TestCase):
    def setUp(self):
        self.channel = Mock(resume_request=None)
        self.state = {"epoch": 1, "owner": {"terminal": "first"}, "tasks": {"7": {"active": "work"}}}
        self.pending = Future()
        self.channel.pool.submit.return_value = self.pending

    def read(self):
        return DirectorChannel.read_resume_sources(self.channel, "resume", self.state)

    def test_repeated_resume_polls_share_one_readback_for_the_same_assignment(self):
        self.assertIsNone(self.read())
        self.assertIsNone(self.read())
        evidence = ({"7": "confirmed"}, {})
        self.pending.set_result(evidence)
        self.assertEqual(self.read(), evidence)
        self.channel.pool.submit.assert_called_once()

    def test_replaced_director_reads_current_sources_before_it_resumes(self):
        self.assertIsNone(self.read())
        self.pending.set_result(({"7": "former assignment"}, {}))
        self.state.update(epoch=2, owner={"terminal": "replacement"})
        self.channel.pool.submit.return_value = Future()
        self.assertIsNone(self.read())
        self.assertEqual(self.channel.pool.submit.call_count, 2)

    def test_idle_project_without_pending_creations_needs_no_source_reads(self):
        self.state["tasks"] = {}
        self.assertEqual(self.read(), ({}, {}))
        self.channel.pool.submit.assert_not_called()
