"""Write one Status on a project item and read it back: the function every script that sets a status through GraphQL
shares (set-verdict for the reviewer's verdicts; the train scripts for Not Ready and Merged). Load it by path (a script
run as `python3 -I` has no import path of its own):

    spec = importlib.util.spec_from_file_location("status_write", os.path.join(PROCESS, "scripts", "status_write.py"))

It shares the gh_process transport and its Failure type with the train commands. The importer passes the transport
as `gh` so the run can record GitHub calls and verify their results.

write_status(gh, project_id, item_id, field, name) runs one updateProjectV2ItemFieldValue mutation for the option
called `name` and one node(id: item_id) read-back, and returns the name read. It writes only `name`: which statuses a
caller may set is that caller's policy, never decided here. `field` is {"id", "name", "options": [{"id", "name"}]}, as
the importer's read gives it, so the option ID is looked up by name once per run and never written down. A read-back
that differs raises Mismatch (its `read` is what the item holds); an option the field lacks, a failed call or output of
the wrong shape (KeyError, TypeError) is a Failure or those errors, which the importer reports as exit 3.

call(gh, *args, parse=True) runs one gh call and turns a rate-limit signal into RateLimited (a Failure): a
set_status.RateLimited from gh (the local gate's refusal, exit 75, whatever its text), gh's error
text, or a GraphQL response that holds a top-level `errors` key, naming RATE_LIMITED, an API or secondary rate limit,
abuse detection, retry-after or HTTP 429. Any other `errors` key is a Failure. Importers end a RateLimited with
exit 75 after writing their local state.
"""
import json
import re
import gh_process as set_status

Failure = set_status.Failure
# A rate-limit signal in gh's error text or in a GraphQL error: GitHub's names for the primary and the secondary
# limit, and HTTP 429 as a whole number (not part of a longer one).
RATE_LIMIT = re.compile(r"RATE_LIMITED|API rate limit exceeded|secondary rate limit|abuse detection|retry-after"
                        r"|(?<![0-9])429(?![0-9])", re.IGNORECASE)
MUTATION = """mutation($project: ID!, $item: ID!, $field: ID!, $option: String!) {
  updateProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item, fieldId: $field,
    value: {singleSelectOptionId: $option}}) { projectV2Item { id } }
}"""
READ_BACK = """query($item: ID!, $field: String!) {
  node(id: $item) { ... on ProjectV2Item {
    fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
  } }
}"""


class RateLimited(Failure):
    """GitHub's rate limit ended a call; the importer writes its state and exits 75."""


class Mismatch(Failure):
    """The read-back differs from what was written; `read` is the name the item holds (None when it has none)."""

    def __init__(self, read, wrote):
        super().__init__("read back %s after writing %s" % (read, wrote))
        self.read, self.wrote = read, wrote


def failure(message):
    """RateLimited when the message carries a rate-limit signal, otherwise a Failure."""
    return (RateLimited if RATE_LIMIT.search(message) else Failure)(message)


def call(gh, *args, parse=True):
    """gh(*args, parse=parse), with a rate limit as RateLimited and a GraphQL `errors` response as a Failure."""
    try:
        value = gh(*args, parse=parse)
    except set_status.RateLimited as error:  # the gate's own refusal (exit 75) has no signal in its text
        raise RateLimited(str(error))
    except Failure as error:
        raise failure(str(error))
    # `parse and` is redundant, so no input tells this guard from one without it (QA's mutant M32). With parse=False
    # the gh the importer passes (set_status.gh, or set-verdict's Run.gh, which returns what set_status.gh gave it)
    # returns raw stdout bytes (set_status.gh: `if not parse: return done.stdout`), and bytes is never a dict, so
    # isinstance(value, dict) is already False there.
    if parse and isinstance(value, dict) and "errors" in value:
        raise failure("gh %s returned errors: %s" % (" ".join(args[:2]), json.dumps(value["errors"])[:500]))
    return value


def option_id(field, name):
    """The ID of the option called `name` in the field's options; a Failure when the field has none."""
    for option in field["options"]:
        if option["name"] == name:
            return option["id"]
    raise Failure("the %s field has no option %s" % (field["name"], name))


def write_status(gh, project_id, item_id, field, name):
    """Set the item's field to the option `name`, read it back, and return the name read; Mismatch when it differs."""
    option = option_id(field, name)
    call(gh, "api", "graphql", "-f", "query=" + MUTATION, "-f", "project=" + project_id, "-f", "item=" + item_id,
         "-f", "field=" + field["id"], "-f", "option=" + option)
    value = call(gh, "api", "graphql", "-f", "query=" + READ_BACK, "-f", "item=" + item_id,
                 "-f", "field=" + field["name"])["data"]["node"]["fieldValueByName"]
    read = value["name"] if value is not None else None
    if read != name:
        raise Mismatch(read, name)
    return read
