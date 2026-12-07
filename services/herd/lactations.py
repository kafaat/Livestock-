"""Source-bound lactation, closure and laboratory records. No quality-to-diagnosis inference."""
import json

from services.herd.store import SCOPE, expect_version, fail, utc


def state(s,opening):
    end = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='lactation.ended' AND subject_id=?",
                        (*s.scope,opening["id"])).fetchone()
    if not end:
        return opening
    closure = json.loads(end["result_json"])
    return {**opening,"state":"closed","ended_at":closure["ended_at"],"end_record_id":closure["id"],"version":2}


def start(s,ident,body):
    animal = s.animal(body.animal_id)
    s.animal_time(animal,body.started_at)
    if animal["sex"] != "female":
        fail("incompatible_lactation","Lactation requires a female animal.")
    if body.birth_id:
        birth = s.fact("births",body.birth_id)
        if birth["dam_id"] != body.animal_id or utc(birth["occurred_at"])>utc(body.started_at):
            fail("birth_link_conflict","Birth evidence belongs to another dam or follows cycle start.")
    rows = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind='milk/lactations' AND subject_id=?",
                         (*s.scope,body.animal_id))
    for row in rows:
        prior = state(s,json.loads(row["result_json"]))
        if (body.birth_id and prior["birth_id"]==body.birth_id) or not prior["ended_at"] or utc(prior["ended_at"])>utc(body.started_at):
            fail("lactation_conflict","A cycle already uses that birth or overlaps this start.",409)
    data = {**body.model_dump(),"state":"open","ended_at":None,"end_record_id":None}
    return s.record("milk/lactations",body.animal_id,data,body.started_at)


def end(s,ident,body):
    cycle = state(s,s.fact("milk/lactations",ident))
    expect_version(cycle,body.expected_version)
    if body.plan_id:
        plan = s.fact("dry-off-plans",body.plan_id)
        if plan["lactation_id"] != ident:
            fail("dry_off_plan_mismatch","This plan belongs to a different lactation cycle.")
    s.past(body.ended_at)
    if cycle["state"]!="open" or utc(body.ended_at) <= utc(cycle["started_at"]):
        fail("invalid_lactation_end","An open cycle requires an end later than its start.")
    later = s.con.execute(f"SELECT result_json FROM core_facts WHERE {SCOPE} AND kind IN ('milk/observations','milk/sessions') AND subject_id=? AND occurred_at>?",
                          (*s.scope,cycle["animal_id"],utc(body.ended_at)))
    if any(json.loads(row["result_json"]).get("lactation_id")==ident for row in later):
        fail("invalid_lactation_end","The end precedes a recorded observation linked to this cycle.")
    return s.record("lactation.ended",ident,{**body.model_dump(),"lactation_id":ident},body.ended_at,version=2)


def validate_observation(s,body):
    if not body.lactation_id:
        return
    cycle = state(s,s.fact("milk/lactations",body.lactation_id))
    if (body.level!="individual" or cycle["animal_id"]!=body.subject_id or utc(body.interval_start)<utc(cycle["started_at"])
            or (cycle["ended_at"] and utc(body.interval_end)>utc(cycle["ended_at"]))):
        fail("lactation_mismatch","Milk observation does not match the recorded subject and cycle interval.")


def quality(s,ident,body):
    obs = s.fact("milk/observations",body.observation_id)
    s.past(body.observed_at)
    if utc(body.observed_at)<utc(obs["interval_start"]):
        fail("quality_before_milk","Laboratory result precedes the milk collection interval.")
    return s.record("milk/quality",body.observation_id,body.model_dump(),body.observed_at)


def dry_off_plan(s, ident, body):
    cycle = state(s, s.fact("milk/lactations", ident))
    expect_version(cycle, body.expected_version)
    if cycle["state"] != "open" or utc(body.planned_for) <= utc(cycle["started_at"]):
        fail("invalid_dry_off_plan","Plan requires an open cycle and a date after its start.")
    data = {**body.model_dump(), "lactation_id":ident, "animal_id":cycle["animal_id"], "state":"planned"}
    return s.record("dry-off-plans", ident, data, body.planned_for)
