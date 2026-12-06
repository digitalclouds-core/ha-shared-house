from datetime import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.shared_house.const import DOMAIN, EVENT_CHORE_COMPLETED

TZ = "Australia/Brisbane"
GROUPS = [
    {
        "id": "pet",
        "name": "Pet",
        "chores": [
            {"id": "bin", "name": "Empty the litter bin", "when": "binary_sensor.bin"},
            {
                "id": "robot_water",
                "name": "Refill robot water",
                "when": [{"entity": "sensor.tank", "not": ["installed"], "label": "Main"}],
                "for": 0,
                "window": 4,
            },
        ],
    }
]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=dt_util.get_time_zone(TZ))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def setup(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(at(8, 3, 0))
    hass.states.async_set("binary_sensor.bin", "off")
    hass.states.async_set("sensor.tank", "installed")
    calls = async_mock_service(hass, "notify", "mobile_app_jake")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={
            "members": [{"name": "Jake", "notify_target": "notify.mobile_app_jake"}],
            "groups": GROUPS,
            "changeover_chores": [],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, calls


async def tick(hass, freezer, moment):
    freezer.move_to(moment)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def items(hass):
    r = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.home_jake_chores"}, blocking=True, return_response=True
    )
    return r["todo.home_jake_chores"]["items"]


async def test_overnight_trigger_waits_for_morning_and_auto_completes(hass, setup, freezer) -> None:
    _, calls = setup
    completed = async_capture_events(hass, EVENT_CHORE_COMPLETED)
    hass.states.async_set("binary_sensor.bin", "on")
    await hass.async_block_till_done()
    assert await items(hass) == []
    hass.states.async_set("binary_sensor.bin", "unavailable")
    await tick(hass, freezer, at(8, 3, 11))
    hass.states.async_set("binary_sensor.bin", "on")
    await tick(hass, freezer, at(8, 3, 12))
    (item,) = await items(hass)
    assert item["summary"] == "Empty the litter bin" and item["due"] == "2026-12-08T19:00:00+10:00"
    assert not calls
    await tick(hass, freezer, at(8, 7, 1))
    assert [c.data["title"] for c in calls] == ["Needed"]
    assert calls[0].data["message"] == "Empty the litter bin (by Tue 19:00)"
    hass.states.async_set("binary_sensor.bin", "off")
    await hass.async_block_till_done()
    assert completed[0].data["auto"] is True
    assert await items(hass) == []
    week = hass.states.get("sensor.home_jake_this_week").attributes
    assert week["done"] == 1 and week["missed"] == 0


async def test_quiet_due_moves_to_morning_and_labels(hass, setup, freezer) -> None:
    await tick(hass, freezer, at(8, 18, 30))
    hass.states.async_set("sensor.tank", "low_water")
    await hass.async_block_till_done()
    (item,) = await items(hass)
    assert item["summary"] == "Refill robot water (Main)"
    assert item["due"] == "2026-12-09T08:00:00+10:00"


async def test_flap_shorter_than_hold_is_ignored(hass, setup, freezer) -> None:
    hass.states.async_set("binary_sensor.bin", "on")
    await tick(hass, freezer, at(8, 10, 0))
    hass.states.async_set("binary_sensor.bin", "off")
    await tick(hass, freezer, at(8, 10, 5))
    hass.states.async_set("binary_sensor.bin", "on")
    await tick(hass, freezer, at(8, 10, 9))
    assert await items(hass) == []
    await tick(hass, freezer, at(8, 10, 20))
    assert len(await items(hass)) == 1
