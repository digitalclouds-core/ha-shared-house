"""Per-member chore lists."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .roster import Member


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(MemberChores(manager, m) for m in manager.house.members)


class MemberChores(SharedHouseEntity, TodoListEntity):
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    _attr_translation_key = "chores"

    def __init__(self, manager, member: Member) -> None:
        super().__init__(manager, f"{member.id}_chores")
        self.member = member
        self._attr_translation_placeholders = {"member": member.name}

    def _update_attrs(self) -> None:
        items = []
        for spec in self.manager.items.get(self.member.id, []):
            done = self.manager.completion(spec.uid)
            items.append(
                TodoItem(
                    summary=spec.summary,
                    uid=spec.uid,
                    status=TodoItemStatus.COMPLETED if done else TodoItemStatus.NEEDS_ACTION,
                    due=self.manager.due_datetime(spec) if spec.due_time else spec.due_date,
                    description=" · ".join(filter(None, [self.manager.group_name(spec.group_id), spec.description])),
                    completed=datetime.fromisoformat(done["at"]) if done else None,
                )
            )
        self._attr_todo_items = items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid and item.status:
            self.manager.async_set_done(
                self.member.id, item.uid, item.status == TodoItemStatus.COMPLETED, self._context
            )
