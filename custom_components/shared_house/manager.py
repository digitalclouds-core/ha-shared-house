"""Runtime state for one Shared House: week, assignments, items, completions, reminders."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Context, Event, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    EVENT_CHORE_COMPLETED,
    EVENT_CHORE_OVERDUE,
    EVENT_CHORE_REASSIGNED,
    EVENT_CHORE_REOPENED,
    EVENT_REMINDER,
    EVENT_WEEK_STARTED,
    EVENT_WEEK_SUMMARY,
    HISTORY_DAYS,
    STORAGE_VERSION,
)
from .job_board import JOB_VERBS, JobBoard
from .model import build_entry, build_jobs
from .reminders import LEVELS, ReminderSettings, schedule
from .roster import Chore, Group, House, ItemSpec, Member, Override, Unit

_LOGGER = logging.getLogger(__name__)
ACTION_PREFIX = "SHARED_HOUSE"
MOBILE_ACTION_EVENT = "mobile_app_notification_action"


def build_house(entry: ConfigEntry) -> tuple[House, ReminderSettings]:
    return build_entry(entry)


@dataclass(frozen=True)
class OpenItem:
    unit_id: str
    spec: ItemSpec


CARRIED = ("weekly", "fortnightly", "monthly")


def _spec_data(spec: ItemSpec) -> dict[str, Any]:
    return {
        "uid": spec.uid,
        "summary": spec.summary,
        "due_date": spec.due_date.isoformat(),
        "due_time": spec.due_time.isoformat() if spec.due_time else None,
        "description": spec.description,
        "group_id": spec.group_id,
        "chore_id": spec.chore_id,
        "frequency": spec.frequency,
    }


def _spec_from(data: dict[str, Any]) -> ItemSpec:
    return ItemSpec(
        uid=data["uid"],
        summary=data["summary"] + " (from last week)",
        due_date=date.fromisoformat(data["due_date"]),
        due_time=time.fromisoformat(data["due_time"]) if data.get("due_time") else None,
        description=data["description"],
        group_id=data["group_id"],
        chore_id=data["chore_id"],
        frequency="carried",
    )


class HouseManager:
    """Owns the week's roster, completion history and reminders for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.house, self.reminders = build_house(entry)
        self._switched_at: time | None = None
        self.jobs = JobBoard(self, *build_jobs(entry, self.house))
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._data: dict[str, Any] = {
            "completions": {},
            "swaps": {},
            "overdue": {},
            "missed": {},
            "reassigned": {},
            "reminders": {},
            "overrides": [],
            "triggers": {},
            "last_week": None,
            "digest_day": None,
            "briefed": {},
            "evening": {},
            "carry": {},
        }
        self._listeners: list[Callable[[], None]] = []
        self._warned: set[str] = set()
        self.today: date = dt_util.now().date()
        self.week_start: date = self.house.week_start(self.today)
        self.assignments: dict[str, str] = {}
        self.items: dict[str, list[ItemSpec]] = {}
        self._starts: dict[str, datetime] = {}

    async def async_setup(self) -> None:
        if stored := await self._store.async_load():
            self._data.update(stored)
        self._apply_overrides()
        self._evaluate_triggers(dt_util.now(), refresh=False)
        self._refresh(fire_events=True)
        self.jobs.refresh()
        if entities := sorted({t.entity for _, c in self._triggered_chores() for t in c.when}):
            self.entry.async_on_unload(async_track_state_change_event(self.hass, entities, self._on_trigger_state))
        self.entry.async_on_unload(async_track_time_change(self.hass, self._on_midnight, hour=0, minute=0, second=5))
        self.entry.async_on_unload(async_track_time_interval(self.hass, self._on_tick, timedelta(minutes=1)))
        self.entry.async_on_unload(self.hass.bus.async_listen(MOBILE_ACTION_EVENT, self._on_action))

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
        self.jobs.refresh()
        self._save()
        self._notify()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        self._check_overdue(end_of_day=False)
        now = dt_util.now()
        self._evaluate_triggers(now)
        if self._expire_carry(now) or self._switch_moment_passed(now):
            self._refresh()
            self._notify()
        self._open_early(now)
        self._send_digest(now)
        self._process_reminders(now)
        self._evening_reminders(now)
        self.jobs.tick(now)

    def _open_early(self, now: datetime) -> None:
        """Put tomorrow's evening-before chores on tonight's list once their time comes."""
        current = {s.uid for specs in self.items.values() for s in specs}
        weeks = self.weeks_ahead()
        expected = {
            s.uid for u in self.house.units for s in self.house.early_items_for(u.id, self.today, now.time(), weeks)
        }
        if expected - current:
            self._refresh()
            self._notify()

    def _evening_reminders(self, now: datetime) -> None:
        """The chosen evening reminder goes out even in quiet hours: it's a time someone picked."""
        sent: dict[str, str] = self._data.setdefault("evening", {})
        chores = {(g.id, c.id): c for g in self.house.groups for c in g.chores}
        for unit_id, specs in self.items.items():
            for spec in specs:
                chore = chores.get((spec.group_id, spec.chore_id))
                if (
                    spec.frequency != "early"
                    or chore is None
                    or chore.early_remind is None
                    or now.time() < chore.early_remind
                    or spec.uid in sent
                    or self.is_done(spec.uid)
                ):
                    continue
                sent[spec.uid] = now.isoformat()
                self._send_unit(
                    unit_id,
                    f"Tonight: {chore.name}",
                    "For tomorrow morning. Do it now and the morning's covered.",
                    tag=spec.uid,
                    uid=spec.uid,
                )
                self._save()

    @callback
    def _refresh(self, fire_events: bool = False) -> None:
        previous = {s.uid: (unit_id, s) for unit_id, specs in self.items.items() for s in specs}
        self.today = dt_util.now().date()
        self.week_start = self.house.week_start(self.today)
        self.assignments = self.house.assignments(self.week_start, self.swaps_for(self.week_start))
        now = dt_util.now()
        weeks = self.weeks_ahead()
        self.next_assignments = weeks[self.week_start + timedelta(weeks=1)]
        items = {
            u.id: self.house.items_for(u.id, self.today, self.assignments, self.next_assignments)
            + self.house.early_items_for(u.id, self.today, now.time(), weeks)
            for u in self.house.units
        }
        self._starts = {}
        for group, chore in self._triggered_chores():
            state = self._data["triggers"].get(f"{group.id}:{chore.id}") or {}
            holder = self.house.daily_holder(group.id, now.time(), self.today, self.assignments, self.next_assignments)
            if not state.get("uid") or holder not in items:
                continue
            due = datetime.fromisoformat(state["due"])
            names = state.get("names") or []
            items[holder].append(
                ItemSpec(
                    uid=state["uid"],
                    summary=chore.name + (f" ({', '.join(names)})" if names else ""),
                    due_date=due.date(),
                    due_time=due.time(),
                    description=chore.done,
                    group_id=group.id,
                    chore_id=chore.id,
                    frequency="triggered",
                )
            )
            self._starts[state["uid"]] = datetime.fromisoformat(state["start"])
        prior = (self.week_start - timedelta(weeks=1)).isoformat()
        for uid in [u for u in self._data["carry"] if not u.startswith(prior)]:
            del self._data["carry"][uid]
        self._expire_carry(now)
        for uid, rec in self._data["carry"].items():
            if rec["unit"] in items and not any(s.uid == uid for s in items[rec["unit"]]):
                items[rec["unit"]].append(_spec_from(rec["spec"]))
        for unit_id, specs in list(items.items()):
            for spec in list(specs):
                target = self._data["reassigned"].get(spec.uid)
                if target and target != unit_id and target in items:
                    specs.remove(spec)
                    items[target].append(spec)
        self.items = items
        self._adopt_renamed_completions()
        current = {s.uid for specs in items.values() for s in specs}
        for uid, (unit_id, spec) in previous.items():
            if uid in current or self.is_done(uid):
                continue
            if until := self._carry_until(unit_id, spec, now):
                self._data["carry"][uid] = {"unit": unit_id, "until": until.isoformat(), "spec": _spec_data(spec)}
                items[unit_id].append(_spec_from(_spec_data(spec)))
            else:
                self._data["missed"][uid] = unit_id
        if fire_events and self._data["last_week"] != self.week_start.isoformat():
            last = self._data["last_week"]
            self._data["last_week"] = self.week_start.isoformat()
            self._prune()
            if last:
                self._week_summary(date.fromisoformat(last))
            self.hass.bus.async_fire(
                EVENT_WEEK_STARTED,
                {
                    "week_start": self.week_start.isoformat(),
                    "assignments": {g.id: self._unit_payload(self.assignments.get(g.id)) for g in self.house.groups},
                },
            )
        self._save()

    def _switch_moment_passed(self, now: datetime) -> bool:
        """On the week's last day, re-allocate alert chores once a leaver goes or an arriver is back."""
        if self.today != self.week_start + timedelta(days=6):
            return False
        switch = self.week_start + timedelta(weeks=1)
        moments = [
            t
            for u in self.house.units
            for t in (self.house.departure(u.id, switch), self.house.arrival(u.id, switch))
            if t and t <= now.time()
        ]
        latest = max(moments, default=None)
        if latest is None or self._switched_at == latest:
            return False
        self._switched_at = latest
        return True

    def _adopt_renamed_completions(self) -> None:
        """Keep ticks when the roster week start changes and this week's chores get new ids:
        a daily chore matches on chore and date, a weekly one on chore and being done this week."""
        completions = self._data["completions"]
        prefix = self.week_start.isoformat()
        start = datetime.combine(self.week_start, time.min, dt_util.get_default_time_zone())
        end = start + timedelta(weeks=1)
        renamed: dict[str, list[dict[str, Any]]] = {}
        for uid, rec in completions.items():
            if not uid.startswith(prefix) and ":" in uid:
                renamed.setdefault(uid.split(":", 1)[1], []).append(rec)
        for specs in self.items.values():
            for spec in specs:
                if spec.uid in completions or not spec.uid.startswith(prefix):
                    continue
                daily = spec.frequency in ("daily", "early")
                for rec in renamed.get(spec.uid.split(":", 1)[1], []):
                    if daily or start <= datetime.fromisoformat(rec["at"]) < end:
                        completions[spec.uid] = dict(rec)
                        break

    def _carry_until(self, unit_id: str, spec: ItemSpec, now: datetime) -> datetime | None:
        """Unfinished weekly-type chores stay on the list for another week if their holder is still here."""
        prior = (self.week_start - timedelta(weeks=1)).isoformat()
        if (
            spec.frequency not in CARRIED
            or not spec.uid.startswith(prior)
            or unit_id not in self.house.present(self.week_start)
        ):
            return None
        return datetime.combine(self.week_start + timedelta(weeks=1), time.min, now.tzinfo)

    def _expire_carry(self, now: datetime) -> bool:
        expired = False
        for uid, rec in list(self._data["carry"].items()):
            if self.is_done(uid) and uid not in {s.uid for specs in self.items.values() for s in specs}:
                del self._data["carry"][uid]
            elif not self.is_done(uid) and now >= datetime.fromisoformat(rec["until"]):
                del self._data["carry"][uid]
                self._data["missed"][uid] = rec["unit"]
                expired = True
        return expired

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

    def remind_at(self, spec: ItemSpec) -> datetime:
        return datetime.combine(
            spec.due_date, spec.due_time or self.reminders.default_due, tzinfo=dt_util.get_default_time_zone()
        )

    def weeks_ahead(self) -> dict[date, dict[str, str]]:
        """Assignments for this week and the next two, for switch-day and evening-before rules."""
        weeks = {self.week_start: self.assignments}
        for n in (1, 2):
            ws = self.week_start + timedelta(weeks=n)
            weeks[ws] = self.house.assignments(ws, self.swaps_for(ws))
        return weeks

    def swaps_for(self, week_start: date) -> list[tuple[str, str]]:
        return [tuple(p) for p in self._data["swaps"].get(week_start.isoformat(), [])]

    def has_overdue(self, unit_id: str) -> bool:
        return any(s.uid in self._data["overdue"] and not self.is_done(s.uid) for s in self.items.get(unit_id, []))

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

    def unit_holding(self, uid: str) -> str | None:
        return next((u for u, specs in self.items.items() if any(s.uid == uid for s in specs)), None)

    def open_items(self, chore_id: str) -> list[OpenItem]:
        return [
            OpenItem(unit_id, spec)
            for unit_id, specs in self.items.items()
            for spec in specs
            if spec.chore_id == chore_id and not self.is_done(spec.uid)
        ]

    def tallies(self, week_start: date) -> dict[str, dict[str, int]]:
        prefix = week_start.isoformat()
        keys = ("done", "missed", "covered_for_others", "covered_by_others")
        result = {u.id: dict.fromkeys(keys, 0) for u in self.house.units}
        for uid, rec in self._data["completions"].items():
            if not uid.startswith(prefix) or rec.get("unit") not in result:
                continue
            result[rec["unit"]]["done"] += 1
            if rec.get("cover"):
                result[rec["unit"]]["covered_by_others"] += 1
                by = self.house.member(rec.get("by") or "")
                if by and (by.unit or by.id) in result:
                    result[by.unit or by.id]["covered_for_others"] += 1
        for uid, unit_id in self._data["missed"].items():
            if uid.startswith(prefix) and unit_id in result:
                result[unit_id]["missed"] += 1
        return result

    # --- commands ----------------------------------------------------------

    @callback
    def async_set_done(self, unit_id: str, uid: str, done: bool, context: Context | None = None) -> None:
        spec = next((s for s in self.items.get(unit_id, []) if s.uid == uid), None)
        if spec is None or done == self.is_done(uid):
            return
        by = self.member_for_user(context.user_id if context else None)
        by_member = self.house.member(by) if by else None
        cover = bool(by_member and (by_member.unit or by_member.id) != unit_id)
        if done:
            self._data["completions"][uid] = {
                "unit": unit_id,
                "by": by,
                "at": dt_util.now().isoformat(),
                "cover": cover,
            }
        else:
            self._data["completions"].pop(uid, None)
        self._save()
        payload = self._event(unit_id, spec) | {"completed_by": self._member_payload(by), "cover": cover}
        self.hass.bus.async_fire(EVENT_CHORE_COMPLETED if done else EVENT_CHORE_REOPENED, payload, context=context)
        if done:
            self._clear(uid)
            if cover and by_member:
                self._send_unit(
                    unit_id, "Covered", f"{by_member.name} did “{spec.summary}” for you", tag=f"{uid}:cover"
                )
        self._notify()

    @callback
    def async_swap(self, a: str, b: str) -> None:
        self._data["swaps"].setdefault(self.week_start.isoformat(), []).append([a, b])
        self._refresh()
        self._notify()

    @callback
    def async_reassign(self, unit_id: str, uid: str, to_unit: str) -> None:
        spec = next(s for s in self.items[unit_id] if s.uid == uid)
        self._data["reassigned"][uid] = to_unit
        self._data["reminders"].pop(uid, None)
        self._refresh()
        frm = self.house.unit(unit_id)
        self.hass.bus.async_fire(
            EVENT_CHORE_REASSIGNED, self._event(to_unit, spec) | {"from": self._unit_payload(unit_id)}
        )
        self._clear(uid)
        self._send_unit(
            to_unit, "Handed to you", f"{frm.name if frm else unit_id} handed you “{spec.summary}”", tag=uid, uid=uid
        )
        self._notify()

    @callback
    def async_add_override(self, member_id: str, home: bool, start: date, end: date) -> str:
        uid = f"override-{member_id}-{start.isoformat()}-{dt_util.now().timestamp():.0f}"
        self._data["overrides"].append(
            {"uid": uid, "member": member_id, "home": home, "start": start.isoformat(), "end": end.isoformat()}
        )
        self._overrides_changed()
        return uid

    @callback
    def async_remove_override(self, uid: str) -> bool:
        before = len(self._data["overrides"])
        self._data["overrides"] = [o for o in self._data["overrides"] if o["uid"] != uid]
        if len(self._data["overrides"]) == before:
            return False
        self._overrides_changed()
        return True

    def _overrides_changed(self) -> None:
        self._apply_overrides()
        self._refresh()
        self._notify()

    def _apply_overrides(self) -> None:
        overrides = tuple(
            Override(o["uid"], o["member"], o["home"], date.fromisoformat(o["start"]), date.fromisoformat(o["end"]))
            for o in self._data["overrides"]
            if self.house.member(o["member"])
        )
        self.house = replace(self.house, overrides=overrides)

    @callback
    def async_snooze(self, uid: str) -> None:
        state = self._data["reminders"].setdefault(uid, {})
        state.pop("nudge", None)
        state["snooze_until"] = (dt_util.now() + self.reminders.snooze).isoformat()
        self._save()

    # --- sensor-triggered chores ---------------------------------------------

    @callback
    def _on_trigger_state(self, _event: Event) -> None:
        self._evaluate_triggers(dt_util.now())

    def _triggered_chores(self) -> list[tuple[Group, Chore]]:
        return [(g, c) for g in self.house.groups for c in g.chores if c.triggered]

    @callback
    def _evaluate_triggers(self, now: datetime, refresh: bool = True) -> None:
        changed = False
        for group, chore in self._triggered_chores():
            key = f"{group.id}:{chore.id}"
            state = self._data["triggers"].get(key, {})
            readings = {
                t.entity: t.active(s.state if (s := self.hass.states.get(t.entity)) else None) for t in chore.when
            }
            if all(r is None for r in readings.values()):
                continue
            if any(readings.values()):
                if state.get("uid"):
                    continue
                state.setdefault("pending", now.isoformat())
                self._data["triggers"][key] = state
                changed = True
                if now - datetime.fromisoformat(state["pending"]) < chore.hold:
                    continue
                start = self.reminders.next_awake(now)
                due = start + chore.window
                if self.reminders.is_quiet(due):
                    due = self.reminders.next_awake(due) + timedelta(hours=1)
                state.update(
                    uid=f"{self.week_start.isoformat()}:{group.id}:{chore.id}:{now:%Y%m%d%H%M}",
                    start=start.isoformat(),
                    due=due.isoformat(),
                    names=[t.label or self._friendly(t.entity) for t in chore.when if readings[t.entity]]
                    if len(chore.when) > 1 or any(t.label for t in chore.when)
                    else [],
                )
            elif state:
                uid = state.get("uid")
                if uid and not self.is_done(uid) and (unit_id := self.unit_holding(uid)):
                    self._auto_complete(unit_id, uid)
                self._data["triggers"].pop(key, None)
                changed = True
        if changed:
            self._save()
            if refresh:
                self._refresh()
                self._notify()

    def _auto_complete(self, unit_id: str, uid: str) -> None:
        spec = next(s for s in self.items[unit_id] if s.uid == uid)
        self._data["completions"][uid] = {"unit": unit_id, "by": None, "at": dt_util.now().isoformat(), "auto": True}
        self.hass.bus.async_fire(
            EVENT_CHORE_COMPLETED, self._event(unit_id, spec) | {"completed_by": None, "auto": True}
        )
        self._clear(uid)

    def _friendly(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        device = state.attributes.get("friendly_name", entity_id) if state else entity_id
        return str(device).split(" - ")[-1].strip()

    # --- reminders ---------------------------------------------------------

    @callback
    def _process_reminders(self, now: datetime) -> None:
        if self.reminders.is_quiet(now):
            return
        changed = False
        for unit_id, specs in self.items.items():
            unit = self.house.unit(unit_id)
            if unit is None:
                continue
            for spec in specs:
                if self.is_done(spec.uid):
                    continue
                sent = self._data["reminders"].setdefault(spec.uid, {})
                due = self.remind_at(spec)
                heads_up_at = self._starts.get(spec.uid)
                if spec.frequency in ("weekly", "fortnightly") and spec.due_date > self.week_start:
                    heads_up_at = due - timedelta(days=1)
                for level in LEVELS:
                    if level in sent:
                        continue
                    at = schedule(level, due, sent, self.reminders, heads_up_at)
                    if at is None or now < at:
                        continue
                    if level == "heads_up" and now >= due:
                        sent[level] = "skipped"
                        changed = True
                        continue
                    if self._deliver(level, unit, spec, now):
                        sent[level] = now.isoformat()
                        changed = True
                    break
        if changed:
            self._save()

    def _deliver(self, level: str, unit: Unit, spec: ItemSpec, now: datetime) -> bool:
        due = self.remind_at(spec)
        if level == "escalate":
            boss = self.house.member(self.reminders.escalate_to or "")
            if boss is None or (boss.unit or boss.id) == unit.id:
                return True
            late = int((now - due).total_seconds() // 3600)
            self._send(
                boss,
                f"{unit.name}: overdue",
                f"“{spec.summary}” is still open ({late}h overdue)",
                tag=spec.uid,
                uid=spec.uid,
            )
        else:
            reachable = [m for m in unit.members if m.notify and m.notify_target]
            home = [m for m in reachable if self._is_home(m)]
            if reachable and not home:
                return False
            title, message = {
                "heads_up": ("Needed", f"{spec.summary} (by {due:%a %H:%M})")
                if spec.frequency == "triggered"
                else ("Due tomorrow", spec.summary),
                "due": ("Chore due", spec.summary + (f" (by {due:%H:%M})" if spec.due_time else "")),
                "nudge": ("Reminder", f"Still open: {spec.summary}"),
            }[level]
            for member in home:
                self._send(member, title, message, tag=spec.uid, uid=spec.uid)
        self.hass.bus.async_fire(EVENT_REMINDER, self._event(unit.id, spec) | {"level": level})
        return True

    @callback
    def _send_digest(self, now: datetime) -> None:
        if (
            self._data["digest_day"] == self.today.isoformat()
            or now.time() < self.reminders.digest
            or self.reminders.is_quiet(now)
        ):
            return
        self._data["digest_day"] = self.today.isoformat()
        kickoff = self.today == self.week_start
        for unit in self.house.units:
            if kickoff:
                self._send_briefing(unit.id)
            today = [s for s in self.items.get(unit.id, []) if s.due_date == self.today and not self.is_done(s.uid)]
            lines = [f"• {s.summary}" + (f" (by {s.due_time:%H:%M})" if s.due_time else "") for s in today]
            if lines:
                self._send_unit(unit.id, "Today's chores", "\n".join(lines), tag="digest")
                self.hass.bus.async_fire(
                    EVENT_REMINDER,
                    {
                        "entry_id": self.entry.entry_id,
                        "level": "digest",
                        "unit": self._unit_payload(unit.id),
                        "items": [s.summary for s in today],
                    },
                )
        self._save()

    def briefing(self, unit_id: str) -> dict[str, Any]:
        return {
            "groups": self.groups_of(unit_id),
            "duties": self.house.duties_for(unit_id, self.assignments),
            "alerts": self.house.alerts_for(unit_id, self.assignments),
            "acknowledged": self._data["briefed"].get(f"{self.week_start.isoformat()}|{unit_id}"),
        }

    def _send_briefing(self, unit_id: str) -> None:
        brief = self.briefing(unit_id)
        if not brief["groups"]:
            return
        count = len(self.items.get(unit_id, []))
        lines = [f"On your list (tick when done): {count} chore{'s' * (count != 1)} this week."]
        if brief["duties"]:
            lines.append("Keep on top of (no tick): " + "; ".join(brief["duties"]) + ".")
        if brief["alerts"]:
            lines.append("You'll get an alert for: " + "; ".join(brief["alerts"]) + ".")
        lines.append("Tap Got it so the house knows you've seen this.")
        self._send_unit(
            unit_id, f"This week: {', '.join(brief['groups'])}", "\n".join(lines), tag="briefing", ack=unit_id
        )

    @callback
    def async_acknowledge(self, unit_id: str, context: Context | None) -> None:
        member = self.house.member(self.member_for_user(context.user_id if context else None) or "")
        self._data["briefed"][f"{self.week_start.isoformat()}|{unit_id}"] = {
            "by": member.name if member else None,
            "at": dt_util.now().isoformat(timespec="minutes"),
        }
        self._save()
        self._notify()

    def _week_summary(self, week_start: date) -> None:
        tallies = self.tallies(week_start)
        self.hass.bus.async_fire(EVENT_WEEK_SUMMARY, {"week_start": week_start.isoformat(), "units": tallies})
        lines = []
        for unit in self.house.units:
            t = tallies[unit.id]
            if not any(t.values()):
                continue
            parts = [f"{t['done']} done"]
            if t["missed"]:
                parts.append(f"{t['missed']} missed")
            if t["covered_for_others"]:
                parts.append(f"covered {t['covered_for_others']} for others")
            if t["covered_by_others"]:
                parts.append(f"{t['covered_by_others']} covered by others")
            lines.append(f"{unit.name}: {', '.join(parts)}")
        if lines:
            for member in self.house.members:
                if member.notify and member.notify_target:
                    self._send(member, "Last week's chores", "\n".join(lines), tag="summary")

    def _is_home(self, member: Member) -> bool:
        state = self.hass.states.get(member.person) if member.person else None
        return state is None or state.state in ("home", STATE_UNKNOWN, STATE_UNAVAILABLE)

    def _send_unit(
        self, unit_id: str, title: str, message: str, tag: str, uid: str | None = None, ack: str | None = None
    ) -> None:
        unit = self.house.unit(unit_id)
        for member in unit.members if unit else ():
            if member.notify and member.notify_target:
                self._send(member, title, message, tag=tag, uid=uid, ack=ack)

    def _service(self, member: Member) -> tuple[str, str] | None:
        if not member.notify_target:
            return None
        domain, service = member.notify_target.split(".", 1)
        if self.hass.services.has_service(domain, service):
            return domain, service
        if member.notify_target not in self._warned:
            self._warned.add(member.notify_target)
            _LOGGER.warning("Shared House: %s has no %s service", member.name, member.notify_target)
        return None

    def action_id(self, verb: str, ref: str) -> str:
        return f"{ACTION_PREFIX}|{self.entry.entry_id}|{verb}|{ref}"

    def _send(
        self,
        member: Member,
        title: str,
        message: str,
        tag: str,
        uid: str | None = None,
        ack: str | None = None,
        actions: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if (target := self._service(member)) is None:
            return
        data: dict[str, Any] = {"tag": tag, "group": DOMAIN} | (extra or {})
        if actions:
            data["actions"] = actions
        if ack:
            data["actions"] = [{"action": f"{ACTION_PREFIX}|{self.entry.entry_id}|ack|{ack}", "title": "Got it"}]
        if uid:
            base = f"{ACTION_PREFIX}|{self.entry.entry_id}"
            snooze = int(self.reminders.snooze.total_seconds() // 60)
            data["actions"] = [
                {"action": f"{base}|done|{uid}", "title": "Done"},
                {"action": f"{base}|snooze|{uid}", "title": f"Snooze {snooze}m"},
            ]
        self.hass.async_create_task(
            self.hass.services.async_call(*target, {"title": title, "message": message, "data": data})
        )

    def _clear(self, uid: str) -> None:
        for member in self.house.members:
            if member.notify and (target := self._service(member)):
                self.hass.async_create_task(
                    self.hass.services.async_call(*target, {"message": "clear_notification", "data": {"tag": uid}})
                )

    @callback
    def _on_action(self, event: Event) -> None:
        parts = str(event.data.get("action", "")).split("|", 3)
        if len(parts) != 4 or parts[0] != ACTION_PREFIX or parts[1] != self.entry.entry_id:
            return
        verb, uid = parts[2], parts[3]
        if verb == "snooze":
            self.async_snooze(uid)
        elif verb == "done" and (unit_id := self.unit_holding(uid)):
            self.async_set_done(unit_id, uid, True, event.context)
        elif verb == "ack" and self.house.unit(uid):
            self.async_acknowledge(uid, event.context)
        elif verb in JOB_VERBS:
            self.jobs.on_action(verb, uid, dict(event.data), event.context)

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
        for key in ("completions", "overdue", "swaps", "missed", "reassigned", "reminders", "briefed", "evening"):
            self._data[key] = {k: v for k, v in self._data[key].items() if k[:10] >= cutoff}
        self._data["overrides"] = [o for o in self._data["overrides"] if o["end"] >= cutoff]

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._data, 2)

    async def async_flush(self) -> None:
        await self._store.async_save(self._data)
