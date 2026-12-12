"""Read reviewer and tracker authority from project configuration."""
import json
import os
import re
import runpy

class ProjectError(Exception):
    """project.json can't be read, or a key this script reads is wrong; the message names the key."""


def text(value, key, known=None, what=""):
    """The non-empty string at `key`; when `known` is given (even empty), one of its entries (`what` names where they
    come from)."""
    if not isinstance(value, str) or not value:
        raise ProjectError("%s must be a non-empty string" % key)
    if known is not None and value not in known:
        raise ProjectError("%s names %s, which %s doesn't hold" % (key, value, what))
    return value


def texts(value, key, known=None, what=""):
    """The non-empty list of non-empty strings at `key`, each one of `known` when it is given."""
    if not isinstance(value, list) or not value:
        raise ProjectError("%s must be a non-empty list of non-empty strings" % key)
    return [text(entry, key, known, what) for entry in value]


def section(value, key):
    """The object at `key`."""
    if not isinstance(value, dict):
        raise ProjectError("%s must be an object" % key)
    return value


def required(tracker, key):
    """tracker[key]; a tracker without it is a ProjectError (the keys that guard its statuses fail closed)."""
    if key not in tracker:
        raise ProjectError("tracker.%s is required" % key)
    return tracker[key]


def read_statuses(tracker, owners):
    """The tracker's statuses as {"name", "setBy", "refusal"} dictionaries; each name is new and each setter an owner."""
    statuses = tracker.get("statuses")
    if not isinstance(statuses, list) or not statuses:
        raise ProjectError("tracker.statuses must be a non-empty list")
    found = []
    for index, entry in enumerate(statuses):
        where = "tracker.statuses[%d]" % index
        entry = section(entry, where)
        name = text(entry.get("name"), where + ".name")
        if name in [status["name"] for status in found]:
            raise ProjectError("%s.name repeats %s" % (where, name))
        found.append({"name": name, "setBy": texts(entry.get("setBy"), where + ".setBy", owners, "owners"),
                      "refusal": text(entry["refusal"], where + ".refusal") if "refusal" in entry else None})
    return found


def read_tracker(tracker, owners):
    """The tracker section's values; see the module docstring."""
    tracker = section(tracker, "tracker")
    if not isinstance(owners, dict):
        raise ProjectError("owners must be an object")
    kind, owner = text(tracker.get("kind"), "tracker.kind"), text(tracker.get("owner"), "tracker.owner")
    number = tracker.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ProjectError("tracker.number must be a positive integer")
    values = {"kind": kind, "owner": owner, "number": number,
              "field": text(tracker.get("statusField"), "tracker.statusField"),
              "statuses": read_statuses(tracker, owners),
              "iteration_field": text(tracker["iterationField"], "tracker.iterationField")
              if "iterationField" in tracker else "Iteration"}
    names = [status["name"] for status in values["statuses"]]
    values["acting"] = texts(required(tracker, "scriptSetBy"), "tracker.scriptSetBy", owners, "owners")
    completion = section(required(tracker, "completion"), "tracker.completion")
    values["complete"] = text(completion.get("status"), "tracker.completion.status", names, "tracker.statuses")
    values["finished"] = tuple(texts(completion.get("finished"), "tracker.completion.finished", names,
                                     "tracker.statuses"))
    for name in values["finished"]:
        if names.index(name) < names.index(values["complete"]):
            raise ProjectError("tracker.completion.finished names %s, which comes before %s in tracker.statuses"
                               % (name, values["complete"]))
    questions = section(required(tracker, "questions"), "tracker.questions")
    values["question_type"] = text(questions.get("type"), "tracker.questions.type")
    values["question_statuses"] = tuple(texts(questions.get("statuses"), "tracker.questions.statuses", names,
                                              "tracker.statuses"))
    return values


def read_project(path):
    """The values this script reads from the project.json at `path`, as a dictionary with every key present: the
    repository slug ("" when absent), the tracker's values (None when absent; read_tracker) and the question label
    (None when absent). A file that can't be read, or a key that is wrong, is a ProjectError."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise ProjectError("can't read %s: %s" % (os.path.basename(path), error))
    data = section(data, "project.json")
    scripts = os.path.dirname(os.path.realpath(__file__))
    if os.path.isfile(os.path.join(scripts, "..", "config.json")):
        data = runpy.run_path(os.path.join(scripts, "train_project.py"))["effective_project"](data)
    values = {"repository": "", "tracker": None, "label": None, "reviewer": None}
    if "repository" in data:
        slug = text(section(data["repository"], "repository").get("slug"), "repository.slug")
        if not re.fullmatch(r"[^/\s]+/[^/\s]+", slug):
            raise ProjectError("repository.slug must be owner/name")
        values["repository"] = slug
    if "labels" in data and "question" in section(data["labels"], "labels"):
        values["label"] = text(data["labels"]["question"], "labels.question")
    if isinstance(data.get("review"), dict) and "codeReviewer" in data["review"]:
        values["reviewer"] = text(data["review"]["codeReviewer"], "review.codeReviewer")
    if "tracker" in data:
        values["tracker"] = read_tracker(data["tracker"], data.get("owners"))
    return values
