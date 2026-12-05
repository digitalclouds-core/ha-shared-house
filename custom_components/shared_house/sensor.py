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
        self.chore_group = group
        self._attr_translation_placeholders = {"group": group.name}

    def _update_attrs(self) -> None:
        unit = self.manager.house.unit(self.manager.assignments.get(self.chore_group.id, ""))
        self._attr_native_value = unit.name if unit else None
        self._attr_extra_state_attributes = {
            "unit_id": unit.id if unit else None,
            "persons": [m.person for m in unit.members if m.person and m.notify] if unit else [],
            "week_start": self.manager.week_start.isoformat(),
            "chores": [c.name for c in self.chore_group.chores],
        }
