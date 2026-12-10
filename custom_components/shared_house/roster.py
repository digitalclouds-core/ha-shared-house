"""Pure roster logic: residency, rotation and the chore items each member owes."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, time, timedelta
from typing import Any

FREQUENCIES = ("daily", "weekly", "fortnightly", "monthly", "as_needed")
RESIDENCIES = ("always", "alternate_weeks")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_ID = re.compile(r"^[a-z0-9_]+$")
MAX_WEEKS_SCANNED = 1040


class RosterError(ValueError):
    """Invalid roster configuration."""


UNREADABLE = ("unknown", "unavailable", "", None)


@dataclass(frozen=True)
class Trigger:
    """One sensor condition that makes a chore needed."""

    entity: str
    states: tuple[str, ...] = ()
    not_states: tuple[str, ...] = ()
    below: float | None = None
    above: float | None = None
    label: str | None = None

    def active(self, state: str | None) -> bool | None:
        """True if it needs doing, False if fine, None if the sensor can't be read."""
        if state in UNREADABLE:
            return None
        if self.below is not None or self.above is not None:
            try:
                value = float(state)
            except (TypeError, ValueError):
                return None
            return (self.below is not None and value < self.below) or (self.above is not None and value > self.above)
        if self.not_states:
            return state not in self.not_states
        return state in (self.states or ("on",))


@dataclass(frozen=True)
class Chore:
    id: str
    name: str
    frequency: str = "weekly"
    due_time: time | None = None
    weekday: int | None = None
    done: str = ""
    week: int = 1
    day: int = 1
    when: tuple[Trigger, ...] = ()
    window: timedelta = timedelta(hours=12)
    hold: timedelta = timedelta(minutes=10)
    early_from: time | None = None
    early_remind: time | None = None

    @property
    def triggered(self) -> bool:
        return bool(self.when)


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    weight: int = 1
    chores: tuple[Chore, ...] = ()
    owner: str | None = None


