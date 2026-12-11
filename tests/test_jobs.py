from datetime import date, datetime

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.shared_house.const import DOMAIN
from custom_components.shared_house.jobs import Job, parse_amount, parse_job, split
from custom_components.shared_house.model import subentries_from_v1
from custom_components.shared_house.roster import RosterError

from .fixtures import CHANGEOVER, GROUPS

TZ = "Australia/Brisbane"
MEMBERS = [
    {"name": "Jake", "person": "person.jake", "unit": "parents", "notify_target": "notify.mobile_app_jake"},
    {"name": "Tanya", "person": "person.tanya", "unit": "parents", "notify": False},
    {"name": "Noah", "person": "person.noah", "notify_target": "notify.mobile_app_noah"},
    {"name": "Lucas", "person": "person.lucas", "notify_target": "notify.mobile_app_lucas"},
]
JOBS = [
    {"name": "Clean the gutters", "pricing": "fixed", "value": 60, "done": "Gutters clear, downpipes flowing"},
    {"name": "Mow", "pricing": "hourly", "hours": 1.5, "repeat": "after", "interval": 14, "period": "days"},
    {"name": "Chainsaw the dead tree", "value": 150, "eligible": ["parents", "lucas"]},
    {"name": "Wash the bins", "value": 10},
]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=dt_util.get_time_zone(TZ))


# --- pure logic ----------------------------------------------------------


def test_every_monthly_clamps_and_waits_for_next():
    job = Job("j", "J", value=1, repeat="every", interval=1, period="months", start=date(2026, 1, 31))
    assert job.next_open(date(2026, 3, 5), None, None) == date(2026, 2, 28)
    assert job.next_open(date(2026, 3, 5), date(2026, 2, 28), None) == date(2026, 3, 31)


def test_after_counts_from_last_done_and_once_opens_once():
    mow = Job("m", "M", value=1, repeat="after", interval=14, period="days")
    assert mow.next_open(date(2026, 12, 8), None, None) == date(2026, 12, 8)
    assert mow.next_open(date(2026, 12, 8), date(2026, 12, 1), date(2026, 12, 3)) == date(2026, 12, 17)
    once = Job("o", "O", value=1, deadline=date(2026, 12, 20))
    assert once.next_open(date(2026, 12, 8), None, None) == date(2026, 12, 8)
    assert once.next_open(date(2026, 12, 9), date(2026, 12, 8), None) is None
    assert once.due(date(2026, 12, 8)) == date(2026, 12, 20)


def test_money_helpers():
    assert split(10, 3) == [3.34, 3.33, 3.33]
    assert parse_amount("2.5h", 30) == 75
    assert parse_amount("$40", 30) == 40
    with pytest.raises(RosterError):
        parse_amount("lots", 30)
    with pytest.raises(RosterError):
        parse_job({"name": "Free", "pricing": "fixed"})


