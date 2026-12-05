"""The project-2 item-Status read (#486): ITEM_QUERY and project_item(). ../../scripts/set_status.py loads it through
library.load("board") and passes in its gh caller, the project's owner and number and its Status field's name (the
tracker's statusField, never a literal here); its docstring holds the exit codes. Output of the wrong shape raises
KeyError or TypeError, which set_status.py reports as exit 3.
"""
ITEM_QUERY = """query($owner: String!, $name: String!, $number: Int!, $statusField: String!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { projectItems(first: 100) { nodes {
    id
    project { number owner { ... on Organization { login } ... on User { login } } }
    fieldValueByName(name: $statusField) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
  } } } }
}"""


def project_item(gh, owner, project, repository, number, status_field):
    """{"id", "status"} of the issue's item on the owner's project (status None when unset), or None when the issue
    isn't on it. One GraphQL query about the one issue through gh, with every value a GraphQL variable (the Status
    field's name `status_field` included); items on other projects are skipped."""
    repository_owner, _, name = repository.partition("/")
    value = gh("api", "graphql", "-f", "query=" + ITEM_QUERY, "-f", "owner=" + repository_owner, "-f", "name=" + name,
               "-F", "number=%d" % number, "-f", "statusField=" + status_field)
    for node in value["data"]["repository"]["issue"]["projectItems"]["nodes"]:
        found = node["project"]
        if str(found["number"]) == project and found["owner"] == {"login": owner}:
            status = node["fieldValueByName"]
            return {"id": node["id"], "status": status["name"] if status is not None else None}
    return None