@dataclass(frozen=True)
class Member:
    id: str
    name: str
    person: str | None = None
    residency: str = "always"
    home_from: date | None = None
    changeover_chores: tuple[Chore, ...] = ()
    unit: str = ""
    unit_name: str | None = None
    notify: bool = True
    notify_target: str | None = None
    leaves_at: time | None = None
    arrives_at: time | None = None

    def is_home(self, week_start: date) -> bool:
        if self.residency == "always" or self.home_from is None:
            return True
        return ((week_start - self.home_from).days // 7) % 2 == 0


@dataclass(frozen=True)
class Unit:
    """Members who share one chore list and take turns as one."""

    id: str
    members: tuple[Member, ...]

    @property
    def name(self) -> str:
        named = next((m.unit_name for m in self.members if m.unit_name), None)
        return named or " & ".join(m.name for m in self.members)


@dataclass(frozen=True)
class Override:
    """A member's residency forced on or off for the roster weeks it covers."""

    uid: str
    member_id: str
    home: bool
    start: date
    end: date  # exclusive

    def covers(self, week_start: date) -> bool:
        overlap = (min(self.end, week_start + timedelta(days=7)) - max(self.start, week_start)).days
        return overlap >= 4


@dataclass(frozen=True)
class ItemSpec:
    uid: str
    summary: str
    due_date: date
    due_time: time | None
    description: str
    group_id: str
    chore_id: str
    frequency: str = "weekly"


@dataclass(frozen=True)
class House:
    week_anchor: date
    members: tuple[Member, ...] = ()
    groups: tuple[Group, ...] = ()
    overrides: tuple[Override, ...] = ()
    units: tuple[Unit, ...] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        grouped: dict[str, list[Member]] = {}
        for m in self.members:
            grouped.setdefault(m.unit or m.id, []).append(m)
        object.__setattr__(self, "units", tuple(Unit(uid, tuple(ms)) for uid, ms in grouped.items()))
        for group in self.groups:
            if group.owner and self.unit_of(group.owner) is None:
                raise RosterError(f"group '{group.name}': owner '{group.owner}' is not a member or unit")

    def member(self, member_id: str) -> Member | None:
        return next((m for m in self.members if m.id == member_id), None)

    def unit(self, unit_id: str) -> Unit | None:
        return next((u for u in self.units if u.id == unit_id), None)

    def unit_of(self, member_or_unit: str) -> Unit | None:
        """Resolve a unit id, or the unit a member id belongs to."""
        if unit := self.unit(member_or_unit):
            return unit
        member = self.member(member_or_unit)
        return self.unit(member.unit or member.id) if member else None

    def week_start(self, day: date) -> date:
        return self.week_anchor + timedelta(days=((day - self.week_anchor).days // 7) * 7)

    def fortnight_week(self, week_start: date) -> int:
        """1 for the anchor week and every second week after it, else 2."""
        return ((week_start - self.week_anchor).days // 7) % 2 + 1

    def member_home(self, member: Member, week_start: date) -> bool:
        for override in reversed(self.overrides):
            if override.member_id == member.id and override.covers(week_start):
                return override.home
        return member.is_home(week_start)

    def unit_home(self, unit: Unit, week_start: date) -> bool:
        return any(self.member_home(m, week_start) for m in unit.members)

    def present(self, week_start: date) -> tuple[str, ...]:
        return tuple(u.id for u in self.units if self.unit_home(u, week_start))

    def rotation_offset(self, week_start: date) -> int:
        """Prior weeks since the anchor with the same members at home."""
        target = self.present(week_start)
        weeks = min((week_start - self.week_anchor).days // 7, MAX_WEEKS_SCANNED)
        return sum(self.present(week_start - timedelta(weeks=i)) == target for i in range(1, weeks + 1))

    def assignments(self, week_start: date, swaps: Iterable[tuple[str, str]] = ()) -> dict[str, str]:
        """Map group id to unit id for the week."""
        present = self.present(week_start)
        if not present:
            return {}
        k = self.rotation_offset(week_start) % len(present)
        order = present[-k:] + present[:-k] if k else present
        rank = {m: i for i, m in enumerate(order)}
        load = dict.fromkeys(order, 0)
        result: dict[str, str] = {}
        for group in sorted((g for g in self.groups if not g.owner), key=lambda g: -g.weight):
            who = min(order, key=lambda m: (load[m], rank[m]))
            result[group.id] = who
            load[who] += group.weight
        for a, b in swaps:
            for gid, who in result.items():
                if who == a:
                    result[gid] = b
                elif who == b:
                    result[gid] = a
        for group in self.groups:
            owner = self.unit_of(group.owner) if group.owner else None
            if owner and owner.id in present:
                result[group.id] = owner.id
        return result

    def monthly_due(self, chore: Chore, ws: date) -> bool:
        """Whether the chore's day of the month falls in the roster week starting ws."""
        end = ws + timedelta(days=6)
        return any(ws <= date(d.year, d.month, chore.day) <= end for d in (ws, end))

    def _moving(self, unit_id: str | None, ws: date, arriving: bool) -> list[Member]:
        unit = self.unit(unit_id) if unit_id else None
        before, after = ws - timedelta(weeks=1), ws
        if unit is None:
            return []
        return [
            m
            for m in unit.members
            if self.member_home(m, after if arriving else before)
            and not self.member_home(m, before if arriving else after)
        ]

    def departure(self, unit_id: str | None, ws: date) -> time | None:
        """When a unit leaving at this switch is last home, if its members set a time."""
        times = [m.leaves_at for m in self._moving(unit_id, ws, arriving=False) if m.leaves_at]
        return max(times) if times else None

    def arrival(self, unit_id: str | None, ws: date) -> time | None:
        """When a unit arriving at this switch is first home, if its members set a time."""
        times = [m.arrives_at for m in self._moving(unit_id, ws, arriving=True) if m.arrives_at]
        return min(times) if times else None

    def daily_holder(
        self,
        group_id: str,
        due: time | None,
        day: date,
        assignments: Mapping[str, str],
        upcoming: Mapping[str, str] | None,
    ) -> str | None:
        """Who does a daily chore on a given day.

        The week switches at the end of its last day. On that day a leaver keeps chores
        due before they go, and an arriver takes chores due once they're back.
        """
        holder = assignments.get(group_id)
        ws = self.week_start(day)
        if day != ws + timedelta(days=6) or not upcoming or upcoming.get(group_id) in (None, holder):
            return holder
        incoming, nxt = upcoming[group_id], ws + timedelta(weeks=1)
        at = due or time.max
        if leaves := self.departure(holder, nxt):
            return holder if at < leaves else incoming
        arrives = self.arrival(incoming, nxt)
        return incoming if arrives and at >= arrives else holder

    def items_for(
        self,
        unit_id: str,
        today: date,
        assignments: Mapping[str, str],
        upcoming: Mapping[str, str] | None = None,
    ) -> list[ItemSpec]:
        unit = self.unit(unit_id)
        if unit is None:
            return []
        ws = self.week_start(today)
        last_day, nxt = ws + timedelta(days=6), ws + timedelta(weeks=1)
        leaves = self.departure(unit_id, nxt)
        items: list[ItemSpec] = []
        for group in self.groups:
            for chore in group.chores:
                if chore.frequency == "daily":
                    if self.daily_holder(group.id, chore.due_time, today, assignments, upcoming) == unit_id:
                        items.append(_spec(f"{ws}:{group.id}:{chore.id}:{today}", chore, today, group.id))
                elif assignments.get(group.id) == unit_id and (
                    chore.frequency == "weekly"
                    or (chore.frequency == "fortnightly" and self.fortnight_week(ws) == chore.week)
                    or (chore.frequency == "monthly" and self.monthly_due(chore, ws))
                ):
                    offset = 6 if chore.weekday is None else (chore.weekday - ws.weekday()) % 7
                    spec = _spec(f"{ws}:{group.id}:{chore.id}", chore, ws + timedelta(days=offset), group.id)
                    if leaves and spec.due_date == last_day and (spec.due_time or time.max) > leaves:
                        spec = replace(spec, due_time=leaves)
                    items.append(spec)
        if today == last_day:
            for member in unit.members:
                if not member.changeover_chores or not (
                    self.member_home(member, ws) and not self.member_home(member, nxt)
                ):
                    continue
                prefix = f"{member.name}: " if len(unit.members) > 1 else ""
                for c in member.changeover_chores:
                    spec = _spec(f"{ws}:changeover:{member.id}:{c.id}", c, last_day, "changeover", prefix)
                    items.append(replace(spec, due_time=member.leaves_at) if member.leaves_at else spec)
        return sorted(items, key=lambda i: (i.due_date, i.due_time or time.max))

    def early_items_for(
        self,
        unit_id: str,
        today: date,
        now: time,
        weeks: Mapping[date, Mapping[str, str]],
    ) -> list[ItemSpec]:
        """Tomorrow's daily chores that can be done this evening.

        They go to whoever does the chore tomorrow, if they're home tonight;
        otherwise (the night before someone arrives) to whoever does it today.
        `weeks` maps week starts to assignments: this week, next week and the one after.
        """
        this_ws = self.week_start(today)
        home = set(self.present(this_ws))
        if today == this_ws + timedelta(days=6):
            switch = this_ws + timedelta(weeks=1)
            home -= {u.id for u in self.units if self.departure(u.id, switch)}
            home |= {u.id for u in self.units if self.arrival(u.id, switch)}
        nxt = today + timedelta(days=1)
        ws = self.week_start(nxt)
        after = ws + timedelta(weeks=1)
        items = []
        for group in self.groups:
            for chore in group.chores:
                if chore.frequency != "daily" or not chore.early_from or now < chore.early_from:
                    continue
                holder = self.daily_holder(group.id, chore.due_time, nxt, weeks[ws], weeks.get(after))
                if holder not in home:
                    holder = self.daily_holder(
                        group.id, chore.due_time, today, weeks[this_ws], weeks.get(this_ws + timedelta(weeks=1))
                    )
                if holder == unit_id:
                    items.append(
                        ItemSpec(
                            f"{ws}:{group.id}:{chore.id}:{nxt}",
                            f"{chore.name} · for tomorrow",
                            nxt,
                            chore.due_time,
                            chore.done,
                            group.id,
                            chore.id,
                            "early",
                        )
                    )
        return items

    def duties_for(self, unit_id: str, assignments: Mapping[str, str]) -> list[str]:
        """Standing duties: no tick, just keep on top of them."""
        return [c.name for c in self._held(unit_id, assignments) if c.frequency == "as_needed" and not c.triggered]

    def alerts_for(self, unit_id: str, assignments: Mapping[str, str]) -> list[str]:
        """Chores that appear on the list when a sensor says they're needed."""
        return [c.name for c in self._held(unit_id, assignments) if c.triggered]

    def _held(self, unit_id: str, assignments: Mapping[str, str]) -> list[Chore]:
        return [c for g in self.groups if assignments.get(g.id) == unit_id for c in g.chores]


def _spec(uid: str, chore: Chore, due: date, group_id: str, prefix: str = "") -> ItemSpec:
    frequency = "changeover" if group_id == "changeover" else chore.frequency
    return ItemSpec(uid, prefix + chore.name, due, chore.due_time, chore.done, group_id, chore.id, frequency)


# --- parsing -----------------------------------------------------------------


def _req(raw: Mapping[str, Any], key: str, where: str) -> Any:
    if raw.get(key) in (None, ""):
        raise RosterError(f"{where}: '{key}' is required")
    return raw[key]


def _ident(value: Any, where: str) -> str:
    value = str(value)
    if not _ID.match(value):
        raise RosterError(f"{where}: id '{value}' must be lowercase letters, digits or _")
    return value


def _time(value: Any, where: str) -> time | None:
    if value in (None, ""):
        return None
    if isinstance(value, time):
        return value
    try:
        return time.fromisoformat(str(value))
    except ValueError as err:
        raise RosterError(f"{where}: due '{value}' is not HH:MM") from err


def _date(value: Any, where: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as err:
        raise RosterError(f"{where}: '{value}' is not YYYY-MM-DD") from err


def _unique(ids: list[str], where: str) -> None:
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise RosterError(f"{where}: duplicate id {', '.join(sorted(dupes))}")


def parse_chore(raw: Mapping[str, Any], where: str) -> Chore:
    if not isinstance(raw, Mapping):
        raise RosterError(f"{where}: expected a mapping")
    name = str(_req(raw, "name", where))
    where = f"{where} '{name}'"
    freq = raw.get("frequency", "weekly")
    if freq not in FREQUENCIES:
        raise RosterError(f"{where}: frequency must be one of {', '.join(FREQUENCIES)}")
    weekday = raw.get("weekday")
    if weekday is not None:
        if str(weekday).lower()[:3] not in WEEKDAYS:
            raise RosterError(f"{where}: weekday must be one of {', '.join(WEEKDAYS)}")
        weekday = WEEKDAYS.index(str(weekday).lower()[:3])
    when = _triggers(raw.get("when"), where)
    if when:
        freq = "as_needed"
    week = raw.get("week", 1)
    if week not in (1, 2):
        raise RosterError(f"{where}: week must be 1 or 2")
    if week == 2 and freq != "fortnightly":
        raise RosterError(f"{where}: week only applies to fortnightly chores")
    day = raw.get("day", 1)
    if not isinstance(day, int) or not 1 <= day <= 28:
        raise RosterError(f"{where}: day must be 1–28")
    if day != 1 and freq != "monthly":
        raise RosterError(f"{where}: day only applies to monthly chores")
    return Chore(
        id=_ident(raw.get("id") or _slug(name), where),
        week=week,
        day=day,
        name=name,
        frequency=freq,
        due_time=_time(raw.get("due"), where),
        weekday=weekday,
        done=str(raw.get("done") or ""),
        when=when,
        window=timedelta(hours=_number(raw.get("window", 12), f"{where} window", minimum=1)),
        hold=timedelta(minutes=_number(raw.get("for", 10), f"{where} for", minimum=0)),
        early_from=_time(raw.get("early_from"), where) if freq == "daily" else None,
        early_remind=_time(raw.get("early_remind"), where) if freq == "daily" else None,
    )


def _number(value: Any, where: str, minimum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as err:
        raise RosterError(f"{where}: must be a number") from err
    if number < minimum:
        raise RosterError(f"{where}: must be {minimum:g} or more")
    return number


def _states(value: Any) -> tuple[str, ...]:
    value = value or ()
    return tuple(str(v) for v in ([value] if isinstance(value, str) else value))


def _triggers(raw: Any, where: str) -> tuple[Trigger, ...]:
    if raw in (None, "", []):
        return ()
    if isinstance(raw, (str, Mapping)):
        raw = [raw]
    if not isinstance(raw, list):
        raise RosterError(f"{where}: when must be a list of sensors")
    result = []
    for item in raw:
        spec = {"entity": item} if isinstance(item, str) else item
        if not isinstance(spec, Mapping) or "." not in str(spec.get("entity", "")):
            raise RosterError(f"{where}: each when entry needs an entity id")

        below = spec.get("below")
        above = spec.get("above")
        result.append(
            Trigger(
                entity=str(spec["entity"]),
                states=_states(spec.get("state")),
                not_states=_states(spec.get("not")),
                label=str(spec["label"]) if spec.get("label") else None,
                below=None if below is None else _number(below, f"{where} below", minimum=float("-inf")),
                above=None if above is None else _number(above, f"{where} above", minimum=float("-inf")),
            )
        )
    return tuple(result)


def parse_chores(raw: Any, where: str) -> tuple[Chore, ...]:
    if raw in (None, ""):
        return ()
    if not isinstance(raw, list):
        raise RosterError(f"{where}: chores must be a list")
    chores = tuple(parse_chore(c, f"{where} chore {i + 1}") for i, c in enumerate(raw))
    _unique([c.id for c in chores], f"{where} chores")
    return chores


def parse_groups(raw: Any) -> tuple[Group, ...]:
    if not isinstance(raw, list):
        raise RosterError("groups must be a list")
    groups = []
    for i, g in enumerate(raw):
        if not isinstance(g, Mapping):
            raise RosterError(f"group {i + 1}: expected a mapping")
        name = str(_req(g, "name", f"group {i + 1}"))
        where = f"group '{name}'"
        try:
            weight = int(g.get("weight", 1))
        except (TypeError, ValueError) as err:
            raise RosterError(f"{where}: weight must be a whole number") from err
        if weight < 1:
            raise RosterError(f"{where}: weight must be 1 or more")
        groups.append(
            Group(
                id=_ident(g.get("id") or _slug(name), where),
                name=name,
                weight=weight,
                chores=parse_chores(g.get("chores"), where),
                owner=_ident(g["owner"], f"{where} owner") if g.get("owner") else None,
            )
        )
    _unique([g.id for g in groups], "groups")
    return tuple(groups)


def parse_members(raw: Any, default_changeover: Any = None) -> tuple[Member, ...]:
    if not isinstance(raw, list):
        raise RosterError("members must be a list")
    members = []
    for i, m in enumerate(raw):
        if not isinstance(m, Mapping):
            raise RosterError(f"member {i + 1}: expected a mapping")
        name = str(_req(m, "name", f"member {i + 1}"))
        where = f"member '{name}'"
        residency = m.get("residency", "always")
        if residency not in RESIDENCIES:
            raise RosterError(f"{where}: residency must be one of {', '.join(RESIDENCIES)}")
        home_from = None
        if residency == "alternate_weeks":
            home_from = _date(_req(m, "home_from", where), f"{where} home_from")
        person = m.get("person")
        if person and not str(person).startswith("person."):
            raise RosterError(f"{where}: person must be a person.* entity")
        changeover = m.get("changeover_chores")
        if changeover is None and residency == "alternate_weeks":
            changeover = default_changeover
        member_id = _ident(m.get("id") or _slug(name), where)
        members.append(
            Member(
                id=member_id,
                unit=_ident(m.get("unit") or member_id, f"{where} unit"),
                unit_name=str(m["unit_name"]) if m.get("unit_name") else None,
                notify=_bool(m.get("notify", True), f"{where} notify"),
                notify_target=_notify_target(m.get("notify_target"), where),
                name=name,
                person=str(person) if person else None,
                residency=residency,
                home_from=home_from,
                changeover_chores=parse_chores(changeover, f"{where} changeover"),
                leaves_at=_time(m.get("leaves_at"), where),
                arrives_at=_time(m.get("arrives_at"), where),
            )
        )
    _unique([m.id for m in members], "members")
    ids = {m.id for m in members}
    for m in members:
        if m.unit != m.id and m.unit in ids and next(o for o in members if o.id == m.unit).unit != m.unit:
            raise RosterError(f"member '{m.name}': unit '{m.unit}' is another member's id")
    return tuple(members)


def _notify_target(value: Any, where: str) -> str | None:
    if value in (None, ""):
        return None
    if not str(value).startswith("notify."):
        raise RosterError(f"{where}: notify_target must be a notify.* service")
    return str(value)


def _bool(value: Any, where: str) -> bool:
    if isinstance(value, bool):
        return value
    raise RosterError(f"{where}: must be true or false")


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "item"
