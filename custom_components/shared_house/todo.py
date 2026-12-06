"""Chore list per household unit."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity, add_by_subentry, unit_device
from .roster import Unit


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    add_by_subentry(
        async_add_entities, ((UnitChores(manager, u), unit_device(manager, u)[1]) for u in manager.house.units)
    )


class UnitChores(SharedHouseEntity, TodoListEntity):
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    _attr_name = None
    domain = "todo"

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_chores", unit_device(manager, unit)[0], f"{unit.name} chores")
        self.house_unit = unit

    def _update_attrs(self) -> None:
        items = []
        for spec in self.manager.items.get(self.house_unit.id, []):
            done = self.manager.completion(spec.uid)
            by = self.manager.house.member(done["by"]) if done and done.get("by") else None
            items.append(
                TodoItem(
                    summary=spec.summary,
                    uid=spec.uid,
                    status=TodoItemStatus.COMPLETED if done else TodoItemStatus.NEEDS_ACTION,
                    due=self.manager.due_datetime(spec) if spec.due_time else spec.due_date,
                    description=" · ".join(
                        filter(
                            None,
                            [
                                self.manager.group_name(spec.group_id),
                                spec.description,
                                f"done by {by.name}" if by and len(self.house_unit.members) > 1 else None,
                            ],
                        )
                    ),
                    completed=datetime.fromisoformat(done["at"]) if done else None,
                )
            )
        self._attr_todo_items = items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid and item.status:
            self.manager.async_set_done(
                self.house_unit.id, item.uid, item.status == TodoItemStatus.COMPLETED, self._context
            )
