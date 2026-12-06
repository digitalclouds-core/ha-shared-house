"""Roster calendar: who's home and who holds each group, with editable residency overrides."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEntityFeature, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity

MAX_WEEKS = 60
OVERRIDE = re.compile(r"^\s*(?P<who>.+?)\s+(?P<state>home|away)\s*$", re.IGNORECASE)


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([RosterCalendar(entry.runtime_data)])


def _as_date(value: date | datetime) -> date:
    return dt_util.as_local(value).date() if isinstance(value, datetime) else value


class RosterCalendar(SharedHouseEntity, CalendarEntity):
    domain = "calendar"
    _attr_translation_key = "roster"
    _attr_supported_features = CalendarEntityFeature.CREATE_EVENT | CalendarEntityFeature.DELETE_EVENT

    def __init__(self, manager) -> None:
        super().__init__(manager, "roster", object_id="roster")

    def _update_attrs(self) -> None:
        pass

    @property
    def event(self) -> CalendarEvent | None:
        ws = self.manager.week_start
        return self._week_events(ws)[0]

    def _week_events(self, ws: date) -> list[CalendarEvent]:
        house = self.manager.house
        end = ws + timedelta(days=7)
        assignments = house.assignments(ws, self.manager.swaps_for(ws))
        roster = " · ".join(
            f"{g.name}: {house.unit(assignments[g.id]).name}" for g in house.groups if g.id in assignments
        )
        home = [m.name for m in house.members if house.member_home(m, ws)]
        events = [
            CalendarEvent(
                start=ws,
                end=end,
                summary=roster or "Nobody home",
                description=f"Home: {', '.join(home) or 'nobody'}",
                uid=f"roster-{ws.isoformat()}",
            )
        ]
        for member in house.members:
            if member.residency != "always" and house.member_home(member, ws):
                events.append(
                    CalendarEvent(start=ws, end=end, summary=f"{member.name} home", uid=f"home-{member.id}-{ws}")
                )
        return events

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        house = self.manager.house
        first, last = house.week_start(_as_date(start_date)), _as_date(end_date)
        events: list[CalendarEvent] = []
        ws = first
        for _ in range(MAX_WEEKS):
            if ws >= last and ws != first:
                break
            events.extend(self._week_events(ws))
            ws += timedelta(days=7)
        for o in house.overrides:
            if o.start < last and o.end > first:
                member = house.member(o.member_id)
                events.append(
                    CalendarEvent(
                        start=o.start,
                        end=o.end,
                        summary=f"{member.name if member else o.member_id} {'home' if o.home else 'away'}",
                        description="Override: delete to undo",
                        uid=o.uid,
                    )
                )
        return events

    async def async_create_event(self, **kwargs: Any) -> None:
        match = OVERRIDE.match(kwargs.get("summary") or "")
        member = None
        if match:
            who = match["who"].casefold()
            member = next((m for m in self.manager.house.members if who in (m.id.casefold(), m.name.casefold())), None)
        if member is None:
            names = ", ".join(m.name for m in self.manager.house.members)
            raise HomeAssistantError(f"Name the event '<member> home' or '<member> away' ({names})")
        start, end = _as_date(kwargs["dtstart"]), _as_date(kwargs["dtend"])
        if isinstance(kwargs["dtend"], datetime):
            end += timedelta(days=1)
        if end <= start:
            raise HomeAssistantError("The event must end after it starts")
        self.manager.async_add_override(member.id, match["state"].lower() == "home", start, end)

    async def async_delete_event(
        self, uid: str, recurrence_id: str | None = None, recurrence_range: str | None = None
    ) -> None:
        if not self.manager.async_remove_override(uid):
            raise HomeAssistantError("Only home/away overrides can be deleted; the roster itself is generated")
