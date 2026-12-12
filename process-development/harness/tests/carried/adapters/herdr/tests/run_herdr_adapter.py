"""Exercise the project-owned adapter through the Director mailbox."""
from pathlib import Path
import sys
import unittest


def load_tests(loader, tests, pattern):
    development = Path(__file__).resolve().parents[5]
    sys.path[:0] = [str(development / "tests/unit"), str(development)]
    return loader.loadTestsFromNames([
        "test_herdr.HerdrTests",
        "test_herdr.ArchiveTerminalTests",
        "test_herdr_adapter.HerdrAdapterTests.test_both_installed_entries_start_only_the_named_issue_through_the_project_director",
        "test_herdr_adapter.HerdrAdapterTests.test_wait_and_close_measure_the_same_receipt_and_never_remove_a_foreign_terminal",
        "test_herdr_adapter.HerdrAdapterTests.test_role_and_scheduler_requests_never_launch_an_unassigned_agent_or_timer",
    ])


if __name__ == "__main__":
    unittest.main()
