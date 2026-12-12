"""Exercise the installed session guards and their broker-owned watchdog."""
from pathlib import Path
import sys
import unittest


def load_tests(loader, tests, pattern):
    development = Path(__file__).resolve().parents[5]
    sys.path[:0] = [str(development / "tests/unit"), str(development)]
    return loader.loadTestsFromNames([
        "test_herdr_adapter.HerdrAdapterTests.test_both_guard_entries_count_idle_sessions_and_only_reap_after_settlement",
        "test_monitor.MonitorTests",
    ])


if __name__ == "__main__":
    unittest.main()
