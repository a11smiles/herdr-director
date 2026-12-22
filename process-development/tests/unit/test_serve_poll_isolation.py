import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from kit.runtime import broker_cli
from kit.runtime.monitor import DeliveryWatch


class Boom:
    def __init__(self, error):
        self.error, self.calls = error, 0

    def poll(self):
        self.calls += 1
        raise self.error


class Fine:
    calls = 0

    def poll(self):
        self.calls += 1


NAMES = ("worker_image", "collector", "delivery_watch", "director_channel", "publications", "process_steps", "process_starts", "owner_stops",
         "question_holds", "question_alerts", "structure", "debts", "adjudicator", "promotions", "assemblies",
         "scheduled_reviews", "context", "tab_names", "places", "wait_faults", "cleanup", "snapshot", "release")


class ServePollIsolationTests(unittest.TestCase):
    def services(self, **broken):
        fake = object.__new__(broker_cli.ServeServices)
        for name in NAMES:
            setattr(fake, name, broken.get(name) or Fine())
        fake.release.deferred = False
        return fake

    def test_a_service_that_raises_stops_neither_the_broker_nor_the_services_after_it(self):
        for error in (KeyError("epoch"), AttributeError("get"), IndexError(0), TypeError("x")):
            broken = Boom(error)
            fake = self.services(collector=broken)
            with redirect_stderr(io.StringIO()):
                fake.poll()
                fake.poll()
            self.assertEqual(broken.calls, 2)
            self.assertEqual((fake.promotions.calls, fake.cleanup.calls, fake.wait_faults.calls), (2, 2, 2))

    def test_the_fault_is_said_once_while_it_repeats(self):
        fake = self.services(delivery_watch=Boom(KeyError("epoch")))
        out = io.StringIO()
        with redirect_stderr(out):
            for _ in range(5):
                fake.poll()
        self.assertEqual(out.getvalue().count("delivery watch poll failed"), 1)

    def test_a_release_restart_still_leaves(self):
        fake = self.services(release=Boom(SystemExit(75)))
        with self.assertRaises(SystemExit):
            fake.poll()

    def test_delivery_watch_survives_an_inspection_that_raises_a_key_error(self):
        with patch("kit.runtime.monitor.time.monotonic", return_value=100):
            watch = DeliveryWatch({"acknowledgmentDeadlineSeconds": 5}, Mock(), Mock(return_value=True), Mock())
            def bad():
                raise KeyError("epoch")
            watch.advance = bad
            watch.poll()
            watch.future.exception(timeout=5)
            watch.next = 0
            with redirect_stderr(io.StringIO()):
                watch.poll()
            self.assertIsNotNone(watch.future)
            watch.close()


class UncutWaitTests(unittest.TestCase):
    def test_a_restart_that_already_waited_while_serving_waits_only_for_what_is_left(self):
        release = Mock(since=1000.0)
        self.assertEqual(broker_cli.uncut_left(release, clock=lambda: 1000.0 + 7000), 200)
        self.assertEqual(broker_cli.uncut_left(release, clock=lambda: 1000.0 + 9000), 0)
        self.assertEqual(broker_cli.uncut_left(Mock(since=None)), broker_cli.UNCUT_WAIT)


class RealServicesTests(unittest.TestCase):
    """The receipt collector and the Director mailbox, each made to raise an AttributeError inside the real poll."""

    def test_an_attribute_error_in_the_receipt_collector_leaves_the_other_services_served_and_is_retried(self):
        import hashlib, tempfile
        from pathlib import Path
        from kit.runtime.worker_receipts import ReceiptCollector
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(project="p", checkoutRoot=root, machine="m")
            action = "a" * 64
            area = Path(root) / (hashlib.sha256(b"p").hexdigest() + "-" + action)
            (area / "outbox").mkdir(parents=True)
            (area / "outbox" / "settle.json").write_text("{}")
            clock = [100.0]
            collector = ReceiptCollector(cfg, Mock(), clock=lambda: clock[0], enabled=lambda: True)
            fake = ServePollIsolationTests().services(collector=collector)
            with patch("kit.runtime.worker_receipts.receive", side_effect=AttributeError("get")) as receive, \
                    redirect_stderr(io.StringIO()):
                fake.poll()
                clock[0] += 5
                fake.poll()
            self.assertEqual(receive.call_count, 2, "retried at the next pass")
            self.assertEqual((fake.promotions.calls, fake.cleanup.calls), (2, 2))

    def test_an_attribute_error_in_the_director_mailbox_leaves_the_other_services_served_and_is_retried(self):
        from kit.runtime.director_channel import DirectorChannel
        channel = object.__new__(DirectorChannel)
        calls = []
        def boom(now):
            calls.append(now)
            raise AttributeError("get")
        channel.next_scan, channel.team_future, channel.cfg = 0, None, {}
        channel.scheduled_bootstrap = boom
        fake = ServePollIsolationTests().services(director_channel=channel)
        with patch("kit.runtime.director_channel.time.monotonic", side_effect=[10, 20]), \
                patch("kit.runtime.issue_team.service"), redirect_stderr(io.StringIO()):
            fake.poll()
            fake.poll()
        self.assertEqual(len(calls), 2)
        self.assertEqual((fake.promotions.calls, fake.cleanup.calls), (2, 2))


if __name__ == "__main__":
    unittest.main()
