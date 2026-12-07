"""Public contracts. Times remain explicit offsets and measured quantities remain decimal strings."""
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from services.herd.models import AnimalCreate, Birth, StrictInput, WeightCreate, nonblank, offset_datetime

Text = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(nonblank)]
Identifier = Annotated[str, Field(min_length=36, max_length=36), AfterValidator(AnimalCreate.valid_parent_id)]
Species = Literal["cattle", "goat", "sheep"]
Sex = Literal["male", "female", "unknown"]
Tag = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(AnimalCreate.normalized_tag)]
Version = Annotated[int, Field(ge=1, le=2147483647)]
Quantity = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,15})(?:\.[0-9]{1,6})?$")]


def timestamp(value):
    offset_datetime(value)
    return value


Time = Annotated[str, AfterValidator(timestamp)]


class Change(StrictInput):
    expected_version: Version
    reason: Text


class IdentifierChange(Change):
    tag: Tag | None


class Changes(StrictInput):
    species: Species | None = None
    sex: Sex | None = None
    birth: Birth | None = None
    breed: Text | None = None
    dam_id: Identifier | None = None
    sire_id: Identifier | None = None

    @model_validator(mode="after")
    def meaningful(self):
        if not self.model_fields_set or any(getattr(self,k) is None for k in {"species","sex","birth"} & self.model_fields_set):
            raise ValueError("A correction must specify a valid identity field.")
        return self


class Correction(Change):
    changes: Changes


class Lifecycle(Change):
    effective_at: Time
    purpose: Literal["milk","meat","breeding","fattening","mixed","replacement","other"] | None = None
    status: Literal["active","dead","sold","transferred"] | None = None

    @model_validator(mode="after")
    def meaningful(self):
        if self.purpose is None and self.status is None:
            raise ValueError("Specify a purpose or lifecycle status.")
        return self


class Group(StrictInput):
    name: Text
    species: Species
    counted_headcount: Annotated[int, Field(ge=0, le=100000000)] | None
    effective_at: Time


class Move(StrictInput):
    expected_version: Version
    animal_id: Identifier
    expected_animal_version: Version
    from_group_id: Identifier | None
    expected_source_version: Version | None
    effective_at: Time
    direction: Literal["enter","leave"] = "enter"


class Reconcile(StrictInput):
    expected_version: Version
    animals: list[AnimalCreate] = Field(min_length=1, max_length=50)
    effective_at: Time


class Offspring(StrictInput):
    sex: Sex
    tag: Tag | None = None
    breed: Text | None = None


class BirthRecord(StrictInput):
    reproduction_event_id: Identifier | None = None
    dam_id: Identifier
    sire_id: Identifier | None
    occurred_at: Time
    offspring_count: int = Field(ge=1,le=50)
    offspring: list[Offspring] = Field(min_length=1,max_length=50)
    source: Text

    @model_validator(mode="after")
    def match_count(self):
        if self.offspring_count != len(self.offspring):
            raise ValueError("Declared offspring must match offspring_count.")
        return self


class Reproduction(StrictInput):
    animal_id: Identifier
    kind: Literal["mating","insemination","pregnancy","pregnancy_exam","expected_birth","weaning"]
    mate_id: Identifier | None = None
    occurred_at: Time
    description: Text
    source: Text
    reference: Text | None = None
    semen_ref: Text | None = None
    exam_result: Literal["positive", "negative", "inconclusive"] | None = None
    exam_method: Text | None = None
    related_event_id: Identifier | None = None
    expected_birth_at: Time | None = None

    @model_validator(mode="after")
    def evidence_fields(self):
        if self.kind in {"insemination", "pregnancy_exam", "expected_birth"} and not self.reference:
            raise ValueError("An explicit source reference is required for this event.")
        if (self.kind == "insemination") != (self.semen_ref is not None):
            raise ValueError("Insemination requires a semen reference; other events cannot use it.")
        if self.kind == "pregnancy_exam":
            if self.exam_result is None or self.exam_method is None:
                raise ValueError("A pregnancy exam requires the recorded result and method.")
        elif self.exam_result is not None or self.exam_method is not None:
            raise ValueError("Exam findings must be recorded as a pregnancy exam.")
        if (self.kind == "expected_birth") != (self.expected_birth_at is not None):
            raise ValueError("An expected date belongs to a distinct expected-birth record.")
        if self.kind == "expected_birth" and self.related_event_id is None:
            raise ValueError("An expected date requires a supporting reproductive event.")
        if self.related_event_id and self.kind not in {"pregnancy_exam", "expected_birth"}:
            raise ValueError("Related reproductive evidence belongs to an exam or expected date.")
        return self


