"""Reminder settings and the time rules of the nag ladder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any

from .roster import RosterError, _time

LEVELS = ("heads_up", "due", "nudge", "escalate")

DEFAULT_REMINDERS: dict[str, Any] = {
    "digest": "07:30",
    "default_due": "18:00",
    "nudge_after": 60,
    "escalate_after": 180,
    "quiet_start": "21:00",
    "quiet_end": "07:00",
    "escalate_to": None,
    "snooze": 60,
}


@dataclass(frozen=True)
class ReminderSettings:
    digest: time
    default_due: time
    nudge_after: timedelta
    escalate_after: timedelta
    quiet_start: time
    quiet_end: time
    escalate_to: str | None
    snooze: timedelta

    def next_awake(self, moment: datetime) -> datetime:
        """The moment itself, or the end of the quiet hours it falls in."""
        if not self.is_quiet(moment):
            return moment
        end = moment.replace(hour=self.quiet_end.hour, minute=self.quiet_end.minute, second=0, microsecond=0)
        return end if end > moment else end + timedelta(days=1)

    def is_quiet(self, moment: datetime) -> bool:
        t = moment.time()
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end


def parse_reminders(raw: Mapping[str, Any] | None, member_ids: set[str]) -> ReminderSettings:
    cfg = {**DEFAULT_REMINDERS, **(raw or {})}
    unknown = set(cfg) - set(DEFAULT_REMINDERS)
    if unknown:
        raise RosterError(f"reminders: unknown key {', '.join(sorted(unknown))}")

    def minutes(key: str) -> timedelta:
        try:
            value = int(cfg[key])
        except (TypeError, ValueError) as err:
            raise RosterError(f"reminders: {key} must be minutes") from err
        if value < 1:
            raise RosterError(f"reminders: {key} must be 1 or more")
        return timedelta(minutes=value)

    def clock(key: str) -> time:
        value = _time(cfg[key], f"reminders {key}")
        if value is None:
            raise RosterError(f"reminders: {key} is required")
        return value

    escalate_to = cfg["escalate_to"] or None
    if escalate_to and escalate_to not in member_ids:
        raise RosterError(f"reminders: escalate_to '{escalate_to}' is not a member id")
    return ReminderSettings(
        digest=clock("digest"),
        default_due=clock("default_due"),
        nudge_after=minutes("nudge_after"),
        escalate_after=minutes("escalate_after"),
        quiet_start=clock("quiet_start"),
        quiet_end=clock("quiet_end"),
        escalate_to=escalate_to,
        snooze=minutes("snooze"),
    )


def schedule(
    level: str, due: datetime, sent: Mapping[str, str], settings: ReminderSettings, heads_up_at: datetime | None
) -> datetime | None:
    """When a level becomes sendable, or None if it doesn't apply (yet)."""
    if level == "heads_up":
        return heads_up_at
    if level == "due":
        return due
    if level == "nudge":
        if "snooze_until" in sent:
            return datetime.fromisoformat(sent["snooze_until"])
        return datetime.fromisoformat(sent["due"]) + settings.nudge_after if "due" in sent else None
    if level == "escalate":
        return due + settings.escalate_after if settings.escalate_to else None
    raise ValueError(level)
