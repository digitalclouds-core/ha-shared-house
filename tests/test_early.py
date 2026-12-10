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


def house(**noah):
    from custom_components.shared_house.roster import House, parse_groups, parse_members

    members = [m | noah if m["name"] == "Noah" else m for m in MEMBERS]
    return House(date(2026, 12, 7), parse_members(members, CHANGEOVER), parse_groups(EARLY))


def weeks_from(h, day: date) -> dict:
    ws = h.week_start(day)
    return {ws + timedelta(weeks=n): h.assignments(ws + timedelta(weeks=n)) for n in range(3)}


def early_holder(h, day: date, now: time = time(20)) -> str:
    weeks = weeks_from(h, day)
    return next(u.id for u in h.units if any(s.chore_id == "unload" for s in h.early_items_for(u.id, day, now, weeks)))


def chores_on(h, unit: str, day: date) -> dict:
    ws = h.week_start(day)
    specs = h.items_for(unit, day, h.assignments(ws), h.assignments(ws + timedelta(weeks=1)))
    return {s.chore_id: s for s in specs}


# Test weeks run Monday to Sunday; Noah is home 7-13, away 14-20, home 21-27.
# Kitchen: parents (7-13), parents (14-20), Noah (21-27), parents (28-).


def test_without_times_the_week_switches_at_midnight():
    h = house()
    assert "sink_check" in chores_on(h, "noah", date(2026, 12, 27))
    assert "unload" in chores_on(h, "parents", date(2026, 12, 20))
    assert early_holder(h, date(2026, 12, 20)) == "parents"
    assert early_holder(h, date(2026, 12, 27)) == "parents"


def test_last_day_leaver_keeps_morning_chores_and_does_changeover_by_leaving():
    h = house(leaves_at="12:00", arrives_at="16:00")
    noah, parents = chores_on(h, "noah", date(2026, 12, 27)), chores_on(h, "parents", date(2026, 12, 27))
    assert "unload" in noah and "sink_check" not in noah
    assert "sink_check" in parents and "unload" not in parents
    changeover = [s for s in noah.values() if s.group_id == "changeover"]
    assert changeover and all(s.due_time == time(12) and s.due_date == date(2026, 12, 27) for s in changeover)
    weekly = [s for s in noah.values() if s.frequency == "weekly" and s.due_date == date(2026, 12, 27)]
    assert all(s.due_time == time(12) for s in weekly)
    assert early_holder(h, date(2026, 12, 26)) == "noah"
    assert early_holder(h, date(2026, 12, 27)) == "parents"


def test_last_day_arriver_takes_chores_due_once_back():
    h = house(leaves_at="12:00", arrives_at="16:00")
    parents, noah = chores_on(h, "parents", date(2026, 12, 20)), chores_on(h, "noah", date(2026, 12, 20))
    assert "unload" in parents and "sink_check" not in parents
    assert "sink_check" in noah
    assert early_holder(h, date(2026, 12, 19)) == "parents"
    assert early_holder(h, date(2026, 12, 20)) == "noah"


async def carry_setup(hass, freezer, hass_admin_user, start: datetime):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(start)
    hass.states.async_set("person.jake", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("person.noah", "home")
    for n in ("jake", "noah"):
        async_mock_service(hass, "notify", f"mobile_app_{n}")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={"members": MEMBERS, "groups": GROUPS, "changeover_chores": CHANGEOVER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


async def test_unfinished_weekly_chore_carries_over_for_someone_still_here(hass, freezer, hass_admin_user):
    manager = await carry_setup(hass, freezer, hass_admin_user, at(13, 20))
    weekly = next(s for s in manager.items["parents"] if s.frequency == "weekly")
    await move(hass, freezer, datetime(2026, 12, 14, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    carried = next(s for s in manager.items["parents"] if s.uid == weekly.uid)
    assert carried.summary.endswith("(from last week)") and weekly.uid not in manager._data["missed"]
    manager.async_set_done("parents", weekly.uid, True, Context(user_id=hass_admin_user.id))
    await move(hass, freezer, datetime(2026, 12, 21, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    assert weekly.uid not in manager._data["missed"]


async def test_leavers_unfinished_weekly_chore_is_missed_when_week_ends(hass, freezer, hass_admin_user):
    manager = await carry_setup(hass, freezer, hass_admin_user, at(13, 20))
    weekly = next(s for s in manager.items["noah"] if s.frequency == "weekly")
    await move(hass, freezer, datetime(2026, 12, 14, 0, 0, 5, tzinfo=dt_util.get_time_zone(TZ)))
    assert manager._data["missed"].get(weekly.uid) == "noah"
    assert weekly.uid not in {s.uid for specs in manager.items.values() for s in specs}


async def test_ticks_survive_a_week_start_change(hass, freezer, hass_admin_user):
    manager = await carry_setup(hass, freezer, hass_admin_user, at(10, 9))
    daily = next(s for s in manager.items["parents"] if s.frequency == "daily")
    weekly = next(s for s in manager.items["noah"] if s.frequency == "weekly")
    manager.async_set_done("parents", daily.uid, True, Context(user_id=hass_admin_user.id))
    manager.async_set_done("noah", weekly.uid, True)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(entry, options={**entry.options, "week_anchor": "2026-12-08"})
    await hass.async_block_till_done()
    manager = entry.runtime_data
    by_chore = {(s.chore_id, s.due_date): s.uid for specs in manager.items.values() for s in specs}
    new_daily = by_chore[(daily.chore_id, daily.due_date)]
    assert new_daily != daily.uid and manager.is_done(new_daily)
    assert manager._data["completions"][new_daily]["by"] == manager._data["completions"][daily.uid]["by"]
    new_weekly = next(uid for (chore, _), uid in by_chore.items() if chore == weekly.chore_id)
    assert manager.is_done(new_weekly)