# --- integration ---------------------------------------------------------


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def house(hass: HomeAssistant, freezer: FrozenDateTimeFactory, hass_admin_user):
    await hass.config.async_set_time_zone(TZ)
    freezer.move_to(at(8, 8, 0))
    users = {"jake": hass_admin_user}
    for name in ("noah", "lucas"):
        users[name] = await hass.auth.async_create_user(name.title(), group_ids=["system-users"])
    for name, user in users.items():
        hass.states.async_set(f"person.{name}", "home", {"user_id": user.id})
    phones = {n: async_mock_service(hass, "notify", f"mobile_app_{n}") for n in ("jake", "noah", "lucas")}
    subs = subentries_from_v1(MEMBERS, GROUPS, CHANGEOVER) + [
        {"subentry_type": "job", "title": j["name"], "unique_id": j["name"], "data": j} for j in JOBS
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        version=4,
        data={"week_anchor": "2026-12-07"},
        options={
            "jobs": {
                "rate": 30,
                "auto_approve_below": 15,
                "no_credit": ["parents"],
                "chores_first": True,
                "announce": "all",
            }
        },
        subentries_data=subs,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await move(hass, freezer, at(8, 8, 6))
    return entry, users, phones


def ctx(user) -> Context:
    return Context(user_id=user.id)


async def tick_todo(hass, entity, uid, user, status="completed"):
    await hass.services.async_call(
        TODO_DOMAIN,
        "update_item",
        {"item": uid, "status": status},
        target={"entity_id": entity},
        blocking=True,
        context=ctx(user),
    )


def titled(calls, prefix):
    return [c.data for c in calls if c.data.get("title", "").startswith(prefix)]


async def items(hass, entity):
    result = await hass.services.async_call(
        TODO_DOMAIN, "get_items", target={"entity_id": entity}, blocking=True, return_response=True
    )
    return result[entity]["items"]


async def test_claim_finish_and_approve_earns_credit(hass, house):
    entry, users, phones = house
    events = async_capture_events(hass, f"{DOMAIN}_job")
    assert titled(phones["noah"], "3 new jobs") and not titled(phones["jake"], "3 new jobs")
    board = [i["summary"] for i in await items(hass, "todo.home_job_board")]
    assert "Clean the gutters · $60" in board and "Mow · ≈$45" in board

    await tick_todo(hass, "todo.home_job_board", "clean_the_gutters", users["noah"])
    assert [i["summary"] for i in await items(hass, "todo.home_noah_jobs")] == ["Clean the gutters · $60"]
    gutters = next(i for i in await items(hass, "todo.home_job_board") if i["uid"] == "clean_the_gutters")
    assert gutters["description"].startswith("Noah on it")

    await tick_todo(hass, "todo.home_noah_jobs", "clean_the_gutters", users["noah"])
    (ask,) = titled(phones["jake"], "Approve: Clean the gutters")
    assert [a["title"] for a in ask["data"]["actions"]] == ["Approve", "Adjust", "Not yet"]
    assert [i["uid"] for i in await items(hass, "todo.home_job_approvals")] == ["clean_the_gutters"]

    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": ask["data"]["actions"][0]["action"]}, context=ctx(users["jake"])
    )
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.home_noah_credit").state) == 60
    assert titled(phones["noah"], "Job approved")
    assert not await items(hass, "todo.home_job_approvals")
    assert "clean_the_gutters" not in [i["uid"] for i in await items(hass, "todo.home_job_board")]
    assert [e.data["type"] for e in events if e.data["job"] == "clean_the_gutters"] == [
        "claimed",
        "submitted",
        "approved",
    ]


def reply(hass, data, user, text=None):
    action = data["data"]["actions"][-1 if text is None else 0]["action"]
    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": action} | ({"reply_text": text} if text else {}), context=ctx(user)
    )


async def test_shared_hourly_job_pays_logged_hours(hass, house):
    _, users, phones = house
    await tick_todo(hass, "todo.home_job_board", "mow", users["noah"])
    await tick_todo(hass, "todo.home_job_board", "mow", users["lucas"])
    assert titled(phones["noah"], "Job shared")
    await tick_todo(hass, "todo.home_lucas_jobs", "mow", users["lucas"])
    (noah_ask,) = titled(phones["noah"], "How long did it take?")
    (lucas_ask,) = titled(phones["lucas"], "How long did it take?")
    assert (await items(hass, "todo.home_lucas_jobs"))[0]["summary"].startswith("⏳ Mow")

    reply(hass, noah_ask, users["noah"], "1")
    await hass.async_block_till_done()
    assert not titled(phones["jake"], "Approve: Mow")
    reply(hass, lucas_ask, users["lucas"], "2h")
    await hass.async_block_till_done()
    (ask,) = titled(phones["jake"], "Approve: Mow")
    assert "$90" in ask["message"] and "⚠️ 3h logged (estimate 1.5h)" in ask["message"]
    assert "Noah $30, Lucas $60" in ask["message"]
    (pending,) = await items(hass, "todo.home_job_approvals")
    assert pending["summary"] == "Mow · $90"

    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": ask["data"]["actions"][1]["action"], "reply_text": "2.5h"},
        context=ctx(users["jake"]),
    )
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.home_noah_credit").state) == 25
    assert float(hass.states.get("sensor.home_lucas_credit").state) == 50


async def test_unanswered_hours_fall_back_to_estimate(hass, house, freezer):
    _, users, phones = house
    await tick_todo(hass, "todo.home_job_board", "mow", users["noah"])
    await tick_todo(hass, "todo.home_noah_jobs", "mow", users["noah"])
    (ask,) = titled(phones["noah"], "How long did it take?")
    reply(hass, ask, users["noah"], "ages")
    await hass.async_block_till_done()
    assert titled(phones["noah"], "Couldn't do that")
    assert len(titled(phones["noah"], "How long did it take?")) == 2
    await move(hass, freezer, at(8, 11, 10))
    (approve,) = titled(phones["jake"], "Approve: Mow")
    assert "1.5h logged (estimate 1.5h)" in approve["message"] and "⚠️" not in approve["message"]


