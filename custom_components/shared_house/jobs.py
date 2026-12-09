"""House jobs: paid, optional work that earns credit. Pure logic, no Home Assistant."""

from __future__ import annotations

import calendar
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .roster import RosterError, _date, _slug

PRICING = ("fixed", "hourly")
REPEATS = ("once", "every", "after")
PERIODS = ("days", "weeks", "months")
PRIORITIES = ("urgent", "normal", "low")
CATEGORIES = ("maintenance", "repair", "improvement", "garden", "cleaning", "other")


@dataclass(frozen=True)
class Job:
    id: str
    name: str
    done: str = ""
    pricing: str = "fixed"
    value: float = 0.0
    hours: float = 0.0
    eligible: tuple[str, ...] = ()
    repeat: str = "once"
    interval: int = 1
    period: str = "weeks"
    start: date | None = None
    deadline: date | None = None
    due_within: int | None = None
    priority: str = "normal"
    category: str = "other"

    @property
    def rank(self) -> int:
        return PRIORITIES.index(self.priority)

    def price(self, rate: float) -> float:
        return round(self.hours * rate if self.pricing == "hourly" else self.value, 2)

    def allows(self, member_id: str, unit_id: str | None) -> bool:
        return not self.eligible or member_id in self.eligible or (unit_id is not None and unit_id in self.eligible)

    def next_open(self, today: date, last_opened: date | None, last_done: date | None) -> date | None:
        """The date the job should (re)appear on the board, or None if it shouldn't."""
        start = self.start or today
        if self.repeat == "once":
            return None if last_opened else start
        if self.repeat == "after":
            return start if last_done is None else _advance(last_done, self.interval, self.period)
        occurrence, k = start, 0
        while occurrence <= today:
            following = _advance(start, self.interval * (k + 1), self.period)
            if following > today:
                break
            occurrence, k = following, k + 1
        if last_opened and occurrence <= last_opened:
            return _advance(start, self.interval * (k + 1), self.period)
        return occurrence

    def due(self, opened: date) -> date | None:
        if self.repeat == "once":
            return self.deadline
        return opened + timedelta(days=self.due_within) if self.due_within else None


@dataclass(frozen=True)
class JobSettings:
    rate: float = 30.0
    auto_approve_below: float = 0.0
    approver: str | None = None
    claim_days: int = 3
    chores_first: bool = True
    no_credit: tuple[str, ...] = field(default_factory=tuple)
    announce: str = "urgent"


DEFAULT_JOB_SETTINGS: dict[str, Any] = {
    "rate": 30.0,
    "auto_approve_below": 0.0,
    "approver": None,
    "claim_days": 3,
    "chores_first": True,
    "no_credit": [],
    "announce": "urgent",
}
ANNOUNCE = ("none", "urgent", "all")


def _step(n: int, period: str) -> timedelta:
    return timedelta(weeks=n) if period == "weeks" else timedelta(days=n)


def _advance(start: date, n: int, period: str) -> date:
    if period != "months":
        return start + _step(n, period)
    month = start.month - 1 + n
    year, month = start.year + month // 12, month % 12 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def _float(raw: Any, name: str, minimum: float = 0) -> float:
    try:
        value = float(raw or 0)
    except (TypeError, ValueError) as err:
        raise RosterError(f"{name} must be a number") from err
    if value < minimum:
        raise RosterError(f"{name} can't be below {minimum:g}")
    return value


