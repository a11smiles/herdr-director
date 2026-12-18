import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime.task_publication import KEPT, amend_description, corrected_description, owned_sections

BLOCK = '<!-- pr-metadata:\n{"schemaVersion": 1, "head": "%s"}\n-->'
ORIGINAL = "## Result\n\nSentry starts in the entry file.\n\n## QA\n\nverify failed on the first head "
PROPOSED = "## Result\n\nSentry starts in the entry file.\n\n## QA\n\nverify passed on the corrected head"


class DescriptionOwnershipTests(unittest.TestCase):
    def corrected(self, current, original=ORIGINAL, proposed=PROPOSED, keep="verify passed on the corrected head"):
        with tempfile.TemporaryDirectory() as tmp:
            old = json.dumps(dict(issue=7, branch="issue-7", head="old", body=original)).encode()
            digest = hashlib.sha256(old).hexdigest()
            (Path(tmp)/digest).write_bytes(old)
            return corrected_description(dict(pr=12, head="old", body=current), dict(pr=12, head="old", handoff=digest),
                                         dict(head="new", branch="issue-7", body=proposed), 7, tmp, keep)

    def test_the_block_the_process_wrote_after_the_handoff_is_not_an_independent_edit(self):
        # The writer appends to the handoff's last line, which the correction also changes.
        written = ORIGINAL + "\n\n" + BLOCK % "old" + "\n\nRefs #33"
        corrected = amend_description(written, ORIGINAL, PROPOSED)
        self.assertEqual(corrected, PROPOSED + "\n\n" + BLOCK % "old" + "\n\nRefs #33")
        self.assertEqual(amend_description(corrected, ORIGINAL, PROPOSED), corrected)

    def test_the_corrected_handoff_brings_its_own_block_when_it_has_one(self):
        corrected = self.corrected(ORIGINAL + "\n\n" + BLOCK % "old", ORIGINAL + "\n\n" + BLOCK % "old",
                                   PROPOSED + "\n\n" + BLOCK % "new")
        self.assertEqual(corrected, PROPOSED + "\n\n" + BLOCK % "new")

    def test_an_edit_elsewhere_merges_and_the_block_returns_after_the_new_handoff(self):
        edited = ORIGINAL.replace("## Result", "Owner: release with the next train.\n\n## Result")
        corrected = self.corrected(edited + "\n\n" + BLOCK % "old")
        self.assertEqual(corrected, PROPOSED.replace("## Result", "Owner: release with the next train.\n\n## Result")
                         + "\n\n" + BLOCK % "old")

    def test_an_overlapping_edit_is_kept_between_the_handoff_and_the_block(self):
        edited = ORIGINAL.replace("verify failed on the first head ", "verify failed; I reran it by hand")
        corrected = self.corrected(edited + "\n\n" + BLOCK % "old")
        self.assertEqual(owned_sections(corrected), (PROPOSED, ["verify failed; I reran it by hand"], BLOCK % "old"))
        self.assertEqual(corrected.count(KEPT), 1)
        # A later correction keeps the same lines once and still publishes.
        later = self.corrected(corrected, PROPOSED, PROPOSED + ", twice", "twice")
        self.assertEqual(owned_sections(later), (PROPOSED + ", twice", ["verify failed; I reran it by hand"], BLOCK % "old"))

    def test_a_merge_that_would_alter_the_approved_qa_report_keeps_the_report_whole(self):
        edited = ORIGINAL.replace("Sentry starts", "Sentry sometimes starts")
        proposed = PROPOSED.replace("## Result", "## Outcome")
        corrected = self.corrected(edited, ORIGINAL, proposed, keep="Sentry starts in the entry file.")
        self.assertEqual(owned_sections(corrected), (proposed, ["Sentry sometimes starts in the entry file."], ""))


if __name__ == "__main__":
    unittest.main()