async def test_rules_eligibility_chores_first_and_approver(hass, house, freezer):
    _, users, _ = house
    with pytest.raises(ServiceValidationError, match="Jake & Tanya, Lucas only"):
        await tick_todo(hass, "todo.home_job_board", "chainsaw_the_dead_tree", users["noah"])
    await tick_todo(hass, "todo.home_job_board", "chainsaw_the_dead_tree", users["lucas"])
    await tick_todo(hass, "todo.home_lucas_jobs", "chainsaw_the_dead_tree", users["lucas"])
    with pytest.raises(ServiceValidationError, match="Only Jake"):
        await tick_todo(hass, "todo.home_job_approvals", "chainsaw_the_dead_tree", users["lucas"])

    manager = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    unit = next(u for u in ("noah", "lucas") if manager.items.get(u))
    manager._data["overdue"][manager.items[unit][0].uid] = "x"
    with pytest.raises(ServiceValidationError, match="Chores first"):
        await tick_todo(hass, "todo.home_job_board", "clean_the_gutters", users[unit])


async def test_small_jobs_auto_approve_and_parents_save(hass, house):
    _, users, phones = house
    await tick_todo(hass, "todo.home_job_board", "wash_the_bins", users["lucas"])
    await tick_todo(hass, "todo.home_lucas_jobs", "wash_the_bins", users["lucas"])
    assert float(hass.states.get("sensor.home_lucas_credit").state) == 10
    assert not titled(phones["jake"], "Approve:")

    await hass.services.async_call(
        DOMAIN, "complete_job", {"job": "clean_the_gutters"}, blocking=True, context=ctx(users["jake"])
    )
    assert float(hass.states.get("sensor.home_jobs_saved").state) == 60
    assert hass.states.get("sensor.home_jake_credit") is None


async def move(hass, freezer, moment):
    freezer.move_to(moment)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_claims_expire_and_repeat_jobs_come_back(hass, house, freezer):
    _, users, phones = house
    await tick_todo(hass, "todo.home_job_board", "mow", users["noah"])
    for day in (9, 10, 11):
        await move(hass, freezer, at(day, 0, 0).replace(second=5))
    await move(hass, freezer, at(11, 8, 10))
    assert titled(phones["noah"], "Job released")
    assert not await items(hass, "todo.home_noah_jobs")

    await hass.services.async_call(
        DOMAIN, "complete_job", {"job": "mow", "hours": 1.5}, blocking=True, context=ctx(users["jake"])
    )
    assert "mow" not in [i["uid"] for i in await items(hass, "todo.home_job_board")]
    await move(hass, freezer, at(24, 0, 0).replace(second=5))
    assert "mow" not in [i["uid"] for i in await items(hass, "todo.home_job_board")]
    await move(hass, freezer, at(25, 0, 0).replace(second=5))
    assert "mow" in [i["uid"] for i in await items(hass, "todo.home_job_board")]


async def test_adjust_credit_service(hass, house):
    _, users, _ = house
    await hass.services.async_call(
        DOMAIN,
        "adjust_credit",
        {"member": "noah", "amount": -5, "note": "Broke a pot"},
        blocking=True,
        context=ctx(users["jake"]),
    )
    state = hass.states.get("sensor.home_noah_credit")
    assert float(state.state) == -5 and state.attributes["recent"][0]["note"] == "Broke a pot"


async def test_urgent_jobs_lead_the_board_and_alert(hass, house, freezer):
    entry, _, phones = house
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={
                "id": "burst_pipe",
                "name": "Fix the dripping tap",
                "value": 40,
                "priority": "urgent",
                "category": "repair",
            },
            subentry_type="job",
            title="Job · Fix the dripping tap",
            unique_id="burst_pipe",
        ),
    )
    await hass.async_block_till_done()
    assert not titled(phones["noah"], "Urgent job")
    await move(hass, freezer, at(8, 8, 12))
    board = await items(hass, "todo.home_job_board")
    assert board[0]["summary"] == "🔴 Fix the dripping tap · $40" and "Repair" in board[0]["description"]
    (alert,) = titled(phones["noah"], "Urgent job: $40")
    assert alert["data"]["push"] == {"interruption-level": "time-sensitive"}


