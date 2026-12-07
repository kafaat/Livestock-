"""Authenticated human observations and references. All release decisions are explicit records."""
import json

from services.herd.store import SCOPE, expect_version, fail, utc


def policy(s, ident, body):
    return s.record("health/withdrawal-policies", body.product, body.model_dump(), body.effective_at)


def eligible_policy(s, policy_id, animal, product, market, occurred_at):
    ref = s.fact("health/withdrawal-policies", policy_id)
    if ((ref["species"], ref["product"], ref["market"]) != (animal["species"], product, market)
            or utc(ref["effective_at"]) > utc(occurred_at)):
        fail("withdrawal_policy_conflict", "Withdrawal reference does not match species, product, market and time.")
    return ref


def linked_record(s, record_id, animal_id, time, kinds=None):
    item = s.fact("health/records", record_id)
    if (item["animal_id"] != animal_id or utc(item["occurred_at"]) > utc(time)
            or kinds and item["kind"] not in kinds):
        fail("clinical_link_conflict", "Clinical reference is incompatible with the animal, time or record kind.")
    return item


def lab_and_followup(s, body):
    lab_values = (body.sample_ref, body.laboratory, body.analyte, body.result_text)
    if body.kind == "lab_result":
        if not all(lab_values):
            fail("incomplete_lab_evidence", "A result requires sample, laboratory, analyte and reported finding.")
    elif any(lab_values):
        fail("invalid_lab_fields", "Laboratory findings belong to a laboratory result.")
    if body.kind == "follow_up" and not body.related_record_id:
        fail("follow_up_reference", "Follow-up requires an earlier clinical record.")
    if body.related_record_id:
        linked_record(s, body.related_record_id, body.animal_id, body.occurred_at)


def quarantine(s, body):
    if body.kind != "quarantine":
        if body.quarantine_action:
            fail("quarantine_action", "Quarantine action applies only to a quarantine record.")
        return
    if not body.quarantine_action:
        fail("quarantine_action", "Specify the observed quarantine entry or exit.")
    rows = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='health/records' AND subject_id=? ORDER BY occurred_at DESC,recorded_at DESC,id DESC",
        (*s.scope, body.animal_id),
    )
    prior = next((r for r in (json.loads(row["result_json"]) for row in rows) if r["kind"] == "quarantine"), None)
    if prior and utc(prior["occurred_at"]) >= utc(body.occurred_at):
        fail("quarantine_conflict", "A subsequent quarantine transition already exists.", 409)
    if body.quarantine_action == "start":
        if prior and prior["quarantine_action"] == "start":
            fail("quarantine_conflict", "There is already an open quarantine interval.", 409)
    elif not prior or prior["quarantine_action"] != "start" or prior["id"] != body.related_record_id:
        fail("quarantine_link_conflict", "Quarantine exit must reference the open entry.")


def health(s, ident, body):
    animal = s.animal(body.animal_id)
    s.animal_time(animal, body.occurred_at)
    lab_and_followup(s, body)
    quarantine(s, body)
    if (body.quantity is None) != (body.unit is None):
        fail("clinical_unit_required", "Recorded quantity and unit must be supplied together.")
    actions = {"administration","treatment_plan","prevention_plan","vaccination"}
    if any(v is not None for v in (body.quantity,body.unit,body.route,body.product_lot_ref)) and body.kind not in actions:
        fail("clinical_action_required", "Product administration or planning is required for these fields.")
    if body.case_id:
        linked_record(s, body.case_id, body.animal_id, body.occurred_at, {"case"})
    if body.plan_id:
        kinds = {"vaccination":"prevention_plan","administration":"treatment_plan"}
        if body.kind not in kinds:
            fail("clinical_plan_conflict", "Only an actual administration can reference a product plan.")
        plan = linked_record(s, body.plan_id, body.animal_id, body.occurred_at, {kinds[body.kind]})
        if plan["product"] != body.product:
            fail("clinical_plan_conflict", "Actual product differs from the linked plan.")
    if body.kind in {"administration","treatment_plan","vaccination"} and not body.product:
        fail("product_required", "The recorded product must be explicit.")
    data = {**body.model_dump(), "species":animal["species"]}
    if body.policy_id and body.kind not in {"administration","vaccination"}:
        fail("invalid_policy_link", "Withdrawal references apply to actual product administration.")
    if body.kind in {"administration","vaccination"}:
        data["withdrawal_status"] = "undetermined"
        if body.policy_id:
            eligible_policy(s, body.policy_id, animal, body.product, body.market, body.occurred_at)
            data["withdrawal_status"] = "reference_recorded_release_undetermined"
    return s.record("health/records", body.animal_id, data, body.occurred_at)


def decision(s, ident, body):
    actual = s.fact("health/records", body.administration_id)
    if actual["kind"] not in {"administration","vaccination"}:
        fail("actual_administration_required", "Decision requires an actual administration record.")
    s.past(body.reviewed_at)
    if utc(body.reviewed_at) < utc(actual["occurred_at"]):
        fail("review_before_administration", "Review precedes administration.")
    prior = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='health/withdrawal-decisions' AND subject_id=? ORDER BY occurred_at DESC LIMIT 1",
        (*s.scope, body.administration_id),
    ).fetchone()
    previous = json.loads(prior["result_json"]) if prior else actual
    expect_version(previous, body.expected_version)
    if prior and utc(body.reviewed_at) <= utc(previous["reviewed_at"]):
        fail("review_time_conflict", "The new decision must follow the prior review.", 409)
    if body.decision == "released" and not body.policy_id:
        fail("qualified_policy_required", "A release attestation requires the applicable qualified policy.")
    species = actual.get("species")
    if body.policy_id:
        if species is None:
            fail("administration_species_unknown","Historical administration has no recorded species for policy qualification.")
        eligible_policy(s, body.policy_id, {"species":species}, actual["product"], actual["market"], actual["occurred_at"])
    data = {**body.model_dump(exclude={"expected_version"}), "animal_id":actual["animal_id"],
            "species":species, "basis":"explicit_human_review", "previous_decision_id":previous["id"] if prior else None}
    return s.record("health/withdrawal-decisions", body.administration_id, data, body.reviewed_at,
                    version=previous["version"] + 1)


def milk_review(s, body, species):
    effective = body.disposition_at or body.interval_end
    if body.disposition_at:
        s.past(effective)
        if utc(effective) < utc(body.interval_end):
            fail("invalid_disposition_time","Disposition precedes the measured interval end.")
    if body.health_decision_id is None:
        return "undetermined"
    decision = s.fact("health/withdrawal-decisions", body.health_decision_id)
    if (body.level != "individual" or body.disposition == "produced" or decision["animal_id"] != body.subject_id
            or not decision.get("species") or decision["species"] != species or utc(decision["reviewed_at"]) > utc(effective)):
        fail("milk_decision_mismatch","Decision must match the measured animal, species, disposition and time.")
    latest = s.con.execute(
        f"SELECT id FROM core_facts WHERE {SCOPE} AND kind='health/withdrawal-decisions' AND subject_id=? "
        "AND occurred_at<=? ORDER BY occurred_at DESC LIMIT 1",
        (*s.scope, decision["administration_id"], utc(effective)),
    ).fetchone()
    if not latest or latest["id"] != body.health_decision_id:
        fail("withdrawal_decision_superseded","Another decision was effective for this administration.")
    if decision["decision"] == "held":
        if body.disposition != "excluded":
            fail("held_milk_disposition","An explicit hold conflicts with delivery, sale or internal use.")
        return "referenced_human_hold"
    return "referenced_human_release"
