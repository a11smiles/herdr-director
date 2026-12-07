import json
import subprocess
import unittest
from unittest.mock import patch

from tests.integration import provider_fixture


class DeliveryTests(unittest.TestCase):
    def refusal(self, hint="nothing was typed; check hc read t2, then retry"):
        error = dict(kind="unavailable",message="t2 is still starting: its output has not settled",hint=hint)
        return subprocess.CompletedProcess([],5,"",json.dumps({"error":error}))

    def test_confirmed_non_delivery_waits_then_delivers_the_same_message_once(self):
        accepted = subprocess.CompletedProcess([],0,"sent","")
        with patch.object(subprocess,"run",side_effect=[self.refusal(),accepted]) as invoke, patch("time.sleep"):
            self.assertIs(provider_fixture.send_when_ready("hc","t2","the exact value",{},deadline_seconds=10),accepted)
        self.assertEqual([call.args[0] for call in invoke.call_args_list],[["hc","send","t2","the exact value"]]*2)

    def test_ambiguous_delivery_is_never_repeated(self):
        refusal = self.refusal("delivery unknown")
        with patch.object(subprocess,"run",return_value=refusal) as invoke:
            self.assertIs(provider_fixture.send_when_ready("hc","t2","value",{}),refusal)
        invoke.assert_called_once()

    def test_startup_refusal_stops_at_deadline(self):
        refusal = self.refusal()
        with patch.object(subprocess,"run",return_value=refusal) as invoke, patch("time.monotonic",side_effect=[0,0,11]):
            self.assertIs(provider_fixture.send_when_ready("hc","t2","value",{},deadline_seconds=10),refusal)
        invoke.assert_called_once()
