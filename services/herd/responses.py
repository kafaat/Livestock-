"""Public response contracts for OpenAPI clients, including explicit unknowns."""
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel

from services.herd import contracts as c
from services.herd.models import AnimalCreate, WeightCreate

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]


class Receipt(BaseModel):
    id: str
    farm_id: str
    version: int
    recorded_at: str
    recorded_by: str


class Animal(Receipt, AnimalCreate):
    purpose: str | None
    status: str


class Weight(Receipt, WeightCreate):
    animal_id: str
    quantity_kg: str


class Headcount(BaseModel):
    as_of: str
    counted_headcount: int | None
    identified_headcount: int
    total_headcount: int | None
    complete: bool


class Snapshot(Headcount):
    id: str
    farm_id: str
    group_id: str
    name: str
    species: c.Species
    source: Literal["livestock-core"]
    observed_at: str
    animal_ids: list[str]
    version: int


class GroupMove(Snapshot):
    animal_id: str
    animal_version: int


class Reconciled(Snapshot):
    animals: list[Animal]


class Birth(Receipt):
    reproduction_event_id: str | None = None
    dam_id: str
    sire_id: str | None
    offspring_count: int
    occurred_at: str
    source: str
    offspring: list[Animal]


class Reproduction(Receipt,c.Reproduction):
    species: c.Species | None = None


class ReproductionSummary(BaseModel):
    animal_id: str
    farm_id: str
    exam_status: Literal["not_recorded", "recorded", "conflicting"]
    latest_exam: Reproduction | None
    latest_exams: list[Reproduction]
    expected_births: list[Reproduction]
    confirmed_births: list[Birth]


class Clinical(Receipt,c.Health):
    species: c.Species | None = None
    withdrawal_status: str | None = None


class Policy(Receipt,c.Policy):
    pass


class Milk(Receipt,c.Milk):
    release_status: Literal["undetermined","referenced_human_hold","referenced_human_release"] = "undetermined"
    measurement_status: Literal["calibration_referenced","unknown_calibration"]
    comparison_status: Literal["source_units_only","incompatible_units"]


class MilkSession(Receipt, c.MilkSession):
    pass


class MilkDisposition(Receipt, c.MilkDisposition):
    session_id: str
    release_status: Literal["undetermined", "referenced_human_hold", "referenced_human_release"]


class EffectiveMilkDisposition(MilkDisposition):
    effective_quantity: str
    correction_ids: list[str]


class MilkCorrection(Receipt, c.MilkCorrection):
    session_id: str
    previous_quantity: str
    previous_correction_id: str | None


class MilkCostEvidence(BaseModel):
    producer: Literal["livestock-core"]
    session_id: str
    session_version: int
    disposition_ids: list[str]
    correction_ids: list[str]


class MilkReconciliation(BaseModel):
    session_id: str
    farm_id: str
    session: MilkSession
    version: int
    unit: Literal["kg", "L"]
    produced_quantity: str
    accounted_quantity: str
    unaccounted_quantity: str
    complete: bool
    dispositions: list[EffectiveMilkDisposition]
    corrections: list[MilkCorrection]
    legacy_observations: Literal["not_included"]
    cost_evidence_ref: MilkCostEvidence


class GrazingPlan(Receipt,c.GrazingPlan):
    assessment: Literal["undetermined"]
    missing_inputs: list[str]


class Assignment(Receipt,c.Assignment):
    contract_id: str | None
    group_id: str
    pasture: str


class Task(Receipt,c.Task):
    follow_up_case_id: str | None = None
    animal_id: str | None = None
    visibility: Literal["general", "clinical"] | None = None


class Execution(Receipt,c.Execution):
    task_id: str
    category: Literal["general", "clinical"] = "general"


class FollowUpSource(BaseModel):
    producer: Literal["livestock-core", "tracking-service"]
    resource_kind: Literal["health_observation", "tracking_alert"]
    resource_id: str
    version: int
    animal_id: str
    farm_id: str
    observed_at: str
    recorded_at: str
    captured_at: str
    recorded_by: str | None
    source_reference: str
    observation: str
    review_outcome: str | None = None
    reviewed_at: str | None = None
    reviewer_id: str | None = None


class FollowUpOutcome(Receipt):
    case_id: str
    animal_id: str
    category: Literal["general", "clinical"]
    state: Literal["open", "closed"]
    occurred_at: str
    source: str
    outcome: Literal["resolved", "needs_follow_up", "referred", "dismissed", "uncertain"]
    task_outcome: Literal["completed", "partial", "failed"]
    note: str
    task_id: str
    execution_id: str
    health_record_id: str | None
    basis: Literal["explicit_human_outcome"]


class FollowUpCase(Receipt):
    animal_id: str
    category: Literal["general", "clinical"]
    source_kind: Literal["tracking_alert", "health_observation"]
    source_id: str
    source_snapshot: FollowUpSource
    opened_at: str
    source: str
    note: str
    task_title: str
    due_at: str
    task_id: str
    health_case_id: str | None
    basis: Literal["explicit_human_follow_up"]
    state: Literal["open", "closed"]
    task: Task
    latest_outcome: FollowUpOutcome | None