async def test_job_and_settings_forms(hass, house):
    entry, _, _ = house
    result = await hass.config_entries.subentries.async_init((entry.entry_id, "job"), context={"source": "user"})
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {
            "name": "Paint the deck",
            "category": "improvement",
            "priority": "low",
            "pricing": "hourly",
            "hours": 6,
            "eligible": ["lucas"],
        },
    )
    assert result["step_id"] == "schedule"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"repeat": "once", "interval": 1, "period": "months", "deadline": "2027-01-31"}
    )
    assert result["type"] == "create_entry" and result["title"] == "Job · Paint the deck"
    await hass.async_block_till_done()
    deck = next(i for i in await items(hass, "todo.home_job_board") if i["uid"] == "paint_the_deck")
    assert deck["summary"] == "Paint the deck · ≈$180" and deck["due"] == "2027-01-31"

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "jobs"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "rate": 35,
            "auto_approve_below": 0,
            "approver": "jake",
            "claim_days": 5,
            "chores_first": False,
            "no_credit": ["parents"],
        },
    )
    await hass.async_block_till_done()
    deck = next(i for i in await items(hass, "todo.home_job_board") if i["uid"] == "paint_the_deck")
    assert deck["summary"] == "Paint the deck · ≈$210"


async def test_jobs_opening_at_midnight_wait_for_morning(hass, house, freezer):
    entry, users, phones = house
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={"id": "hedge", "name": "Trim the hedge", "value": 30, "start": "2026-12-09"},
            subentry_type="job",
            title="Job · Trim the hedge",
            unique_id="hedge",
        ),
    )
    await hass.async_block_till_done()
    await move(hass, freezer, at(9, 0, 0).replace(second=5))
    await move(hass, freezer, at(9, 0, 10))
    assert "hedge" in [i["uid"] for i in await items(hass, "todo.home_job_board")]
    assert not titled(phones["noah"], "New job")
    await move(hass, freezer, at(9, 7, 0))
    assert titled(phones["noah"], "New job: $30")


async def test_pull_by_default_only_urgent_jobs_alert(hass, house, freezer):
    entry, _, phones = house
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "jobs": {**entry.options["jobs"], "announce": "urgent"}}
    )
    await hass.async_block_till_done()
    for job_id, priority in (("quiet_one", "normal"), ("loud_one", "urgent")):
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(
                data={"id": job_id, "name": job_id.replace("_", " ").title(), "value": 20, "priority": priority},
                subentry_type="job",
                title=f"Job · {job_id}",
                unique_id=job_id,
            ),
        )
        await hass.async_block_till_done()
    await move(hass, freezer, at(8, 8, 20))
    assert [c["message"] for c in titled(phones["noah"], "Urgent job")] == ["Loud One"]
    assert not titled(phones["noah"], "New job")


async def test_ticking_your_own_claim_again_lets_it_go(hass, house):
    _, users, _ = house
    await tick_todo(hass, "todo.home_job_board", "mow", users["noah"])
    await tick_todo(hass, "todo.home_job_board", "mow", users["lucas"])
    await tick_todo(hass, "todo.home_job_board", "mow", users["noah"])
    mow = next(i for i in await items(hass, "todo.home_job_board") if i["uid"] == "mow")
    assert mow["description"].startswith("Lucas on it")
    assert not await items(hass, "todo.home_noah_jobs")
    await tick_todo(hass, "todo.home_job_board", "mow", users["lucas"])
    mow = next(i for i in await items(hass, "todo.home_job_board") if i["uid"] == "mow")
    assert "on it" not in mow.get("description", "")


async def test_reopen_undoes_a_sign_off(hass, house):
    _, users, _ = house
    await tick_todo(hass, "todo.home_job_board", "wash_the_bins", users["lucas"])
    await tick_todo(hass, "todo.home_lucas_jobs", "wash_the_bins", users["lucas"])
    assert float(hass.states.get("sensor.home_lucas_credit").state) == 10
    with pytest.raises(ServiceValidationError, match="Only Jake"):
        await hass.services.async_call(
            DOMAIN, "reopen_job", {"job": "wash_the_bins"}, blocking=True, context=ctx(users["lucas"])
        )
    await hass.services.async_call(
        DOMAIN, "reopen_job", {"job": "wash_the_bins"}, blocking=True, context=ctx(users["jake"])
    )
    assert float(hass.states.get("sensor.home_lucas_credit").state) == 0
    assert "wash_the_bins" in [i["uid"] for i in await items(hass, "todo.home_job_board")]
    with pytest.raises(ServiceValidationError, match="still on the board"):
        await hass.services.async_call(
            DOMAIN, "reopen_job", {"job": "wash_the_bins"}, blocking=True, context=ctx(users["jake"])
        )

    await hass.services.async_call(
        DOMAIN, "complete_job", {"job": "clean_the_gutters"}, blocking=True, context=ctx(users["jake"])
    )
    assert float(hass.states.get("sensor.home_jobs_saved").state) == 60
    await hass.services.async_call(
        DOMAIN, "reopen_job", {"job": "clean_the_gutters"}, blocking=True, context=ctx(users["jake"])
    )
    assert float(hass.states.get("sensor.home_jobs_saved").state) == 0
