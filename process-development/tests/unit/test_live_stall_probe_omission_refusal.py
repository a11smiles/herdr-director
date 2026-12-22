"""A plan revision that drops the probes of the approved plan is refused with the way to fix it, not a bare sentence.

Live shape: Task #101's successor plan (its lead's own refinement turn) was refused "the revision omits a required probe" and
nothing more. The lead, which cannot see the probes a refused draft lacks, sat idle until the seat was taken back, a fresh
lead was seated, and the cycle ran again for an hour. Every other settlement refusal names what to correct."""
import unittest

import runtime_loaded  # noqa: F401
from kit.runtime.dispatch import Refused
from kit.runtime.probe_evidence import probe_contracts

CRITERION = "After sign-in, Sentry.setUser receives only the user id and role."
PRIOR = [dict(id="c1-signin-setuser", criterion=CRITERION, entry="Submit the web sign-in form at /sign-in",
              target="The Sentry transaction envelope", postcondition="The user object deep-equals {id, role}",
              windows=["after the code step"], environments=["local"], prerequisites=[], actions=["sign in"],
              teardownActions=["stop the processes"], redRequired=False)]


class ProbeOmissionTests(unittest.TestCase):
    def test_the_refusal_names_the_omitted_probe_and_the_block_that_carries_it(self):
        draft = "### Scope\n\n- apps/web/lib/session.ts\n\n### Plan\n\nWrite it.\n"
        with self.assertRaises(Refused) as caught:
            # the shape both callers pass: the revision text, the Task's criteria, the Task's recorded probeContracts
            probe_contracts(draft, [CRITERION], PRIOR)
        said = str(caught.exception)
        self.assertIn("c1-signin-setuser", said)
        self.assertIn("process-probes", said)


if __name__ == "__main__":
    unittest.main()
