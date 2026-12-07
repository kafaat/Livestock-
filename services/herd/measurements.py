"""Comparability and exact measured change without converting samples into individual facts."""
from decimal import Decimal, localcontext
from fractions import Fraction

from services.herd.animals import WEIGHT_SELECT, _weight
from services.herd.models import offset_datetime, quantity_kg
from services.herd.store import SCOPE, fail


def sample_weight(s,group_id,body):
    s.past(body.observed_at)
    snapshot = s.snapshot(group_id,body.observed_at)
    headcount = snapshot["total_headcount"]
    if headcount is not None and body.sample_size > headcount:
        fail("invalid_sample_size","The sample exceeds the observed group headcount.")
    data = {**body.model_dump(),"group_id":group_id,"group_version":snapshot["version"],
            "group_headcount":headcount,"measurement_level":"sample_total","quantity_kg":quantity_kg(body.quantity,body.unit)}
    return s.record("sample-weights",group_id,data,body.observed_at)


def growth(s,animal_id,first_id,last_id):
    s.animal(animal_id)
    rows = []
    for weight_id in (first_id,last_id):
        row = s.con.execute(
            WEIGHT_SELECT + " WHERE w.tenant_id=? AND w.farm_id=? AND w.animal_id=? AND w.id=?",
            (*s.scope,animal_id,weight_id)).fetchone()
        if row is None:
            fail("weight_not_found","Selected weight was not found on this animal.",404)
        rows.append(_weight(row))
    first,last = rows
    result = {"animal_id":animal_id,"measurement_level":"individual","sample_size":1,
              "first_weight_id":first_id,"last_weight_id":last_id,"start":first["observed_at"],"end":last["observed_at"],
              "sources":[first["source"],last["source"]],"methods":[first["method"],last["method"]],
              "status":"undetermined","reason":None,"gain_kg":None,"kg_per_day":None}
    delta = offset_datetime(last["observed_at"]) - offset_datetime(first["observed_at"])
    microseconds = (delta.days*86400 + delta.seconds)*1000000 + delta.microseconds
    if microseconds <= 0:
        result["reason"] = "nonpositive_interval"
    elif "estimated" in (first["measurement_basis"],last["measurement_basis"]):
        result["reason"] = "estimated_weights"
    elif "unknown" in (first["measurement_basis"],last["measurement_basis"]):
        result["reason"] = "measurement_basis_unknown"
    elif first["method"] != last["method"]:
        result["reason"] = "measurement_methods_differ"
    else:
        # Legacy weights admit 128 digits; the calculation must retain every digit.
        with localcontext() as decimal_context:
            decimal_context.prec = 150
            gain = Decimal(last["quantity_kg"]) - Decimal(first["quantity_kg"])
            result["gain_kg"] = format(gain.normalize(),"f")
        daily = Fraction(gain) * Fraction(86400*1000000,microseconds)
        result["kg_per_day"] = {"numerator":str(daily.numerator),"denominator":str(daily.denominator)}
        result["status"] = "computed"
    return result
