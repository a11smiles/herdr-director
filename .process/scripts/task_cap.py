"""Read the configured board's ten-task In Progress limit for launch admission."""
from collections.abc import Mapping
import os


PARKED = "PROCESS_PARKED_TASKS"


def same_status(first, second):
    """Whether two status names are the same status: the board's spelling of one may differ in case from the
    settings' or from the name written here, and GitHub itself tells them apart by nothing else."""
    return isinstance(first, str) and isinstance(second, str) and first.casefold() == second.casefold()


def parked_tasks(environ=None):
    """This repository's Tasks that the process reports as In Progress with nobody at work: parked for their owner,
    held on a Question or on another Task, or held by the process. The broker names them when it runs the start
    (task_start.parked_env). In Progress means agents are working on it now, and the limit bounds that work: a Task
    that holds no team seat is not counted until it resumes. The limit itself stays where it is."""
    text = (os.environ if environ is None else environ).get(PARKED, "")
    return {int(part) for part in text.split(",") if part.strip().isdigit()}


def refusal_text(number, working, waiting, cap=10):
    listed = ", ".join('#%d "%s"' % task for task in working[:cap])
    left = ("; %d more %s In Progress, parked for the owner or held by the process, and not counted: %s"
            % (len(waiting), "is" if len(waiting) == 1 else "are", ", ".join("#%d" % task for task, _ in waiting))) if waiting else ""
    return ("Refused: #%d can't start: %d Tasks are In Progress (cap %d); the first %d by number: %s%s; "
            "nothing was changed." % (number, len(working), cap, cap, listed, left))


ISSUE_PROJECTS = """
query($owner:String!, $repo:String!, $issue:Int!, $field:String!, $cursor:String) {
  repository(owner:$owner,name:$repo) { issue(number:$issue) {
    projectItems(first:100,after:$cursor) { pageInfo {hasNextPage endCursor}
      nodes {id isArchived project {id} status:fieldValueByName(name:$field) {
        ... on ProjectV2ItemFieldSingleSelectValue {name} } } }
  } }
}"""
IN_PROGRESS = """
query($project:ID!, $field:String!, $filter:String!, $cursor:String) {
  node(id:$project) { ... on ProjectV2 {
    items(first:100,after:$cursor,query:$filter) { pageInfo {hasNextPage endCursor}
      nodes {id isArchived status:fieldValueByName(name:$field) {
        ... on ProjectV2ItemFieldSingleSelectValue {name} }
        content {__typename ... on Issue {number title issueType {name} repository {nameWithOwner}}}
      }
    }
  } }
}"""


class Failure(ValueError):
    """A complete task-cap observation could not be obtained."""


class TaskLimit:
    Failure = Failure

    def __init__(self, config, gh):
        self.gh = gh
        self.REPOSITORY = config["repository"]["slug"]
        self.tracker = config["tracker"]
        self.project_id = None

    def board(self, timeout):
        if self.project_id is None:
            view = self.gh("project","view",str(self.tracker["number"]),"--owner",self.tracker["owner"],
                           "--format","json",timeout=timeout)
            if not isinstance(view.get("id"),str) or not view["id"]:
                raise Failure("missing project ID")
            self.project_id = view["id"]
        return self.project_id

    def rows(self, query, variables, path, timeout):
        args = ["api","graphql","-f","query="+query,"-f","field="+self.tracker["statusField"]]
        for key,value in variables.items():
            args.extend(["-F" if type(value) is int else "-f",f"{key}={value}"])
        cursor, cursors, seen = [], set(), set()
        while True:
            response = self.gh(*args,*cursor,timeout=timeout)
            if response.get("errors"):
                raise Failure("partial task-cap inventory")
            page = response["data"]
            for key in path:
                page = page[key]
            if not isinstance(page["nodes"],list):
                raise Failure("missing task-cap page")
            for row in page["nodes"]:
                if not isinstance(row["id"],str) or not row["id"] or row["id"] in seen or type(row["isArchived"]) is not bool:
                    raise Failure("invalid task-cap inventory")
                seen.add(row["id"])
                if not row["isArchived"]:
                    yield row
            info = page["pageInfo"]
            if info["hasNextPage"] is False:
                return
            after = info["endCursor"]
            if info["hasNextPage"] is not True or not isinstance(after,str) or not after or after in cursors:
                raise Failure("incomplete task-cap inventory")
            cursors.add(after)
            cursor = ["-f","cursor="+after]

    def issue(self, number, timeout):
        return self.gh("api",f"repos/{self.REPOSITORY}/issues/{number}",timeout=timeout)

    def project_item(self, repository, number, timeout):
        project = self.board(timeout)
        owner, repo = repository.split("/")
        variables = dict(owner=owner,repo=repo,issue=number)
        for row in self.rows(ISSUE_PROJECTS,variables,("repository","issue","projectItems"),timeout):
            if row["project"]["id"] == project:
                return dict(status=row["status"]["name"] if row["status"] is not None else None)
        return None

    def in_progress_tasks(self, timeout=None):
        field = self.tracker["statusField"]
        variables = dict(project=self.board(timeout),filter=f'"{field}":"In Progress"')
        found = []
        for row in self.rows(IN_PROGRESS,variables,("node","items"),timeout):
            content = row["content"]
            if content is None:
                raise Failure("unreadable In Progress item")
            if (content["__typename"] == "Issue" and same_status((row["status"] or {}).get("name"), "In Progress")
                    and (content["issueType"] or {}).get("name") == "Task"):
                found.append((content["repository"]["nameWithOwner"],content["number"],content["title"]))
        return sorted(found,key=lambda item:(item[1],item[0]))

    def cap_refusal(self, number, timeout=None):
        mine = self.REPOSITORY.casefold()
        rows = [(repo,issue,title) for repo,issue,title in self.in_progress_tasks(timeout) if (repo.casefold(),issue) != (mine,number)]
        parked = parked_tasks()
        working = [(issue,title) for repo,issue,title in rows if not (repo.casefold() == mine and issue in parked)]
        waiting = [(issue,title) for repo,issue,title in rows if repo.casefold() == mine and issue in parked]
        return refusal_text(number,working,waiting) if len(working) >= 10 else None

    def start_refusal(self, number, timeout=None):
        kind = self.issue(number,timeout).get("type")
        if kind is not None and (not isinstance(kind,Mapping) or not isinstance(kind.get("name"),str)):
            raise Failure("invalid issue type")
        if kind and kind["name"] == "Task":
            current = self.project_item(self.REPOSITORY,number,timeout)
            if current is None or current["status"] is None or any(
                    same_status(current["status"], name) for name in ("Todo","Planned")):
                return self.cap_refusal(number,timeout)
        return None
