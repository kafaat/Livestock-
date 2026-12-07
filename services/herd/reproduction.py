"""Distinct source-bound breeding, exam, expected date and confirmed birth evidence."""
from services.herd.milk_sessions import active_at, facts
from services.herd.store import fail, utc


def reference(s, event_id, animal_id, time, *, expected=False):
    event = s.fact("reproduction", event_id)
    if event["animal_id"] != animal_id or utc(event["occurred_at"]) > utc(time):
        fail("reproduction_reference_conflict", "Reproductive evidence must match the animal and precede this event.")
    kinds = {"mating", "insemination", "pregnancy_exam"}
    if not expected:
        kinds.add("pregnancy")
    if event["kind"] not in kinds or (expected and event["kind"] == "pregnancy_exam" and event.get("exam_result") != "positive"):
        fail("reproduction_reference_conflict", "The supporting event does not substantiate this reproductive reference.")
    return event


def record(s, ident, body):
    animal = s.animal(body.animal_id)
    active_at(s, animal, body.occurred_at)
    if body.kind in {"insemination", "pregnancy", "pregnancy_exam", "expected_birth"} and animal["sex"] != "female":
        fail("invalid_parent", "This reproductive event requires a female animal.")
    if body.mate_id:
        mate = s.animal(body.mate_id)
        active_at(s, mate, body.occurred_at)
        if (body.kind not in {"mating", "insemination"} or animal["species"] != mate["species"]
                or {animal["sex"],mate["sex"]} != {"male","female"}):
            fail("invalid_mating", "Breeding partners must have compatible species and recorded sex.")
    if body.related_event_id:
        reference(s, body.related_event_id, body.animal_id, body.occurred_at, expected=body.kind == "expected_birth")
    if body.expected_birth_at and utc(body.expected_birth_at) <= utc(body.occurred_at):
        fail("expected_birth_time", "The recorded expected date must follow the dated expectation.")
    prior = facts(s, "reproduction", body.animal_id)
    if body.reference and any((item.get("reference") or "").strip() == body.reference.strip() for item in prior):
        fail("reproduction_reference_used", "This animal already has a record with this source reference.", 409)
    data = {**body.model_dump(), "species": animal["species"]}
    return s.record("reproduction", body.animal_id, data, body.occurred_at,
                    version=max([0, *[item["version"] for item in prior]]) + 1)


def birth_reference(s, body):
    if body.reproduction_event_id is None:
        return
    event = s.fact("reproduction", body.reproduction_event_id)
    if event["kind"] == "expected_birth":
        if event["animal_id"] != body.dam_id or utc(event["occurred_at"]) > utc(body.occurred_at):
            fail("reproduction_reference_conflict", "Expected birth belongs to another dam or follows the actual birth.")
        reference(s, event["related_event_id"], body.dam_id, event["occurred_at"], expected=True)
    else:
        reference(s, event["id"], body.dam_id, body.occurred_at, expected=True)
    chain = reference_chain(s, body.reproduction_event_id)
    if any(chain & reference_chain(s, item.get("reproduction_event_id")) for item in facts(s, "births", body.dam_id)):
        fail("reproduction_birth_already_recorded", "This reproductive reference already has a confirmed birth.", 409)


def reference_chain(s, event_id):
    chain = set()
    while event_id:
        if event_id in chain:
            fail("reproduction_reference_cycle", "The supporting record chain is invalid.")
        chain.add(event_id)
        event_id = s.fact("reproduction", event_id).get("related_event_id")
    return chain


def summary(s, animal_id):
    s.animal(animal_id)
    events = facts(s, "reproduction", animal_id)
    exams = [item for item in events if item["kind"] == "pregnancy_exam"]
    latest = max((utc(item["occurred_at"]) for item in exams), default=None)
    candidates = sorted([item for item in exams if utc(item["occurred_at"]) == latest], key=lambda item:item["version"])
    conflicting = len({item["exam_result"] for item in candidates}) > 1
    return {"animal_id":animal_id, "farm_id":s.p.farm_id,
            "exam_status":"conflicting" if conflicting else "recorded" if candidates else "not_recorded",
            "latest_exam": candidates[-1] if candidates and not conflicting else None, "latest_exams":candidates,
            "expected_births":[item for item in events if item["kind"] == "expected_birth"],
            "confirmed_births":facts(s, "births", animal_id)}
