"""
GoogleTasksManager — all Google Tasks API operations.

Single responsibility: manage tasks and subtasks (CRUD, listing, moving).
"""
from __future__ import annotations

from typing import Dict, List, Optional

import pendulum
from loguru import logger

from src.tools.calendar._base import BaseGoogleManager
from src.tools.calendar._schemas import (
    CreateSubtaskSchema,
    CreateTaskSchema,
    DeleteTaskSchema,
    ListSubtasksSchema,
    ListTasksSchema,
    MoveTaskSchema,
    UpdateTaskSchema,
)


class GoogleTasksManager(BaseGoogleManager):
    """
    Manages Google Tasks.

    Operations:
    - list_task_lists                                — task list discovery
    - list_tasks / create_task / update_task
      / delete_task / complete_task                  — CRUD
    - create_subtask / list_subtasks / move_task    — subtask hierarchy
    """

    _service_name = "tasks"
    _service_version = "v1"

    def __init__(self) -> None:
        self._init_base()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_datetime(self, time_str: str) -> str:
        """Convert a user-supplied datetime string to RFC 3339 (Google Tasks format)."""
        try:
            dt = pendulum.parse(time_str, tz=self.user_tz)
            return dt.to_rfc3339_string()
        except Exception:
            # Fallback: date-only input → noon local time
            dt = pendulum.parse(time_str, tz=self.user_tz).start_of("day").add(hours=12)
            return dt.to_rfc3339_string()

    async def _get_task_list_id(self, list_name: Optional[str] = None) -> str:
        """Resolve a task list name to its API ID, defaulting to ``@default``."""
        if not list_name:
            return "@default"
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            for tl in result.get("items", []):
                if tl.get("title", "").lower() == list_name.lower():
                    return tl["id"]
        except Exception:
            pass
        return "@default"

    # ------------------------------------------------------------------
    # Task list operations
    # ------------------------------------------------------------------

    async def list_task_lists(self) -> str:
        try:
            request = self.service.tasklists().list()
            result = await self._execute_async(request)
            lists = result.get("items", [])
            if not lists:
                return "📋 No task lists found."
            report = "📋 <b>Task lists:</b>\n"
            for tl in lists:
                report += f"• {tl.get('title', 'Untitled')} [ID: {tl['id'][-8:]}]\n"
            return report
        except Exception as exc:
            return f"Error loading task lists: {exc}"

    # ------------------------------------------------------------------
    # Task CRUD
    # ------------------------------------------------------------------

    async def list_tasks(self, args: dict) -> str:
        try:
            data = ListTasksSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=data.show_completed,
                showHidden=data.show_completed,
            )
            result = await self._execute_async(request)
            tasks = result.get("items", [])

            if not tasks:
                return "📝 No active tasks. All done! 🎉"

            # Build parent → children map for tree rendering
            children: Dict[str, List[dict]] = {}
            roots: List[dict] = []
            for task in tasks:
                parent_id = task.get("parent")
                if parent_id:
                    children.setdefault(parent_id, []).append(task)
                else:
                    roots.append(task)

            now = pendulum.now(tz=self.user_tz)

            def _due_str(task: dict) -> str:
                due = task.get("due")
                if not due:
                    return ""
                due_date = pendulum.parse(due)
                if due_date < now.start_of("day"):
                    return f" ⚠️ <b>Overdue:</b> {due_date.format('DD.MM')}"
                if due_date.is_same_day(now):
                    return " 🔥 <b>Today!</b>"
                return f" 📅 Due {due_date.format('DD.MM')}"

            def _format_task(task: dict, indent: int = 0) -> str:
                status_icon = "✅" if task.get("status") == "completed" else "⬜"
                title = task.get("title", "Untitled")
                task_id = task.get("id", "")
                due = _due_str(task)

                notes = task.get("notes", "")
                pad = "   " * (indent + 1)
                notes_str = (
                    f"\n{pad}💬 {notes[:60]}…"
                    if notes and len(notes) > 60
                    else (f"\n{pad}💬 {notes}" if notes else "")
                )

                sub_list = children.get(task_id, [])
                subtask_badge = (
                    f" [{len(sub_list)} subtask{'s' if len(sub_list) != 1 else ''}]"
                    if sub_list
                    else ""
                )

                prefix = "   " * indent + ("└─ " if indent > 0 else "")
                line = (
                    f"{prefix}[ID: {task_id}] {status_icon} "
                    f"<b>{title}</b>{subtask_badge}{due}{notes_str}\n"
                )
                for sub in sub_list:
                    line += _format_task(sub, indent + 1)
                return line + "\n" if indent == 0 else line

            report = "📝 <b>Tasks:</b>\n\n"
            for root in roots:
                report += _format_task(root, indent=0)
            return report.strip()
        except Exception as exc:
            return f"Error loading tasks: {exc}"

    async def create_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = CreateTaskSchema(**args)

            if dry_run:
                due_info = ""
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    due_info = f"\n⏰ Time: {dt.format('DD.MM HH:mm')}"
                else:
                    due_info = "\n⏰ Time: not set"
                notes_info = f"\n💬 {data.notes}" if data.notes else ""
                return (
                    f"📝 <b>Task draft</b>\n"
                    f"📌 <b>{data.title}</b>"
                    f"{due_info}"
                    f"{notes_info}"
                )

            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Duplicate title check
            existing_req = self.service.tasks().list(
                tasklist=task_list_id, showCompleted=False, showHidden=False
            )
            existing_result = await self._execute_async(existing_req)
            new_title_lower = data.title.lower().strip()
            for task in existing_result.get("items", []):
                if task.get("title", "").lower().strip() == new_title_lower:
                    return f"⚠️ Task '<b>{task.get('title')}</b>' already exists."

            task_body: dict = {"title": data.title}
            if data.notes:
                task_body["notes"] = data.notes
            if data.due_datetime:
                task_body["due"] = self._parse_datetime(data.due_datetime)

            request = self.service.tasks().insert(tasklist=task_list_id, body=task_body)
            await self._execute_async(request)

            due_str = ""
            if data.due_datetime:
                dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                due_str = f" (⏰ {dt.format('DD.MM HH:mm')})"
            return f"✅ <b>Task created:</b> {data.title}{due_str}"
        except Exception as exc:
            return f"Error creating task: {exc}"

    async def update_task(self, args: dict, dry_run: bool = False) -> str:
        try:
            data = UpdateTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            get_request = self.service.tasks().get(
                tasklist=task_list_id, task=data.task_id
            )
            current_task = await self._execute_async(get_request)
            old_title = current_task.get("title", "Untitled")

            if dry_run:
                changes = [f"📌 Task: {old_title}"]
                if data.title:
                    changes.append(f"✏️ Title -> {data.title}")
                if data.notes:
                    changes.append("📝 Notes updated")
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    changes.append(f"⏰ Time -> {dt.format('DD.MM HH:mm')}")
                if data.completed is not None:
                    changes.append(
                        "✅ Status: Completed" if data.completed else "⬜ Status: In progress"
                    )
                return "✏️ <b>Task update preview</b>\n" + "\n".join(changes)

            if data.title:
                current_task["title"] = data.title
            if data.notes is not None:
                current_task["notes"] = data.notes
            if data.due_datetime:
                current_task["due"] = self._parse_datetime(data.due_datetime)
            if data.completed is not None:
                current_task["status"] = "completed" if data.completed else "needsAction"
                if data.completed:
                    current_task["completed"] = pendulum.now().to_rfc3339_string()
                else:
                    current_task.pop("completed", None)

            update_request = self.service.tasks().update(
                tasklist=task_list_id, task=data.task_id, body=current_task
            )
            await self._execute_async(update_request)

            if data.completed:
                return f"✅ Task '{old_title}' marked as completed!"
            return f"✅ Task '{old_title}' updated."
        except Exception as exc:
            return f"Error updating task: {exc}"

    async def delete_task(self, args: dict) -> str:
        try:
            data = DeleteTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)
            request = self.service.tasks().delete(
                tasklist=task_list_id, task=data.task_id
            )
            await self._execute_async(request)
            return "✅ Task deleted."
        except Exception as exc:
            return f"Error deleting task: {exc}"

    async def complete_task(self, args: dict) -> str:
        args["completed"] = True
        return await self.update_task(args)

    # ------------------------------------------------------------------
    # Subtask operations
    # ------------------------------------------------------------------

    async def create_subtask(self, args: dict, dry_run: bool = False) -> str:
        """Create a subtask under an existing parent task."""
        try:
            data = CreateSubtaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fast path: LLM already knows the parent title from list_tasks —
            # use it directly to avoid an extra network round-trip.
            if data.parent_task_title:
                parent_title = data.parent_task_title
            else:
                # Fallback: resolve via list() (slower, only when hint not provided).
                try:
                    list_req = self.service.tasks().list(
                        tasklist=task_list_id,
                        showCompleted=True,
                        showHidden=True,
                    )
                    list_result = await self._execute_async(list_req)
                    all_tasks = list_result.get("items", [])
                    parent_task = next(
                        (t for t in all_tasks if t.get("id") == data.parent_task_id),
                        None,
                    )
                    parent_title = (
                        parent_task.get("title", "Unknown task")
                        if parent_task
                        else "Unknown task"
                    )
                except Exception as exc:
                    logger.warning(
                        f"Could not resolve parent task title "
                        f"for {data.parent_task_id!r}: {exc}"
                    )
                    parent_title = f"[{data.parent_task_id[-8:]}]"

            if dry_run:
                due_info = ""
                if data.due_datetime:
                    dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                    due_info = f"\n⏰ Time: {dt.format('DD.MM HH:mm')}"
                else:
                    due_info = "\n⏰ Time: not set"
                notes_info = f"\n💬 {data.notes}" if data.notes else ""
                return (
                    f"📝 <b>Subtask draft</b>\n"
                    f"📌 <b>{data.title}</b>\n"
                    f"↳ Under: {parent_title}"
                    f"{due_info}"
                    f"{notes_info}"
                )

            task_body: dict = {"title": data.title}
            if data.notes:
                task_body["notes"] = data.notes
            if data.due_datetime:
                task_body["due"] = self._parse_datetime(data.due_datetime)

            request = self.service.tasks().insert(
                tasklist=task_list_id,
                parent=data.parent_task_id,
                body=task_body,
            )
            await self._execute_async(request)

            due_str = ""
            if data.due_datetime:
                dt = pendulum.parse(data.due_datetime, tz=self.user_tz)
                due_str = f" (⏰ {dt.format('DD.MM HH:mm')})"
            return (
                f"✅ <b>Subtask created:</b> {data.title}{due_str}\n"
                f"↳ Under: {parent_title}"
            )
        except Exception as exc:
            return f"Error creating subtask: {exc}"

    async def list_subtasks(self, args: dict) -> str:
        """List all subtasks of a specific parent task."""
        try:
            data = ListSubtasksSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fetch all tasks in one call: derive both parent title and subtask list.
            request = self.service.tasks().list(
                tasklist=task_list_id,
                showCompleted=True,
                showHidden=True,
            )
            result = await self._execute_async(request)
            all_tasks = result.get("items", [])

            parent_obj = next(
                (t for t in all_tasks if t.get("id") == data.parent_task_id), None
            )
            parent_title = (
                parent_obj.get("title", "Unknown task")
                if parent_obj
                else f"[{data.parent_task_id[-8:]}]"
            )

            subtasks = [t for t in all_tasks if t.get("parent") == data.parent_task_id]

            if not subtasks:
                return f"📝 No subtasks found under <b>{parent_title}</b>."

            now = pendulum.now(tz=self.user_tz)
            report = f"📝 <b>Subtasks of:</b> {parent_title}\n\n"
            for task in subtasks:
                status_icon = "✅" if task.get("status") == "completed" else "⬜"
                title = task.get("title", "Untitled")
                task_id = task.get("id", "")

                due = task.get("due")
                due_str = ""
                if due:
                    due_date = pendulum.parse(due)
                    if due_date < now.start_of("day"):
                        due_str = f" ⚠️ Overdue: {due_date.format('DD.MM')}"
                    elif due_date.is_same_day(now):
                        due_str = " 🔥 Today!"
                    else:
                        due_str = f" 📅 {due_date.format('DD.MM')}"

                notes = task.get("notes", "")
                notes_str = (
                    f"\n   💬 {notes[:60]}…"
                    if notes and len(notes) > 60
                    else (f"\n   💬 {notes}" if notes else "")
                )
                report += (
                    f"└─ [ID: {task_id}] {status_icon} "
                    f"<b>{title}</b>{due_str}{notes_str}\n"
                )
            return report.strip()
        except Exception as exc:
            return f"Error listing subtasks: {exc}"

    async def move_task(self, args: dict, dry_run: bool = False) -> str:
        """Move a task: make it a subtask, or promote it to top-level."""
        try:
            data = MoveTaskSchema(**args)
            task_list_id = await self._get_task_list_id(data.task_list_name)

            # Fetch all tasks once and build a lookup map.
            # tasks().list() is consistent with list_tasks() and avoids silent
            # 404 failures that tasks().get() can produce in some tasklist configs.
            try:
                list_req = self.service.tasks().list(
                    tasklist=task_list_id,
                    showCompleted=True,
                    showHidden=True,
                )
                list_result = await self._execute_async(list_req)
                tasks_map: Dict[str, dict] = {
                    t["id"]: t
                    for t in list_result.get("items", [])
                    if "id" in t
                }
            except Exception as exc:
                logger.warning(f"Could not fetch task list for title lookup: {exc}")
                tasks_map = {}

            task_obj = tasks_map.get(data.task_id)
            task_title = (
                task_obj.get("title", "Unknown task")
                if task_obj
                else f"[{data.task_id[-8:]}]"
            )

            parent_title: Optional[str] = None
            if data.parent_task_id:
                parent_obj = tasks_map.get(data.parent_task_id)
                parent_title = (
                    parent_obj.get("title", "Unknown task")
                    if parent_obj
                    else f"[{data.parent_task_id[-8:]}]"
                )

            if dry_run:
                if data.parent_task_id:
                    return (
                        f"🔀 <b>Move task preview</b>\n"
                        f"📌 <b>{task_title}</b>\n"
                        f"↳ Becomes subtask of: <b>{parent_title}</b>"
                    )
                return (
                    f"🔀 <b>Move task preview</b>\n"
                    f"📌 <b>{task_title}</b>\n"
                    f"↑ Promoted to top-level task"
                )

            move_kwargs: dict = {"tasklist": task_list_id, "task": data.task_id}
            if data.parent_task_id:
                move_kwargs["parent"] = data.parent_task_id

            request = self.service.tasks().move(**move_kwargs)
            await self._execute_async(request)

            if data.parent_task_id:
                return (
                    f"✅ <b>Task moved:</b> {task_title}\n"
                    f"↳ Now subtask of: {parent_title}"
                )
            return f"✅ <b>Task promoted:</b> {task_title} is now a top-level task."
        except Exception as exc:
            return f"Error moving task: {exc}"
