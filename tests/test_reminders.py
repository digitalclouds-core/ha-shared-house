from datetime import datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import Context, HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.shared_house.const import DOMAIN, EVENT_CHORE_COMPLETED, EVENT_WEEK_SUMMARY

from .fixtures import CHANGEOVER, GROUPS

TZ = "Australia/Brisbane"
MEMBERS = [
    {"name": "Jake", "person": "person.jake", "unit": "parents", "notify_target": "notify.mobile_app_jake"},
    {"name": "Tanya", "person": "person.tanya", "unit": "parents", "notify": False},
    {
        "name": "Noah",
        "person": "person.noah",
        "residency": "alternate_weeks",
        "home_from": "2026-12-07",
        "notify_target": "notify.mobile_app_noah",
    },
]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=dt_util.get_time_zone(TZ))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def setup(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_admin_user):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(at(8, 6, 50))
    hass.states.async_set("person.jake", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("person.noah", "home")
    jake = async_mock_service(hass, "notify", "mobile_app_jake")
    noah = async_mock_service(hass, "notify", "mobile_app_noah")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={"week_anchor": "2026-12-07"},
        options={
            "members": MEMBERS,
            "groups": GROUPS,
            "changeover_chores": CHANGEOVER,
            "reminders": {"escalate_to": "jake", "escalate_after": 120},
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, jake, noah


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory, moment: datetime) -> None:
    freezer.move_to(moment)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def titled(calls, title):
    return [c.data for c in calls if c.data.get("title") == title]


async def test_digest_then_due_then_nudge(hass, setup, freezer) -> None:
    _, jake, noah = setup
    await tick(hass, freezer, at(8, 6, 59))
    assert not jake
    await tick(hass, freezer, at(8, 7, 31))
    (digest,) = titled(jake, "Today's chores")
    assert "Unload the dishwasher (by 09:00)" in digest["message"]
    assert titled(noah, "Today's chores")
    await tick(hass, freezer, at(8, 9, 1))
    (due,) = titled(jake, "Chore due")
    assert due["message"] == "Unload the dishwasher (by 09:00)"
    assert [a["title"] for a in due["data"]["actions"]] == ["Done", "Snooze 60m"]
    await tick(hass, freezer, at(8, 9, 30))
    assert not titled(jake, "Reminder")
    await tick(hass, freezer, at(8, 10, 2))
    assert titled(jake, "Reminder") == [
        {"title": "Reminder", "message": "Still open: Unload the dishwasher", "data": due["data"]}
    ]


async def test_escalates_to_jake_not_within_own_unit(hass, setup, freezer) -> None:
    _, jake, noah = setup
    for hour, minute in ((18, 1), (19, 2), (20, 3)):
        await tick(hass, freezer, at(8, hour, minute))
    assert titled(noah, "Chore due") and titled(noah, "Reminder")
    escalations = titled(jake, "Noah: overdue")
    assert escalations and "Pet: food and water topped up" in escalations[0]["message"]
    assert not titled(jake, "Jake & Tanya: overdue")


async def test_waits_until_home_and_respects_quiet_hours(hass, setup, freezer) -> None:
    _, _, noah = setup
    hass.states.async_set("person.noah", "Work")
    await tick(hass, freezer, at(8, 18, 5))
    assert not titled(noah, "Chore due")
    hass.states.async_set("person.noah", "home")
    await tick(hass, freezer, at(8, 18, 40))
    assert titled(noah, "Chore due")
    count = len(noah)
    await tick(hass, freezer, at(8, 21, 30))
    await tick(hass, freezer, at(8, 23, 0))
    assert len(noah) == count


async def test_done_button_records_cover_and_tells_owner(hass, setup, freezer, hass_admin_user) -> None:
    entry, _, noah = setup
    events = async_capture_events(hass, EVENT_CHORE_COMPLETED)
    await tick(hass, freezer, at(8, 18, 1))
    uid = titled(noah, "Chore due")[0]["data"]["tag"]
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": f"SHARED_HOUSE|{entry.entry_id}|done|{uid}"},
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()
    assert events[0].data["cover"] is True and events[0].data["completed_by"]["id"] == "jake"
    assert titled(noah, "Covered")[0]["message"] == "Jake did “Pet: food and water topped up” for you"
    assert any(c.data["message"] == "clear_notification" for c in noah)
    week = hass.states.get("sensor.home_noah_this_week")
    assert week.attributes["covered_by_others"] == 1
    assert hass.states.get("sensor.home_jake_tanya_this_week").attributes["covered_for_others"] == 1


async def test_snooze_delays_nudge(hass, setup, freezer) -> None:
    entry, jake, _ = setup
    await tick(hass, freezer, at(8, 9, 1))
    uid = titled(jake, "Chore due")[0]["data"]["tag"]
    freezer.move_to(at(8, 9, 40))
    hass.bus.async_fire("mobile_app_notification_action", {"action": f"SHARED_HOUSE|{entry.entry_id}|snooze|{uid}"})
    await hass.async_block_till_done()
    await tick(hass, freezer, at(8, 10, 2))
    assert not titled(jake, "Reminder")
    await tick(hass, freezer, at(8, 10, 41))
    assert titled(jake, "Reminder")


async def test_reassign_moves_item_and_is_not_a_cover(hass, setup, freezer) -> None:
    _, _, noah = setup
    await hass.services.async_call(DOMAIN, "reassign_chore", {"chore": "fridge", "to": "noah"}, blocking=True)
    await hass.async_block_till_done()
    assert (
        titled(noah, "Handed to you")[0]["message"]
        == "Jake & Tanya handed you “Clear old leftovers, wipe fridge shelves”"
    )
    items = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.home_noah_chores"}, blocking=True, return_response=True
    )
    assert "Clear old leftovers, wipe fridge shelves" in [i["summary"] for i in items["todo.home_noah_chores"]["items"]]
    await hass.services.async_call(DOMAIN, "complete_chore", {"chore": "fridge"}, blocking=True)
    assert hass.states.get("sensor.home_noah_this_week").attributes["covered_by_others"] == 0


