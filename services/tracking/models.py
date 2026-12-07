from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID
from pydantic import Field, field_validator, model_validator
from services.herd.models import StrictInput, offset_datetime, nonblank


def identifier(value):
    return str(UUID(value))


class Device(StrictInput):
    name:str=Field(min_length=1,max_length=160)
    external_id:str=Field(min_length=1,max_length=128)
    provider:str=Field(min_length=1,max_length=128)
    qualified_species:list[Literal['goat','sheep','cattle']]=Field(min_length=1,max_length=3)
    source_reference:str=Field(min_length=1,max_length=500)
    _text=field_validator('name','external_id','provider','source_reference')(nonblank)

    @field_validator('qualified_species')
    @classmethod
    def unique(cls,value):
        if len(set(value))!=len(value):raise ValueError('Species must be distinct')
        return value


class Assignment(StrictInput):
    device_id:str
    animal_id:str
    effective_from:str
    expected_version:int=Field(ge=1)
    reason:str=Field(min_length=1,max_length=500)
    boundary_id:str|None=None
    _ids=field_validator('device_id','animal_id')(identifier)
    _time=field_validator('effective_from')(lambda v:(offset_datetime(v),v)[1])
    _reason=field_validator('reason')(nonblank)
    _boundary=field_validator('boundary_id')(lambda value:identifier(value) if value is not None else None)


class Telemetry(StrictInput):
    provider_event_id:str=Field(min_length=1,max_length=128)
    device_id:str
    observed_at:str
    kind:Literal['position','heartbeat','activity']
    latitude:str|None=None
    longitude:str|None=None
    accuracy_m:str|None=None
    activity:str|None=Field(default=None,max_length=200)
    _id=field_validator('device_id')(identifier)
    _time=field_validator('observed_at')(lambda v:(offset_datetime(v),v)[1])
    _event=field_validator('provider_event_id')(nonblank)

    @model_validator(mode='after')
    def coordinates(self):
        for field,low,high in [('latitude',-90,90),('longitude',-180,180),('accuracy_m',0,1000000)]:
            text=getattr(self,field)
            if text is None:continue
            try:
                if len(text)>64:raise ValueError('Coordinate too long')
                value=Decimal(text)
                if not value.is_finite() or not low<=value<=high:raise ValueError('Coordinate/accuracy outside bounds')
            except InvalidOperation as error:raise ValueError('Coordinate must be a finite decimal string') from error
        if self.kind=='position' and (self.latitude is None or self.longitude is None):raise ValueError('Position requires both coordinates')
        if self.kind!='position' and any(v is not None for v in (self.latitude,self.longitude,self.accuracy_m)):
            raise ValueError('Coordinates belong only to a position measurement')
        return self


class Batch(StrictInput):
    events:list[Telemetry]=Field(min_length=1,max_length=100)


class Alert(StrictInput):
    animal_id:str
    observation:str=Field(min_length=1,max_length=1000)
    observed_at:str
    source_reference:str=Field(min_length=1,max_length=500)
    _id=field_validator('animal_id')(identifier)
    _time=field_validator('observed_at')(lambda v:(offset_datetime(v),v)[1])
    _text=field_validator('observation','source_reference')(nonblank)


class Review(StrictInput):
    expected_version:int=Field(ge=1)
    outcome:Literal['confirmed_observation','false_positive','uncertain']
    note:str=Field(min_length=1,max_length=1000)
    follow_up:str|None=Field(default=None,max_length=1000)
    _note=field_validator('note')(nonblank)


class Command(StrictInput):
    device_id:str
    action:Literal['apply_boundary','stop_control']
    boundary_version:int=Field(ge=1)
    expires_at:str
    approval_reference:str=Field(min_length=1,max_length=500)
    _id=field_validator('device_id')(identifier)
    _time=field_validator('expires_at')(lambda v:(offset_datetime(v),v)[1])
