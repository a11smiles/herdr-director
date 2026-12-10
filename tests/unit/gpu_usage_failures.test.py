"""gpu-usage's argument handling, clock-table discovery and every way the macOS sampler can fail."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import plistlib
import runpy
import unittest
from unittest.mock import MagicMock, patch

PROGRAM = Path(__file__).resolve().parents[2] / "director/bin/gpu-usage"
NAMES = {1: b"GPUPH", 2: b"OFF", 3: b"P1", 4: b"P2", 5: b"OTHER"}


def run(argv=(), states=((2, 60), (3, 30), (4, 10)), channel=1, clocks=None, ioreg=None, load_error=False,
        chans=1, sub=1, samples=(1, 1), delta=1, items_array=1, sleep=None):
    cf, report = MagicMock(), MagicMock()
    cf.CFArrayGetCount.return_value = 1
    cf.CFDictionaryGetValue.return_value = items_array
    report.IOReportChannelGetChannelName.return_value = channel
    report.IOReportStateGetCount.return_value = len(states)
    report.IOReportStateGetNameForIndex.side_effect = [n for n, _ in states]
    report.IOReportStateGetResidency.side_effect = [r for _, r in states]
    report.IOReportCopyChannelsInGroup.return_value = chans
    report.IOReportCreateSubscription.return_value = sub
    report.IOReportCreateSamples.side_effect = list(samples)
    report.IOReportCreateSamplesDelta.return_value = delta

    def read_string(ref, buf, size, encoding):
        buf.value = NAMES[ref]
        return True
    cf.CFStringGetCString.side_effect = read_string
    loads = [cf, OSError("missing")] if load_error else [cf, report]
    output = io.StringIO()
    with patch("ctypes.util.find_library", return_value="CoreFoundation"), patch("ctypes.CDLL", side_effect=loads), \
            patch("sys.platform", "darwin"), patch("sys.argv", [str(PROGRAM), *argv]), \
            patch("time.sleep") as slept, patch("subprocess.run") as shell, redirect_stdout(output):
        if ioreg is None:
            data = b"".join((mhz * 1_000_000).to_bytes(4, "little") + bytes(4) for mhz in (clocks or []))
            shell.return_value.stdout = plistlib.dumps([{"voltage-states9": data}]) if clocks else b""
        elif isinstance(ioreg, Exception):
            shell.side_effect = ioreg
        else:
            shell.return_value.stdout = ioreg
        code = None
        try:
            runpy.run_path(str(PROGRAM), run_name="__main__")
        except SystemExit as stop:
            code = stop.code
    return code, json.loads(output.getvalue()), slept.call_args.args[0] if slept.called else None


class GpuUsageFailureTests(unittest.TestCase):
    def test_the_sampling_window_comes_from_the_argument_within_limits_and_ignores_garbage(self):
        for argv, seconds in ((["2000"], 2.0), (["50"], 0.1), (["99999"], 5.0), (["abc"], 0.5), ([], 0.5)):
            with self.subTest(argv=argv):
                self.assertEqual(run(argv)[2], seconds)

    def test_each_unavailable_sampler_reports_its_reason_and_exits_one(self):
        cases = [
            (dict(load_error=True), "IOReport isn't available"),
            (dict(chans=0), "no GPU performance-state channel"),
            (dict(sub=0), "couldn't subscribe"),
            (dict(samples=(0, 1)), "couldn't sample GPU stats"),
            (dict(delta=0), "couldn't read GPU stats"),
            (dict(items_array=0), "reported no performance states"),
            (dict(channel=5), "reported no performance states"),
            (dict(states=((2, 5), (2, 5))), "reported no running states"),
        ]
        for kwargs, message in cases:
            with self.subTest(message=message):
                code, out, _ = run(**kwargs)
                self.assertEqual(code, 1)
                self.assertIn(message, out["error"])

    def test_clock_tables_are_found_in_nested_plists_and_bad_ioreg_output_falls_back_to_time_running(self):
        nested = plistlib.dumps([{"a": [{"b": {"voltage-states9": (0).to_bytes(4, "little") + bytes(4)
                                               + (500_000_000).to_bytes(4, "little") + bytes(4)
                                               + (1_000_000_000).to_bytes(4, "little") + bytes(4)}}]}, {"c": 1}])
        code, out, _ = run(ioreg=nested)
        self.assertEqual((code, out["max_mhz"]), (None, 1000))
        for broken in (OSError("no ioreg"), b"not a plist", plistlib.dumps([{"voltage-states9": "text"}]),
                       plistlib.dumps([{"other": [1, {"x": 2}]}])):
            with self.subTest(broken=repr(broken)[:20]):
                code, out, _ = run(ioreg=broken)
                self.assertEqual((code, out), (None, {"active": 40.0, "usage": 40.0}))


if __name__ == "__main__":
    unittest.main()
