"""Job board runtime: opening, claiming, approval, ledger and job notifications."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .jobs import PRIORITIES, Job, JobSettings, balances, parse_amount, parse_hours, split
from .roster import Member, RosterError

if TYPE_CHECKING:
    from .manager import HouseManager

EVENT_JOB = f"{DOMAIN}_job"
EVENT_CREDIT = f"{DOMAIN}_credit"
JOB_VERBS = ("claim", "approve", "adjust", "reject", "hours")
LOG_WAIT = timedelta(hours=3)
OVER_ESTIMATE = 1.5
ANNOUNCE_SETTLE = timedelta(minutes=5)


def money(value: float) -> str:
    return f"${value:,.0f}" if value == int(value) else f"${value:,.2f}"


def _rescale(shares: dict[str, float], total: float) -> dict[str, float]:
    """Spread an adjusted total in proportion to the original shares."""
    base = sum(shares.values())
    if not base:
        return dict(zip(shares, split(total, len(shares)), strict=True))
    out = {m: round(total * v / base, 2) for m, v in shares.items()}
    first = next(iter(out))
    out[first] = round(out[first] + total - sum(out.values()), 2)
    return out


@dataclass(frozen=True)
class BoardItem:
    job: Job
    state: dict[str, Any]
    price: float


class JobBoard:
    def __init__(self, manager: HouseManager, jobs: list[Job], settings: JobSettings) -> None:
        self.manager = manager
        self.jobs = {j.id: j for j in jobs}
        self.settings = settings

    # --- state -------------------------------------------------------------

    @property
    def _states(self) -> dict[str, dict[str, Any]]:
        return self.manager._data.setdefault("jobs", {})

    @property
    def ledger(self) -> list[dict[str, Any]]:
        return self.manager._data.setdefault("ledger", [])

    def state(self, job_id: str) -> dict[str, Any]:
        return self._states.setdefault(job_id, {"status": None, "claimants": []})

    def price(self, job: Job) -> float:
        return job.price(self.settings.rate)

    def items(self, *statuses: str) -> list[BoardItem]:
        found = [
            BoardItem(job, st, self.price(job))
            for job in self.jobs.values()
            if (st := self.state(job.id))["status"] in statuses
        ]
        return sorted(found, key=lambda i: (i.job.rank, i.state.get("due") or "9999", i.job.name))

    def unit_items(self, unit_id: str) -> list[BoardItem]:
        return [i for i in self.items("claimed", "logging", "pending") if unit_id in self._units(i.state["claimants"])]

    @property
    def approver(self) -> Member | None:
        house = self.manager.house
        chosen = self.settings.approver or self.manager.reminders.escalate_to
        if chosen and (member := house.member(chosen)):
            return member
        return next((m for u in house.units if u.id in self.settings.no_credit for m in u.members), None)

    def earns(self, member_id: str) -> bool:
        unit = self.manager.house.unit_of(member_id)
        return unit is not None and unit.id not in self.settings.no_credit

    def balance(self, member_id: str) -> float:
        return balances(self.ledger).get(member_id, 0.0)

    def saved(self) -> float:
        return round(sum(e["amount"] for e in self.ledger if e.get("kind") == "saved"), 2)

    def recent(self, member_id: str, count: int = 10) -> list[dict[str, Any]]:
        return [
            {k: e.get(k) for k in ("at", "amount", "kind", "job_name", "note")}
            for e in reversed(self.ledger)
            if e["member"] == member_id and e.get("kind") != "saved"
        ][:count]

    def names(self, member_ids: list[str]) -> str:
        members = [self.manager.house.member(m) for m in member_ids]
        return " & ".join(m.name for m in members if m)

    def eligible_names(self, job: Job) -> str | None:
        if not job.eligible:
            return None
        house = self.manager.house
        names = [(house.member(e) or house.unit(e)).name for e in job.eligible if house.member(e) or house.unit(e)]
        return ", ".join(names)

    def _units(self, member_ids: list[str]) -> set[str]:
        return {u.id for m in member_ids if (u := self.manager.house.unit_of(m))}

    # --- lifecycle ---------------------------------------------------------

    def refresh(self, notify: bool = True) -> None:
        """Drop state for deleted jobs and open the ones that are due."""
        for job_id in set(self._states) - set(self.jobs):
            del self._states[job_id]
        today = self.manager.today
        opened = []
        for job in self.jobs.values():
            st = self.state(job.id)
            if st["status"] is not None:
                continue
            last_opened = date.fromisoformat(st["opened"]) if st.get("opened") else None
            last_done = date.fromisoformat(st["last_done"]) if st.get("last_done") else None
            when = job.next_open(today, last_opened, last_done)
            if when is None or when > today:
                continue
            due = job.due(today)
            st.update(status="open", opened=today.isoformat(), due=due.isoformat() if due else None, claimants=[])
            st.pop("reminded", None)
            opened.append(job)
            self._fire("opened", job)
        if opened and notify:
            queued = self.manager._data.setdefault("announce", {})
            stamp = dt_util.now().isoformat()
            queued.update(dict.fromkeys((j.id for j in opened), stamp))

    def tick(self, now: datetime) -> None:
        changed = self._flush_announcements(now)
        if not self.manager.reminders.is_quiet(now):
            for item in self.items("logging"):
                since = dt_util.parse_datetime(item.state.get("logging_since") or "")
                if since is None or now - since >= LOG_WAIT:
                    self.manager._clear(f"hours_{item.job.id}")
                    self._request_approval(item.job)
        expiry = timedelta(days=self.settings.claim_days)
        for item in self.items("claimed"):
            claimed = dt_util.parse_datetime(item.state.get("claimed_at") or "")
            if claimed and now - claimed > expiry:
                who = item.state["claimants"]
                item.state.update(status="open", claimants=[], claimed_at=None)
                self._fire("released", item.job, members=who, reason="expired")
                for m in who:
                    self._tell(m, "Job released", f"“{item.job.name}” went back on the board (claim ran out).")
                changed = True
        if now.time() >= self.manager.reminders.digest and not self.manager.reminders.is_quiet(now):
            changed |= self._deadline_reminders()
        if changed:
            self._changed()

    def _flush_announcements(self, now: datetime) -> bool:
        """New jobs go out together once things settle, never in quiet hours."""
        queued: dict[str, str] = self.manager._data.get("announce") or {}
        if not queued or self.manager.reminders.is_quiet(now):
            return False
        latest = max(dt_util.parse_datetime(t) for t in queued.values())
        if now - latest < ANNOUNCE_SETTLE:
            return False
        wanted = {"none": (), "urgent": ("urgent",)}.get(self.settings.announce, PRIORITIES)
        jobs = [
            self.jobs[j]
            for j in queued
            if j in self.jobs and self.state(j)["status"] == "open" and self.jobs[j].priority in wanted
        ]
        self.manager._data["announce"] = {}
        if jobs:
            self._announce(jobs)
        return True

    def _deadline_reminders(self) -> bool:
        today = self.manager.today
        sent = False
        for item in self.items("open", "claimed"):
            st, job = item.state, item.job
            if not st.get("due") or st.get("reminded") == today.isoformat():
                continue
            left = (date.fromisoformat(st["due"]) - today).days
            if st["status"] == "claimed" and left in (0, 1):
                when = "today" if left == 0 else "tomorrow"
                for m in st["claimants"]:
                    self._tell(m, "Job due " + when, f"“{job.name}” ({money(item.price)}) is due {when}.")
            elif st["status"] == "open" and left < 0 and (approver := self.approver):
                self._tell(approver.id, "Job past its deadline", f"Nobody has taken “{job.name}” yet.")
            else:
                continue
            st["reminded"] = today.isoformat()
            sent = True
        return sent

    # --- actions -----------------------------------------------------------

    def claim(self, job_id: str, member_id: str | None) -> None:
        job, st, member = self._job(job_id), self.state(job_id), self._member(member_id)
        if st["status"] not in ("open", "claimed"):
            raise ServiceValidationError(f"“{job.name}” isn't on the board right now")
        if member.id in st["claimants"]:
            return
        self._check_can_take(job, member)
        st["claimants"] = [*st["claimants"], member.id]
        if st["status"] == "open":
            st.update(status="claimed", claimed_at=dt_util.now().isoformat())
        else:
            for m in st["claimants"][:-1]:
                self._tell(m, "Job shared", f"{member.name} joined you on “{job.name}”. Credit will be split.")
        self._fire("claimed", job, members=st["claimants"])
        self._changed()

    def release(self, job_id: str, member_ids: list[str]) -> None:
        job, st = self._job(job_id), self.state(job_id)
        if st["status"] != "claimed":
            raise ServiceValidationError(f"“{job.name}” isn't claimed")
        st["claimants"] = [m for m in st["claimants"] if m not in member_ids]
        if not st["claimants"]:
            st.update(status="open", claimed_at=None)
        self._fire("released", job, members=member_ids, reason="released")
        self._changed()

    def submit(self, job_id: str, member_id: str | None, hours: float | None = None) -> None:
        job, st, member = self._job(job_id), self.state(job_id), self._member(member_id)
        if st["status"] in ("logging", "pending"):
            if hours is not None and st["status"] == "logging":
                self.log_hours(job_id, member.id, hours)
            return
        if st["status"] not in ("open", "claimed"):
            raise ServiceValidationError(f"“{job.name}” isn't on the board right now")
        if member.id not in st["claimants"]:
            self._check_can_take(job, member)
            st["claimants"] = [*st["claimants"], member.id]
        st.update(submitted_at=dt_util.now().isoformat(), submitted_by=member.id, hours={})
        self._fire("submitted", job, members=st["claimants"])
        if job.pricing != "hourly":
            self._request_approval(job)
            return
        st.update(status="logging", logging_since=dt_util.now().isoformat())
        if hours is not None:
            st["hours"][member.id] = hours
        for m in st["claimants"]:
            if m not in st["hours"]:
                self._ask_hours(job, m)
        if self._all_logged(job):
            self._request_approval(job)
        else:
            self._changed()

    def log_hours(self, job_id: str, member_id: str | None, hours: float) -> None:
        job, st, member = self._job(job_id), self.state(job_id), self._member(member_id)
        if st["status"] != "logging":
            raise ServiceValidationError(f"“{job.name}” isn't waiting for hours")
        if member.id not in st["claimants"]:
            raise ServiceValidationError(f"{member.name} isn't on “{job.name}”")
        if not 0 < hours <= 100:
            raise ServiceValidationError("Hours must be between 0 and 100")
        st["hours"][member.id] = round(hours, 2)
        self.manager._clear(f"hours_{job.id}")
        if self._all_logged(job):
            self._request_approval(job)
        else:
            self._changed()

    def shares(self, job: Job) -> dict[str, float]:
        """Each doer's credit: logged hours at the house rate, or an even split of the fixed price."""
        st = self.state(job.id)
        doers = st["claimants"]
        if job.pricing != "hourly":
            return dict(zip(doers, split(self.price(job), len(doers)), strict=True))
        default = job.hours / len(doers)
        logged = st.get("hours") or {}
        return {m: round(logged.get(m, default) * self.settings.rate, 2) for m in doers}

    def logged_hours(self, job: Job) -> float:
        st = self.state(job.id)
        default = job.hours / max(len(st["claimants"]), 1)
        return round(sum((st.get("hours") or {}).get(m, default) for m in st["claimants"]), 2)

    def _all_logged(self, job: Job) -> bool:
        st = self.state(job.id)
        return all(m in st["hours"] or not self._can_ask(m) for m in st["claimants"])

    def _can_ask(self, member_id: str) -> bool:
        member = self.manager.house.member(member_id)
        return bool(member and member.notify and member.notify_target)

    def _ask_hours(self, job: Job, member_id: str) -> None:
        self._tell(
            member_id,
            "How long did it take?",
            f"“{job.name}” (estimate {job.hours:g}h). Your hours earn {money(self.settings.rate)}/h.",
            tag=f"hours_{job.id}",
            actions=[
                {
                    "action": self.manager.action_id("hours", job.id),
                    "title": "Log hours",
                    "behavior": "textInput",
                    "textInputButtonTitle": "Log",
                    "textInputPlaceholder": "Hours, e.g. 2.5",
                }
            ],
        )

    def _request_approval(self, job: Job) -> None:
        st = self.state(job.id)
        doers, shares = st["claimants"], self.shares(job)
        total = round(sum(shares.values()), 2)
        st.update(status="pending", logging_since=None)
        if not any(self.earns(m) for m in doers) or total < self.settings.auto_approve_below:
            self.approve(job.id, None, auto=True)
            return
        lines = [f"{self.names(doers)} finished “{job.name}”: {money(total)}."]
        if job.pricing == "hourly":
            logged = self.logged_hours(job)
            lines.append(f"{logged:g}h logged (estimate {job.hours:g}h)")
            if logged > job.hours * OVER_ESTIMATE:
                lines[-1] = "⚠️ " + lines[-1]
            if len(doers) > 1:
                lines.append(", ".join(f"{self.names([m])} {money(v)}" for m, v in shares.items()))
        if job.done:
            lines.append(f"Done means: {job.done}")
        if approver := self.approver:
            self._tell(
                approver.id,
                f"Approve: {job.name}",
                "\n".join(lines),
                tag=f"job_{job.id}",
                actions=[
                    {"action": self.manager.action_id("approve", job.id), "title": "Approve"},
                    {
                        "action": self.manager.action_id("adjust", job.id),
                        "title": "Adjust",
                        "behavior": "textInput",
                        "textInputButtonTitle": "Approve",
                        "textInputPlaceholder": "Amount, e.g. 40 or 2.5h",
                    },
                    {"action": self.manager.action_id("reject", job.id), "title": "Not yet"},
                ],
            )
        self._changed()

    def approve(self, job_id: str, by: str | None, amount: float | None = None, auto: bool = False) -> None:
        job, st = self._job(job_id), self.state(job_id)
        if st["status"] != "pending":
            raise ServiceValidationError(f"“{job.name}” isn't waiting for approval")
        self._check_approver(by, auto)
        doers, shares = st["claimants"], self.shares(job)
        if amount is not None:
            shares = _rescale(shares, round(amount, 2))
        logged = st.get("hours") or {}
        now = dt_util.now().isoformat(timespec="seconds")
        for member_id, share in shares.items():
            kind = "job" if self.earns(member_id) else "saved"
            self.ledger.append(
                {
                    "id": uuid4().hex[:12],
                    "at": now,
                    "member": member_id,
                    "amount": share,
                    "kind": kind,
                    "job": job.id,
                    "job_name": job.name,
                    "category": job.category,
                    "hours": logged.get(member_id) if job.pricing == "hourly" else None,
                    "note": "auto" if auto else None,
                    "by": by,
                }
            )
            if kind == "job" and not auto:
                self._tell(member_id, "Job approved", f"“{job.name}”: {money(share)} credit.")
        st.update(status=None, claimants=[], claimed_at=None, hours={}, last_done=self.manager.today.isoformat())
        self.manager._clear(f"job_{job.id}")
        self._fire("approved", job, members=doers, amount=round(sum(shares.values()), 2), auto=auto)
        self._changed()

    def reopen(self, job_id: str, by: str | None) -> None:
        """Undo the last sign-off: reverse its credit (or saving) and put the job back on the board."""
        job, st = self._job(job_id), self.state(job_id)
        self._check_approver(by)
        if st["status"] is not None:
            raise ServiceValidationError(f"“{job.name}” is still on the board")
        done = [e for e in self.ledger if e.get("job") == job.id and e.get("kind") in ("job", "saved")]
        live = [e for e in done if not e.get("reversed") and e["amount"] > 0]
        if not live:
            raise ServiceValidationError(f"“{job.name}” has no sign-off to undo")
        last = max(e["at"] for e in live)
        now = dt_util.now().isoformat(timespec="seconds")
        for entry in [e for e in live if e["at"] == last]:
            entry["reversed"] = now
            self.ledger.append(
                entry | {"id": uuid4().hex[:12], "at": now, "amount": -entry["amount"], "note": "undone", "by": by}
            )
        earlier = sorted({e["at"][:10] for e in live if e["at"] != last})
        st.update(status="open", claimants=[], claimed_at=None, hours={}, last_done=earlier[-1] if earlier else None)
        if not st.get("opened"):
            st["opened"] = self.manager.today.isoformat()
        self._fire("reopened", job)
        self._changed()

    def reject(self, job_id: str, by: str | None, reason: str | None = None) -> None:
        job, st = self._job(job_id), self.state(job_id)
        if st["status"] != "pending":
            raise ServiceValidationError(f"“{job.name}” isn't waiting for approval")
        self._check_approver(by)
        st.update(status="claimed", claimed_at=dt_util.now().isoformat(), hours={})
        for m in st["claimants"]:
            self._tell(m, "Job not signed off yet", f"“{job.name}”" + (f": {reason}" if reason else ". Have a word."))
        self.manager._clear(f"job_{job.id}")
        self._fire("rejected", job, members=st["claimants"], reason=reason)
        self._changed()

    def adjust(self, member_id: str, amount: float, note: str, by: str | None) -> None:
        member = self._member(member_id)
        entry = {
            "id": uuid4().hex[:12],
            "at": dt_util.now().isoformat(timespec="seconds"),
            "member": member.id,
            "amount": round(amount, 2),
            "kind": "adjustment",
            "job": None,
            "job_name": None,
            "note": note,
            "by": by,
        }
        self.ledger.append(entry)
        self.manager.hass.bus.async_fire(EVENT_CREDIT, {"entry_id": self.manager.entry.entry_id} | entry)
        self._changed()

    def on_action(self, verb: str, job_id: str, data: dict[str, Any], context: Context | None) -> None:
        if job_id not in self.jobs:
            return
        member = self.manager.member_for_user(context.user_id if context else None)
        try:
            if verb == "claim":
                self.claim(job_id, member)
            elif verb == "approve":
                self.approve(job_id, member)
            elif verb == "reject":
                self.reject(job_id, member)
            elif verb == "adjust":
                self.approve(job_id, member, parse_amount(str(data.get("reply_text") or ""), self.settings.rate))
            elif verb == "hours":
                self.log_hours(job_id, member, parse_hours(str(data.get("reply_text") or "")))
        except (ServiceValidationError, RosterError) as err:
            if member:
                self._tell(member, "Couldn't do that", str(err))
                if verb == "hours" and self.state(job_id)["status"] == "logging":
                    self._ask_hours(self.jobs[job_id], member)

    # --- helpers -----------------------------------------------------------

    def _job(self, job_id: str) -> Job:
        if job := self.jobs.get(job_id):
            return job
        raise ServiceValidationError(f"No job '{job_id}'")

    def _member(self, member_id: str | None) -> Member:
        if member_id and (member := self.manager.house.member(member_id)):
            return member
        raise ServiceValidationError("Only house members can take jobs")

    def _check_can_take(self, job: Job, member: Member) -> None:
        unit = self.manager.house.unit_of(member.id)
        if not job.allows(member.id, unit.id if unit else None):
            raise ServiceValidationError(f"“{job.name}” is for {self.eligible_names(job)} only")
        if self.settings.chores_first and unit and self.earns(member.id) and self.manager.has_overdue(unit.id):
            raise ServiceValidationError("Chores first: finish your overdue chores, then grab a job")

    def _check_approver(self, by: str | None, auto: bool = False) -> None:
        approver = self.approver
        if auto or by is None or approver is None or by == approver.id:
            return
        raise ServiceValidationError(f"Only {approver.name} can sign off jobs")

    def _announce(self, jobs: list[Job]) -> None:
        house = self.manager.house
        for member in house.members:
            if not self.earns(member.id):
                continue
            unit = house.unit_of(member.id)
            theirs = [j for j in jobs if j.allows(member.id, unit.id if unit else None)]
            for job in [j for j in theirs if j.priority == "urgent"]:
                self._announce_one(member.id, job)
            theirs = [j for j in theirs if j.priority != "urgent"]
            if len(theirs) == 1:
                self._announce_one(member.id, theirs[0])
            elif theirs:
                total = sum(self.price(j) for j in theirs)
                self._tell(
                    member.id,
                    f"{len(theirs)} new jobs on the board",
                    f"Worth {money(total)} between them: " + ", ".join(j.name for j in theirs),
                )

    def _announce_one(self, member_id: str, job: Job) -> None:
        due = self.state(job.id).get("due")
        urgent = job.priority == "urgent"
        self._tell(
            member_id,
            f"{'Urgent job' if urgent else 'New job'}: {money(self.price(job))}",
            job.name + (f"\nBy {date.fromisoformat(due):%a %-d %b}" if due else ""),
            tag=f"job_{job.id}",
            actions=[{"action": self.manager.action_id("claim", job.id), "title": "Claim it"}],
            urgent=urgent,
        )

    def _tell(
        self,
        member_id: str,
        title: str,
        message: str,
        tag: str = "job",
        actions: list | None = None,
        urgent: bool = False,
    ) -> None:
        member = self.manager.house.member(member_id)
        if member and member.notify and member.notify_target:
            extra = {"push": {"interruption-level": "time-sensitive"}, "priority": "high", "ttl": 0} if urgent else None
            self.manager._send(member, title, message, tag=tag, actions=actions, extra=extra)

    def _fire(self, kind: str, job: Job, **extra: Any) -> None:
        self.manager.hass.bus.async_fire(
            EVENT_JOB,
            {"entry_id": self.manager.entry.entry_id, "type": kind, "job": job.id, "name": job.name} | extra,
        )

    def _changed(self) -> None:
        self.manager._save()
        self.manager._notify()
