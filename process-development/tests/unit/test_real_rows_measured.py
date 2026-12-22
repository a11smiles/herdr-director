"""Every pending row of every anonymised real QA body, read against the section built from a realistic fresh packet: which rows
the section names the very thing for, row by row, and which stay findings (a probe that runs after merge, a missing toolchain,
rows that wait for the delivery review itself)."""
import json
from pathlib import Path
import re
import unittest

from test_measured_fresh import HEAD, packet_of

BODIES = json.loads((Path(__file__).resolve().parents[1]/"fixtures/qa-record/real-shapes.json").read_text())
PENDING = re.compile(r"(?i)blocked|pending")
DELIVERY_ROWS = {"G17": {"delivery-check"}, "G18": {"mergeable", "qa-gate"}, "G19": {"hosted-checks", "review-threads", "qa-gate"},
                 "G20": {"metadata-validation", "qa-gate", "delivery-check"}}
NEVER = re.compile(r"(?i)toolchain|JDK|unavailable|absent|lacks|after merge|probe|deployment|Terraform")


def pending_rows(body):
    """(row id or command name, the row's line) for every row whose result waits."""
    rows = []
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and PENDING.search(cells[-1] if not re.fullmatch(r"G\d+", cells[0]) else cells[1]):
            rows.append((cells[0], line))
    return rows


def requirement(name, line):
    """The entries of the section a row names the very thing it waits for, or None when no entry of the section can be it."""
    if name == "G1":
        return {"pull-request-head"}
    if name in DELIVERY_ROWS:
        return DELIVERY_ROWS[name]
    if name == "G21":
        return {"security-review"}
    if name == "G27":
        return set().union(*DELIVERY_ROWS.values())
    if name in ("G12", "G13"):
        return None if "delivery review" in line else {"hosted-checks"}
    if re.fullmatch(r"G\d+", name) or NEVER.search(line):
        return None
    return {"hosted-checks"}


def section_for(body, **more):
    from kit.runtime.measured_facts import fresh_section
    packet = packet_of(body=body, **more)
    return fresh_section(packet, HEAD, delivery=dict(result="passed", evidence="the delivery check printed its pass line for this head"),
                         security=dict(result="passed", evidence="the recorded security review of this head passed"))


def uncovered(body, **more):
    passed = {row["name"] for row in section_for(body, **more)["gates"] if row["result"] == "passed"}
    found = set()
    for name, line in pending_rows(body):
        needs = requirement(name, line)
        if needs is None or not needs <= passed:
            found.add(name)
    return found


EXPECTED = {0: set(), 1: set(), 2: {"G13"}, 3: set(), 4: {"native-bundle", "row-4", "row-5"}, 5: {"row-2", "G4"},
            6: {"actionlint", "row-7"}, 7: set(), 8: {"terraform", "G4", "G8", "G9", "G13", "G24", "G29"}}


class RealRowsTests(unittest.TestCase):
    def test_row_by_row_each_real_body_keeps_only_the_rows_the_section_cannot_name(self):
        self.assertEqual(len(BODIES), len(EXPECTED))
        for number, body in enumerate(BODIES):
            with self.subTest(body=number):
                self.assertEqual(uncovered(body), EXPECTED[number])
        self.assertEqual(sum(1 for number in EXPECTED if not EXPECTED[number]), 4)

    def test_when_the_section_shows_the_hosted_checks_failed_or_unmeasured_those_rows_stay_findings(self):
        body = BODIES[0]
        self.assertEqual(uncovered(body, checkRollup="FAILURE", checks=[dict(name="build", conclusion="FAILURE")]), {"G19", "G27"})
        self.assertEqual(uncovered(body, checkRollup=None, checks=[]), {"G19", "G27"})
