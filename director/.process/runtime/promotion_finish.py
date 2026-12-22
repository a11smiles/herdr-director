"""Drive final train description, independent provenance and exact-body promotion from durable receipts."""
import json

from .authority import canonical
from .dispatch import BudgetExhausted,Refused
from .plans import read_plan,save_bytes
from .promotion_record import final_description,publish_final_description,promote_verified,TrainRejected,member_failures,waiting
from .pull_review import ReviewEvidenceChanged
from .train_provenance import draft_provenance, SCRIPTED_PROVENANCE_STEPS, script_verdict
from .train_report import publish_report,report_confirmed


WRITES = {"publish-final-description","report-train-provenance","correct-train-description"}
STEPS = SCRIPTED_PROVENANCE_STEPS|WRITES|{"verify-promotion-provenance","review-train-provenance","assess-train-provenance",
               "verify-reported-train","merge-verified-train"}


def matching_source(first,second):
    left,right = first.get("train") or {},second.get("train") or {}
    return first.get("branch")==second.get("branch") and all(left.get(k)==right.get(k) for k in ("pr","head","base","merge"))


class _Stage:
    """The durable state and collaborators one final-promotion stage reads."""
    def __init__(self,**fields):
        self.__dict__.update(fields)


def confirm_body(stage,digest):
    found = stage.observe(stage.binding,stage.slot)
    if not matching_source(stage.observation,found) or found["train"]["body"]!=digest:
        raise ReviewEvidenceChanged("promotion description differs from its writer's readback")
    return found


def describe_stage(stage):
    original = stage.read_record(stage.binding,stage.observation["train"])
    intent = stage.describe(stage.binding,stage.observation,stage.candidate,stage.storage,original)
    return stage.observation,dict(stage.candidate,next="publish-final-description",descriptionIntent=intent),None


def publish_stage(stage):
    intent = stage.candidate["descriptionIntent"]
    stage.fence()
    digest = stage.write(stage.binding,intent,stage.storage,stage.lock)
    found = confirm_body(stage,digest)
    changes = dict(next="review-train-provenance",publication=intent["publication"],metadata=intent["metadata"])
    return found,dict(stage.candidate,**changes),None


def reject_stage(stage):
    candidate = stage.candidate
    changes = dict(next="reject-train",rejection=candidate.get("assessment") or candidate["provenance"])
    return stage.observation,dict(candidate,**changes),None


def provenance_stage(stage):
    candidate,observation = stage.candidate,stage.observation
    latest = stage.measure(stage.binding,candidate["publication"],candidate["metadata"],stage.storage)
    digest = save_bytes(stage.storage,canonical(latest))
    if latest["body"]!=observation["train"]["body"]:
        raise ReviewEvidenceChanged("promotion body changed during its provenance check")
    if script_verdict(latest):
        changes = dict(next="merge-verified-train",verifiedProvenance=digest,provenanceReport=dict(body=latest["body"]))
    else:
        changes = dict(next="reject-train",rejection=digest)
    return observation,dict(candidate,**changes),None


def merge_stage(stage):
    binding,observation,candidate,storage = stage.binding,stage.observation,stage.candidate,stage.storage
    included = stage.read_record(binding,observation["train"])["included"]
    from .train_delivered import failures
    # A member whose Task the journal no longer has delivered is dropped like one whose hosted checks fail.
    undelivered = failures(stage.state,included) if isinstance(stage.state,dict) else {}
    if undelivered:
        return observation,dict(candidate,next="drop-failed-member-checks",failedMembers=undelivered),None
    failed = stage.member_checks(binding,included,require_passing=True)
    if failed is None:
        waiting("a member pull request's hosted checks are still running")
        return observation,candidate,None
    if failed:
        return observation,dict(candidate,next="drop-failed-member-checks",failedMembers=failed),None
    stage.fence()
    try:
        result = stage.merge(binding,observation,candidate,storage,stage.lock)
    except TrainRejected as error:
        import sys
        print(f"Train PR #{observation['train']['pr']} rejected at merge-verified-train: {error}",file=sys.stderr,flush=True)
        rejection = save_bytes(storage,canonical(dict(train=observation,reason=str(error))))
        return observation,dict(candidate,next="reject-train",rejection=rejection),None
    if result is None:
        return observation,candidate,None
    landed = stage.observe(binding,stage.slot)
    train = landed["train"] or {}
    if (landed["branch"]!=observation["branch"] or train.get("pr")!=observation["train"]["pr"]
            or train.get("head")!=observation["train"]["head"] or train.get("merge")!=result["verified_merge"]
            or result["left"] or not isinstance(result["verified_tasks"],list)):
        raise Refused("hosted train merge or tracker readback is incomplete")
    return landed,None,result


STAGES = {"verify-promotion-provenance":describe_stage,"publish-final-description":publish_stage,
          "reconcile-promotion-provenance-limit":reject_stage,"correct-train-description":reject_stage,
          "merge-verified-train":merge_stage,**{step:provenance_stage for step in SCRIPTED_PROVENANCE_STEPS
                                                 if step not in {"reconcile-promotion-provenance-limit",
                                                                 "correct-train-description"}}}


def finish(binding,observation,slot,candidate,state,storage,lock,read_record,observe,fence,assess,*,
           describe=final_description,write=publish_final_description,measure=draft_provenance,report=publish_report,
           merge=promote_verified, member_checks=member_failures):
    handler = STAGES.get(candidate["next"])
    if handler is None:
        raise Refused("unknown final promotion stage")
    return handler(_Stage(binding=binding,observation=observation,slot=slot,candidate=candidate,storage=storage,lock=lock,
                          read_record=read_record,observe=observe,fence=fence,describe=describe,write=write,state=state,
                          measure=measure,merge=merge,member_checks=member_checks))
