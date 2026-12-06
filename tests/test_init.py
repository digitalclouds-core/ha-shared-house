from datetime import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_fire_time_changed

from custom_components.shared_house.const import (
    DEFAULT_GROUPS as SHIPPED_GROUPS,
)
from custom_components.shared_house.const import (
    DOMAIN,
    EVENT_CHORE_COMPLETED,
    EVENT_CHORE_OVERDUE,
)

from .fixtures import CHANGEOVER as DEFAULT_CHANGEOVER
from .fixtures import GROUPS as DEFAULT_GROUPS

MEMBERS = [
    {"name": "Jake", "person": "person.jake", "unit": "parents"},
    {"name": "Tanya", "person": "person.tanya", "unit": "parents", "notify": False},
    {"name": "Noah", "residency": "alternate_weeks", "home_from": "2026-12-07"},
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> MockConfigEntry:
    await hass.config.async_set_time_zone("Australia/Brisbane")
    freezer.move_to(datetime(2026, 12, 8, 8, 0, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={"members": MEMBERS, "groups": DEFAULT_GROUPS, "changeover_chores": DEFAULT_CHANGEOVER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities(hass: HomeAssistant, entry) -> None:
    assert hass.states.get("sensor.home_kitchen").state == "Jake & Tanya"
    assert hass.states.get("sensor.home_bathrooms_bins").state == "Noah"
    assert hass.states.get("sensor.home_floors_linen_pet").state == "Noah"
    assert hass.states.get("binary_sensor.home_noah_home_this_week").state == "on"
    assert hass.states.get("binary_sensor.home_tanya_home_this_week").attributes["groups"] == ["Kitchen"]
    assert (
        int(hass.states.get("todo.home_jake_tanya_chores").state) == 5
    )  # unload, sink check, fridge, surfaces, filter
    assert hass.states.get("todo.home_jake_chores") is None


async def test_complete_via_todo_and_service(hass: HomeAssistant, entry, hass_admin_user) -> None:
    hass.states.async_set("person.jake", "home", {"user_id": hass_admin_user.id})
    events = async_capture_events(hass, EVENT_CHORE_COMPLETED)
    items = await hass.services.async_call(
        TODO_DOMAIN, "get_items", {"entity_id": "todo.home_jake_tanya_chores"}, blocking=True, return_response=True
    )
    unload = next(i for i in items["todo.home_jake_tanya_chores"]["items"] if i["summary"] == "Unload the dishwasher")
    await hass.services.async_call(
        TODO_DOMAIN,
        "update_item",
        {"entity_id": "todo.home_jake_tanya_chores", "item": unload["uid"], "status": "completed"},
        blocking=True,
    )
    assert int(hass.states.get("todo.home_jake_tanya_chores").state) == 4
    await hass.services.async_call(
        DOMAIN,
        "complete_chore",
        {"chore": "sink_check", "unit": "tanya"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    assert int(hass.states.get("todo.home_jake_tanya_chores").state) == 3
    assert [e.data["chore"] for e in events] == ["unload", "sink_check"]
    assert events[0].data["completed_by"] is None
    assert events[1].data["completed_by"]["id"] == "jake"
    assert events[1].data["unit"]["persons"] == ["person.jake"]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "complete_chore", {"chore": "unload"}, blocking=True)


async def test_overdue_event(hass: HomeAssistant, entry, freezer: FrozenDateTimeFactory) -> None:
    events = async_capture_events(hass, EVENT_CHORE_OVERDUE)
    freezer.move_to(datetime(2026, 12, 8, 9, 1, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert [e.data["chore"] for e in events] == ["unload"]
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_week_rollover_and_swap(hass: HomeAssistant, entry, freezer: FrozenDateTimeFactory) -> None:
    await hass.services.async_call(DOMAIN, "swap", {"unit_a": "tanya", "unit_b": "noah"}, blocking=True)
    assert hass.states.get("sensor.home_kitchen").state == "Noah"
    assert hass.states.get("sensor.home_bathrooms_bins").state == "Jake & Tanya"
    freezer.move_to(datetime(2026, 12, 14, 0, 0, 5, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.home_noah_home_this_week").state == "off"
    assert hass.states.get("sensor.home_kitchen").state == "Jake & Tanya"
    assert hass.states.get("sensor.home_bathrooms_bins").state == "Jake & Tanya"


async def test_config_and_options_flow(hass: HomeAssistant, entry) -> None:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "members"})
    bad = await hass.config_entries.options.async_configure(
        result["flow_id"], {"members": [{"name": "X", "residency": "alternate_weeks"}]}
    )
    assert bad["errors"] == {"base": "invalid"} and "home_from" in bad["description_placeholders"]["error"]
    done = await hass.config_entries.options.async_configure(
        result["flow_id"], {"members": MEMBERS + [{"name": "Lucas"}]}
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get("todo.home_lucas_chores") is not None

    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    created = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Beach house", "week_anchor": "2026-12-11"}
    )
    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["options"]["groups"] == SHIPPED_GROUPS
