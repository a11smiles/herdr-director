"""Every free seat that has a ready queue entry is filled by one pass, not one seat for each pass."""
import copy
import tempfile
import unittest


def waiting(world, issues):
    """Existing pull requests of the earliest iteration that waited for a seat, each resumed and ready (as #451 is)."""
    entry = copy.deepcopy(world.store.state["migrationInventory"]["451"])
    entry["row"] = dict(entry["row"], iteration="MVP1")
    entry["iterationStart"] = "2026-12-01"
    for offset, issue in enumerate(issues):
        world.store.state["migrationInventory"][str(issue)] = dict(copy.deepcopy(entry), pr=460 + issue % 100, slotWait=world.now - 3600 + offset,
                                                                    row=dict(entry["row"], issue=issue))


class OnePassTests(unittest.TestCase):
    def test_three_free_seats_and_three_ready_queue_entries_are_all_seated_by_one_pass(self):
        from liveness_world import seated, two_iterations
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 3
            waiting(world, [451, 452, 453])
            with world.installed():
                world.step(60)
                self.assertEqual(seated(world), (3, {451, 452, 453}))

    def test_two_ready_entries_and_three_free_seats_seat_both(self):
        from liveness_world import seated, two_iterations
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 3
            waiting(world, [451, 452])
            with world.installed():
                world.step(60)
                self.assertEqual(seated(world), (3, {451, 452}))

    def test_the_seat_cap_still_holds_with_more_entries_than_seats(self):
        from liveness_world import seated, two_iterations
        with tempfile.TemporaryDirectory() as root:
            world = two_iterations(root, ready=False)
            world.seats = 2
            waiting(world, [451, 452, 453])
            with world.installed():
                world.step(60)
                cap, held = seated(world)
                self.assertEqual((cap, len(held), held <= {451, 452, 453}), (2, 2, True))
                self.assertIn(451, held)

    def registered(self, world, issues):
        for offset, issue in enumerate(issues):
            world.store.state["tasks"][str(issue)] = dict(
                stage="development", active=None, slotWait=world.now - 3600 + offset, iterationStart="2026-12-01",
                scope_evidence="e", slotEpoch=world.store.state["epoch"], criteria=["It works."])

    def test_registered_tasks_and_queued_pull_requests_are_seated_together_in_one_pass_up_to_the_free_seats(self):
        from liveness_world import seated, two_iterations
        for tasks, pulls, seats, expected in (((777,), (451,), 3, {777, 451}), ((777, 778), (451,), 3, {777, 778, 451}),
                                              ((777,), (451, 452), 3, {777, 451, 452}), ((777, 778, 779), (451, 452), 4, None)):
            with self.subTest(tasks=tasks, pulls=pulls, seats=seats), tempfile.TemporaryDirectory() as root:
                world = two_iterations(root, ready=False)
                world.seats = seats
                waiting(world, list(pulls))
                self.registered(world, tasks)
                with world.installed():
                    failed = world.step(60)
                    cap, held = seated(world)
                    self.assertEqual((failed, cap), ([], seats))
                    if expected:
                        self.assertEqual(held, expected)
                    else:
                        # more entries than seats: the cap holds and nothing is left waiting while a seat is free
                        self.assertEqual(len(held), seats)


if __name__ == "__main__":
    unittest.main()
