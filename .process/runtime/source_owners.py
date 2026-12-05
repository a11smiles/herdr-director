"""Resolve cited default-branch lines to their commits and the merged PRs that own them."""
import re
import subprocess

from .dispatch import Refused
from .delivery import SHA
from .requirement_review import verify_source
from .tracker import query


def source_commits(root,revision,ref):
    verify_source(root,revision,ref)
    git=["git","--no-replace-objects","--literal-pathspecs","-C",root]
    content=subprocess.check_output([*git,"cat-file","blob",ref["blob"]],timeout=60)
    excerpt=ref["quote"].encode()
    pos=content.find(excerpt)
    if pos<0:
        raise Refused("could not locate the cited source in the pinned blob")
    if content.find(excerpt,pos+1)>=0:
        return []
    first=1+content.count(b"\n",0,pos)
    last=first+excerpt.rstrip(b"\n").count(b"\n")
    blamed=subprocess.check_output([*git,"blame","--line-porcelain","-L",f"{first},{last}",revision,"--",ref["path"]],timeout=90)
    return sorted({m[1].decode() for m in re.finditer(rb"(?m)^([0-9a-f]{40}|[0-9a-f]{64}) [0-9]+ [0-9]+(?: [0-9]+)?$",blamed)})


def landed_source_owners(binding,root,packet,report,*,read=query):
    from .scope_reconciliation import contribution_owners
    origins={}
    merges={}
    links={}
    for row in report["criteria"]:
        attributed=set()
        for ref in row["implementation"]+row["verification"]:
            key=(ref["path"],ref["blob"],ref["quote"])
            if key not in origins:
                origins[key]=source_commits(root,packet["revision"],ref)
            for oid in origins[key]:
                if oid not in merges:
                    pages=read(["api","--paginate","--slurp",f"repos/{binding['slug']}/commits/{oid}/pulls?per_page=100"])
                    if not isinstance(pages,list) or not pages or any(not isinstance(p,list) for p in pages):
                        raise Refused("associated PR inventory is incomplete")
                    numbers=set()
                    for page in pages:
                        for pr in page:
                            if not pr.get("merged_at") or pr["base"]["repo"]["full_name"].casefold()!=binding["slug"].casefold():
                                continue
                            n=pr["number"]
                            if type(n)!=int or n<1 or n in numbers or not SHA.fullmatch(pr["merge_commit_sha"]):
                                raise Refused("inconsistent merged PR ownership evidence")
                            merged=pr["merge_commit_sha"]
                            exists=subprocess.run(["git","--no-replace-objects","-C",root,"cat-file","-e",merged+"^{commit}"],
                                                  capture_output=True,timeout=60)
                            if exists.returncode:
                                continue
                            reachable=subprocess.run(["git","--no-replace-objects","-C",root,"merge-base","--is-ancestor",
                                                      merged,packet["revision"]],capture_output=True,timeout=60)
                            if reachable.returncode==1:
                                continue
                            if reachable.returncode:
                                raise Refused("could not verify the landed commit on the measured default branch")
                            numbers.add(n)
                            if n not in links:
                                links[n]=dict(pr=n,merge=pr["merge_commit_sha"],
                                              tasks=contribution_owners(binding,n,pr["merge_commit_sha"],read,merged=True))
                    merges[oid]=numbers
                attributed.update(merges[oid])
        if attributed:
            yield dict(criterion=row["criterion"],pulls=[links[n] for n in sorted(attributed)])
