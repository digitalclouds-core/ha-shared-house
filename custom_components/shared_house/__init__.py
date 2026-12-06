"""Shared House: chore roster for a household with part-time residents."""

from __future__ import annotations

from types import MappingProxyType

import probatio as vol
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ConfigEntryError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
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
from .model import subentries_from_v1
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


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version > 2:
        return False
    if entry.version == 1:
        opts = {**entry.data, **entry.options}
        for sub in subentries_from_v1(
            opts.get(CONF_MEMBERS, []),
            opts.get(CONF_GROUPS, DEFAULT_GROUPS),
            opts.get(CONF_CHANGEOVER, DEFAULT_CHANGEOVER),
        ):
            hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(sub["data"]), **{k: sub[k] for k in ("subentry_type", "title", "unique_id")}
                ),
            )
        options = {k: v for k, v in entry.options.items() if k in (CONF_WEEK_ANCHOR, CONF_REMINDERS)}
        hass.config_entries.async_update_entry(entry, options=options, version=2)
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
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SharedHouseConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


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

    hass.services.async_register(DOMAIN, SERVICE_COMPLETE_CHORE, complete_chore, COMPLETE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SWAP, swap, SWAP_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REASSIGN, reassign, REASSIGN_SCHEMA)
