"""Chore list per household unit, plus the job board, each unit's jobs and approvals."""

from __future__ import annotations

from datetime import date, datetime

from homeassistant.components.todo import TodoItem, TodoItemStatus, TodoListEntity, TodoListEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SharedHouseConfigEntry
from .entity import SharedHouseEntity
from .job_board import BoardItem, money
from .roster import Unit


async def async_setup_entry(
    hass: HomeAssistant, entry: SharedHouseConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [
            *(UnitChores(manager, u) for u in manager.house.units),
            JobBoardList(manager),
            *(UnitJobs(manager, u) for u in manager.house.units),
            JobApprovals(manager),
        ]
    )


class UnitChores(SharedHouseEntity, TodoListEntity):
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM
    domain = "todo"

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_chores", f"{unit.name} chores")
        self._attr_name = unit.name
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


def _due(item: BoardItem) -> date | None:
    return date.fromisoformat(item.state["due"]) if item.state.get("due") else None


class _Jobs(SharedHouseEntity, TodoListEntity):
    domain = "todo"
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM | TodoListEntityFeature.DELETE_TODO_ITEM

    @property
    def board(self):
        return self.manager.jobs

    def _me(self) -> str | None:
        return self.manager.member_for_user(self._context.user_id if self._context else None)

    def _item(self, item: BoardItem, summary: str, *notes: str | None) -> TodoItem:
        return TodoItem(
            summary=summary,
            uid=item.job.id,
            status=TodoItemStatus.NEEDS_ACTION,
            due=_due(item),
            description=" · ".join(n for n in notes if n),
        )

    @staticmethod
    def _title(item: BoardItem) -> str:
        value = ("≈" if item.job.pricing == "hourly" else "") + money(item.price)
        return ("🔴 " if item.job.priority == "urgent" else "") + f"{item.job.name} · {value}"

    @staticmethod
    def _tags(item: BoardItem) -> str:
        return " · ".join(
            t for t in (item.job.category.title(), "Low priority" if item.job.priority == "low" else None) if t
        )

    def _hourly(self, item: BoardItem) -> str | None:
        if item.job.pricing != "hourly":
            return None
        return f"Estimate {item.job.hours:g}h at {money(self.board.settings.rate)}/h, paid on hours logged"


class JobBoardList(_Jobs):
    """Jobs up for grabs. Tick to claim (or join); tick your own claim again to let it go."""

    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM

    def __init__(self, manager) -> None:
        super().__init__(manager, "job_board", "job board")
        self._attr_name = "Job board"

    def _update_attrs(self) -> None:
        items = []
        for i in self.board.items("open", "claimed"):
            who = self.board.eligible_names(i.job)
            taken = (
                f"{self.board.names(i.state['claimants'])} on it. Tick to join, or tick again to let it go"
                if i.state["claimants"]
                else None
            )
            items.append(
                self._item(
                    i,
                    self._title(i),
                    taken,
                    i.job.done,
                    self._hourly(i),
                    who and f"For {who}",
                    self._tags(i),
                )
            )
        self._attr_todo_items = items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid and item.status == TodoItemStatus.COMPLETED:
            me = self._me()
            try:
                if me and me in self.board.state(item.uid)["claimants"]:
                    self.board.release(item.uid, [me])
                else:
                    self.board.claim(item.uid, me)
            finally:
                self.async_write_ha_state()


class UnitJobs(_Jobs):
    """A unit's claimed jobs. Tick when done (goes for sign-off); delete to hand it back."""

    def __init__(self, manager, unit: Unit) -> None:
        super().__init__(manager, f"{unit.id}_jobs", f"{unit.name} jobs")
        self._attr_name = f"{unit.name} jobs"
        self.house_unit = unit

    def _update_attrs(self) -> None:
        items = []
        for i in self.board.unit_items(self.house_unit.id):
            status = i.state["status"]
            names = self.board.names(i.state["claimants"])
            waiting = {
                "pending": "Waiting for sign-off",
                "logging": "Log your hours from the notification",
            }.get(status)
            items.append(
                self._item(
                    i,
                    "⏳ " + self._title(i).removeprefix("🔴 ") if waiting else self._title(i),
                    waiting,
                    names if len(i.state["claimants"]) > 1 or len(self.house_unit.members) > 1 else None,
                    i.job.done,
                    self._hourly(i),
                )
            )
        self._attr_todo_items = items

    def _mine(self) -> str | None:
        me = self._me()
        ids = [m.id for m in self.house_unit.members]
        return me if me in ids else None

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid and item.status == TodoItemStatus.COMPLETED:
            st = self.board.state(item.uid)
            member = self._mine() or next(
                (m for m in st["claimants"] if self.manager.house.unit_of(m) == self.house_unit), None
            )
            try:
                self.board.submit(item.uid, member)
            finally:
                self.async_write_ha_state()

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        ours = [m.id for m in self.house_unit.members]
        for uid in uids:
            self.board.release(uid, [self._mine()] if self._mine() else ours)


class JobApprovals(_Jobs):
    """Finished jobs waiting for sign-off. Tick to approve at full value; delete to send back."""

    def __init__(self, manager) -> None:
        super().__init__(manager, "job_approvals", "job approvals")
        self._attr_name = "Job approvals"

    def _update_attrs(self) -> None:
        self._attr_todo_items = [
            self._item(
                i,
                f"{i.job.name} · {money(sum(self.board.shares(i.job).values()))}",
                f"By {self.board.names(i.state['claimants'])}",
                i.job.pricing == "hourly" and f"{self.board.logged_hours(i.job):g}h logged (estimate {i.job.hours:g}h)",
                i.job.done and f"Done means: {i.job.done}",
            )
            for i in self.board.items("pending")
        ]

    async def async_update_todo_item(self, item: TodoItem) -> None:
        if item.uid and item.status == TodoItemStatus.COMPLETED:
            try:
                self.board.approve(item.uid, self._me())
            finally:
                self.async_write_ha_state()

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        for uid in uids:
            self.board.reject(uid, self._me())
