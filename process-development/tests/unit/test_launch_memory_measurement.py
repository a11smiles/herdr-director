from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime import admission


class LaunchMemoryMeasurementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(admission.__file__).resolve().parents[1] / "scripts" / "launch-rules.py"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            cls.gate = runpy.run_path(str(script))

    def test_macos_counts_free_and_reclaimable_pages_at_the_reported_page_size(self):
        output = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free: 65536.\n"
                  "Pages active: 9000000.\nPages inactive: 262144.\nPages speculative: 131072.\n"
                  "Pages wired down: 800000.\nPages purgeable: 65536.\n")
        with patch.object(sys, "platform", "darwin"), patch("subprocess.run") as measure:
            measure.return_value.stdout = output
            self.assertEqual(self.gate["free_memory"](), 8)
            self.assertEqual(measure.call_args.args[0], ["vm_stat"])

    def test_linux_reads_the_memory_a_new_run_can_have(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = Path(tmp) / "meminfo"
            info.write_text("MemAvailable: 50331648 kB\nMemFree: 4194304 kB\n")
            measure = self.gate["free_memory"]
            with patch.object(sys, "platform", "linux"), patch.dict(measure.__globals__, MEMINFO=str(info)):
                self.assertEqual(measure(), 48)
                info.write_text("MemFree: 4194304 kB\n")
                self.assertEqual(measure(), 4)

    def test_an_ambiguous_free_page_sample_is_unusable_for_the_full_matrix(self):
        with patch.object(sys, "platform", "darwin"), patch("subprocess.run") as measure:
            measure.return_value.stdout = "page size of 16384 bytes\nPages free: 1.\nPages free: 524288.\n"
            with self.assertRaisesRegex(self.gate["Failure"], "invalid vm_stat measurement"):
                self.gate["free_memory"]()
