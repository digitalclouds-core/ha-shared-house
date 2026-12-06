"""Who holds each chore group this week."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity, add_by_subentry, group_device, unit_device
from .roster import Group, Unit


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    add_by_subentry(
        async_add_entities,
        [
            *((GroupAssignee(manager, g), group_device(manager, g)[1]) for g in manager.house.groups),
            *((UnitWeek(manager, u), unit_device(manager, u)[1]) for u in manager.house.units),
        ],
    )


class GroupAssignee(SharedHouseEntity, SensorEntity):
    _attr_name = None
    domain = "sensor"

    def __init__(self, manager, group: Group) -> None:
        super().__init__(manager, f"group_{group.id}", group_device(manager, group)[0], group.name)
        self.chore_group = group

    def _update_attrs(self) -> None:
        unit = self.manager.house.unit(self.manager.assignments.get(self.chore_group.id, ""))
        self._attr_native_value = unit.name if unit else None
        self._attr_extra_state_attributes = {
            "unit_id": unit.id if unit else None,
            "persons": [m.person for m in unit.members if m.person and m.notify] if unit else [],
            "week_start": self.manager.week_start.isoformat(),
            "chores": [c.name for c in self.chore_group.chores],
        }


class UnitWeek(SharedHouseEntity, SensorEntity):
    """Chores a unit has done this roster week, with misses and covers."""

    _attr_translation_key = "unit_week"
    domain = "sensor"
    _attr_native_unit_of_measurement = "chores"

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_week", unit_device(manager, unit)[0], f"{unit.name} this week")
        self.house_unit = unit

    def _update_attrs(self) -> None:
        tally = self.manager.tallies(self.manager.week_start)[self.house_unit.id]
        self._attr_native_value = tally["done"]
        self._attr_extra_state_attributes = tally | {
            "open": sum(not self.manager.is_done(s.uid) for s in self.manager.items.get(self.house_unit.id, [])),
            "week_start": self.manager.week_start.isoformat(),
        }
