"""Chore list per household unit."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .roster import Unit


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(UnitChores(manager, u) for u in manager.house.units)


class UnitChores(SharedHouseEntity, TodoListEntity):
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    _attr_translation_key = "chores"

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_chores")
        self.house_unit = unit
        self._attr_translation_placeholders = {"unit": unit.name}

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
