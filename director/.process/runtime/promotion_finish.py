"""Drive final train description, independent provenance and exact-body promotion from durable receipts."""
import json

from .authority import canonical
from .dispatch import BudgetExhausted,Refused
from .plans import read_plan,save_bytes
from .promotion_record import final_description,publish_final_description,promote_verified,TrainRejected,member_failures
from .pull_review import ReviewEvidenceChanged
from .train_provenance import draft_provenance, SCRIPTED_PROVENANCE_STEPS, script_verdict
from .train_report import publish_report,report_confirmed


WRITES = {"publish-final-description","report-train-provenance","correct-train-description"}
STEPS = SCRIPTED_PROVENANCE_STEPS|WRITES|{"verify-promotion-provenance","review-train-provenance","assess-train-provenance",
               "verify-reported-train","merge-verified-train"}


def matching_source(first,second):
    left,right = first.get("train") or {},second.get("train") or {}
    return first.get("branch")==second.get("branch") and all(left.get(k)==right.get(k) for k in ("pr","head","base","merge"))


def finish(binding,observation,slot,candidate,state,storage,lock,read_record,observe,fence,assess,*,
           describe=final_description,write=publish_final_description,measure=draft_provenance,report=publish_report,
           merge=promote_verified, member_checks=member_failures):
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
    elif step in {"reconcile-promotion-provenance-limit","correct-train-description"}:
        changes = dict(next="reject-train",rejection=candidate.get("assessment") or candidate["provenance"])
    elif step in SCRIPTED_PROVENANCE_STEPS:
        latest = measure(binding,candidate["publication"],candidate["metadata"],storage)
        digest = save_bytes(storage,canonical(latest))
        if latest["body"]!=observation["train"]["body"]:
            raise ReviewEvidenceChanged("promotion body changed during its provenance check")
        if script_verdict(latest):
            changes = dict(next="merge-verified-train",verifiedProvenance=digest,
                           provenanceReport=dict(body=latest["body"]))
        else:
            changes = dict(next="reject-train",rejection=digest)
    elif step=="merge-verified-train":
        failed=member_checks(binding,read_record(binding,observation["train"])["included"],require_passing=True)
        if failed is None:
            return observation,candidate,None
        if failed:
            return observation,dict(candidate,next="drop-failed-member-checks",failedMembers=failed),None
        fence()
        try:
            result = merge(binding,observation,candidate,storage,lock)
        except TrainRejected as error:
            rejection = save_bytes(storage,canonical(dict(train=observation,reason=str(error))))
            return observation,dict(candidate,next="reject-train",rejection=rejection),None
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
