"""Whether each member is in residence this roster week."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity, add_by_subentry, member_device
from .roster import Member


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    add_by_subentry(
        async_add_entities, ((InResidence(manager, m), member_device(manager, m.id)[1]) for m in manager.house.members)
    )


class InResidence(SharedHouseEntity, BinarySensorEntity):
    domain = "binary_sensor"

    def __init__(self, manager, member: Member) -> None:
        unit = manager.house.unit_of(member.id)
        super().__init__(
            manager,
            f"{member.id}_in_residence",
            member_device(manager, member.id)[0],
            f"{member.name} home this week",
        )
        self.member = member
        alone = unit is not None and len(unit.members) == 1
        self._attr_translation_key = "home" if alone else "in_residence"
        self._attr_translation_placeholders = {"member": member.name}

    def _update_attrs(self) -> None:
        ws = self.manager.week_start
        house = self.manager.house
        self._attr_is_on = house.member_home(self.member, ws)
        self._attr_extra_state_attributes = {
            "week_start": ws.isoformat(),
            "home_next_week": house.member_home(self.member, ws + timedelta(weeks=1)),
            "unit": self.member.unit,
            "groups": self.manager.groups_of(self.member.unit),
            "duties": self.manager.house.duties_for(self.member.unit, self.manager.assignments),
        }
