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


async def test_v1_options_migrate_to_subentries(hass: HomeAssistant, entry) -> None:
    assert entry.version == 2 and set(entry.options) == set()
    kinds = [s.subentry_type for s in entry.subentries.values()]
    assert kinds.count("member") == 3 and kinds.count("group") == 3 and kinds.count("chore") == 19
    titles = {s.title for s in entry.subentries.values()}
    assert {
        "Jake",
        "Kitchen",
        "Kitchen: Unload the dishwasher",
        "Changeover: Room tidy, bed stripped, linen in the wash",
    } <= titles


async def _sub(hass, entry, kind, *steps, subentry_id=None):
    context = {"source": "reconfigure", "subentry_id": subentry_id} if subentry_id else {"source": "user"}
    result = await hass.config_entries.subentries.async_init((entry.entry_id, kind), context=context)
    for step in steps:
        result = await hass.config_entries.subentries.async_configure(result["flow_id"], step)
    await hass.async_block_till_done()
    return result


async def test_member_form(hass: HomeAssistant, entry) -> None:
    bad = await _sub(
        hass,
        entry,
        "member",
        {
            "name": "Lucas",
            "unit": "__own__",
            "residency": "alternate_weeks",
            "notify_target": "__none__",
            "notify": True,
        },
    )
    assert bad["errors"] == {"base": "invalid"} and "home_from" in bad["description_placeholders"]["error"]
    done = await _sub(
        hass,
        entry,
        "member",
        {"name": "Lucas", "unit": "__own__", "residency": "always", "notify_target": "__none__", "notify": True},
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert hass.states.get("todo.home_lucas_chores") is not None
    dupe = await _sub(
        hass,
        entry,
        "member",
        {"name": "Lucas", "unit": "__own__", "residency": "always", "notify_target": "__none__", "notify": True},
    )
    assert "already taken" in dupe["description_placeholders"]["error"]


async def test_chore_form_add_and_edit(hass: HomeAssistant, entry) -> None:
    done = await _sub(
        hass,
        entry,
        "chore",
        {"group": "kitchen", "name": "Windows", "frequency": "monthly"},
        {"day": 10, "weekday": "__end__"},
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    sub = next(s for s in entry.subentries.values() if s.title == "Kitchen: Windows")
    assert sub.data["day"] == 10 and "weekday" not in sub.data
    edit = await _sub(
        hass,
        entry,
        "chore",
        {"group": "kitchen", "name": "Windows", "frequency": "sensor"},
        {"sensors": ["binary_sensor.dirty"], "condition": "on", "window": 6, "hold": 0},
        subentry_id=sub.subentry_id,
    )
    assert edit["type"] is FlowResultType.ABORT and edit["reason"] == "reconfigure_successful"
    data = entry.subentries[sub.subentry_id].data
    assert data["frequency"] == "sensor" and "day" not in data and data["hold"] == 0


async def test_group_owner_form(hass: HomeAssistant, entry) -> None:
    await _sub(hass, entry, "group", {"name": "Own", "weight": 1, "owner": "parents"})
    await _sub(hass, entry, "chore", {"group": "own", "name": "Ensuite", "frequency": "weekly"}, {"weekday": "__end__"})
    assert hass.states.get("sensor.home_own").state == "Jake & Tanya"


async def test_settings_forms(hass: HomeAssistant, entry) -> None:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "reminders"})
    done = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "digest": "07:00:00",
            "default_due": "18:00:00",
            "nudge_after": 30,
            "escalate_after": 120,
            "escalate_to": "jake",
            "quiet_start": "21:00:00",
            "quiet_end": "07:00:00",
            "snooze": 60,
        },
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["reminders"]["escalate_to"] == "jake" and entry.options["reminders"]["nudge_after"] == 30


async def test_new_install_gets_default_roster(hass: HomeAssistant, entry) -> None:
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    created = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Beach house", "week_anchor": "2026-12-11"}
    )
    assert created["type"] is FlowResultType.CREATE_ENTRY
    new = created["result"]
    assert sorted(s.subentry_type for s in new.subentries.values()).count("group") == len(SHIPPED_GROUPS)
