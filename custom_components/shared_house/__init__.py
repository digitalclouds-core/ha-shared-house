"""Shared House: chore roster and paid house jobs for a household with part-time residents."""

from __future__ import annotations

from types import MappingProxyType

import probatio as vol
from homeassistant.config_entries import ConfigEntry, ConfigSubentry, ConfigSubentryData
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CHANGEOVER,
    CONF_GROUPS,
    CONF_MEMBERS,
    CONF_REMINDERS,
    CONF_WEEK_ANCHOR,
    DEFAULT_CHANGEOVER,
    DEFAULT_GROUPS,
    DOMAIN,
    SERVICE_COMPLETE_CHORE,
    SERVICE_REASSIGN,
    SERVICE_SWAP,
)
from .manager import HouseManager
from .model import fold_v2, group_subentry, subentries_from_v1, subentry_title
from .roster import RosterError

PLATFORMS = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR, Platform.TODO]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SharedHouseConfigEntry = ConfigEntry[HouseManager]

COMPLETE_SCHEMA = vol.Schema(
    {
        vol.Required("chore"): cv.string,
        vol.Optional("unit"): cv.string,
        vol.Optional("config_entry_id"): cv.string,
    }
)
SWAP_SCHEMA = vol.Schema(
    {
        vol.Required("unit_a"): cv.string,
        vol.Required("unit_b"): cv.string,
        vol.Optional("config_entry_id"): cv.string,
    }
)

JOB_SCHEMA = vol.Schema(
    {
        vol.Required("job"): cv.string,
        vol.Optional("member"): cv.string,
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("hours"): vol.All(vol.Coerce(float), vol.Range(min=0.01, max=100)),
        vol.Optional("reason"): cv.string,
        vol.Optional("config_entry_id"): cv.string,
    }
)
ACK_SCHEMA = vol.Schema({vol.Optional("unit"): cv.string, vol.Optional("config_entry_id"): cv.string})
CREDIT_SCHEMA = vol.Schema(
    {
        vol.Required("member"): cv.string,
        vol.Required("amount"): vol.Coerce(float),
        vol.Required("note"): cv.string,
        vol.Optional("config_entry_id"): cv.string,
    }
)