class Health(StrictInput):
    quantity: Quantity | None = None
    unit: Text | None = None
    route: Text | None = None
    product_lot_ref: Text | None = None
    animal_id: Identifier
    kind: Literal["observation","case","exam","lab_result","diagnosis","follow_up","treatment_plan","administration",
                  "prevention_plan","vaccination","quarantine"]
    related_record_id: Identifier | None = None
    quarantine_action: Literal["start","end"] | None = None
    sample_ref: Text | None = None
    laboratory: Text | None = None
    analyte: Text | None = None
    result_text: Text | None = None
    occurred_at: Time
    source: Text
    description: Text
    case_id: Identifier | None = None
    plan_id: Identifier | None = None
    policy_id: Identifier | None = None
    product: Text | None = None
    market: Text | None = None


class Policy(StrictInput):
    duration: Quantity | None = None
    duration_unit: Literal["hours","days"] | None = None

    @model_validator(mode="after")
    def duration_pair(self):
        if (self.duration is None) != (self.duration_unit is None):
            raise ValueError("A recorded duration must have an explicit unit.")
        return self

    species: Species
    product: Text
    market: Text
    version_label: Text
    source: Text
    qualified_by: Text
    reference: Text
    effective_at: Time


class Milk(StrictInput):
    health_decision_id: Identifier | None = None
    disposition_at: Time | None = None
    lactation_id: Identifier | None = None
    disposition_reason: Text | None = None
    species: Species | None = None
    activity: Literal["milk","mixed","meat","breeding","fattening","replacement","other"] | None = None
    level: Literal["individual","group","tank"]
    subject_id: Text
    quantity: Quantity
    unit: Literal["kg","L"]
    interval_start: Time
    interval_end: Time
    source: Text
    disposition: Literal["produced","excluded","calf_internal","delivered","sold"]
    calibration_ref: Text | None = None


class MilkSession(StrictInput):
    session_ref: Text
    level: Literal["individual", "group", "tank"]
    subject_id: Text
    species: Species
    activity: Literal["dairy", "meat", "breeding", "calf_rearing", "fattening", "maintenance", "mixed"]
    quantity: Quantity
    unit: Literal["kg", "L"]
    interval_start: Time
    interval_end: Time
    source: Text
    lactation_id: Identifier | None = None
    calibration_ref: Text | None = None


class MilkDisposition(StrictInput):
    expected_version: Version
    disposition: Literal["excluded", "calf_internal", "delivered", "sold"]
    quantity: Quantity
    unit: Literal["kg", "L"]
    occurred_at: Time
    source: Text
    reference: Text
    reason: Text
    health_decision_id: Identifier | None = None


class MilkCorrection(StrictInput):
    expected_version: Version
    target_type: Literal["production", "disposition"]
    target_id: Identifier
    quantity: Quantity
    unit: Literal["kg", "L"]
    corrected_at: Time
    source: Text
    reference: Text
    reason: Text


class GrazingPlan(StrictInput):
    contract_id: Identifier | None = None
    boundary_id: Identifier | None = None
    boundary_version: Version | None = None
    group_id: Identifier
    pasture: Text
    starts_at: Time
    ends_at: Time
    source: Text
    weather_ref: Text | None = None
    water_ref: Text | None = None
    dry_matter_ref: Text | None = None


class Assignment(StrictInput):
    observed_headcount: Annotated[int, Field(ge=0,le=100000000)] | None = None
    before_note: Text | None = None
    after_note: Text | None = None
    plan_id: Identifier
    effective_at: Time
    ends_at: Time
    source: Text


class Task(StrictInput):
    title: Text
    due_at: Time
    source: Text
    plan_id: Identifier | None = None


class Execution(StrictInput):
    occurred_at: Time
    source: Text
    outcome: Literal["completed","partial","failed"]
    note: Text


