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
        tonight = h.assignments(h.week_start(day))
        tomorrow = h.assignments(h.week_start(day + timedelta(days=1)))
        return next(
            u.id
            for u in h.units
            if any(s.chore_id == "unload" for s in h.early_items_for(u.id, day, evening, tonight, tomorrow))
        )

    # The night before Noah arrives (kitchen is his tomorrow), whoever is home tonight does it.
    assert h.assignments(date(2026, 12, 21))["kitchen"] == "noah"
    assert holder(date(2026, 12, 20)) == "parents"
    # Noah's last night with the kitchen: it's the parents' tomorrow and they're home, so it's theirs.
    assert h.assignments(date(2026, 12, 28))["kitchen"] == "parents"
    assert holder(date(2026, 12, 27)) == "parents"
    # Mid-week it stays with whoever has the week.
    assert holder(date(2026, 12, 23)) == "noah"
