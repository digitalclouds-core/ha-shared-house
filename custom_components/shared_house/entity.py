"""Base entity and devices for Shared House."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

from .const import DOMAIN
from .manager import HouseManager


def house_device(manager: HouseManager) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, manager.entry.entry_id)},
        name=manager.entry.title,
        entry_type=DeviceEntryType.SERVICE,
    )


class SharedHouseEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    domain: str

    def __init__(self, manager: HouseManager, key: str, object_id: str | None = None) -> None:
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_{key}"
        self._attr_device_info = house_device(manager)
        if object_id:
            self.entity_id = f"{self.domain}.{slugify(manager.entry.title)}_{slugify(object_id)}"

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.manager.async_add_listener(self._handle_update))
        self._handle_update(write=False)

    def _handle_update(self, write: bool = True) -> None:
        self._update_attrs()
        if write:
            self.async_write_ha_state()

    def _update_attrs(self) -> None:
        raise NotImplementedError


__all__ = ["Callable"]
