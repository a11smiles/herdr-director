"""Select one slice of a module's cases so a long module can run as several processes."""
import os
import re
import unittest


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def select(suite, spec=None):
    """Return the cases of SUITE that belong to PROCESS_TEST_SHARD ("INDEX/TOTAL", one-based), dealt round-robin."""
    spec = os.environ.get("PROCESS_TEST_SHARD") if spec is None else spec
    if not spec:
        return suite
    if not re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", spec) or int(spec.split("/")[0]) > int(spec.split("/")[1]):
        raise ValueError("PROCESS_TEST_SHARD must be INDEX/TOTAL, one-based: " + spec)
    index, count = map(int, spec.split("/"))
    return unittest.TestSuite(case for position, case in enumerate(flatten(suite)) if position % count == index - 1)
