"""Who holds each chore group, each unit's week, and job credit."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .roster import Group, Member, Unit


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            *(GroupAssignee(manager, g) for g in manager.house.groups),
            *(UnitWeek(manager, u) for u in manager.house.units),
            *(MemberCredit(manager, m) for m in manager.house.members if manager.jobs.earns(m.id)),
            JobsSaved(manager),
        ]
    )


class GroupAssignee(SharedHouseEntity, SensorEntity):
    domain = "sensor"

    def __init__(self, manager, group: Group) -> None:
        super().__init__(manager, f"group_{group.id}", group.name)
        self._attr_name = group.name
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

    domain = "sensor"
    _attr_native_unit_of_measurement = "chores"

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_week", f"{unit.name} this week")
        self._attr_name = f"{unit.name} this week"
        self.house_unit = unit

    def _update_attrs(self) -> None:
        tally = self.manager.tallies(self.manager.week_start)[self.house_unit.id]
        self._attr_native_value = tally["done"]
        self._attr_extra_state_attributes = (
            tally
            | {
                "open": sum(not self.manager.is_done(s.uid) for s in self.manager.items.get(self.house_unit.id, [])),
                "week_start": self.manager.week_start.isoformat(),
            }
            | self.manager.briefing(self.house_unit.id)
        )


class _Money(SharedHouseEntity, SensorEntity):
    domain = "sensor"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    @property
    def native_unit_of_measurement(self) -> str:
        return self.hass.config.currency


class MemberCredit(_Money):
    """Job credit a member has earned, less adjustments."""

    def __init__(self, manager, member: Member) -> None:
        super().__init__(manager, f"{member.id}_credit", f"{member.name} credit")
        self._attr_name = f"{member.name} credit"
        self.member = member

    def _update_attrs(self) -> None:
        board = self.manager.jobs
        unit = self.manager.house.unit_of(self.member.id)
        self._attr_native_value = board.balance(self.member.id)
        self._attr_extra_state_attributes = {
            "unit_total": round(sum(board.balance(m.id) for m in unit.members), 2) if unit else None,
            "recent": board.recent(self.member.id),
        }


class JobsSaved(_Money):
    """What jobs done by the non-earning units would have cost to pay for."""

    def __init__(self, manager) -> None:
        super().__init__(manager, "jobs_saved", "jobs saved")
        self._attr_name = "Jobs saved"

    def _update_attrs(self) -> None:
        self._attr_native_value = self.manager.jobs.saved()
