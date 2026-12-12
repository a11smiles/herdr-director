"""Exercise the broker's registered inference target in a private Herdr Core."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integration"))
import test_worker_checkout
import test_director_container


class BrokerInferenceTests(unittest.TestCase):
    def test_hosted_director_accepts_start_in_its_registered_herdr_session(self):
        test_director_container.DirectorContainerTests().exercise_director(hosted="codex")

    def test_hosted_copilot_director_accepts_start_in_its_registered_herdr_session(self):
        test_director_container.DirectorContainerTests().exercise_director(hosted="copilot")

    def test_hosted_claude_director_accepts_start_in_its_registered_herdr_session(self):
        test_director_container.DirectorContainerTests().exercise_director(hosted="claude")

    def test_hosted_codex_plan_worker_settles_the_signed_herdr_assignment(self):
        test_worker_checkout.WorkerCheckoutTests().exercise_checkout(hosted_review="codex")

    def test_hosted_claude_plan_worker_settles_the_signed_herdr_assignment(self):
        test_worker_checkout.WorkerCheckoutTests().exercise_checkout(hosted_review="claude")

    def test_hosted_copilot_plan_worker_settles_the_signed_herdr_assignment(self):
        test_worker_checkout.WorkerCheckoutTests().exercise_checkout(hosted_review="copilot")

    def test_registered_worker_authenticates_and_releases_inference(self):
        weights = Path(os.environ["PROCESS_VETTING_MODEL"]).resolve(strict=True)
        test_worker_checkout.WorkerCheckoutTests().exercise_checkout(weights)
