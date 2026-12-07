"""Recorded husbandry, clinical evidence, milk measurement, and grazing execution."""
import json

from services.herd import boundaries, lactations, clinical, task_visibility
from services.herd.store import SCOPE, fail, interval, utc


def milk(s, ident, body):
    interval(body.interval_start,body.interval_end)
    s.past(body.interval_end)
    lactations.validate_observation(s,body)
    species = body.species
    if body.level=="individual":
        animal = s.animal(body.subject_id)
        s.animal_time(animal,body.interval_start)
        species = animal["species"]
        if animal["sex"]=="male":
            fail("incompatible_measurement","Individual milk production cannot be attributed to a male.")
    elif body.level=="group":
        s.state(body.subject_id,body.interval_start)
        species = s.group(body.subject_id)["species"]
    if body.species and species != body.species:
        fail("milk_species_conflict","Recorded species conflicts with the measurement subject.")
    overlap = s.con.execute(
        f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind=? AND subject_id=? AND occurred_at>?",
        (*s.scope,"milk/observations",body.subject_id,utc(body.interval_start)))
    status = "source_units_only"
    for row in overlap:
        prior = json.loads(row["result_json"])
        if (prior["level"]==body.level and utc(prior["interval_start"])<utc(body.interval_end)
                and prior["unit"]!=body.unit):
            status = "incompatible_units"
            break
    review = clinical.milk_review(s, body, species)
    data = {**body.model_dump(),"species":species,"release_status":review,"measurement_status":"calibration_referenced" if body.calibration_ref else "unknown_calibration",
            "comparison_status":status}
    return s.record("milk/observations",body.subject_id,data,body.interval_end)


def grazing_contract(s, ident, body):
    s.group(body.group_id)
    interval(body.starts_at, body.ends_at)
    boundaries.validate_plan(s, body)
    return s.record("grazing/contracts", body.group_id, body.model_dump(), body.starts_at)


def grazing_plan(s, ident, body):
    s.group(body.group_id)
    boundaries.validate_plan(s,body)
    interval(body.starts_at,body.ends_at)
    if body.contract_id:
        contract = s.fact("grazing/contracts", body.contract_id)
        if (contract["group_id"] != body.group_id or contract["pasture"] != body.pasture
                or utc(body.starts_at) < utc(contract["starts_at"]) or utc(body.ends_at) > utc(contract["ends_at"])
                or (contract["boundary_id"] and (body.boundary_id, body.boundary_version) !=
                    (contract["boundary_id"], contract["boundary_version"]))):
            fail("grazing_contract_conflict", "Planned group, pasture, boundary or period conflicts with the contract.")
    data = {**body.model_dump(),"assessment":"undetermined","missing_inputs":[
        field for field in ("weather_ref","water_ref","dry_matter_ref") if getattr(body,field) is None]}
    return s.record("grazing/plans",body.group_id,data,body.starts_at)


def assignment(s, ident, body):
    plan = s.fact("grazing/plans",body.plan_id)
    interval(body.effective_at,body.ends_at)
    s.past(body.effective_at)
    if utc(body.effective_at)<utc(plan["starts_at"]) or utc(body.ends_at)>utc(plan["ends_at"]):
        fail("outside_plan","Dated assignment lies outside the recorded plan.")
    rows = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind=? AND subject_id=? AND occurred_at<?",
                         (*s.scope,"grazing/assignments",plan["group_id"],utc(body.ends_at)))
    for row in rows:
        prior = json.loads(row["result_json"])
        if utc(prior["ends_at"])>utc(body.effective_at):
            fail("pasture_assignment_overlap","Group already has an assignment in this interval.",409)
    data = {**body.model_dump(),"group_id":plan["group_id"],"pasture":plan["pasture"],"contract_id":plan.get("contract_id")}
    return s.record("grazing/assignments",plan["group_id"],data,body.effective_at)


def task(s, ident, body):
    if body.plan_id:
        s.fact("grazing/plans",body.plan_id)
    return s.record("tasks",body.plan_id or "",body.model_dump(),body.due_at)


def execution(s, ident, body):
    task = s.fact("tasks",ident)
    task_visibility.require_task(s,task,"health.write")
    s.past(body.occurred_at)
    if task.get("follow_up_case_id"):
        case = s.fact("follow-up/cases",task["follow_up_case_id"])
        if utc(body.occurred_at) < utc(case["opened_at"]):
            fail("follow_up_execution_time","Task execution cannot precede the linked follow-up opening.",409)
    return s.record("task.executions",ident,{**body.model_dump(),"task_id":ident,
        "category":"clinical" if task_visibility.clinical_task(s,task) else "general"},body.occurred_at)
