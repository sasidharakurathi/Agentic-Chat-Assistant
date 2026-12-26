"""Scheduled assistants over the API (`services.schedules`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.schedule import NAME_MAX, PROMPT_MAX
from app.schemas.common import ApiModel

Cadence = Literal["daily", "weekdays", "weekly"]
Audience = Literal["me", "group"]
_TIME = r"^([01]\d|2[0-3]):[0-5]\d$"
#: Monday to Sunday, as `weekday` counts them.
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def check_zone(value: str) -> str:
    name = value.strip()
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"{name!r} isn't a time zone (try Asia/Kolkata)") from exc
    return name


class _Timing(BaseModel):
    cadence: Cadence
    #: For a weekly one: 0 is Monday.
    weekday: int | None = Field(default=None, ge=0, le=6)
    at: str = Field(pattern=_TIME, description='The time of day, "HH:MM".')
    timezone: str = Field(min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str) -> str:
        return check_zone(v)

    @model_validator(mode="after")
    def _day_for_weekly(self) -> _Timing:
        if self.cadence == "weekly" and self.weekday is None:
            raise ValueError("Choose the day a weekly schedule runs on")
        if self.cadence != "weekly":
            self.weekday = None
        return self


class ScheduleIn(_Timing):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    prompt: str = Field(min_length=1, max_length=PROMPT_MAX)
    audience: Audience = "me"
    #: The group, when it is for a group.
    group_id: uuid.UUID | None = None

    @field_validator("name", "prompt")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("can't be blank")
        return v.strip()

    @model_validator(mode="after")
    def _group_when_for_one(self) -> ScheduleIn:
        if self.audience == "group" and self.group_id is None:
            raise ValueError("Choose the group it is for")
        if self.audience == "me":
            self.group_id = None
        return self


class ScheduleUpdate(BaseModel):
    """Only what is sent changes. The timing is sent whole, or not at all."""

    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    prompt: str | None = Field(default=None, min_length=1, max_length=PROMPT_MAX)
    enabled: bool | None = None
    cadence: Cadence | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    at: str | None = Field(default=None, pattern=_TIME)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str | None) -> str | None:
        return check_zone(v) if v is not None else None

    @field_validator("name", "prompt")
    @classmethod
    def _not_blank(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():
            raise ValueError("can't be blank")
        return v.strip() if v is not None else None

    @model_validator(mode="after")
    def _whole_timing(self) -> ScheduleUpdate:
        timing = (self.cadence, self.at, self.timezone)
        if any(t is not None for t in timing) and any(t is None for t in timing):
            raise ValueError("Send the cadence, time and time zone together")
        if self.cadence == "weekly" and self.weekday is None:
            raise ValueError("Choose the day a weekly schedule runs on")
        return self


class ScheduleOut(ApiModel):
    id: uuid.UUID
    assistant_id: uuid.UUID
    assistant_name: str
    name: str
    prompt: str
    cadence: Cadence
    weekday: int | None
    at: str
    timezone: str
    audience: Audience
    group_id: uuid.UUID | None
    group_name: str | None = None
    enabled: bool
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_status: str | None
    last_note: str | None
    created_by_name: str | None = None
    #: Whether the caller may change it: its creator, or for a group's, the
    #: assistant's editors.
    can_edit: bool = False
    created_at: datetime


__all__ = ["WEEKDAYS", "ScheduleIn", "ScheduleOut", "ScheduleUpdate", "check_zone"]
