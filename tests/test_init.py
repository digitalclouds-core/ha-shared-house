from datetime import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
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
from custom_components.shared_house.model import subentries_from_v1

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
    assert entry.version == 4 and set(entry.options) == set()
    kinds = [s.subentry_type for s in entry.subentries.values()]
    assert kinds.count("member") == 3 and kinds.count("group") == 4 and "chore" not in kinds
    groups = {
        s.title.removeprefix("Chore group · "): s.data for s in entry.subentries.values() if s.subentry_type == "group"
    }
    assert len(groups["Kitchen"]["chores"]) == 6 and len(groups["Changeover day"]["chores"]) == 3


async def test_v2_chore_subentries_fold_into_groups(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Australia/Brisbane")
    freezer.move_to(datetime(2026, 12, 8, 8, 0, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    sub = lambda kind, title, uid, data: {"subentry_type": kind, "title": title, "unique_id": uid, "data": data}  # noqa: E731
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        version=2,
        data={"week_anchor": "2026-12-07"},
        subentries_data=[
            sub("member", "Jake", "jake", {"id": "jake", "name": "Jake"}),
            sub("group", "Kitchen", "kitchen", {"id": "kitchen", "name": "Kitchen", "weight": 3, "owner": ""}),
            sub(
                "chore",
                "Kitchen: Unload",
                "kitchen:unload",
                {"id": "unload", "group": "kitchen", "name": "Unload", "frequency": "daily", "due": "09:00"},
            ),
            sub(
                "chore",
                "Changeover: Sheets",
                "changeover:sheets",
                {"id": "sheets", "group": "changeover", "name": "Sheets"},
            ),
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 4
    groups = {
        s.title.removeprefix("Chore group · "): s.data for s in entry.subentries.values() if s.subentry_type == "group"
    }
    assert groups["Kitchen"]["chores"] == [{"id": "unload", "name": "Unload", "frequency": "daily", "due": "09:00"}]
    assert groups["Changeover day"]["chores"] == [{"id": "sheets", "name": "Sheets"}]
    assert hass.states.get("todo.home_jake_chores").state == "1"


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


def _group_id(entry, title):
    return next(sid for sid, s in entry.subentries.items() if s.title == f"Chore group · {title}")


async def test_chores_live_inside_their_group(hass: HomeAssistant, entry) -> None:
    kitchen = _group_id(entry, "Kitchen")
    menu = await _sub(hass, entry, "group", subentry_id=kitchen)
    assert menu["type"] is FlowResultType.MENU
    assert menu["menu_options"] == ["details", "add_chore", "edit_chore", "remove_chores"]
    done = await _sub(
        hass,
        entry,
        "group",
        {"next_step_id": "add_chore"},
        {"name": "Windows", "frequency": "monthly"},
        {"day": 10, "weekday": "__end__"},
        subentry_id=kitchen,
    )
    assert done["reason"] == "reconfigure_successful"
    windows = entry.subentries[kitchen].data["chores"][-1]
    assert windows["day"] == 10 and "weekday" not in windows
    dupe = await _sub(
        hass,
        entry,
        "group",
        {"next_step_id": "add_chore"},
        {"name": "Windows", "frequency": "as_needed"},
        subentry_id=kitchen,
    )
    assert "already has" in dupe["description_placeholders"]["error"]
    last = str(len(entry.subentries[kitchen].data["chores"]) - 1)
    edit = await _sub(
        hass,
        entry,
        "group",
        {"next_step_id": "edit_chore"},
        {"chore": last},
        {"name": "Windows", "frequency": "sensor"},
        {"sensors": ["binary_sensor.dirty"], "condition": "on", "window": 6, "hold": 0},
        subentry_id=kitchen,
    )
    assert edit["reason"] == "reconfigure_successful"
    windows = entry.subentries[kitchen].data["chores"][-1]
    assert windows["frequency"] == "sensor" and "day" not in windows and windows["hold"] == 0
    await _sub(hass, entry, "group", {"next_step_id": "remove_chores"}, {"chores": [last]}, subentry_id=kitchen)
    assert len(entry.subentries[kitchen].data["chores"]) == 6
    changeover = await _sub(hass, entry, "group", subentry_id=_group_id(entry, "Changeover day"))
    assert changeover["menu_options"] == ["add_chore", "edit_chore", "remove_chores"]


async def test_group_owner_form(hass: HomeAssistant, entry) -> None:
    await _sub(hass, entry, "group", {"name": "Own", "weight": 1, "owner": "parents"})
    await _sub(
        hass,
        entry,
        "group",
        {"next_step_id": "add_chore"},
        {"name": "Ensuite", "frequency": "weekly"},
        {"weekday": "__end__"},
        subentry_id=_group_id(entry, "Own"),
    )
    own = hass.states.get("sensor.home_own")
    assert own.state == "Jake & Tanya" and own.attributes["chores"] == ["Ensuite"]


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
    assert [s.subentry_type for s in new.subentries.values()].count("group") == len(SHIPPED_GROUPS) + 1


async def test_settings_list_is_grouped_and_device_free(hass: HomeAssistant, entry) -> None:
    titles = sorted(s.title for s in entry.subentries.values())
    kinds = [t.split(" · ")[0] for t in titles]
    assert kinds == sorted(kinds) and set(kinds) == {"Chore group", "Member"}
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [d.identifiers for d in devices] == [{(DOMAIN, entry.entry_id)}]
    assert all(
        e.config_subentry_id is None for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    )


async def test_v3_titles_and_devices_migrate(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Australia/Brisbane")
    freezer.move_to(datetime(2026, 12, 8, 8, 0, tzinfo=dt_util.get_time_zone("Australia/Brisbane")))
    subs = [s | {"title": s["data"]["name"]} for s in subentries_from_v1(MEMBERS, DEFAULT_GROUPS, DEFAULT_CHANGEOVER)]
    entry = MockConfigEntry(
        domain=DOMAIN, title="Home", version=3, data={"week_anchor": "2026-12-07"}, subentries_data=subs
    )
    entry.add_to_hass(hass)
    old = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "old_unit")})
    er.async_get(hass).async_get_or_create(
        "todo",
        DOMAIN,
        f"{entry.entry_id}_noah_chores",
        config_entry=entry,
        device_id=old.id,
        suggested_object_id="home_noah_chores",
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 4
    assert "Member · Noah" in {s.title for s in entry.subentries.values()}
    assert dr.async_get(hass).async_get(old.id) is None
    kept = er.async_get(hass).async_get("todo.home_noah_chores")
    assert kept and kept.unique_id == f"{entry.entry_id}_noah_chores" and kept.device_id != old.id
