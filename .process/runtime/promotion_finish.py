"""Drive final train description, independent provenance and exact-body promotion from durable receipts."""
import json

from .authority import canonical
from .dispatch import BudgetExhausted,Refused
from .plans import read_plan,save_bytes
from .promotion_record import final_description,publish_final_description,promote_verified
from .pull_review import ReviewEvidenceChanged
from .train_provenance import draft_provenance
from .train_report import publish_report,report_confirmed


WRITES = {"publish-final-description","report-train-provenance","correct-train-description"}
STEPS = WRITES|{"verify-promotion-provenance","review-train-provenance","assess-train-provenance",
               "verify-reported-train","merge-verified-train"}


def matching_source(first,second):
    left,right = first.get("train") or {},second.get("train") or {}
    return first.get("branch")==second.get("branch") and all(left.get(k)==right.get(k) for k in ("pr","head","base","merge"))


def finish(binding,observation,slot,candidate,state,storage,lock,read_record,observe,fence,assess,*,
           describe=final_description,write=publish_final_description,measure=draft_provenance,report=publish_report,
           merge=promote_verified):
    step = candidate["next"]
    new_observation = observation
    def confirm_body(digest):
        found = observe(binding,slot)
        if not matching_source(observation,found) or found["train"]["body"]!=digest:
            raise ReviewEvidenceChanged("promotion description differs from its writer's readback")
        return found
    if step=="verify-promotion-provenance":
        original = read_record(binding,observation["train"])
        intent = describe(binding,observation,candidate,storage,original)
        changes = dict(next="publish-final-description",descriptionIntent=intent)
    elif step=="publish-final-description":
        intent = candidate["descriptionIntent"]
        fence()
        digest = write(binding,intent,storage,lock)
        new_observation = confirm_body(digest)
        changes = dict(next="review-train-provenance",publication=intent["publication"],metadata=intent["metadata"])
    elif step in {"review-train-provenance","verify-reported-train"}:
        latest = measure(binding,candidate["publication"],candidate["metadata"],storage)
        digest = save_bytes(storage,canonical(latest))
        if latest["body"]!=observation["train"]["body"]:
            raise ReviewEvidenceChanged("promotion body changed during its provenance check")
        changes = dict(next="assess-train-provenance",provenance=digest)
        if step=="verify-reported-train" and latest["body"]==candidate["provenanceReport"]["body"]:
            action = state["actions"][candidate["provenanceReview"]]
            prior = json.loads(read_plan(storage,action["evidence"]))
            if report_confirmed(prior,latest):
                changes = dict(next="merge-verified-train",verifiedProvenance=digest)
    elif step=="assess-train-provenance":
        if not assess:
            return observation,None,None
        try:
            action = assess(slot,candidate,storage)
        except BudgetExhausted:
            changes = dict(next="reconcile-promotion-provenance-limit")
        else:
            if not action or action["status"]!="settled":
                return observation,None,None
            following = {"approved":"report-train-provenance","revision-required":"correct-train-description",
                         "exhausted":"reconcile-promotion-provenance-limit"}[action["disposition"]]
            changes = dict(next=following,provenanceReview=action["id"],assessment=action["assessment"])
    elif step in {"report-train-provenance","correct-train-description"}:
        correction = step=="correct-train-description"
        action = state["actions"][candidate["provenanceReview"]]
        fence()
        published = report(binding,candidate,action,storage,lock,correction=correction)
        new_observation = confirm_body(published["body"])
        changes = (dict(next="review-train-provenance",descriptionCorrection=published) if correction
                   else dict(next="verify-reported-train",provenanceReport=published))
    elif step=="merge-verified-train":
        fence()
        result = merge(binding,observation,candidate,storage,lock)
        if result is None:
            return observation,candidate,None
        landed = observe(binding,slot)
        train = landed["train"] or {}
        if (landed["branch"]!=observation["branch"] or train.get("pr")!=observation["train"]["pr"]
                or train.get("head")!=observation["train"]["head"] or train.get("merge")!=result["verified_merge"]
                or result["left"] or not isinstance(result["verified_tasks"],list)):
            raise Refused("hosted train merge or tracker readback is incomplete")
        return landed,None,result
    else:
        raise Refused("unknown final promotion stage")
    return new_observation,dict(candidate,**changes),None
