"""Real GitHub data for exercising the Director in its private acceptance project."""
import json
import subprocess
import uuid


def gh(*args):
    return subprocess.check_output(["gh",*args],text=True,stderr=subprocess.PIPE,timeout=60).strip()


class PaletteFixture:
    def __init__(self, settings, case):
        self.repo=settings["project"]
        self.owner=self.repo.split("/")[0]
        self.created=[]
        self.run=uuid.uuid4().hex[:12]
        self.expected={}
        self.lanes={}
        self.board=settings["board"]
        metadata=json.loads(gh("project","view",str(self.board),"--owner",self.owner,"--format","json"))
        if (not self.repo.split("/")[-1].startswith("herdr-process-vetting-") or
                gh("repo","view",self.repo,"--json","isPrivate","--jq",".isPrivate")!="true" or
                not metadata["title"].startswith("Disposable Director ") or metadata.get("public") is not False):
            raise ValueError("Palette fixture requires a private disposable Director board and repository")
        if settings["base"] != gh("repo","view",self.repo,"--json","defaultBranchRef","--jq",".defaultBranchRef.name"):
            raise ValueError("The qualification base must be the GitHub default branch for native closing references")
        self.project=metadata["id"]
        self.iteration=settings["iteration"]
        self.status=settings["status"]

    def issue(self, kind, title, body, parent=None):
        url=gh("issue","create","-R",self.repo,"--type",kind,"--title",title+" ("+self.run+")","--body",body)
        number=int(url.rsplit("/",1)[1])
        self.created.append(number)
        print(f"Fixture {self.run} created {url}",flush=True)
        if parent:
            identity=gh("api",f"repos/{self.repo}/issues/{number}","--jq",".id")
            gh("api","-X","POST",f"repos/{self.repo}/issues/{parent}/sub_issues","-F","sub_issue_id="+identity)
        return number,url

    def release(self):
        while self.created:
            gh("issue","close",str(self.created[-1]),"-R",self.repo)
            self.created.pop()

    def assign_iteration(self, url):
        try:
            item=json.loads(gh("project","item-add",str(self.board),"--owner",self.owner,"--url",url,"--format","json"))
        except subprocess.CalledProcessError as error:
            if "Content already exists in this project" not in (error.stderr or ""):
                raise
            query="query($url:URI!){resource(url:$url){... on Issue{projectItems(first:100){nodes{id project{id}}}}}}"
            rows=json.loads(gh("api","graphql","-f","query="+query,"-f","url="+url))["data"]["resource"]["projectItems"]["nodes"]
            item=next((row for row in rows if row["project"]["id"]==self.project),None)
            if item is None:
                raise
        gh("project","item-edit","--project-id",self.project,"--id",item["id"],
           "--field-id",self.iteration["field"],"--iteration-id",self.iteration["value"])
        return item["id"]

    def seed(self):
        feature,_=self.issue("Feature","Publish a palette record","### Outcome\nProduce a machine-readable palette record.")
        paths=[f"palette-{self.run}-{part}.txt" for part in ("first","second","third")]
        parent,url=self.issue("Requirement","Provide the palette input record",
            "### Outcome\nA downstream consumer can read the palette as one record.\n\n### Acceptance criteria\n"
            +f"- [ ] 1. In the repository root, `paste -d: {' '.join(paths)}` prints exactly `ochre:teal:indigo` followed by one newline.",
            feature)
        items=[self.assign_iteration(url)]
        for path,color,lane in zip(paths,("ochre","teal","indigo"),("Trivial","Standard","High")):
            number,url=self.issue("Task","Supply the "+color+" input",
                f"### Outcome\nProvide the {color} palette input.\n\n### Acceptance criteria\n"
                +f"- [ ] 1. The root file `{path}` contains exactly `{color}` followed by a single newline.\n\n"
                +f"### Area\n- Lane: {lane}\n\n### Context\n- Budget: Unmeasured (development, QA, delivery).\n"
                +f"- Blocked by: none.\n- Verification: `printf '{color}\\n' | cmp - {path}` exits zero.\n\n"
                +f"### Write scope\n- `{path}`\n",parent)
            items.append(self.assign_iteration(url))
            self.expected[number]=(path,color+"\n")
            self.lanes[number]=lane
        for item in items:
            gh("project","item-edit","--project-id",self.project,"--id",item,
               "--field-id",self.status["field"],"--single-select-option-id",self.status["value"])
