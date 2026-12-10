import unittest
from unittest.mock import Mock

from kit.runtime.backlog import Refused,settle_merged,siblings_merged


class Tracker:
    def __init__(self,rows,children=None):
        self.rows=rows
        self.children=children or {}
        self.status={}
        self.blocks=[]

    def read(self,issue):
        return self.rows[issue]

    def read_children(self,issue):
        return self.children[issue]


class MergeStepTests(unittest.TestCase):
    def test_siblings_merged_only_counts_children_of_the_verified_kind(self):
        rows={1:("Task","Merged"),2:("Task","Done"),3:("Bug","In Progress"),4:("Task","Ready"),5:("Task",""),6:(None,"Done")}
        for children,expected in (([1,2],True),([1,2,3],True),([1,4],False),([4,1],False)):
            with self.subTest(children=children):
                self.assertIs(siblings_merged(Tracker(rows,{9:children}),9,1,"Task"),expected)

    def test_siblings_merged_refuses_inconsistent_links_and_unreadable_children(self):
        rows={1:("Task","Merged"),2:("Task","Done"),5:("Task",""),6:(None,"Done"),7:("Bug","Done")}
        for children,message in (([2],"links disagree"),([1,6],"incomplete child type"),([1,5],"incomplete child status")):
            with self.subTest(children=children),self.assertRaisesRegex(Refused,message):
                siblings_merged(Tracker(rows,{9:children}),9,1,"Task")
        with self.assertRaisesRegex(Refused,"incomplete child type"):
            siblings_merged(Tracker(dict(rows,**{1:("Bug","Done")}),{9:[1]}),9,1,"Task")

    def test_settle_merged_writes_once_releases_dependents_and_verifies_both_reads(self):
        for status,writes in (("Ready",1),("Merged",0),("Done",0)):
            with self.subTest(status=status):
                tracker=Mock()
                tracker.read.return_value=("Task","Merged")
                tracker.dependents.side_effect=[[8,9],[]]
                settle_merged(tracker,3,status)
                self.assertEqual(tracker.set_merged.call_count,writes)
                if writes:
                    tracker.set_merged.assert_called_once_with(3,expected="Ready")
                self.assertEqual([c.args for c in tracker.remove_block.call_args_list],[(3,8),(3,9)])
        tracker=Mock()
        tracker.read.return_value=("Task","Ready")
        with self.assertRaisesRegex(Refused,"status write has not been verified"):
            settle_merged(tracker,3,"Ready")
        tracker.remove_block.assert_not_called()
        tracker=Mock()
        tracker.read.return_value=("Task","Done")
        tracker.dependents.return_value=[8]
        with self.assertRaisesRegex(Refused,"dependency removal has not been verified"):
            settle_merged(tracker,3,"Done")
