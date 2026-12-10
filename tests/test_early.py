import copy
from datetime import date, datetime, time, timedelta

import pytest
from homeassistant.core import Context
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.shared_house.const import DOMAIN
from custom_components.shared_house.roster import parse_chore

from .fixtures import CHANGEOVER, GROUPS
from .test_reminders import MEMBERS, TZ, at

EARLY = copy.deepcopy(GROUPS)
EARLY[0]["chores"][0] |= {"due": "06:00", "early_from": "18:00", "early_remind": "21:00"}


def test_early_fields_only_for_daily_chores():
    daily = parse_chore({"name": "Feed", "frequency": "daily", "early_from": "18:00"}, "x")
    weekly = parse_chore({"name": "Mop", "early_from": "18:00"}, "x")
    assert daily.early_from == time(18) and weekly.early_from is None


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def move(hass, freezer, moment: datetime) -> None:
    freezer.move_to(moment)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_evening_before_chore(hass, freezer, hass_admin_user):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(at(8, 17, 0))
    hass.states.async_set("person.jake", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("person.noah", "home")
    phones = {n: async_mock_service(hass, "notify", f"mobile_app_{n}") for n in ("jake", "noah")}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={"members": MEMBERS, "groups": EARLY, "changeover_chores": CHANGEOVER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = entry.runtime_data
    holder = manager.assignments["kitchen"]
    tomorrow_uid = f"2026-12-07:kitchen:unload:{date(2026, 12, 9)}"
    assert tomorrow_uid not in {s.uid for s in manager.items[holder]}

    await move(hass, freezer, at(8, 18, 1))
    early = next(s for s in manager.items[holder] if s.uid == tomorrow_uid)
    assert early.summary == "Unload the dishwasher · for tomorrow"

    await move(hass, freezer, at(8, 21, 0))
    calls = [c for p in phones.values() for c in p if c.data.get("title") == "Tonight: Unload the dishwasher"]
    assert len(calls) == 1
    await move(hass, freezer, at(8, 21, 5))
    assert len([c for p in phones.values() for c in p if c.data.get("title", "").startswith("Tonight:")]) == 1

    manager.async_set_done(holder, tomorrow_uid, True, Context(user_id=hass_admin_user.id))
    await hass.async_block_till_done()
    await move(hass, freezer, datetime(2026, 12, 9, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    assert manager.is_done(tomorrow_uid)
    assert tomorrow_uid in {s.uid for specs in manager.items.values() for s in specs}
    assert tomorrow_uid not in manager._data["missed"]


def test_evening_chore_goes_to_tomorrows_holder_if_home_tonight():
    from custom_components.shared_house.roster import House, parse_groups, parse_members

    h = House(date(2026, 12, 7), parse_members(MEMBERS), parse_groups(EARLY))
    evening = time(19)

    def holder(day: date) -> str:
        return early_holder(h, day, evening)

    # The night before Noah arrives (kitchen is his tomorrow), whoever is home tonight does it.
    assert h.assignments(date(2026, 12, 21))["kitchen"] == "noah"
    assert holder(date(2026, 12, 20)) == "parents"
    # Noah's last night with the kitchen: it's the parents' tomorrow and they're home, so it's theirs.
    assert h.assignments(date(2026, 12, 28))["kitchen"] == "parents"
    assert holder(date(2026, 12, 27)) == "parents"
    # Mid-week it stays with whoever has the week.
    assert holder(date(2026, 12, 23)) == "noah"


def early_holder(h, day: date, now: time) -> str:
    ws = h.week_start(day)
    previous = h.assignments(ws - timedelta(weeks=1))
    tonight = h.assignments(ws)
    tomorrow = h.assignments(h.week_start(day + timedelta(days=1)))
    return next(
        u.id
        for u in h.units
        if any(s.chore_id == "unload" for s in h.early_items_for(u.id, day, now, previous, tonight, tomorrow))
    )


def switching_house():
    from custom_components.shared_house.roster import House, parse_groups, parse_members

    members = [m | {"leaves_at": "12:00", "arrives_at": "18:30"} if m["name"] == "Noah" else m for m in MEMBERS]
    return House(date(2026, 12, 7), parse_members(members, CHANGEOVER), parse_groups(EARLY))


def chores_on(h, unit: str, day: date) -> dict[str, str]:
    ws = h.week_start(day)
    specs = h.items_for(unit, day, h.assignments(ws), h.assignments(ws - timedelta(weeks=1)))
    return {s.chore_id: s for s in specs if s.due_date == day}


def test_switch_day_arrival_keeps_early_chores_with_last_week():
    h = switching_house()
    arrive = date(2026, 12, 21)
    assert h.assignments(arrive)["kitchen"] == "noah"
    parents, noah = chores_on(h, "parents", arrive), chores_on(h, "noah", arrive)
    assert {"unload", "sink_check"} <= parents.keys()
    assert "unload" not in noah and "sink_check" not in noah
    assert "unload" in chores_on(h, "noah", date(2026, 12, 22))
    assert early_holder(h, date(2026, 12, 20), time(20)) == "parents"


def test_switch_day_departure_keeps_morning_chores_and_moves_changeover():
    h = switching_house()
    leave = date(2026, 12, 28)
    noah, parents = chores_on(h, "noah", leave), chores_on(h, "parents", leave)
    assert "unload" in noah and "sink_check" not in noah
    assert "sink_check" in parents and "unload" not in parents
    changeover = [s for s in noah.values() if s.group_id == "changeover"]
    assert changeover and all(s.due_time == time(12) for s in changeover)
    assert all(s.uid.startswith("2026-12-21:changeover:noah:") for s in changeover)
    assert not [s for s in chores_on(h, "noah", date(2026, 12, 27)).values() if s.group_id == "changeover"]
    assert early_holder(h, date(2026, 12, 27), time(20)) == "noah"


async def carry_setup(hass, freezer, hass_admin_user, start: datetime):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(start)
    hass.states.async_set("person.jake", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("person.noah", "home")
    for n in ("jake", "noah"):
        async_mock_service(hass, "notify", f"mobile_app_{n}")
    members = [m | {"leaves_at": "12:00"} if m["name"] == "Noah" else m for m in MEMBERS]
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={"members": members, "groups": GROUPS, "changeover_chores": CHANGEOVER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = entry.runtime_data
    weekly = next(s for s in manager.items["noah"] if s.frequency == "weekly")
    return manager, weekly


async def test_unfinished_weekly_chore_waits_for_the_leaver(hass, freezer, hass_admin_user):
    manager, weekly = await carry_setup(hass, freezer, hass_admin_user, at(13, 20))
    await move(hass, freezer, datetime(2026, 12, 14, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    carried = [s for s in manager.items["noah"] if s.uid == weekly.uid]
    assert carried and carried[0].summary.endswith("(from last week)")
    assert weekly.uid not in manager._data["missed"]
    await move(hass, freezer, at(14, 9))
    manager.async_set_done("noah", weekly.uid, True, Context(user_id=hass_admin_user.id))
    await hass.async_block_till_done()
    await move(hass, freezer, at(14, 12, 5))
    assert weekly.uid not in manager._data["missed"]
    assert manager.tallies(date(2026, 12, 7))["noah"]["done"] >= 1


async def test_unfinished_weekly_chore_missed_once_they_leave(hass, freezer, hass_admin_user):
    manager, weekly = await carry_setup(hass, freezer, hass_admin_user, at(13, 20))
    await move(hass, freezer, datetime(2026, 12, 14, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    await move(hass, freezer, at(14, 12, 1))
    assert manager._data["missed"].get(weekly.uid) == "noah"
    assert weekly.uid not in {s.uid for s in manager.items["noah"]}


async def test_already_missed_chore_comes_back_before_departure(hass, freezer, hass_admin_user):
    manager, _ = await carry_setup(hass, freezer, hass_admin_user, at(13, 20))
    freezer.move_to(at(14, 6, 50))
    manager._refresh()
    last_week = manager.house.items_for("noah", date(2026, 12, 7), manager.previous_assignments)
    weekly = next(s for s in last_week if s.frequency == "weekly")
    manager._data["missed"][weekly.uid] = "noah"
    manager._data["carry"].pop(weekly.uid, None)
    manager._refresh()
    assert weekly.uid in {s.uid for s in manager.items["noah"]}
    assert weekly.uid not in manager._data["missed"]