async def test_missed_and_week_summary(hass, setup, freezer) -> None:
    _, jake, _ = setup
    summaries = async_capture_events(hass, EVENT_WEEK_SUMMARY)
    await tick(hass, freezer, at(9, 0, 0).replace(second=6))
    assert hass.states.get("sensor.home_jake_tanya_this_week").attributes["missed"] == 2
    await tick(hass, freezer, at(14, 0, 0).replace(second=6))
    assert summaries and summaries[0].data["units"]["parents"]["missed"] >= 2
    assert "Jake & Tanya:" in titled(jake, "Last week's chores")[0]["message"]


async def test_unknown_presence_does_not_block(hass, setup, freezer) -> None:
    _, _, noah = setup
    hass.states.async_set("person.noah", "unknown")
    await tick(hass, freezer, at(8, 18, 5))
    assert titled(noah, "Chore due")


async def test_week_briefing_lists_duties_and_records_got_it(hass, setup, freezer, hass_admin_user) -> None:
    entry, jake, _ = setup
    await tick(hass, freezer, at(14, 0, 1))
    await tick(hass, freezer, at(14, 7, 31))
    (brief,) = [c.data for c in jake if c.data["title"].startswith("This week: ")]
    assert "Keep on top of (no tick)" in brief["message"]
    assert [a["title"] for a in brief["data"]["actions"]] == ["Got it"]
    week = hass.states.get("sensor.home_jake_tanya_this_week")
    assert week.attributes["duties"] and week.attributes["acknowledged"] is None
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": brief["data"]["actions"][0]["action"]},
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_jake_tanya_this_week").attributes["acknowledged"]["by"] == "Jake"
    await tick(hass, freezer, at(15, 7, 31))
    assert len([c for c in jake if c.data["title"].startswith("This week: ")]) == 1


async def test_acknowledge_week_service(hass, setup, hass_admin_user) -> None:
    await hass.services.async_call(
        "shared_house", "acknowledge_week", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    assert hass.states.get("sensor.home_jake_tanya_this_week").attributes["acknowledged"]["by"] == "Jake"
    await hass.services.async_call("shared_house", "acknowledge_week", {"unit": "noah"}, blocking=True)
    assert hass.states.get("sensor.home_noah_this_week").attributes["acknowledged"]["by"] is None
