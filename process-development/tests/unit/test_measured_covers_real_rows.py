"""For every anonymised real QA record body, the rows that wait on publication are covered by the section of the packet."""
import json
from pathlib import Path
import re
import unittest

from kit.runtime.measured_facts import measured_gates, section

HEAD = "a" * 40
BODIES = json.loads((Path(__file__).resolve().parents[1]/"fixtures/qa-record/real-shapes.json").read_text())
# Row by row: the gates of the section "Measured by the process at this head" that answer a QA row waiting on publication.
# A row mapped to nothing waits on something the process does not measure (the delivery reviewer judges it from the diff).
COVERS = {
    "G1": ["pull-request-head"],                       # the PR head comparison
    "G12": ["hosted-checks"], "G13": ["hosted-checks"],  # the project matrix, run as hosted checks
    "G17": ["delivery-check"],                         # the project's delivery check
    "G18": ["mergeable"],                              # PR mergeability
    "G19": ["hosted-checks", "review-threads"],        # hosted scanning and review threads
    "G20": ["metadata-validation"],                    # PR metadata
    "G21": ["security-review"],                        # the independent security verdict
    "G27": ["delivery-check"],                         # the final pushed-head delivery checks
    "G4": [], "G8": [], "G9": [], "G24": [], "G29": [],  # native tools, red-green and mutation runs, tracker dependencies
}
REQUIRED = ("G17", "G18", "G19", "G20")
PENDING = re.compile(r"(?i)blocked|pending")


def pending_rows(body):
    """The ids of the gate rows and the names of the command rows whose result waits."""
    rows = []
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and PENDING.search(cells[-1] if not re.fullmatch(r"G\d+",cells[0]) else cells[1]):
            rows.append(cells[0])
    return rows


def everything_measured():
    """The section for a head the completion check measured in full, from the gates it really records."""
    pull = dict(mergeable="MERGEABLE",unresolved=[],threadCount=1,checkRollup="SUCCESS",pendingChecks=[],reviewedHead=True,draft=False,
                head=HEAD,checks=[dict(name="build",conclusion="SUCCESS")])
    packet = dict(pull=pull,task=dict(criterionProblems=[]),metadata=dict(current=True,valid=True),qaGate=dict(required=False),
                  trunk=dict(required=False),provenance=dict(exit=0))
    gates = measured_gates(HEAD,packet,dict(verdict="pass",evidence="passed"),delivery=dict(passed=True,evidence="passed"))
    return section(dict(completionCheck=dict(next="complete",head=HEAD,measured=dict(head=HEAD,gates=gates))),HEAD)


class RealRowsTests(unittest.TestCase):
    def test_every_pending_gate_row_of_every_real_body_that_the_table_covers_is_answered_by_a_measured_gate(self):
        found = {row["name"] for row in everything_measured()["gates"] if row["result"]=="passed"}
        seen = set()
        for number, body in enumerate(BODIES):
            for row in pending_rows(body):
                if re.fullmatch(r"G\d+",row):
                    seen.add(row)
                    with self.subTest(body=number,row=row):
                        self.assertIn(row,COVERS)
                        self.assertTrue(set(COVERS[row]) <= found)
        self.assertTrue(set(REQUIRED) <= seen)

    def test_the_delivery_check_hosted_checks_mergeability_and_threads_rows_are_covered_in_every_body_that_has_them(self):
        found = {row["name"] for row in everything_measured()["gates"] if row["result"]=="passed"}
        for number, body in enumerate(BODIES):
            for row in set(pending_rows(body)) & set(REQUIRED):
                with self.subTest(body=number,row=row):
                    self.assertTrue(COVERS[row] and set(COVERS[row]) <= found)
        hosted_commands = [row for body in BODIES for row in pending_rows(body) if not re.fullmatch(r"G\d+",row)]
        self.assertTrue(hosted_commands)
