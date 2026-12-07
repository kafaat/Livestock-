"""Bounded authenticated reads from the owner of alert evidence."""
import asyncio
import json
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from common.api import DomainError
from common.correlation import current_correlation
from services.herd import contracts as c


class AlertReview(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    id: c.Identifier
    alert_id: c.Identifier
    farm_id: str = Field(min_length=1, max_length=128)
    version: c.Version
    reviewer_id: str = Field(min_length=1, max_length=128)
    reviewed_at: c.Time
    outcome: Literal["confirmed_observation", "false_positive", "uncertain"]


class AlertEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    id: c.Identifier
    animal_id: c.Identifier
    farm_id: str = Field(min_length=1, max_length=128)
    version: c.Version
    observed_at: c.Time
    recorded_at: c.Time
    recorded_by: str | None = Field(default=None, min_length=1, max_length=128)
    observation: str = Field(min_length=1, max_length=1000)
    source_reference: str = Field(min_length=1, max_length=500)
    status: Literal["awaiting_review", "reviewed"]
    latest_review: AlertReview | None = None


class TrackingClient:
    def __init__(self, base_url: str, *, transport=None, timeout: float = 5):
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.timeout = timeout

    async def get_alert(self, token: str, farm_id: str, alert_id: str) -> dict:
        headers = {"Authorization": "Bearer " + token}
        if current_correlation.get():
            headers["X-Correlation-ID"] = current_correlation.get()
        path = f"/v1/farms/{quote(farm_id, safe='')}/alerts/{quote(alert_id, safe='')}"
        try:
            async with asyncio.timeout(self.timeout + 1), httpx.AsyncClient(
                base_url=self.base_url, transport=self.transport, timeout=self.timeout,
                trust_env=False, follow_redirects=False,
            ) as client:
                async with client.stream("GET", path, headers=headers) as response:
                    if response.status_code in {401, 403, 404}:
                        raise DomainError(response.status_code, "alert_unavailable", "Alert evidence is not available in this farm to the current account.")
                    if response.status_code != 200:
                        raise DomainError(503, "tracking_unavailable", "The alert owner could not confirm the source.")
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=4096):
                        data.extend(chunk)
                        if len(data) > 131072:
                            raise ValueError("Alert response exceeds the supported bound.")
            alert = AlertEvidence.model_validate(json.loads(data))
            if alert.id != alert_id or alert.farm_id != farm_id:
                raise ValueError("Alert identity differs from the requested scope.")
            review = alert.latest_review
            if alert.status == "reviewed":
                if review is None or (review.alert_id, review.farm_id, review.version) != (alert_id, farm_id, alert.version):
                    raise ValueError("Review does not match the confirmed alert revision.")
            elif review is not None or alert.version != 1:
                raise ValueError("Unreviewed alert has inconsistent revision evidence.")
            return {"producer": "tracking-service", "resource_kind": "tracking_alert", "resource_id": alert.id,
                    "version": alert.version, "animal_id": alert.animal_id, "farm_id": alert.farm_id,
                    "observed_at": alert.observed_at, "recorded_at": alert.recorded_at,
                    "recorded_by": alert.recorded_by, "source_reference": alert.source_reference,
                    "observation": alert.observation, "review_outcome": review.outcome if review else None,
                    "reviewed_at": review.reviewed_at if review else None,
                    "reviewer_id": review.reviewer_id if review else None}
        except (httpx.HTTPError, TimeoutError) as error:
            raise DomainError(503, "tracking_unavailable", "The alert owner could not confirm the source.") from error
        except (ValueError, TypeError, UnicodeError, ValidationError) as error:
            raise DomainError(503, "tracking_protocol_error", "The alert owner returned evidence that could not be verified.") from error
