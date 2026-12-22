"""What the matcher reads as 'blocked for this pull request's own publication': the wordings reviewers found it missing or
wrongly excluding, with the pull request's own number never read as another Task."""
import unittest

from kit.runtime.qa_record import stale_rows

TABLE = "| Row | Result | Evidence |\n| --- | --- | --- |\n"


def stale(reason,**named):
    return stale_rows(TABLE+"| a | BLOCKED | "+reason+" |\n",**named)


class OwnPublicationTests(unittest.TestCase):
    def test_the_pull_requests_own_number_is_not_another_task(self):
        self.assertEqual(stale("PR #77 checks pending publication",pr=77),["a"])
        self.assertEqual(stale("pending the delivery of Task #12",pr=77),[])
        self.assertEqual(stale("pending publication of #482",pr=77),[])

    def test_the_wordings_of_a_row_waiting_for_its_own_publication_or_hosted_run(self):
        for reason in ("hosted CI environment pending publication","awaits CI","not yet published","PR not yet published",
                       "cannot run until publication","awaiting hosted CI"):
            with self.subTest(reason):
                self.assertEqual(stale(reason),["a"])

    def test_a_row_blocked_for_something_else_stays_blocked(self):
        for reason in ("no Azure environment; hosted run pending","owner decision pending","awaiting the owner's decision on publication policy",
                       "credentials pending"):
            with self.subTest(reason):
                self.assertEqual(stale(reason),[])


class NotATableTests(unittest.TestCase):
    def test_a_tilde_fence_an_html_comment_and_an_indented_code_block_hold_no_table(self):
        row = TABLE+"| a | BLOCKED | pending publication |\n"
        for name,text in {"tilde fence":"~~~\n"+row+"~~~\n","comment":"<!--\n"+row+"-->\n","one line comment":"<!-- "+row.replace("\n"," ")+" -->\n",
                          "indented code":"".join("    "+line+"\n" for line in row.splitlines())}.items():
            with self.subTest(name):
                self.assertEqual(stale_rows(text,pr=77),[])
        self.assertEqual(stale_rows("~~~\ncode\n~~~\n"+row,pr=77),["a"])
