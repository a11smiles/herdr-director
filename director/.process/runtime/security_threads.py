"""Resolve the original security thread only after a signed independent recheck at the corrected head."""
import re

from .dispatch import Refused
from .tracker import query


THREAD="""query($id:ID!){node(id:$id){... on PullRequestReviewThread{id isResolved path
  pullRequest{number headRefOid state repository{nameWithOwner}} comments(first:2){totalCount nodes{
    fullDatabaseId body originalLine originalCommit{oid} author{login} pullRequestReview{fullDatabaseId}
  }}}}}"""
RESOLVE="""mutation($id:ID!){resolveReviewThread(input:{threadId:$id}){thread{id isResolved}}}"""


def resolve_verified(binding,action,packet,report,unresolved,fence,*,read=query):
    if action["disposition"]!="approved" or report["verdict"]!="pass" or report["head"]!=action["head"]:
        raise Refused("verified corrected head required for security thread resolution")
    prior=packet["rechecks"]
    results=report["rechecks"]
    if not all(r["fixed"] for r in results) or [r["id"] for r in results]!=[p["id"] for p in prior]:
        raise Refused("security rechecks must verify every assigned finding")
    targets={}
    for item,result in zip(prior,results):
        finding=item["finding"]
        key=(str(item["review"]),item["head"],finding["path"],finding["line"],f'[{finding["level"]}] {finding["body"]}')
        targets[key]=f'Verified at {action["head"]}. '+result["evidence"]
    caller=read(["api","user"])["login"]
    def observe(thread):
        reply=read(["api","graphql","-f","query="+THREAD,"-f","id="+thread])
        node=(reply.get("data") or {}).get("node") or {}
        pr=node.get("pullRequest") or {}
        if (reply.get("errors") or node.get("id")!=thread or pr.get("number")!=action["pr"] or pr["state"]!="OPEN"
                or pr["headRefOid"]!=action["head"] or pr["repository"]["nameWithOwner"].casefold()!=binding["slug"].casefold()):
            raise Refused("review thread no longer belongs to the expected open PR head")
        return node
    for row in unresolved:
        if not any(item["finding"]["path"]==row["path"] for item in prior):
            continue
        thread=row["thread"]
        node=observe(thread)
        comments=node["comments"]
        if node["isResolved"] or comments["totalCount"] not in (1,2) or len(comments["nodes"])!=comments["totalCount"]:
            continue
        original=comments["nodes"][0]
        if (original.get("author") or {}).get("login")!=caller:
            continue
        key=(str(original["pullRequestReview"]["fullDatabaseId"]),original["originalCommit"]["oid"],
             node["path"],original["originalLine"],original["body"])
        body=targets.get(key)
        if not body:
            continue
        if comments["totalCount"]==1:
            fence()
            if observe(thread)!=node:
                raise Refused("security thread changed before replying")
            endpoint=f'repos/{binding["slug"]}/pulls/{action["pr"]}/comments/{original["fullDatabaseId"]}/replies'
            read(["api","--method","POST",endpoint,"-f","body="+body])
        latest=observe(thread)
        replies=latest["comments"]
        if (latest["isResolved"] or replies["totalCount"]!=2 or len(replies["nodes"])!=2 or
                replies["nodes"][0]!=original or (replies["nodes"][1].get("author") or {}).get("login")!=caller
                or replies["nodes"][1]["body"]!=body):
            continue
        fence()
        response=read(["api","graphql","-f","query="+RESOLVE,"-f","id="+thread])
        if response.get("errors") or not observe(thread)["isResolved"]:
            raise Refused("security thread resolution needs readback")


ADVISORY=("Advisory finding of the security review that passed this pull request at %s. It does not hold the "
          "delivery back. Program manager: file it in the backlog if it should be corrected.")


def resolve_advisory(binding,pr,head,review,unresolved,fence,*,read=query):
    """Close the threads a passing security review opened on the head it passed. They advise; they never block."""
    caller=read(["api","user"])["login"]
    closed=0
    for row in unresolved:
        reply=read(["api","graphql","-f","query="+THREAD,"-f","id="+row["thread"]])
        node=(reply.get("data") or {}).get("node") or {}
        pull=node.get("pullRequest") or {}
        comments=(node.get("comments") or {}).get("nodes") or []
        if (reply.get("errors") or node.get("isResolved") or not comments or pull.get("number")!=pr
                or pull.get("headRefOid")!=head or (comments[0].get("author") or {}).get("login")!=caller
                or str((comments[0].get("pullRequestReview") or {}).get("fullDatabaseId"))!=str(review)):
            continue
        fence()
        if len(comments)==1:
            read(["api","--method","POST",f'repos/{binding["slug"]}/pulls/{pr}/comments/{comments[0]["fullDatabaseId"]}/replies',
                  "-f","body="+ADVISORY % head])
        response=read(["api","graphql","-f","query="+RESOLVE,"-f","id="+row["thread"]])
        if not response.get("errors"):
            closed+=1
    return closed


TAIL="""query($id:ID!){node(id:$id){... on PullRequestReviewThread{id isResolved
  pullRequest{number headRefOid state} first:comments(first:1){nodes{fullDatabaseId}}
  last:comments(last:1){nodes{body author{login}}}}}}"""
ANSWER=re.compile(r"^[ \t]*(?:[-*][ \t]+)?Thread[ \t]+#?([0-9]+)[ \t]*:[ \t]*(\S.*?)[ \t]*$",re.I|re.M)
ANSWERED="Answered by the developer's correction at %s, which independent QA approved: %s"
UNANSWERED="the correction's commit message gives no separate line for this comment"


def developer_answers(binding,base,head,*,read=query):
    """The developer's line for each numbered review comment, from the commit messages of its correction."""
    answers={}
    for row in read(["api",f'repos/{binding["slug"]}/compare/{base}...{head}']).get("commits") or []:
        for found in ANSWER.finditer((row.get("commit") or {}).get("message") or ""):
            answers[int(found.group(1))]=found.group(2)[:1000]
    return answers


def resolve_answered(binding,pr,head,threads,answers,fence,*,read=query):
    """Post the developer's answer on each review comment its correction was sent, and resolve the comment. Returns
    the threads that are resolved; a comment that left this open PR head is passed over."""
    caller=read(["api","user"])["login"]
    closed=[]
    for number,row in enumerate(threads,1):
        reply=read(["api","graphql","-f","query="+TAIL,"-f","id="+row["thread"]])
        node=(reply.get("data") or {}).get("node") or {}
        pull=node.get("pullRequest") or {}
        opened=((node.get("first") or {}).get("nodes") or [{}])[0]
        latest=((node.get("last") or {}).get("nodes") or [{}])[0]
        if (reply.get("errors") or node.get("id")!=row["thread"] or pull.get("number")!=pr or pull.get("state")!="OPEN"
                or pull.get("headRefOid")!=head or not opened.get("fullDatabaseId")):
            continue
        if not node["isResolved"]:
            body=ANSWERED % (head,answers.get(number) or UNANSWERED)
            fence()
            if ((latest.get("author") or {}).get("login"),latest.get("body"))!=(caller,body):
                read(["api","--method","POST",f'repos/{binding["slug"]}/pulls/{pr}/comments/{opened["fullDatabaseId"]}/replies',
                      "-f","body="+body])
            if read(["api","graphql","-f","query="+RESOLVE,"-f","id="+row["thread"]]).get("errors"):
                raise Refused("a review comment could not be resolved after its answer was posted")
        closed.append(row["thread"])
    return closed
