"""Stored settings (config entry options + subentries) to and from the roster's raw config."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentryData

from .const import CONF_REMINDERS, CONF_WEEK_ANCHOR
from .jobs import Job, JobSettings, parse_job_settings, parse_jobs
from .reminders import ReminderSettings, parse_reminders
from .roster import House, RosterError, _date, _slug, parse_groups, parse_members

SUB_MEMBER = "member"
SUB_GROUP = "group"
SUB_CHORE = "chore"
SUB_JOB = "job"
CONF_JOBS = "jobs"
CHANGEOVER = "changeover"
SENSOR = "sensor"
CONDITIONS = ("on", "not", "below", "above")


def _split(text: Any) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(t).strip() for t in text if str(t).strip()]
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


def chore_raw(data: Mapping[str, Any], changeover: bool = False) -> dict[str, Any]:
    """Form-shaped chore data to the roster's raw chore dict."""
    raw: dict[str, Any] = {"id": data["id"], "name": data["name"], "done": data.get("done") or ""}
    if changeover or data.get("group") == CHANGEOVER:
        return raw
    freq = data.get("frequency", "weekly")
    if freq == SENSOR:
        labels = _split(data.get("labels"))
        condition = data.get("condition", "on")
        when = []
        for i, entity in enumerate(data.get("sensors") or []):
            trigger: dict[str, Any] = {"entity": entity}
            if condition == "not":
                trigger["not"] = _split(data.get("normal"))
            elif condition in ("below", "above"):
                trigger[condition] = data.get("value")
            if i < len(labels):
                trigger["label"] = labels[i]
            when.append(trigger)
        raw |= {"when": when, "window": data.get("window", 12), "for": data.get("hold", 10)}
        return raw
    raw["frequency"] = freq
    for key in ("due", "weekday", "early_from", "early_remind"):
        if data.get(key):
            raw[key] = data[key]
    if freq == "fortnightly":
        raw["week"] = int(data.get("week", 1))
    if freq == "monthly":
        raw["day"] = int(data.get("day", 1))
    return raw


def chore_form(raw: Mapping[str, Any], changeover: bool = False) -> dict[str, Any]:
    """A raw chore dict (v1 options) to form-shaped chore data."""
    data: dict[str, Any] = {
        "id": raw.get("id") or _slug(str(raw["name"])),
        "name": raw["name"],
        "done": raw.get("done") or "",
    }
    if changeover:
        return data
    when = raw.get("when")
    if not when:
        data["frequency"] = raw.get("frequency", "weekly")
        for key in ("due", "weekday", "week", "day", "early_from", "early_remind"):
            if raw.get(key) is not None:
                data[key] = str(raw[key]) if key == "week" else raw[key]
        return data
    listed = when if isinstance(when, list) else [when]
    triggers = [{"entity": w} if isinstance(w, str) else dict(w) for w in listed]
    first = triggers[0]
    condition = next((c for c in ("below", "above", "not") if c in first), "on")
    if condition in ("below", "above"):
        triggers = [t for t in triggers if condition in t]
    data |= {
        "frequency": SENSOR,
        "sensors": [t["entity"] for t in triggers],
        "condition": condition,
        "window": raw.get("window", 12),
        "hold": raw.get("for", 10),
    }
    if condition == "not":
        data["normal"] = ", ".join(dict.fromkeys(s for t in triggers for s in _split(t.get("not"))))
    if condition in ("below", "above"):
        data["value"] = first[condition]
    if any(t.get("label") for t in triggers):
        data["labels"] = ", ".join(str(t.get("label") or "") for t in triggers)
    return data


