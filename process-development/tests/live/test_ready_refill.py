"""Observe the hourly Ready verdict and the subsequent automatic issue assignment on a full project."""
import json
import os
from pathlib import Path
import time
import unittest

from test_director_pipeline import read_json


class ReadyRefill(unittest.TestCase):
    def test_hourly_ready_releases_an_issue_slot_to_the_waiting_architect(self):
        config=Path(os.environ["DIRECTOR_E2E_CONFIG"]).resolve()
        broker=config.parents[1]/"bin/process-broker"
        waiting=int(os.environ["DIRECTOR_E2E_WAITING_ISSUE"])
        limit=int(os.environ["DIRECTOR_E2E_ISSUE_CAP"])
        snapshot=lambda:read_json(broker,"state","--config",config)["state"]
        initial=snapshot()
        owner=initial["owner"]
        leads={issue:key for issue,key in initial["issueTeams"].items()
               if initial["actions"][key]["status"]=="acknowledged"}
        self.assertEqual(len(leads),limit)
        self.assertNotIn(str(waiting),initial["issueTeams"])
        print("Full project",initial["project"],"assigned issues",sorted(leads),"waiting issue",waiting,flush=True)
        deadline=time.monotonic()+int(os.environ.get("DIRECTOR_E2E_SECONDS","7200"))
        while time.monotonic()<deadline:
            state=snapshot()
            self.assertEqual((state["owner"],state["epoch"]),(owner,initial["epoch"]))
            replacement=state["actions"].get(state["issueTeams"].get(str(waiting)),{})
            if replacement:
                released=[state["actions"][key] for key in leads.values() if state["actions"][key].get("readyReceipt")]
                self.assertTrue(released,"A waiting issue was assigned before a Ready verdict released capacity")
                for lead in released:
                    verdict=lead["reviewVerdict"]
                    review=state["actions"][lead["readyReceipt"]]
                    task=state["tasks"].get(str(lead["issue"])) or state["migrationInventory"][str(lead["issue"])]
                    self.assertEqual(task["completionCheck"]["head"],review["head"])
                    self.assertEqual((lead["status"],lead["disposition"],review["stage"],review["disposition"],
                                      verdict["head"],verdict["status"]),
                                     ("settled","approved","delivery-review","approved",review["head"],"Ready"))
                    job=state["jobs"][review["slot"]]
                    self.assertEqual(job["job"],"completed-work-review")
                    self.assertEqual(job["verdicts"][str(lead["issue"])],verdict)
                if replacement.get("status")=="acknowledged":
                    terminal=read_json("hc","get","--json",replacement["terminal"])
                    self.assertEqual(terminal["state"],"live")
                    self.assertNotEqual(terminal["address"],owner["terminal"])
                    self.assertIn("application-architect",terminal["labels"]["herdr.tab"])
                    print("Ready releases",[(a["issue"],a["readyReceipt"]) for a in released],
                          "replacement",waiting,replacement["terminal"],flush=True)
                    return
            time.sleep(10)
        self.fail(f"Waiting issue #{waiting} did not receive an architect after the scheduled Ready review")