class FollowUpCreate(StrictInput):
    animal_id: Identifier
    category: Literal["general", "clinical"]
    source_kind: Literal["tracking_alert", "health_observation"]
    source_id: Identifier
    expected_source_version: Version
    opened_at: Time
    source: Text
    note: Text
    task_title: Text
    due_at: Time

    @model_validator(mode="after")
    def clinical_source(self):
        if self.source_kind == "health_observation" and self.category != "clinical":
            raise ValueError("A health observation may only create a clinical follow-up.")
        return self


class FollowUpOutcome(StrictInput):
    expected_version: Version
    occurred_at: Time
    source: Text
    outcome: Literal["resolved", "needs_follow_up", "referred", "dismissed", "uncertain"]
    task_outcome: Literal["completed", "partial", "failed"]
    note: Text


class Attachment(StrictInput):
    resource_type: Literal["animal","group","task"]
    resource_id: Identifier
    media_type: Literal["text/plain","image/png","image/jpeg","audio/wav"]
    content_base64: str = Field(min_length=4,max_length=2796204)


class BatchItem(StrictInput):
    operation_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
    kind: str = Field(min_length=1,max_length=80)
    resource_id: Identifier | None = None
    payload: dict


class Batch(StrictInput):
    operations: list[BatchItem | dict] = Field(min_length=1,max_length=50)


class SampleWeight(WeightCreate):
    sample_size: int = Field(ge=1,le=1000000)


class Lactation(StrictInput):
    animal_id: Identifier
    birth_id: Identifier | None
    started_at: Time
    source: Text


class EndLactation(StrictInput):
    plan_id: Identifier | None = None
    ended_at: Time
    expected_version: Version
    source: Text


class Quality(StrictInput):
    observation_id: Identifier
    sample_ref: Text
    laboratory: Text
    analyte: Text
    quantity: Quantity
    unit: Text
    observed_at: Time
    source: Text


Coordinate = Annotated[str, Field(pattern=r"^-?(?:0|[1-9][0-9]{0,2})(?:\.[0-9]{1,7})?$")]
Point = Annotated[list[Coordinate], Field(min_length=2,max_length=2)]
Ring = Annotated[list[Point], Field(min_length=4,max_length=257)]


class Boundary(StrictInput):
    name: Text
    effective_at: Time
    source: Text
    ring: Ring


class BoundaryRevision(StrictInput):
    expected_version: Version
    effective_at: Time
    source: Text
    reason: Text
    ring: Ring

class WithdrawalDecision(StrictInput):
    administration_id: Identifier
    expected_version: Version
    policy_id: Identifier | None
    decision: Literal["held","released"]
    reviewed_at: Time
    reviewer_qualification_ref: Text
    reference: Text
    reason: Text
    source: Text


Headcount = Annotated[int, Field(ge=0,le=100000000)]


class Facility(StrictInput):
    kind: Literal["housing","water"]
    name: Text
    capacity_headcount: Headcount | None
    effective_at: Time
    source: Text


class FacilityRevision(StrictInput):
    expected_version: Version
    name: Text
    capacity_headcount: Headcount | None
    effective_at: Time
    reason: Text
    source: Text


class Occupancy(StrictInput):
    facility_id: Identifier
    facility_version: Version
    subject_type: Literal["individual","group"]
    subject_id: Identifier
    starts_at: Time
    ends_at: Time | None
    observed_headcount: Headcount | None
    source: Text


class OccupancyEnd(StrictInput):
    expected_version: Version
    ended_at: Time
    source: Text


class Water(StrictInput):
    facility_id: Identifier
    facility_version: Version
    group_id: Identifier | None
    observed_at: Time
    kind: Literal["inspection","water_provided","water_remaining"]
    quantity: Quantity | None
    unit: Literal["L","m3"] | None
    observed_headcount: Headcount | None
    source: Text
    note: Text


class GrazingContract(StrictInput):
    group_id: Identifier
    pasture: Text
    counterparty: Text
    reference: Text
    starts_at: Time
    ends_at: Time
    contracted_headcount: Headcount | None
    source: Text
    boundary_id: Identifier | None = None
    boundary_version: Version | None = None


class SharingGrant(StrictInput):
    grantee_id: Identifier
    resource_type: Literal["animal","task"]
    resource_id: Identifier
    valid_from: Time
    valid_until: Time
    can_execute: bool
    can_locate: bool = False
    source: Text
    reason: Text | None = None


class RevokeGrant(Change):
    pass


class DryOffPlan(StrictInput):
    expected_version: Version
    planned_for: Time
    source: Text
    reason: Text
