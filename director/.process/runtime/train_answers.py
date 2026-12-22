"""A reason already given for a reviewer's comment is not asked of a developer again when the same comment comes back.

A draft train is rebuilt many times, and a reviewer that comments on one files the same text on the same file of the
next. A member pull request that answered such a comment with a reason (not an issue, handled elsewhere) and has not
changed since owes no new turn for it: the reason is posted on the new train's thread and the thread is resolved, by the
same closing path that resolves any answered comment (security_threads.resolve_answered). What a Task answered before is
read from its own record (comment_rounds.answered_before): the comment, the file and the reason. A comment is the same
when its file and its text, without the spacing, are the same."""
import hashlib
import re
import subprocess

from .dispatch import Refused

FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
LIMIT=400


def digest(body,*,kept=False):
    """The digest of a comment's text as the record keeps it (its first LIMIT characters, spacing and case ignored); `kept`
    when the text is already the record's own shortened copy."""
    from .convergence import short
    words=re.sub(r"\s+"," ",str(body or "") if kept else short(body,LIMIT)).strip().casefold()
    return hashlib.sha256(words.encode()).hexdigest()[:24] if words else None


def remembered(rows):
    """{(file, comment digest): the reason} of the reasons a Task gave earlier, from comment_rounds.answered_before's rows."""
    from .review_threads import answer_case
    found={}
    for row in rows:
        if answer_case(row.get("answer"))=="reasoned" and row.get("path") and digest(row.get("comment"),kept=True):
            found[(row["path"],digest(row["comment"],kept=True))]=row["answer"]
    return found


def reusable(rows,reasons):
    """[(thread row, its reason)] for the open train threads whose file and comment were answered with a reason before."""
    return [(row,reasons[(row["path"],row["digest"])]) for row in rows
            if row.get("train") and row.get("path") and row.get("digest") and (row["path"],row["digest"]) in reasons]


def reuse(binding,state,key,task,storage,fence,*,answered=None,resolve=None):
    """(the threads resolved with an earlier reason, the owed threads left): the answer given before is posted on each
    train thread it matches and the thread is resolved; nothing is sent to a developer for them."""
    from . import comment_rounds,review_threads
    from .security_threads import resolve_answered
    published=task.get("publication") or {}
    rows=review_threads.recorded(state,published.get("pr"),published.get("head")) if published.get("pr") else []
    if not any(row.get("train") and row.get("digest") for row in rows):
        return [],rows
    reasons=remembered((answered or comment_rounds.answered_before)(binding,state,int(key),task,storage))
    found=reusable(rows,reasons)
    if not found:
        return [],rows
    closed=(resolve or resolve_answered)(binding,published["pr"],published["head"],[row for row,_ in found],
                                         {number:reason for number,(_,reason) in enumerate(found,1)},fence,confirmed=True)
    return closed,[row for row in rows if row["thread"] not in closed]
