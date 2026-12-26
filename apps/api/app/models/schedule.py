"""A question an assistant is asked on a timetable (`services.schedules`).

Each run asks it as each recipient, in a new conversation of theirs: the
schedule's creator, or each member of a group (set by one of the
assistant's editors). The answer lands in Chat like any other.

- **When**: daily, on weekdays, or weekly on one day, at a time of day in
  the schedule's own time zone. `next_run_at` is that moment in UTC, worked
  out after each run; the worker's sweep claims a schedule by moving it on
  before it runs, so two sweeps never run the same moment twice.
- **How it went**: the last run's time, outcome and a short note (never the
  answer). A schedule pauses itself after `MAX_FAILURES` runs in a row
  delivered nothing.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import TZDateTime

NAME_MAX = 120
PROMPT_MAX = 4000
NOTE_MAX = 300
#: Runs in a row that delivered nothing before a schedule pauses itself.
MAX_FAILURES = 3


class ScheduleCadence(enum.StrEnum):
    daily = "daily"
    weekdays = "weekdays"
    weekly = "weekly"


class ScheduleAudience(enum.StrEnum):
    #: The person who made it.
    me = "me"
    #: Each member of a group.
    group = "group"


class Schedule(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "schedules"
    #: The sweep reads the enabled schedules that are due.
    __table_args__ = (Index("ix_schedules_due", "enabled", "next_run_at"),)

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: Who made it: its recipient when it is just for them. Null once their
    #: account is gone, and then it runs for nobody.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str] = mapped_column(String(NAME_MAX), nullable=False)
    #: What it asks, as if the recipient typed it.
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    cadence: Mapped[ScheduleCadence] = mapped_column(
        SAEnum(ScheduleCadence, name="schedule_cadence", native_enum=False, length=10),
        nullable=False,
    )
    #: For a weekly one: 0 is Monday.
    weekday: Mapped[int | None] = mapped_column(Integer)
    #: The time of day, "HH:MM", in `timezone`.
    at: Mapped[str] = mapped_column(String(5), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    audience: Mapped[ScheduleAudience] = mapped_column(
        SAEnum(ScheduleAudience, name="schedule_audience", native_enum=False, length=10),
        nullable=False,
    )
    #: The group it is for; null once the group is deleted (it then runs for
    #: nobody, and says so).
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL"), index=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    last_run_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    #: "delivered", "partial", "failed" or "nobody".
    last_status: Mapped[str | None] = mapped_column(String(20))
    last_note: Mapped[str | None] = mapped_column(String(NOTE_MAX))
    #: Runs in a row that delivered nothing.
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


__all__ = [
    "MAX_FAILURES",
    "NAME_MAX",
    "NOTE_MAX",
    "PROMPT_MAX",
    "Schedule",
    "ScheduleAudience",
    "ScheduleCadence",
]
