"""Runtime state for one Shared House: week, assignments, items, completions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CHANGEOVER,
    CONF_GROUPS,
    CONF_MEMBERS,
    CONF_WEEK_ANCHOR,
    DEFAULT_CHANGEOVER,
    DEFAULT_GROUPS,
    DOMAIN,
    EVENT_CHORE_COMPLETED,
    EVENT_CHORE_OVERDUE,
    EVENT_CHORE_REOPENED,
    EVENT_WEEK_STARTED,
    HISTORY_DAYS,
    STORAGE_VERSION,
)
from .roster import House, ItemSpec, _date, parse_groups, parse_members


def build_house(entry: ConfigEntry) -> House:
    opts = {**entry.data, **entry.options}
    return House(
        week_anchor=_date(opts[CONF_WEEK_ANCHOR], "week_anchor"),
        members=parse_members(opts.get(CONF_MEMBERS, []), opts.get(CONF_CHANGEOVER, DEFAULT_CHANGEOVER)),
        groups=parse_groups(opts.get(CONF_GROUPS, DEFAULT_GROUPS)),
    )


@dataclass(frozen=True)
class OpenItem:
    unit_id: str
    spec: ItemSpec


class HouseManager:
    """Owns the week's roster and completion history for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.house = build_house(entry)
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._data: dict[str, Any] = {"completions": {}, "swaps": {}, "overdue": {}, "last_week": None}
        self._listeners: list[Callable[[], None]] = []
        self.today: date = dt_util.now().date()
        self.week_start: date = self.house.week_start(self.today)
        self.assignments: dict[str, str] = {}
        self.items: dict[str, list[ItemSpec]] = {}

    async def async_setup(self) -> None:
        if stored := await self._store.async_load():
            self._data.update(stored)
        self._refresh(fire_events=True)
        self.entry.async_on_unload(async_track_time_change(self.hass, self._on_midnight, hour=0, minute=0, second=5))
        self.entry.async_on_unload(async_track_time_interval(self.hass, self._on_tick, timedelta(minutes=1)))

    # --- listeners ---------------------------------------------------------

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # --- schedule ----------------------------------------------------------

    @callback
    def _on_midnight(self, _now: datetime) -> None:
        self._check_overdue(end_of_day=True)
        self._refresh(fire_events=True)
        self._notify()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        self._check_overdue(end_of_day=False)

    @callback
    def _refresh(self, fire_events: bool = False) -> None:
        self.today = dt_util.now().date()
        self.week_start = self.house.week_start(self.today)
        swaps = [tuple(p) for p in self._data["swaps"].get(self.week_start.isoformat(), [])]
        self.assignments = self.house.assignments(self.week_start, swaps)
        self.items = {u.id: self.house.items_for(u.id, self.today, self.assignments) for u in self.house.units}
        if fire_events and self._data["last_week"] != self.week_start.isoformat():
            self._data["last_week"] = self.week_start.isoformat()
            self._prune()
            self._save()
            self.hass.bus.async_fire(
                EVENT_WEEK_STARTED,
                {
                    "week_start": self.week_start.isoformat(),
                    "assignments": {g.id: self._unit_payload(self.assignments.get(g.id)) for g in self.house.groups},
                },
            )

    @callback
    def _check_overdue(self, end_of_day: bool) -> None:
        now = dt_util.now()
        fired = False
        for unit_id, specs in self.items.items():
            for spec in specs:
                if self.is_done(spec.uid) or spec.uid in self._data["overdue"]:
                    continue
                due = self.due_datetime(spec)
                if (spec.due_time and now >= due) or (end_of_day and not spec.due_time and spec.due_date <= self.today):
                    self._data["overdue"][spec.uid] = now.isoformat()
                    fired = True
                    self.hass.bus.async_fire(EVENT_CHORE_OVERDUE, self._event(unit_id, spec))
        if fired:
            self._save()

    # --- queries -----------------------------------------------------------

    def due_datetime(self, spec: ItemSpec) -> datetime:
        return datetime.combine(
            spec.due_date if spec.due_time else spec.due_date + timedelta(days=1),
            spec.due_time or datetime.min.time(),
            tzinfo=dt_util.get_default_time_zone(),
        )

    def is_done(self, uid: str) -> bool:
        return uid in self._data["completions"]

    def completion(self, uid: str) -> dict[str, Any] | None:
        return self._data["completions"].get(uid)

    def group_name(self, group_id: str) -> str:
        return next((g.name for g in self.house.groups if g.id == group_id), "Changeover")

    def groups_of(self, unit_id: str) -> list[str]:
        return [g.name for g in self.house.groups if self.assignments.get(g.id) == unit_id]

    def member_for_user(self, user_id: str | None) -> str | None:
        if not user_id:
            return None
        for member in self.house.members:
            if member.person and (state := self.hass.states.get(member.person)):
                if state.attributes.get("user_id") == user_id:
                    return member.id
        return None

    def open_items(self, chore_id: str) -> list[OpenItem]:
        return [
            OpenItem(unit_id, spec)
            for unit_id, specs in self.items.items()
            for spec in specs
            if spec.chore_id == chore_id and not self.is_done(spec.uid)
        ]

    # --- commands ----------------------------------------------------------

    @callback
    def async_set_done(self, unit_id: str, uid: str, done: bool, context: Context | None = None) -> None:
        spec = next((s for s in self.items.get(unit_id, []) if s.uid == uid), None)
        if spec is None or done == self.is_done(uid):
            return
        by = self.member_for_user(context.user_id if context else None)
        if done:
            self._data["completions"][uid] = {"unit": unit_id, "by": by, "at": dt_util.now().isoformat()}
        else:
            self._data["completions"].pop(uid, None)
        self._save()
        payload = self._event(unit_id, spec) | {"completed_by": self._member_payload(by)}
        self.hass.bus.async_fire(EVENT_CHORE_COMPLETED if done else EVENT_CHORE_REOPENED, payload, context=context)
        self._notify()

    @callback
    def async_swap(self, a: str, b: str) -> None:
        key = self.week_start.isoformat()
        self._data["swaps"].setdefault(key, []).append([a, b])
        self._save()
        self._refresh()
        self._notify()

    # --- helpers -----------------------------------------------------------

    def _member_payload(self, member_id: str | None) -> dict[str, Any] | None:
        member = self.house.member(member_id) if member_id else None
        if member is None:
            return None
        return {"id": member.id, "name": member.name, "person": member.person}

    def _unit_payload(self, unit_id: str | None) -> dict[str, Any] | None:
        unit = self.house.unit(unit_id) if unit_id else None
        if unit is None:
            return None
        return {
            "id": unit.id,
            "name": unit.name,
            "members": [self._member_payload(m.id) for m in unit.members],
            "persons": [m.person for m in unit.members if m.person and m.notify],
        }

    def _event(self, unit_id: str, spec: ItemSpec) -> dict[str, Any]:
        return {
            "entry_id": self.entry.entry_id,
            "unit": self._unit_payload(unit_id),
            "group": spec.group_id,
            "group_name": self.group_name(spec.group_id),
            "chore": spec.chore_id,
            "summary": spec.summary,
            "uid": spec.uid,
            "due": self.due_datetime(spec).isoformat() if spec.due_time else spec.due_date.isoformat(),
        }

    def _prune(self) -> None:
        cutoff = (self.today - timedelta(days=HISTORY_DAYS)).isoformat()
        for key in ("completions", "overdue", "swaps"):
            self._data[key] = {k: v for k, v in self._data[key].items() if k[:10] >= cutoff}

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._data, 2)
