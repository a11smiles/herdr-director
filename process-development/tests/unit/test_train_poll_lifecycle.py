import unittest
from unittest.mock import Mock

from kit.runtime.assembly_service import AssemblyService
from kit.runtime.promotion import PromotionService


class TrainPollLifecycleTests(unittest.TestCase):
    def test_stopped_director_reserves_no_train_executor_and_start_enables_both(self):
        for service_type in (AssemblyService, PromotionService):
            with self.subTest(service=service_type.__name__):
                enabled = Mock(return_value=False)
                service = service_type({}, None, enabled)
                self.addCleanup(service.close)
                with unittest.mock.patch.object(service.pool, "submit") as submit:
                    service.poll()
                    submit.assert_not_called()
                    enabled.return_value = True
                    service.poll()
                    submit.assert_called_once()
