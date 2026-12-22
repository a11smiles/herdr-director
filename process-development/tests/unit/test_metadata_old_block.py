"""A block the old writer made is rewritten by the process, never refused for ever as its author's fault.

The old writer zeroed an agent the notes stopped crediting but kept its time, tokens and sessions, and a squash or a late
note leaves an entry attributed that the notes do not credit. Both are what the process's own rewrite repairs: only a block
still refused after that rewrite is the author's."""
import json
import unittest
from unittest.mock import Mock

import test_pr_metadata_train as base
from test_pr_metadata_pipeline import META, pull
import test_pr_metadata_agent_fields as fields_of

TOKENS = {"input": 1, "cachedInput": 0, "cacheWrite": 0, "output": 2, "reasoning": 0}


class OldWriterBlockTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: base.PrMetadataTrainTests.setUpClass.__func__(cls))
    tearDownClass = classmethod(lambda cls: base.PrMetadataTrainTests.tearDownClass.__func__(cls))
    invoke = base.PrMetadataTrainTests.invoke
    ghost = fields_of.AgentFieldTests.ghost
    member = fields_of.AgentFieldTests.member

    def refused(self, member):
        code, said = fields_of.AgentFieldTests.refused(self, member)
        return code, [row for row in said if "ghost" in row]

    OLD = dict(wallSeconds=50, activeSeconds=40, tokens=TOKENS, sessions=["s-old"])

    def rewritten(self, member):
        code, out, err, _ = self.invoke({member["number"]: member}, str(member["number"]), "--notes-only", "--json")
        self.assertEqual(code, 0, err)
        body = "Lane: Standard\n<!-- pr-metadata:\n%s\n-->" % out.strip()
        return pull(self.fixture, number=member["number"], body=body), err

    def test_an_unattributed_entry_that_kept_its_time_and_a_still_attributed_uncredited_one_validate_after_one_rewrite_that_says_so(self):
        for fields in (self.OLD, dict(self.OLD, commits=3, lines={"added": 4, "removed": 0})):
            with self.subTest(fields=fields):
                member = self.member(11, self.ghost(**fields))
                self.assertEqual(len(self.refused(member)[1]), 1)
                fixed, said = self.rewritten(member)
                self.assertEqual(self.refused(fixed)[1], [])
                self.assertEqual(len([line for line in said.splitlines() if "ghost" in line and "cleared" in line]), 1)

    def test_the_two_refusals_belong_to_the_process_first_and_to_the_author_only_when_a_rewrite_leaves_them(self):
        from kit.runtime import metadata_owners as owners
        lines = [said for fields in (self.OLD, dict(commits=3)) for said in self.refused(self.member(11, self.ghost(**fields)))[1]]
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual([owners.kind(line)[1] for line in lines], ["process", "process"])
        member = dict(pr=11, issue=9, head="a" * 40, reasons=lines)
        repair = Mock(return_value="rewritten")
        first = owners.settle({}, {}, None, dict(blockedMembers=[member], invalidMetadata=[11]), {}, repair=repair)
        self.assertEqual((repair.call_count, first.get("failedMembers")), (1, None))
        again = owners.settle({}, {}, None, dict(blockedMembers=[member], invalidMetadata=[11]),
                              dict(next="repair-included-metadata", invalidMetadata=[11], metadataPasses=1), repair=repair)
        self.assertEqual(again["failedMembers"]["11"]["owner"], "author")


if __name__ == "__main__":
    unittest.main()
