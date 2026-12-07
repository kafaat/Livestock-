"""Finite public-to-owner routing table and the flat browser command schemas."""
from dataclasses import dataclass
from functools import lru_cache
from inspect import Parameter, Signature
import re
from typing import Annotated
from uuid import UUID

from fastapi import Query, Request
from pydantic import BaseModel, Field, create_model

from common.outbox import Dispatch
from services.economics.app import Financial, Reversal
from services.economics.allocations import Allocate, Policy, PolicyRevision
from services.herd import contracts as core
from services.herd.models import AnimalCreate, WeightCreate
from services.operations.app import FeedIssueInput, FeedLotInput, VoidInput
from services.operations.materials import MaterialLot, MaterialMovement, Reconcile, ReconcileCorrection, Resolve
from services.operations.supply import Feeding, Movement, Ration, Revision
from services.tracking import models as tracking

PAGE = ("limit","offset")
FarmID = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")]


@dataclass(frozen=True)
class Route:
    service: str
    suffix: str
    read: bool = True
    command: type[BaseModel] | None = None
    query: tuple[str,...] = ()
    upstream: str | None = None
    binary: bool = False
    required_query: tuple[str,...] = ()


ROUTES = (
    Route("herd","animals",command=AnimalCreate),
    Route("herd","animals/{animal_id}"),
    Route("herd","animals/{animal_id}/weights",command=WeightCreate),
    Route("herd","animals/{animal_id}/identifiers",False,core.IdentifierChange),
    Route("herd","animals/{animal_id}/corrections",False,core.Correction),
    Route("herd","animals/{animal_id}/lifecycle",False,core.Lifecycle),
    Route("herd","animals/{animal_id}/history",query=PAGE),
    Route("herd","animals/{animal_id}/growth",query=("first_weight_id","last_weight_id")),
    Route("herd","groups",command=core.Group,query=PAGE),
    Route("herd","headcount"),
    Route("herd","groups/{group_id}/moves",False,core.Move),
    Route("herd","groups/{group_id}/reconcile",False,core.Reconcile),
    Route("herd","groups/{group_id}/snapshot",query=("as_of",)),
    Route("herd","groups/{group_id}/sample-weights",command=core.SampleWeight,query=PAGE),
    Route("herd","births",command=core.BirthRecord,query=PAGE),
    Route("herd","reproduction",command=core.Reproduction,query=PAGE),
    Route("herd","animals/{animal_id}/reproduction-summary"),
    Route("herd","sharing/grants",command=core.SharingGrant,query=PAGE),
    Route("herd","sharing/grants/{grant_id}/revoke",False,core.RevokeGrant),
    Route("herd","shared/animals",query=PAGE),
    Route("herd","shared/tasks",query=PAGE),
    Route("herd","shared/tasks/{task_id}/executions",False,core.Execution),
    Route("herd","health/records/{record_id}"),
    Route("herd","health/withdrawal-decisions",command=core.WithdrawalDecision,query=PAGE),
    Route("herd","facilities",command=core.Facility,query=PAGE),
    Route("herd","facilities/{facility_id}/versions",command=core.FacilityRevision,query=PAGE),
    Route("herd","housing/occupancies",command=core.Occupancy,query=PAGE),
    Route("herd","housing/occupancies/{occupancy_id}/end",False,core.OccupancyEnd),
    Route("herd","watering/observations",command=core.Water,query=PAGE),
    Route("herd","grazing/contracts",command=core.GrazingContract,query=PAGE),
    Route("herd","health/records",command=core.Health,query=PAGE),
    Route("herd","health/withdrawal-policies",command=core.Policy,query=PAGE),
    Route("herd","follow-up/cases",command=core.FollowUpCreate,query=("category",*PAGE)),
    Route("herd","follow-up/cases/{resource_id}"),
    Route("herd","follow-up/cases/{resource_id}/outcomes",command=core.FollowUpOutcome,query=PAGE),
    Route("herd","milk/observations",command=core.Milk,query=PAGE),
    Route("herd","milk/sessions",command=core.MilkSession,query=PAGE),
    Route("herd","milk/sessions/{session_id}/dispositions",False,core.MilkDisposition),
    Route("herd","milk/sessions/{session_id}/corrections",False,core.MilkCorrection),
    Route("herd","milk/sessions/{session_id}/reconciliation"),
    Route("herd","milk/lactations",command=core.Lactation,query=PAGE),
    Route("herd","milk/lactations/{lactation_id}/dry-off-plans",command=core.DryOffPlan,query=PAGE),
    Route("herd","milk/lactations/{lactation_id}/end",False,core.EndLactation),
    Route("herd","milk/quality",command=core.Quality,query=PAGE),
    Route("herd","grazing/plans",command=core.GrazingPlan,query=PAGE),
    Route("herd","grazing-plans",command=core.GrazingPlan,query=PAGE,upstream="grazing/plans"),
    Route("herd","grazing/assignments",command=core.Assignment,query=PAGE),
    Route("herd","tasks",command=core.Task,query=("include_clinical",*PAGE)),
    Route("herd","tasks/{task_id}/executions",command=core.Execution,query=PAGE),
    Route("herd","boundaries",command=core.Boundary,query=PAGE),
    Route("herd","boundaries/{boundary_id}/versions",command=core.BoundaryRevision,query=PAGE),
    Route("herd","boundaries/{boundary_id}/at",query=("at",),required_query=("at",)),
    Route("herd","attachments",command=core.Attachment,query=("include_clinical",*PAGE)),
    Route("herd","attachments/{attachment_id}",binary=True),
    Route("herd","events:batch",False,core.Batch),
    Route("operations","feed-lots",command=FeedLotInput),
    Route("operations","feed-lots/{lot_id}/movements",False,Movement),
    Route("operations","feed-issues",command=FeedIssueInput),
    Route("operations","feed-issues/{issue_id}/void",False,VoidInput),
    Route("operations","cost-summary"),
    Route("operations","rations",command=Ration),
    Route("operations","rations/{ration_id}/versions",False,Revision),
    Route("operations","feedings",command=Feeding),
    Route("operations","material-lots",command=MaterialLot),
    Route("operations","material-lots/{lot_id}/movements",command=MaterialMovement),
    Route("operations","material-reconciliations",command=Reconcile),
    Route("operations","material-reconciliations/{reconciliation_id}/corrections",False,ReconcileCorrection),
    Route("operations","material-reconciliations/{reconciliation_id}/resolve",False,Resolve),
    Route("economics","allocation-policies",command=Policy),
    Route("economics","allocation-policies/{policy_id}/versions",False,PolicyRevision),
    Route("economics","cost-allocations",command=Allocate),
    Route("economics","financial-records",command=Financial),
    Route("economics","financial-records/{record_id}/reverse",False,Reversal),
    Route("economics","reports/summary"),
    Route("economics","reports/period",query=("from_at","until_at","revenue_basis")),
    Route("economics","reports/growth-cost",query=("animal_id","first_weight_id","last_weight_id","activity"),required_query=("animal_id","activity")),
    Route("economics","reports/milk-cost",query=("session_id",),required_query=("session_id",)),
    Route("economics","reports/operations",query=("from_at","until_at","plan_id","species","activity")),
    Route("economics","reports/farm-cycle",query=("from_at","until_at","revenue_basis","species","activity")),
    Route("tracking","devices",command=tracking.Device,query=PAGE),
    Route("tracking","device-assignments",command=tracking.Assignment,query=("device_id",*PAGE)),
    Route("tracking","telemetry:batch",False,tracking.Batch),
    Route("tracking","telemetry",query=("animal_id","device_id",*PAGE)),
    Route("tracking","map",query=("stale_after",)),
    Route("tracking","shared/map",query=("stale_after",)),
    Route("tracking","alerts",command=tracking.Alert,query=PAGE),
    Route("tracking","alerts/{alert_id}"),
    Route("tracking","alerts/{alert_id}/reviews",command=tracking.Review),
    Route("tracking","commands",False,tracking.Command),
    Route("adapter","sahool/context",upstream="context"),
    Route("web","assistant/animal",query=("animal_id",),required_query=("animal_id",)),
    Route("web","assistant/alert",query=("alert_id",),required_query=("alert_id",)),
    Route("web","assistant/health",query=("record_id",),required_query=("record_id",)),
    Route("web","assistant/period",query=("from_at","until_at","revenue_basis")),
    *(route for service,alias in (("herd","core"),("operations","supply"),("tracking","tracking"))
      for route in (Route(service,alias+"/outbox",query=("limit","after"),upstream="outbox"),
                    Route(service,alias+"/outbox/dispatch",False,Dispatch,upstream="outbox/dispatch"))),
)


@lru_cache(maxsize=128)
def browser_body(model):
    """Reuse the owner's model with the single gateway coordination field."""
    name = "Browser"+model.__module__.replace(".","_")+"_"+model.__name__
    return create_model(name,__base__=model,operation_id=(str | None,None))


def public_signature(route,method):
    """Declare FastAPI's actual typed parameters for each explicit static alias."""
    keyword = Parameter.KEYWORD_ONLY
    args = [Parameter("request",keyword,annotation=Request),Parameter("farm_id",keyword,annotation=FarmID)]
    args.extend(Parameter(name,keyword,annotation=UUID) for name in re.findall(r"{(\w+)}",route.suffix))
    if method=="POST":
        args.append(Parameter("payload",keyword,annotation=browser_body(route.command)))
    else:
        for name in route.query:
            kind = UUID if name.endswith("_id") else bool if name=="include_clinical" else str if name in {"at","as_of","from_at","until_at","revenue_basis","activity","species","category"} else int
            required = name in {"first_weight_id","last_weight_id","from_at","until_at","revenue_basis"} or name in route.required_query
            args.append(Parameter(name,keyword,annotation=kind if required else kind | None,
                                  default=Query(... if required else None)))
    return Signature(args)
