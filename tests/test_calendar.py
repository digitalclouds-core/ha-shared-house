from datetime import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.shared_house.const import DOMAIN

from .fixtures import CHANGEOVER, GROUPS

CAL = "calendar.home_roster"
MEMBERS = [
    {"name": "Jake", "unit": "parents"},
    {"name": "Tanya", "unit": "parents"},
    {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"},
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone("Australia/Brisbane")
    freezer.move_to(datetime(2026, 12, 8, 8, 0, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={"members": MEMBERS, "groups": GROUPS, "changeover_chores": CHANGEOVER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def events(hass, start, end):
    result = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": CAL, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    return result[CAL]["events"]


async def test_roster_events(hass: HomeAssistant, entry) -> None:
    state = hass.states.get(CAL)
    assert state.attributes["message"].startswith("Kitchen: Jake & Tanya")
    evs = await events(hass, "2026-12-07T00:00:00", "2026-12-21T00:00:00")
    summaries = [e["summary"] for e in evs]
    assert "Noah home" in summaries
    assert any(s.startswith("Kitchen: Jake & Tanya · Bathrooms & Bins: Jake & Tanya") for s in summaries)


async def test_override_flips_week_and_can_be_deleted(hass: HomeAssistant, entry, hass_ws_client) -> None:
    await hass.services.async_call(
        "calendar",
        "create_event",
        {"entity_id": CAL, "summary": "Noah away", "start_date": "2026-12-07", "end_date": "2026-12-14"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.home_noah_home_this_week").state == "off"
    assert hass.states.get("sensor.home_bathrooms_bins").state == "Jake & Tanya"
    assert "Noah away" in [e["summary"] for e in await events(hass, "2026-12-07T00:00:00", "2026-12-14T00:00:00")]
    uid = entry.runtime_data.house.overrides[0].uid

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "calendar/event/delete", "entity_id": CAL, "uid": uid})
    assert (await client.receive_json())["success"]
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.home_noah_home_this_week").state == "on"

    await client.send_json_auto_id({"type": "calendar/event/delete", "entity_id": CAL, "uid": "roster-2026-12-07"})
    assert not (await client.receive_json())["success"]


async def test_override_home_on_away_week(hass: HomeAssistant, entry) -> None:
    await hass.services.async_call(
        "calendar",
        "create_event",
        {"entity_id": CAL, "summary": "noah HOME", "start_date": "2026-12-14", "end_date": "2026-12-21"},
        blocking=True,
    )
    summaries = [e["summary"] for e in await events(hass, "2026-12-14T00:00:00", "2026-12-21T00:00:00")]
    assert summaries.count("Noah home") == 2  # generated week + the override itself


async def test_bad_override_name(hass: HomeAssistant, entry) -> None:
    with pytest.raises(HomeAssistantError, match="home' or"):
        await hass.services.async_call(
            "calendar",
            "create_event",
            {"entity_id": CAL, "summary": "Camp", "start_date": "2026-12-14", "end_date": "2026-12-21"},
            blocking=True,
        )
