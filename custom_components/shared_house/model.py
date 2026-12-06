"""Stored settings (config entry options + subentries) to and from the roster's raw config."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentryData

from .const import CONF_REMINDERS, CONF_WEEK_ANCHOR, DOMAIN
from .reminders import ReminderSettings, parse_reminders
from .roster import House, RosterError, _date, _slug, parse_groups, parse_members

SUB_MEMBER = "member"
SUB_GROUP = "group"
SUB_CHORE = "chore"
CHANGEOVER = "changeover"
SENSOR = "sensor"
CONDITIONS = ("on", "not", "below", "above")


def _split(text: Any) -> list[str]:
    if isinstance(text, (list, tuple)):
        return [str(t).strip() for t in text if str(t).strip()]
    return [t.strip() for t in str(text or "").split(",") if t.strip()]


def chore_raw(data: Mapping[str, Any]) -> dict[str, Any]:
    """Form-shaped chore data to the roster's raw chore dict."""
    raw: dict[str, Any] = {"id": data["id"], "name": data["name"], "done": data.get("done") or ""}
    if data.get("group") == CHANGEOVER:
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
    for key in ("due", "weekday"):
        if data.get(key):
            raw[key] = data[key]
    if freq == "fortnightly":
        raw["week"] = int(data.get("week", 1))
    if freq == "monthly":
        raw["day"] = int(data.get("day", 1))
    return raw


def chore_form(raw: Mapping[str, Any], group: str) -> dict[str, Any]:
    """A raw chore dict (v1 options) to form-shaped subentry data."""
    data: dict[str, Any] = {
        "id": raw.get("id") or _slug(str(raw["name"])),
        "group": group,
        "name": raw["name"],
        "done": raw.get("done") or "",
    }
    if group == CHANGEOVER:
        return data
    when = raw.get("when")
    if not when:
        data["frequency"] = raw.get("frequency", "weekly")
        for key in ("due", "weekday", "week", "day"):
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
    members, groups, chores = [], {}, []
    for kind, data in subentries:
        if kind == SUB_MEMBER:
            members.append({k: v for k, v in data.items() if v not in (None, "")})
        elif kind == SUB_GROUP:
            groups[data["id"]] = {k: v for k, v in data.items() if v not in (None, "")} | {"chores": []}
        elif kind == SUB_CHORE:
            chores.append(data)
    changeover = []
    for data in chores:
        if data.get("group") == CHANGEOVER:
            changeover.append(chore_raw(data))
        elif data.get("group") in groups:
            groups[data["group"]]["chores"].append(chore_raw(data))
    return members, list(groups.values()), changeover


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


def subentries_from_v1(
    members: list[Mapping[str, Any]], groups: list[Mapping[str, Any]], changeover: list[Mapping[str, Any]]
) -> list[ConfigSubentryData]:
    """v1 YAML options to subentries, in the same order."""
    result: list[ConfigSubentryData] = []
    for m in members:
        data = dict(m) | {"id": m.get("id") or _slug(str(m["name"]))}
        result.append({"subentry_type": SUB_MEMBER, "title": str(m["name"]), "unique_id": data["id"], "data": data})
    for g in groups:
        gid = g.get("id") or _slug(str(g["name"]))
        data = {"id": gid, "name": g["name"], "weight": g.get("weight", 1), "owner": g.get("owner") or ""}
        result.append({"subentry_type": SUB_GROUP, "title": str(g["name"]), "unique_id": gid, "data": data})
        for c in g.get("chores") or []:
            form = chore_form(c, gid)
            result.append(chore_subentry(form, str(g["name"])))
    for c in changeover:
        result.append(chore_subentry(chore_form(c, CHANGEOVER), "Changeover"))
    return result


def chore_subentry(data: Mapping[str, Any], group_name: str) -> ConfigSubentryData:
    return {
        "subentry_type": SUB_CHORE,
        "title": f"{group_name}: {data['name']}",
        "unique_id": f"{data['group']}:{data['id']}",
        "data": dict(data),
    }


def validate(entry: ConfigEntry, replace: str | None, kind: str, data: Mapping[str, Any]) -> str | None:
    """The roster error the change would cause, or None. `replace` is the edited subentry id."""
    pairs = [(s.subentry_type, s.data) for sid, s in entry.subentries.items() if sid != replace]
    pairs.append((kind, data))
    opts = {**entry.data, **entry.options}
    try:
        build(opts[CONF_WEEK_ANCHOR], opts.get(CONF_REMINDERS), pairs)
    except RosterError as err:
        return str(err)
    return None


__all__ = ["DOMAIN"]
