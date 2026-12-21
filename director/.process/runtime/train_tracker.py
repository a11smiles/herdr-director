"""Read typed GitHub issue hierarchies and remove only a verified source's outgoing blocks."""
from .dispatch import Refused

# The login the project's built-in "Item closed" workflow writes as: a Done it wrote is not the owner's Done.
PROJECT_AUTOMATION = "github-project-automation"


STATUS = """query($id:ID!, $field:String!, $cursor:String) {
  node(id:$id) { ... on Issue {
    id issueType {name} projectItems(first:100, after:$cursor) {
      totalCount pageInfo {hasNextPage endCursor} nodes {
        id isArchived project {id}
        value:fieldValueByName(name:$field) { ... on ProjectV2ItemFieldSingleSelectValue {name creator{login}} }
      }
    }
  } }
}"""
PARENT = """query($id:ID!){node(id:$id){... on Issue{id parent{id}}}}"""
REMOVE = """mutation($source:ID!, $target:ID!) {
  removeBlockedBy(input:{issueId:$target, blockingIssueId:$source}) {clientMutationId}
}"""


class TrainTracker:
    def __init__(self, run, project, field):
        self.run, self.project, self.field = run, project, field
        config = run.config
        self.statuses = {config.ready:"Ready",config.merged:"Merged",config.done:"Done"}

    def request(self, query, **variables):
        args = ["api","graphql","-f","query="+query]
        for key,value in variables.items():
            args.extend(["-f",key+"="+value])
        return self.run.call(*args)["data"]

    def pages(self, issue, connection, query, **variables):
        seen, cursors = set(), set()
        total = None
        while True:
            node = self.request(query,id=issue,**variables)["node"]
            if node["id"] != issue:
                raise Refused("rollup issue identity changed")
            page = node[connection]
            if total is None:
                total = page["totalCount"]
            if type(total) is not int or total < 0 or page["totalCount"] != total:
                raise Refused("rollup inventory changed during pagination")
            for row in page["nodes"]:
                if not row or not row["id"] or row["id"] in seen:
                    raise Refused("incomplete rollup issue inventory")
                seen.add(row["id"])
            yield node,page["nodes"]
            info = page["pageInfo"]
            if info["hasNextPage"] is False:
                if len(seen) != total:
                    raise Refused("incomplete rollup page count")
                return
            cursor = info["endCursor"]
            if info["hasNextPage"] is not True or not cursor or cursor in cursors:
                raise Refused("incomplete rollup pagination")
            cursors.add(cursor)
            variables["cursor"] = cursor

    def item(self, issue):
        return self.detail(issue)[:3]

    def detail(self, issue):
        """(kind, status, project item id, login that wrote the status): one read."""
        matched = []
        kind = None
        for page_index, (node, rows) in enumerate(self.pages(issue,"projectItems",STATUS,field=self.field["name"])):
            observed = (node["issueType"] or {}).get("name")
            if page_index and kind != observed:
                raise Refused("issue type changed during rollup")
            kind = observed
            matched.extend(row for row in rows if row["project"]["id"] == self.project and row["isArchived"] is False)
        if len(matched) > 1:
            raise Refused("ambiguous rollup project item")
        row = matched[0] if matched else {}
        value = (row.get("value") or {}).get("name")
        status = self.statuses.get(value)
        if value is not None and status is None:
            status = ("other",value)
        creator = ((row.get("value") or {}).get("creator") or {}).get("login")
        return kind,status,row.get("id"),creator

    def read(self, issue):
        return self.item(issue)[:2]

    def read_parent(self, issue):
        node = self.request(PARENT,id=issue)["node"]
        if node["id"] != issue:
            raise Refused("rollup parent lookup identity changed")
        return node["parent"]["id"] if node["parent"] else None

    def related(self, issue, field):
        query = """query($id:ID!, $cursor:String){node(id:$id){... on Issue{
          id FIELD(first:100,after:$cursor){totalCount pageInfo{hasNextPage endCursor} nodes{id}}
        }}}""".replace("FIELD",field)
        return [row["id"] for _,rows in self.pages(issue,field,query) for row in rows]

    def read_children(self, issue):
        return self.related(issue,"subIssues")

    def dependents(self, issue):
        return self.related(issue,"blocking")

    def remove_block(self, source, target):
        self.request(REMOVE,source=source,target=target)

    def set_merged(self, issue, expected):
        _, status, item, creator = self.detail(issue)
        if status == "Merged" or (status == "Done" and creator != PROJECT_AUTOMATION):
            return
        if status == "Done":
            expected = status  # the project's own workflow wrote it when the issue closed: it is not the owner's
        if not item or status != expected:
            raise Refused("rollup status changed before the update")
        self.run.tools.status_write.write_status(self.run.gh,self.project,item,self.field,self.run.config.merged)