REASSIGN_SCHEMA = vol.Schema(
    {
        vol.Required("chore"): cv.string,
        vol.Required("to"): cv.string,
        vol.Optional("unit"): cv.string,
        vol.Optional("config_entry_id"): cv.string,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    _register_services(hass)
    return True


def _add(hass: HomeAssistant, entry: ConfigEntry, sub: ConfigSubentryData) -> None:
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(sub["data"]),
            subentry_type=sub["subentry_type"],
            title=sub["title"],
            unique_id=sub["unique_id"],
        ),
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version > 4:
        return False
    if entry.version == 1:
        opts = {**entry.data, **entry.options}
        for sub in subentries_from_v1(
            opts.get(CONF_MEMBERS, []),
            opts.get(CONF_GROUPS, DEFAULT_GROUPS),
            opts.get(CONF_CHANGEOVER, DEFAULT_CHANGEOVER),
        ):
            _add(hass, entry, sub)
        options = {k: v for k, v in entry.options.items() if k in (CONF_WEEK_ANCHOR, CONF_REMINDERS)}
        hass.config_entries.async_update_entry(entry, options=options, version=4)
    elif entry.version == 2:
        updates, chores = fold_v2((sid, s.subentry_type, s.data) for sid, s in entry.subentries.items())
        for sid in chores:
            hass.config_entries.async_remove_subentry(entry, sid)
        changeover = updates.pop("")
        for sid, data in updates.items():
            hass.config_entries.async_update_subentry(entry, entry.subentries[sid], data=data)
        _add(hass, entry, group_subentry(changeover))
        hass.config_entries.async_update_entry(entry, version=3)
    if entry.version == 3:
        for sub in list(entry.subentries.values()):
            hass.config_entries.async_update_subentry(entry, sub, title=subentry_title(sub.subentry_type, sub.data))
        hass.config_entries.async_update_entry(entry, version=4)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SharedHouseConfigEntry) -> bool:
    try:
        manager = HouseManager(hass, entry)
    except RosterError as err:
        raise ConfigEntryError(str(err)) from err
    await manager.async_setup()
    entry.runtime_data = manager
    entry.async_on_unload(entry.add_update_listener(_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _prune_devices(hass, entry)
    return True


def _prune_devices(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Everything now lives on the one house device; drop the older per-unit and per-group ones."""
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if (DOMAIN, entry.entry_id) not in device.identifiers:
            registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SharedHouseConfigEntry) -> bool:
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_flush()
    return unloaded


async def _reload(hass: HomeAssistant, entry: SharedHouseConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _managers(hass: HomeAssistant, entry_id: str | None) -> list[HouseManager]:
    entries = [e for e in hass.config_entries.async_loaded_entries(DOMAIN) if entry_id in (None, e.entry_id)]
    if not entries:
        raise ServiceValidationError("No loaded Shared House matches")
    return [e.runtime_data for e in entries]


@callback
def _register_services(hass: HomeAssistant) -> None:
    async def complete_chore(call: ServiceCall) -> None:
        chore, who = call.data["chore"], call.data.get("unit")
        for manager in _managers(hass, call.data.get("config_entry_id")):
            candidates = manager.open_items(chore)
            if who:
                unit = manager.house.unit_of(who)
                candidates = [c for c in candidates if unit and c.unit_id == unit.id]
            if candidates:
                first = min(candidates, key=lambda c: manager.due_datetime(c.spec))
                manager.async_set_done(first.unit_id, first.spec.uid, True, call.context)
                return
        raise ServiceValidationError(f"No open '{chore}' chore today")

    async def swap(call: ServiceCall) -> None:
        a, b = call.data["unit_a"], call.data["unit_b"]
        for manager in _managers(hass, call.data.get("config_entry_id")):
            ua, ub = manager.house.unit_of(a), manager.house.unit_of(b)
            if ua and ub and ua != ub:
                manager.async_swap(ua.id, ub.id)
                return
        raise ServiceValidationError(f"'{a}' and '{b}' must be two different members or units")

    async def reassign(call: ServiceCall) -> None:
        chore, to, frm = call.data["chore"], call.data["to"], call.data.get("unit")
        for manager in _managers(hass, call.data.get("config_entry_id")):
            target = manager.house.unit_of(to)
            if target is None:
                continue
            candidates = [c for c in manager.open_items(chore) if c.unit_id != target.id]
            if frm:
                source = manager.house.unit_of(frm)
                candidates = [c for c in candidates if source and c.unit_id == source.id]
            if candidates:
                first = min(candidates, key=lambda c: manager.due_datetime(c.spec))
                manager.async_reassign(first.unit_id, first.spec.uid, target.id)
                return
        raise ServiceValidationError(f"No open '{chore}' chore to hand to '{to}'")

    def _job_manager(call: ServiceCall) -> HouseManager:
        for manager in _managers(hass, call.data.get("config_entry_id")):
            if call.data.get("job", "") in manager.jobs.jobs or "job" not in call.data:
                return manager
        raise ServiceValidationError(f"No job '{call.data.get('job')}'")

    def _who(manager: HouseManager, call: ServiceCall) -> str | None:
        return call.data.get("member") or manager.member_for_user(call.context.user_id)

    async def job_action(call: ServiceCall) -> None:
        manager, job = _job_manager(call), call.data["job"]
        board, who = manager.jobs, _who(manager, call)
        match call.service:
            case "claim_job":
                board.claim(job, who)
            case "release_job":
                board.release(job, [who] if who else list(board.state(job)["claimants"]))
            case "complete_job":
                board.submit(job, who or next(iter(board.state(job)["claimants"]), None), call.data.get("hours"))
            case "log_hours":
                board.log_hours(job, who, call.data["hours"])
            case "approve_job":
                board.approve(job, manager.member_for_user(call.context.user_id), call.data.get("amount"))
            case "reopen_job":
                board.reopen(job, manager.member_for_user(call.context.user_id))
            case "reject_job":
                board.reject(job, manager.member_for_user(call.context.user_id), call.data.get("reason"))

    async def adjust_credit(call: ServiceCall) -> None:
        manager = _job_manager(call)
        manager.jobs.adjust(
            call.data["member"], call.data["amount"], call.data["note"], manager.member_for_user(call.context.user_id)
        )

    for name in ("claim_job", "release_job", "complete_job", "log_hours", "approve_job", "reject_job", "reopen_job"):
        hass.services.async_register(DOMAIN, name, job_action, JOB_SCHEMA)
    hass.services.async_register(DOMAIN, "adjust_credit", adjust_credit, CREDIT_SCHEMA)

    async def acknowledge_week(call: ServiceCall) -> None:
        for manager in _managers(hass, call.data.get("config_entry_id")):
            who = call.data.get("unit") or manager.member_for_user(call.context.user_id)
            unit = manager.house.unit(who or "") or manager.house.unit_of(who or "")
            if unit is None:
                raise ServiceValidationError("Pick a unit, or run this as a house member")
            manager.async_acknowledge(unit.id, call.context)

    hass.services.async_register(DOMAIN, "acknowledge_week", acknowledge_week, ACK_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_COMPLETE_CHORE, complete_chore, COMPLETE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SWAP, swap, SWAP_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REASSIGN, reassign, REASSIGN_SCHEMA)