class Attachment(Receipt):
    resource_type: str
    resource_id: str
    media_type: str
    size_bytes: int
    sha256: str
    category: Literal["general", "clinical"] = "general"


class HistoricalEvent(BaseModel):
    event_type: str
    recorded_at: str
    request: dict | None
    result: dict


class OperationResult(BaseModel):
    operation_id: str | None
    status: Literal["accepted","rejected","conflict"]
    replay: bool | None = None
    receipt: dict | None = None
    error: dict | None = None


class BatchReceipt(BaseModel):
    results: list[OperationResult]


OUTPUTS = {
    "animals":Animal,
    "animals/{resource_id}/weights":Weight,
    "animals/{resource_id}/identifiers":Animal,
    "animals/{resource_id}/corrections":Animal,
    "animals/{resource_id}/lifecycle":Animal,
    "groups":Snapshot,
    "groups/{resource_id}/moves":GroupMove,
    "groups/{resource_id}/reconcile":Reconciled,
    "births":Birth,
    "reproduction":Reproduction,
    "health/records":Clinical,
    "health/withdrawal-policies":Policy,
    "milk/observations":Milk,
    "milk/sessions":MilkSession,
    "milk/sessions/{resource_id}/dispositions":MilkDisposition,
    "milk/sessions/{resource_id}/corrections":MilkCorrection,
    "grazing/plans":GrazingPlan,
    "grazing/assignments":Assignment,
    "tasks":Task,
    "tasks/{resource_id}/executions":Execution,
    "follow-up/cases":FollowUpCase,
    "follow-up/cases/{resource_id}/outcomes":FollowUpOutcome,
    "attachments":Attachment,
}


class SampleWeight(Receipt,c.SampleWeight):
    group_id: str
    group_version: int
    group_headcount: int | None
    measurement_level: Literal["sample_total"]
    quantity_kg: str


class Growth(BaseModel):
    animal_id: str
    first_weight_id: str
    last_weight_id: str
    start: str
    end: str
    methods: list[str]
    sources: list[str]
    measurement_level: Literal["individual"]
    sample_size: int
    status: Literal["computed","undetermined"]
    reason: str | None
    gain_kg: str | None
    kg_per_day: dict[str,str] | None


class Lactation(Receipt,c.Lactation):
    state: Literal["open","closed"]
    ended_at: str | None
    end_record_id: str | None


class Closure(Receipt,c.EndLactation):
    lactation_id: str


class Quality(Receipt,c.Quality):
    pass


class Boundary(Receipt,c.Boundary):
    crs: Literal["EPSG:4326"]
    reason: str | None
    boundary_id: str


OUTPUTS.update({
    "groups/{resource_id}/sample-weights":SampleWeight,
    "milk/lactations":Lactation,
    "milk/lactations/{resource_id}/end":Closure,
    "milk/quality":Quality,
    "boundaries":Boundary,
    "boundaries/{resource_id}/versions":Boundary,
})


class WithdrawalDecision(Receipt, c.WithdrawalDecision):
    species: c.Species | None = None
    expected_version: int | None = None
    animal_id: str
    basis: Literal["explicit_human_review"]
    previous_decision_id: str | None


class Facility(Receipt, c.Facility):
    facility_id: str
    reason: str | None


class Occupancy(Receipt, c.Occupancy):
    assigned_headcount: int | None
    headcount_source: str
    animal_ids_at_start: list[str]
    group_version: int | None
    exit_record_id: str | None
    capacity_assessment_at_entry: Literal["undetermined","within_recorded_capacity"]


class HousingExit(Receipt, c.OccupancyEnd):
    occupancy_id: str


class Water(Receipt, c.Water):
    pass


class GrazingContract(Receipt, c.GrazingContract):
    pass


OUTPUTS.update({
    "health/withdrawal-decisions":WithdrawalDecision,
    "facilities":Facility,
    "facilities/{resource_id}/versions":Facility,
    "housing/occupancies":Occupancy,
    "housing/occupancies/{resource_id}/end":HousingExit,
    "watering/observations":Water,
    "grazing/contracts":GrazingContract,
})


class Grant(Receipt, c.SharingGrant):
    state: Literal["scheduled","active","expired","revoked"]
    revocation_id: str | None = None
    revoked_by: str | None = None
    revoked_at: str | None = None
    revocation_reason: str | None = None


class Revocation(Receipt):
    grant_id: str
    grantee_id: str
    resource_type: str
    resource_id: str
    reason: str
    state: Literal["revoked"]


class SharedAnimal(BaseModel):
    can_locate: bool
    id: str
    farm_id: str
    tag: str | None
    species: c.Species
    sex: c.Sex
    status: str
    purpose: str | None


class SharedTask(BaseModel):
    id: str
    title: str
    due_at: str
    can_execute: bool


OUTPUTS.update({
    "sharing/grants":Grant,
    "sharing/grants/{resource_id}/revoke":Revocation,
    "shared/tasks/{resource_id}/executions":Execution,
})


class DryOffPlan(Receipt, c.DryOffPlan):
    lactation_id: str
    animal_id: str
    state: Literal["planned"]


OUTPUTS["milk/lactations/{resource_id}/dry-off-plans"] = DryOffPlan
