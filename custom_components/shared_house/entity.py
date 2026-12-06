"""Base entity and devices for Shared House."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from .const import DOMAIN
from .manager import HouseManager
from .model import SUB_GROUP, SUB_MEMBER
from .roster import Group, Unit


def house_device(manager: HouseManager) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, manager.entry.entry_id)},
        name=manager.entry.title,
        entry_type=DeviceEntryType.SERVICE,
    )


def _sub_ids(manager: HouseManager, kind: str) -> dict[str, str]:
    return {s.data.get("id"): sid for sid, s in manager.entry.subentries.items() if s.subentry_type == kind}


def unit_device(manager: HouseManager, unit: Unit) -> tuple[DeviceInfo, str | None]:
    """A unit's device: its list and tally, on the unit's first member's settings item."""
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{manager.entry.entry_id}_unit_{unit.id}")},
        name=unit.name,
        entry_type=DeviceEntryType.SERVICE,
    )
    return info, _sub_ids(manager, SUB_MEMBER).get(unit.members[0].id)


def member_device(manager: HouseManager, member_id: str) -> tuple[DeviceInfo | None, str | None]:
    """The first member of a unit shares the unit's device; others get their own."""
    unit = manager.house.unit_of(member_id)
    member = manager.house.member(member_id)
    if unit is None or member is None:
        return None, None
    if unit.members[0].id == member_id:
        return unit_device(manager, unit)
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{manager.entry.entry_id}_member_{member_id}")},
        name=member.name,
        entry_type=DeviceEntryType.SERVICE,
    )
    return info, _sub_ids(manager, SUB_MEMBER).get(member_id)


def group_device(manager: HouseManager, group: Group) -> tuple[DeviceInfo, str | None]:
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{manager.entry.entry_id}_group_{group.id}")},
        name=group.name,
        entry_type=DeviceEntryType.SERVICE,
    )
    return info, _sub_ids(manager, SUB_GROUP).get(group.id)


def member_subentry(manager: HouseManager, member_id: str) -> str | None:
    return _sub_ids(manager, SUB_MEMBER).get(member_id)


def add_by_subentry(add: AddConfigEntryEntitiesCallback, entities: Iterable[tuple[Entity, str | None]]) -> None:
    grouped: dict[str | None, list[Entity]] = defaultdict(list)
    for entity, sid in entities:
        grouped[sid].append(entity)
    for sid, batch in grouped.items():
        add(batch, config_subentry_id=sid)


class SharedHouseEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    domain: str

    def __init__(
        self, manager: HouseManager, key: str, device: DeviceInfo | None = None, object_id: str | None = None
    ) -> None:
        self.manager = manager
        self._attr_unique_id = f"{manager.entry.entry_id}_{key}"
        self._attr_device_info = device or house_device(manager)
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