def raw_config(
    subentries: Iterable[tuple[str, Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(members, groups with chores, changeover chores) from (subentry_type, data) pairs."""
    members, groups, changeover = [], [], []
    for kind, data in subentries:
        if kind == SUB_MEMBER:
            members.append({k: v for k, v in data.items() if v not in (None, "")})
        elif kind == SUB_GROUP and data.get(CHANGEOVER):
            changeover.extend(chore_raw(c, changeover=True) for c in data.get("chores") or ())
        elif kind == SUB_GROUP:
            group = {k: v for k, v in data.items() if k != "chores" and v not in (None, "")}
            groups.append(group | {"chores": [chore_raw(c) for c in data.get("chores") or ()]})
    return members, groups, changeover


def build(
    week_anchor: Any, reminders: Mapping[str, Any] | None, subentries: Iterable[tuple[str, Mapping[str, Any]]]
) -> tuple[House, ReminderSettings]:
    members_raw, groups_raw, changeover = raw_config(subentries)
    house = House(
        week_anchor=_date(week_anchor, "week_anchor"),
        members=parse_members(members_raw, changeover),
        groups=parse_groups(groups_raw),
    )
    reminders = dict(reminders or {})
    if reminders.get("escalate_to") and not house.member(reminders["escalate_to"]):
        reminders["escalate_to"] = None
    return house, parse_reminders(reminders, {m.id for m in house.members})


def entry_pairs(entry: ConfigEntry) -> list[tuple[str, Mapping[str, Any]]]:
    return [(s.subentry_type, s.data) for s in entry.subentries.values()]


def build_entry(entry: ConfigEntry) -> tuple[House, ReminderSettings]:
    opts = {**entry.data, **entry.options}
    return build(opts[CONF_WEEK_ANCHOR], opts.get(CONF_REMINDERS), entry_pairs(entry))


def build_jobs(entry: ConfigEntry, house: House) -> tuple[list[Job], JobSettings]:
    member_ids, unit_ids = {m.id for m in house.members}, {u.id for u in house.units}
    raws = [s.data for s in entry.subentries.values() if s.subentry_type == SUB_JOB]
    return (
        parse_jobs(raws, member_ids, unit_ids),
        parse_job_settings(entry.options.get(CONF_JOBS), member_ids, unit_ids),
    )


def subentry_title(kind: str, data: Mapping[str, Any]) -> str:
    """Prefixed so the integration page's alphabetical list keeps each kind together."""
    if kind == SUB_MEMBER:
        return f"Member · {data['name']}"
    if kind == SUB_JOB:
        return f"Job · {data['name']}"
    return f"Chore group · {'Changeover day' if data.get(CHANGEOVER) else data['name']}"


def _subentry(kind: str, data: dict[str, Any]) -> ConfigSubentryData:
    return {"subentry_type": kind, "title": subentry_title(kind, data), "unique_id": data["id"], "data": data}


def member_subentry(m: Mapping[str, Any]) -> ConfigSubentryData:
    return _subentry(SUB_MEMBER, dict(m) | {"id": m.get("id") or _slug(str(m["name"]))})


def group_subentry(data: Mapping[str, Any]) -> ConfigSubentryData:
    return _subentry(SUB_GROUP, dict(data))


def changeover_group(chores: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return {"id": CHANGEOVER, "name": "Changeover day", CHANGEOVER: True, "chores": list(chores)}


def subentries_from_v1(
    members: list[Mapping[str, Any]], groups: list[Mapping[str, Any]], changeover: list[Mapping[str, Any]]
) -> list[ConfigSubentryData]:
    """v1 YAML options to subentries, in the same order."""
    result = [member_subentry(m) for m in members]
    for g in groups:
        data = {
            "id": g.get("id") or _slug(str(g["name"])),
            "name": g["name"],
            "weight": g.get("weight", 1),
            "owner": g.get("owner") or "",
            "chores": [chore_form(c) for c in g.get("chores") or ()],
        }
        result.append(group_subentry(data))
    result.append(group_subentry(changeover_group(chore_form(c, changeover=True) for c in changeover)))
    return result


def fold_v2(subentries: Iterable[tuple[str, str, Mapping[str, Any]]]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """v2 chore subentries folded into their groups: ({group subentry id: new data}, chore subentry ids)."""
    items = list(subentries)
    groups = {data["id"]: (sid, dict(data) | {"chores": []}) for sid, kind, data in items if kind == SUB_GROUP}
    changeover: list[dict[str, Any]] = []
    chore_ids = []
    for sid, kind, data in items:
        if kind != SUB_CHORE:
            continue
        chore_ids.append(sid)
        chore = {k: v for k, v in data.items() if k != "group"}
        if data.get("group") == CHANGEOVER:
            changeover.append(chore)
        elif data.get("group") in groups:
            groups[data["group"]][1]["chores"].append(chore)
    updates = {sid: data for sid, data in groups.values()}
    updates[""] = changeover_group(changeover)
    return updates, chore_ids


def validate(entry: ConfigEntry, changes: Mapping[str | None, tuple[str, Mapping[str, Any]]]) -> str | None:
    """The roster error the changes would cause, or None. Keys are subentry ids (None: a new one)."""
    pairs = [changes.get(sid, (s.subentry_type, s.data)) for sid, s in entry.subentries.items()]
    if None in changes:
        pairs.append(changes[None])
    opts = {**entry.data, **entry.options}
    try:
        house, _ = build(opts[CONF_WEEK_ANCHOR], opts.get(CONF_REMINDERS), pairs)
        parse_jobs(
            [data for kind, data in pairs if kind == SUB_JOB],
            {m.id for m in house.members},
            {u.id for u in house.units},
        )
    except RosterError as err:
        return str(err)
    return None
