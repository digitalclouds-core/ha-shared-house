"""Who holds each chore group this week."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .roster import Group


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(GroupAssignee(manager, g) for g in manager.house.groups)


class GroupAssignee(SharedHouseEntity, SensorEntity):
    _attr_translation_key = "assignee"

    def __init__(self, manager, group: Group) -> None:
        super().__init__(manager, f"group_{group.id}")
        self.group = group
        self._attr_translation_placeholders = {"group": group.name}

    def _update_attrs(self) -> None:
        member = self.manager.house.member(self.manager.assignments.get(self.group.id, ""))
        self._attr_native_value = member.name if member else None
        self._attr_extra_state_attributes = {
            "member_id": member.id if member else None,
            "person": member.person if member else None,
            "week_start": self.manager.week_start.isoformat(),
            "chores": [c.name for c in self.group.chores],
        }
