"""Whether each member is in residence this roster week."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .roster import Member


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(InResidence(manager, m) for m in manager.house.members)


class InResidence(SharedHouseEntity, BinarySensorEntity):
    domain = "binary_sensor"

    def __init__(self, manager, member: Member) -> None:
        super().__init__(manager, f"{member.id}_in_residence", f"{member.name} home this week")
        self.member = member
        self._attr_translation_key = "in_residence"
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