def parse_job(raw: Mapping[str, Any]) -> Job:
    name = str(raw.get("name") or "").strip()
    if not name:
        raise RosterError("Every job needs a name")
    pricing = raw.get("pricing", "fixed")
    repeat = raw.get("repeat", "once")
    period = raw.get("period", "weeks")
    priority, category = raw.get("priority") or "normal", raw.get("category") or "other"
    if pricing not in PRICING or repeat not in REPEATS or period not in PERIODS:
        raise RosterError(f"'{name}': unknown pricing, repeat or period")
    if priority not in PRIORITIES or category not in CATEGORIES:
        raise RosterError(f"'{name}': unknown priority or type")
    job = Job(
        id=_slug(str(raw.get("id") or name)),
        name=name,
        done=str(raw.get("done") or ""),
        pricing=pricing,
        value=_float(raw.get("value"), f"'{name}' value"),
        hours=_float(raw.get("hours"), f"'{name}' hours"),
        eligible=tuple(raw.get("eligible") or ()),
        repeat=repeat,
        interval=int(_float(raw.get("interval", 1), f"'{name}' interval", 1)),
        period=period,
        start=_date(raw["start"], "start") if raw.get("start") else None,
        deadline=_date(raw["deadline"], "deadline") if raw.get("deadline") else None,
        due_within=int(raw["due_within"]) if raw.get("due_within") else None,
        priority=priority,
        category=category,
    )
    if job.price(1) <= 0:
        raise RosterError(f"'{name}' needs a value" if pricing == "fixed" else f"'{name}' needs its hours")
    return job


def parse_jobs(raws: Iterable[Mapping[str, Any]], member_ids: set[str], unit_ids: set[str]) -> list[Job]:
    jobs = [parse_job(r) for r in raws]
    ids = [j.id for j in jobs]
    if len(ids) != len(set(ids)):
        raise RosterError("Two jobs share a name")
    known = member_ids | unit_ids
    return [Job(**{**j.__dict__, "eligible": tuple(e for e in j.eligible if e in known)}) for j in jobs]


def parse_job_settings(raw: Mapping[str, Any] | None, member_ids: set[str], unit_ids: set[str]) -> JobSettings:
    raw = {**DEFAULT_JOB_SETTINGS, **(raw or {})}
    approver = raw.get("approver")
    return JobSettings(
        rate=_float(raw["rate"], "Hourly rate"),
        auto_approve_below=_float(raw["auto_approve_below"], "Auto-approve limit"),
        approver=approver if approver in member_ids else None,
        claim_days=int(_float(raw["claim_days"], "Claim days", 1)),
        chores_first=bool(raw["chores_first"]),
        no_credit=tuple(u for u in raw.get("no_credit") or () if u in unit_ids),
        announce=raw["announce"] if raw.get("announce") in ANNOUNCE else "urgent",
    )


def split(amount: float, n: int) -> list[float]:
    """Amount split n ways to the cent, any remainder cent to the first shares."""
    cents = round(amount * 100)
    base, extra = divmod(cents, n)
    return [(base + (i < extra)) / 100 for i in range(n)]


def parse_amount(text: str, rate: float) -> float:
    """'45', '$45' or '2.5h' (hours at the house rate) to dollars."""
    cleaned = text.strip().lower().replace("$", "").replace(",", "")
    try:
        if cleaned.endswith(("h", "hr", "hrs", "hours")):
            return round(float(cleaned.rstrip("hours").rstrip()) * rate, 2)
        return round(float(cleaned), 2)
    except ValueError as err:
        raise RosterError(f"Can't read '{text}' as an amount: try 40 or 2.5h") from err


def parse_hours(text: str) -> float:
    """'2.5', '2.5h', '2h30' or '90m' to hours."""
    cleaned = text.strip().lower().replace(" ", "").removesuffix("rs").removesuffix("our")
    try:
        if cleaned.endswith(("m", "min", "mins")):
            return round(float(cleaned.rstrip("mins")) / 60, 2)
        if "h" in cleaned:
            hours, _, minutes = cleaned.partition("h")
            return round(float(hours or 0) + (float(minutes) / 60 if minutes else 0), 2)
        return round(float(cleaned), 2)
    except ValueError as err:
        raise RosterError(f"Can't read '{text}' as hours: try 2.5 or 90m") from err


def balances(ledger: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for entry in ledger:
        if entry.get("kind") != "saved":
            totals[entry["member"]] = round(totals.get(entry["member"], 0) + entry["amount"], 2)
    return totals
