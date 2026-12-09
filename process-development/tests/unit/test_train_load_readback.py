import unittest
from unittest.mock import patch

from kit.runtime.build_checks import executor_load
from kit.runtime.dispatch import Refused


class TrainLoadReadbackTests(unittest.TestCase):
    image = "sha256:" + "1"*64

    def test_train_admission_uses_the_one_minute_load_from_its_selected_executor(self):
        with patch("kit.runtime.build_checks.run_container", return_value=(0, "7.25 4.00 3.00 1/200 99")) as run:
            self.assertEqual(executor_load(self.image), 7.25)
        _, image, command = run.call_args.args
        self.assertEqual((image, command), (self.image, ["cat", "/proc/loadavg"]))

    def test_unusable_measurements_cannot_admit_heavy_train_work(self):
        for output in ("", "unavailable", "nan", "-1", "inf"):
            with self.subTest(output=output), patch("kit.runtime.build_checks.run_container", return_value=(0, output)):
                with self.assertRaises(Refused):
                    executor_load(self.image)

    def test_failed_executor_probe_refuses_even_when_its_output_starts_with_zero_load(self):
        with patch("kit.runtime.build_checks.run_container", return_value=(1, "0.00")):
            with self.assertRaises(Refused):
                executor_load(self.image)
