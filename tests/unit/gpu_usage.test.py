"""Director machine metrics use the sampled GPU residency and its measured clocks."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import plistlib
import runpy
import unittest
import unittest.mock
from unittest.mock import MagicMock, patch


PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/gpu-usage"


class GpuUsageTests(unittest.TestCase):
    def sample(self, clocks):
        cf, report = MagicMock(), MagicMock()
        cf.CFArrayGetCount.return_value = 1
        report.IOReportChannelGetChannelName.return_value = 1
        report.IOReportStateGetCount.return_value = 3
        report.IOReportStateGetNameForIndex.side_effect = [2, 3, 4]
        report.IOReportStateGetResidency.side_effect = [60, 30, 10]

        def read_string(ref, buf, size, encoding):
            buf.value = {1: b"GPUPH", 2: b"OFF", 3: b"P1", 4: b"P2"}[ref]
            return True

        cf.CFStringGetCString.side_effect = read_string
        states = b"".join((mhz * 1_000_000).to_bytes(4, "little") + bytes(4) for mhz in clocks)
        output = io.StringIO()
        with patch("ctypes.util.find_library", return_value="CoreFoundation"), \
             patch("ctypes.CDLL", side_effect=[cf, report]), patch("sys.platform", "darwin"), \
             patch("sys.argv", [str(PROGRAM)]), patch("time.sleep"), patch("subprocess.run") as ioreg, \
             redirect_stdout(output):
            ioreg.return_value.stdout = plistlib.dumps([{"voltage-states9": states}])
            runpy.run_path(str(PROGRAM), run_name="__main__")
        return json.loads(output.getvalue())

    def test_report_scales_busy_time_by_the_measured_clock(self):
        self.assertEqual(self.sample([0, 500, 1000]),
                         {"active": 40.0, "usage": 25.0, "mhz": 625, "max_mhz": 1000})

    def test_missing_clocks_falls_back_to_measured_active_time(self):
        self.assertEqual(self.sample([]), {"active": 40.0, "usage": 40.0})

    def test_non_mac_host_reports_unavailable_without_loading_apple_libraries(self):
        output = io.StringIO()
        with patch("sys.platform", "linux"), patch("shutil.which", return_value=None), \
             patch("ctypes.CDLL") as load, redirect_stdout(output):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(PROGRAM), run_name="__main__")
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(json.loads(output.getvalue()), {"error": "no GPU sampler on this platform (needs macOS or nvidia-smi)"})
        load.assert_not_called()

    def test_linux_host_with_nvidia_smi_reports_its_utilization(self):
        output = io.StringIO()
        done = MagicMock(stdout="37, 1200, 1800\n")
        with patch("sys.platform", "linux"), patch("shutil.which", return_value="/x/nvidia-smi"), \
             patch("subprocess.run", return_value=done), patch("ctypes.CDLL") as load, redirect_stdout(output):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(PROGRAM), run_name="__main__")
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(json.loads(output.getvalue()), {"active": 37.0, "usage": 37.0, "mhz": 1200, "max_mhz": 1800})
        self.assertNotIn(unittest.mock.call("/usr/lib/libIOReport.dylib"), load.call_args_list)


if __name__ == "__main__":
    unittest.main()
