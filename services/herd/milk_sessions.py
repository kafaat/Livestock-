"""One measured session, append-only allocations and explicit quantity corrections."""
from decimal import Decimal, localcontext
import json
from types import SimpleNamespace

from services.herd import clinical, lactations
from services.herd.store import SCOPE, expect_version, fail, interval, utc


def decimal_text(value):
    text = format(Decimal(value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def facts(s, kind, subject=None):
    where, args = f"{SCOPE} AND kind=?", [*s.scope, kind]
    if subject is not None:
        where += " AND subject_id=?"
        args.append(subject)
    return [json.loads(row["result_json"]) for row in s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {where} ORDER BY recorded_at,id", args)]


def active_at(s, animal, time):
    s.animal_time(animal, time)
    if animal["status"] != "active" and animal["lifecycle_at"] and utc(time) >= utc(animal["lifecycle_at"]):
        fail("inactive_animal", "The observed event follows this animal's recorded farm exit.")


def create(s, ident, body):
    interval(body.interval_start, body.interval_end)
    s.past(body.interval_end)
    lactations.validate_observation(s, body)
    if body.level == "individual":
        animal = s.animal(body.subject_id)
        active_at(s, animal, body.interval_start)
        active_at(s, animal, body.interval_end)
        if animal["sex"] != "female" or animal["species"] != body.species:
            fail("milk_subject_conflict", "Milk session requires a female subject of the recorded species.")
    elif body.level == "group":
        s.state(body.subject_id, body.interval_start)
        if s.group(body.subject_id)["species"] != body.species:
            fail("milk_subject_conflict", "Milk session species differs from the group.")
    for prior in facts(s, "milk/sessions"):
        if prior["session_ref"].strip() == body.session_ref.strip():
            fail("milk_session_reference_conflict", "This milking source reference was already recorded.", 409)
        if (prior["level"], prior["subject_id"].strip()) == (body.level, body.subject_id.strip()) and (
                utc(prior["interval_start"]) < utc(body.interval_end) and utc(body.interval_start) < utc(prior["interval_end"])):
            fail("milk_session_overlap", "This subject already has a measured session overlapping the interval.", 409)
    return s.record("milk/sessions", body.subject_id, body.model_dump(), body.interval_end)


def reconciliation(s, session_id):
    session = s.fact("milk/sessions", session_id)
    dispositions = [{**item, "effective_quantity": decimal_text(item["quantity"]), "correction_ids": []}
                    for item in sorted(facts(s, "milk/dispositions", session_id), key=lambda item:item["version"])]
    corrections = sorted(facts(s, "milk/corrections", session_id), key=lambda item: item["version"])
    by_id = {item["id"]:item for item in dispositions}
    produced = Decimal(session["quantity"])
    for item in corrections:
        if item["target_type"] == "production":
            produced = Decimal(item["quantity"])
        else:
            target = by_id[item["target_id"]]
            target["effective_quantity"] = decimal_text(item["quantity"])
            target["correction_ids"].append(item["id"])
    version = max([session["version"], *[item["version"] for item in dispositions + corrections]])
    with localcontext() as context:
        context.prec = 48
        accounted = sum((Decimal(item["effective_quantity"]) for item in dispositions), Decimal(0))
        remaining = produced - accounted
    return {"session_id": session_id, "farm_id": s.p.farm_id, "session": session, "version": version,
            "unit": session["unit"], "produced_quantity": decimal_text(produced),
            "accounted_quantity": decimal_text(accounted), "unaccounted_quantity": decimal_text(remaining),
            "complete": remaining == 0, "dispositions": dispositions, "corrections": corrections,
            "legacy_observations": "not_included", "cost_evidence_ref": {"producer": "livestock-core",
                "session_id": session_id, "session_version": version,
                "disposition_ids": [item["id"] for item in dispositions], "correction_ids": [item["id"] for item in corrections]}}


def amendment_order(view, time, reference):
    history = view["dispositions"] + view["corrections"]
    latest = max([utc(view["session"]["interval_end"]),
                  *[utc(item.get("corrected_at") or item["occurred_at"]) for item in history]])
    if utc(time) < latest:
        fail("milk_history_conflict", "An earlier effective change would reorder this session's recorded history.", 409)
    if any(item["reference"].strip() == reference.strip() for item in history):
        fail("milk_reference_conflict", "This session already records this source reference.", 409)


def disposition(s, session_id, body):
    view = reconciliation(s, session_id)
    session = view["session"]
    expect_version(view, body.expected_version)
    s.past(body.occurred_at)
    if utc(body.occurred_at) < utc(session["interval_end"]):
        fail("milk_disposition_time", "A disposition cannot precede the measured session end.")
    if body.unit != session["unit"]:
        fail("milk_unit_conflict", "Disposition must use the recorded session unit without an inferred conversion.")
    amendment_order(view, body.occurred_at, body.reference)
    quantity = Decimal(body.quantity)
    if quantity <= 0 or quantity > Decimal(view["unaccounted_quantity"]):
        fail("milk_quantity_conflict", "Positive disposition quantity must not exceed the unaccounted measured quantity.")
    review = clinical.milk_review(s, SimpleNamespace(**{
        **session, "disposition": body.disposition, "disposition_at": body.occurred_at,
        "health_decision_id": body.health_decision_id}), session["species"])
    data = {**body.model_dump(), "session_id": session_id, "release_status": review}
    return s.record("milk/dispositions", session_id, data, body.occurred_at, version=view["version"] + 1)


def correct(s, session_id, body):
    view = reconciliation(s, session_id)
    expect_version(view, body.expected_version)
    s.past(body.corrected_at)
    if body.unit != view["unit"]:
        fail("milk_unit_conflict", "A quantity correction cannot change the measured unit.")
    amendment_order(view, body.corrected_at, body.reference)
    quantity = Decimal(body.quantity)
    accounted, produced = Decimal(view["accounted_quantity"]), Decimal(view["produced_quantity"])
    if body.target_type == "production":
        if body.target_id != session_id:
            fail("milk_correction_target", "Production correction must reference this session.")
        previous, produced = produced, quantity
    else:
        target = next((item for item in view["dispositions"] if item["id"] == body.target_id), None)
        if target is None:
            fail("milk_correction_target", "Disposition correction must reference a disposition in this session.")
        previous = Decimal(target["effective_quantity"])
        with localcontext() as context:
            context.prec = 48
            accounted = accounted - previous + quantity
    if accounted > produced:
        fail("milk_quantity_conflict", "Corrected quantities would allocate more than the measured production.")
    if quantity == previous:
        fail("milk_correction_unchanged", "A correction must change the effective quantity.", 409)
    chain = [item for item in view["corrections"] if item["target_id"] == body.target_id]
    data = {**body.model_dump(), "session_id": session_id, "previous_quantity": decimal_text(previous),
            "previous_correction_id": chain[-1]["id"] if chain else None}
    return s.record("milk/corrections", session_id, data, body.corrected_at, version=view["version"] + 1)
