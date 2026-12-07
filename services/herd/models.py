"""Strict input contracts and exact, non-clinical herd value handling."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
DECIMAL_PATTERN = re.compile(r"[0-9]+(?:\.[0-9]+)?\Z")
TIME_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def calendar_date(value: str) -> date:
    if not DATE_PATTERN.fullmatch(value):
        raise ValueError("Date must use YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Date must be a real calendar date.") from exc


def offset_datetime(value: str) -> datetime:
    if not TIME_PATTERN.fullmatch(value):
        raise ValueError("Timestamp must be ISO8601 with an explicit UTC offset.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError("Missing UTC offset.")
        # Ensure the represented instant also fits the supported UTC calendar.
        parsed.astimezone(timezone.utc)
        return parsed
    except (ValueError, OverflowError) as exc:
        raise ValueError("Timestamp must contain a real date, time and UTC offset.") from exc


def nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must contain non-whitespace characters.")
    if any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Control or formatting characters are not accepted.")
    return value


class KnownBirth(StrictInput):
    mode: Literal["known"]
    date: str = Field(min_length=10, max_length=10)

    @field_validator("date")
    @classmethod
    def valid_date(cls, value: str) -> str:
        calendar_date(value)
        return value


class EstimatedBirth(StrictInput):
    mode: Literal["estimated"]
    minimum_days: int = Field(ge=0, strict=True)
    maximum_days: int = Field(ge=0, strict=True)
    as_of: str = Field(min_length=10, max_length=10)
    source: str = Field(min_length=1, max_length=500)

    @field_validator("as_of")
    @classmethod
    def valid_date(cls, value: str) -> str:
        calendar_date(value)
        return value

    @field_validator("source")
    @classmethod
    def valid_source(cls, value: str) -> str:
        return nonblank(value)

    @model_validator(mode="after")
    def valid_range(self) -> "EstimatedBirth":
        if self.minimum_days > self.maximum_days:
            raise ValueError("minimum_days must not exceed maximum_days.")
        try:
            calendar_date(self.as_of) - timedelta(days=self.maximum_days)
        except (OverflowError, ValueError) as exc:
            raise ValueError("Estimated age exceeds the supported calendar range.") from exc
        return self


class UnknownBirth(StrictInput):
    mode: Literal["unknown"]


Birth = Annotated[KnownBirth | EstimatedBirth | UnknownBirth, Field(discriminator="mode")]


class AnimalCreate(StrictInput):
    tag: str | None = Field(default=None, min_length=1, max_length=100)
    species: Literal["cattle", "sheep", "goat"]
    sex: Literal["female", "male", "unknown"]
    breed: str | None = Field(min_length=1, max_length=160)
    birth: Birth
    dam_id: str | None
    sire_id: str | None

    @field_validator("tag")
    @classmethod
    def normalized_tag(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = unicodedata.normalize("NFKC", value).strip()
        nonblank(normalized)
        if len(normalized) > 100:
            raise ValueError("Normalized tag must not exceed 100 characters.")
        return normalized

    @field_validator("breed")
    @classmethod
    def valid_breed(cls, value: str | None) -> str | None:
        return nonblank(value) if value is not None else None

    @field_validator("dam_id", "sire_id")
    @classmethod
    def valid_parent_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(UUID(value))
        except ValueError as exc:
            raise ValueError("Parent identity must be a UUID or explicit null.") from exc


class WeightCreate(StrictInput):
    measurement_basis: Literal["measured","estimated","unknown"] = "unknown"
    purpose: Literal["routine","weaning","sale","other"] | None = None
    calibration_ref: str | None = Field(default=None,min_length=1,max_length=500)

    @field_validator("calibration_ref")
    @classmethod
    def calibration_text(cls,value):
        return nonblank(value) if value is not None else None

    quantity: str = Field(min_length=1, max_length=128)
    unit: Literal["kg", "g"]
    observed_at: str = Field(min_length=17, max_length=40)
    method: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=500)

    @field_validator("quantity")
    @classmethod
    def positive_decimal(cls, value: str) -> str:
        if not DECIMAL_PATTERN.fullmatch(value):
            raise ValueError("Quantity must be a positive, finite plain decimal string.")
        if not any(char in "123456789" for char in value):
            raise ValueError("Quantity must be greater than zero.")
        return value

    @field_validator("observed_at")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        offset_datetime(value)
        return value

    @field_validator("method", "source")
    @classmethod
    def valid_text(cls, value: str) -> str:
        return nonblank(value)

    @model_validator(mode="after")
    def exact_precision(self) -> "WeightCreate":
        places = len(self.quantity.partition(".")[2])
        allowed = 6 if self.unit == "kg" else 3
        if places > allowed:
            raise ValueError(f"{self.unit} quantities support at most {allowed} decimal places.")
        return self


def quantity_kg(quantity: str, unit: str) -> str:
    """Shift decimal digits exactly; never use floating point or round a value."""
    whole, _, fraction = quantity.partition(".")
    digits = (whole + fraction).lstrip("0") or "0"
    scale = len(fraction) + (3 if unit == "g" else 0)
    if not scale:
        return digits
    digits = digits.zfill(scale + 1)
    result = digits[:-scale] + "." + digits[-scale:]
    return result.rstrip("0").rstrip(".")


def earliest_birth_date(birth: dict) -> date | None:
    """A lower bound for chronology, never an invented exact estimated birth."""
    if birth["mode"] == "known":
        return calendar_date(birth["date"])
    if birth["mode"] == "estimated":
        return calendar_date(birth["as_of"]) - timedelta(days=birth["maximum_days"])
    return None
