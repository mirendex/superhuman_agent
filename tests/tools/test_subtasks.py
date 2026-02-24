"""
Tests for Google Tasks subtask integration.

Covers:
- list_tasks: tree-view rendering with subtasks (full IDs, indentation, badges)
- create_subtask: dry-run preview + real API call
- list_subtasks: filtering and rendering
- move_task: dry-run preview + reparent + promote-to-top-level
- ToolExecutor registration (SENSITIVE / GOOGLE sets)
"""

import pytest
from unittest.mock import MagicMock, patch, AsyncMock

from src.tools.calendar_tools import GoogleTasksManager
from src.tools.executor import ToolExecutor, SENSITIVE_TOOLS, GOOGLE_TOOLS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_tasks_service():
    """Patches GoogleAuthService + googleapiclient.build for Tasks API."""
    with (
        patch("src.tools.calendar._base.GoogleAuthService") as mock_auth,
        patch("src.tools.calendar._base.build") as mock_build,
    ):
        mock_auth.get_credentials.return_value = MagicMock()

        mock_service = MagicMock()
        mock_build.return_value = mock_service

        # Stub out tasklists().list() so _get_task_list_id always returns "@default"
        mock_service.tasklists().list().execute.return_value = {"items": []}

        GoogleTasksManager.reset_instance()
        manager = GoogleTasksManager()

        yield manager, mock_service


def _make_task(task_id: str, title: str, parent: str | None = None,
               status: str = "needsAction", due: str | None = None,
               notes: str | None = None) -> dict:
    """Helper to build a minimal Google Tasks API task dict."""
    t: dict = {"id": task_id, "title": title, "status": status}
    if parent:
        t["parent"] = parent
    if due:
        t["due"] = due
    if notes:
        t["notes"] = notes
    return t


# ---------------------------------------------------------------------------
# list_tasks – tree view
# ---------------------------------------------------------------------------

class TestListTasksTreeView:

    @pytest.mark.asyncio
    async def test_flat_list_shows_full_ids(self, mock_tasks_service):
        manager, service = mock_tasks_service
        task_id = "FULL_TASK_ID_12345ABCDEF"
        service.tasks().list().execute.return_value = {
            "items": [_make_task(task_id, "Buy milk")]
        }

        result = await manager.list_tasks({})

        assert task_id in result, "Full task ID must be shown (not truncated)"
        assert "Buy milk" in result

    @pytest.mark.asyncio
    async def test_subtask_indented_under_parent(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "PARENT_ID_ABCDEF"
        child_id = "CHILD_ID_123456"

        service.tasks().list().execute.return_value = {
            "items": [
                _make_task(parent_id, "Project Alpha"),
                _make_task(child_id, "Research phase", parent=parent_id),
            ]
        }

        result = await manager.list_tasks({})

        # Parent appears at top level
        assert "Project Alpha" in result
        # Child is rendered and indented
        assert "Research phase" in result
        assert "└─" in result

    @pytest.mark.asyncio
    async def test_parent_shows_subtask_count_badge(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "PARENT_777"

        service.tasks().list().execute.return_value = {
            "items": [
                _make_task(parent_id, "Big Project"),
                _make_task("CHILD_A", "Step 1", parent=parent_id),
                _make_task("CHILD_B", "Step 2", parent=parent_id),
            ]
        }

        result = await manager.list_tasks({})

        assert "2 subtasks" in result

    @pytest.mark.asyncio
    async def test_single_subtask_uses_singular_badge(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "PARENT_ONLY_ONE"

        service.tasks().list().execute.return_value = {
            "items": [
                _make_task(parent_id, "Solo Parent"),
                _make_task("CHILD_ONLY", "Single sub", parent=parent_id),
            ]
        }

        result = await manager.list_tasks({})

        assert "1 subtask" in result
        assert "1 subtasks" not in result  # must be singular

    @pytest.mark.asyncio
    async def test_empty_task_list_returns_done_message(self, mock_tasks_service):
        manager, service = mock_tasks_service
        service.tasks().list().execute.return_value = {"items": []}

        result = await manager.list_tasks({})

        assert "All done" in result or "No active" in result

    @pytest.mark.asyncio
    async def test_overdue_task_shows_warning(self, mock_tasks_service):
        manager, service = mock_tasks_service
        # Use a past date so it shows as overdue
        service.tasks().list().execute.return_value = {
            "items": [_make_task("T1", "Old task", due="2000-01-01T12:00:00.000Z")]
        }

        result = await manager.list_tasks({})

        assert "Overdue" in result


# ---------------------------------------------------------------------------
# create_subtask
# ---------------------------------------------------------------------------

class TestCreateSubtask:

    @pytest.mark.asyncio
    async def test_dry_run_shows_parent_title(self, mock_tasks_service):
        manager, service = mock_tasks_service

        # Parent title is now resolved via tasks().list() + filter
        service.tasks().list().execute.return_value = {
            "items": [{"id": "PARENT_ID", "title": "Main Project", "status": "needsAction"}]
        }

        result = await manager.create_subtask(
            {"parent_task_id": "PARENT_ID", "title": "Draft outline"},
            dry_run=True,
        )

        assert "Subtask draft" in result
        assert "Draft outline" in result
        assert "Main Project" in result

    @pytest.mark.asyncio
    async def test_dry_run_shows_due_time(self, mock_tasks_service):
        manager, service = mock_tasks_service

        service.tasks().get().execute.return_value = {
            "id": "P", "title": "Parent", "status": "needsAction"
        }

        result = await manager.create_subtask(
            {
                "parent_task_id": "P",
                "title": "Sub with deadline",
                "due_datetime": "2026-03-15T14:00:00",
            },
            dry_run=True,
        )

        assert "15.03" in result
        assert "14:00" in result

    @pytest.mark.asyncio
    async def test_real_execution_calls_insert_with_parent(self, mock_tasks_service):
        manager, service = mock_tasks_service

        # Parent fetch
        service.tasks().get().execute.return_value = {
            "id": "PARENT_ID", "title": "Main Project", "status": "needsAction"
        }
        # Insert result
        service.tasks().insert().execute.return_value = {
            "id": "NEW_CHILD_ID", "title": "Draft outline", "status": "needsAction"
        }

        result = await manager.create_subtask(
            {"parent_task_id": "PARENT_ID", "title": "Draft outline"}
        )

        assert "✅" in result
        assert "Draft outline" in result

        # Verify insert was called with the parent parameter
        insert_call = service.tasks().insert.call_args
        assert insert_call is not None
        kwargs = insert_call[1] if insert_call[1] else {}
        # parent should be passed as keyword arg
        assert kwargs.get("parent") == "PARENT_ID" or (
            len(insert_call[0]) > 0 and "PARENT_ID" in str(insert_call)
        )

    @pytest.mark.asyncio
    async def test_real_execution_includes_notes(self, mock_tasks_service):
        manager, service = mock_tasks_service

        service.tasks().get().execute.return_value = {
            "id": "P", "title": "Parent", "status": "needsAction"
        }
        service.tasks().insert().execute.return_value = {
            "id": "C", "title": "Step with note", "status": "needsAction"
        }

        await manager.create_subtask(
            {
                "parent_task_id": "P",
                "title": "Step with note",
                "notes": "Check documentation first",
            }
        )

        # The body passed to insert should contain notes
        insert_call = service.tasks().insert.call_args
        body = insert_call[1].get("body", {})
        assert body.get("notes") == "Check documentation first"

    @pytest.mark.asyncio
    async def test_graceful_parent_not_found(self, mock_tasks_service):
        """When parent fetch fails, dry-run must still return a usable preview."""
        manager, service = mock_tasks_service

        service.tasks().get().execute.side_effect = Exception("Not found")

        result = await manager.create_subtask(
            {"parent_task_id": "MISSING_ID", "title": "Orphaned subtask"},
            dry_run=True,
        )

        # Should not raise; should contain fallback ID reference
        assert "Subtask draft" in result
        assert "Orphaned subtask" in result


# ---------------------------------------------------------------------------
# list_subtasks
# ---------------------------------------------------------------------------

class TestListSubtasks:

    @pytest.mark.asyncio
    async def test_returns_only_children_of_parent(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "PARENT_AAA"

        service.tasks().get().execute.return_value = {
            "id": parent_id, "title": "Parent Task", "status": "needsAction"
        }
        service.tasks().list().execute.return_value = {
            "items": [
                _make_task(parent_id, "Parent Task"),
                _make_task("CHILD_1", "Sub A", parent=parent_id),
                _make_task("CHILD_2", "Sub B", parent=parent_id),
                _make_task("OTHER_PARENT", "Unrelated Task"),
                _make_task("CHILD_3", "Sub of other", parent="OTHER_PARENT"),
            ]
        }

        result = await manager.list_subtasks({"parent_task_id": parent_id})

        assert "Sub A" in result
        assert "Sub B" in result
        assert "Unrelated Task" not in result
        assert "Sub of other" not in result

    @pytest.mark.asyncio
    async def test_no_subtasks_shows_empty_message(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "LONELY_PARENT"

        service.tasks().get().execute.return_value = {
            "id": parent_id, "title": "Lone Ranger", "status": "needsAction"
        }
        service.tasks().list().execute.return_value = {"items": []}

        result = await manager.list_subtasks({"parent_task_id": parent_id})

        assert "No subtasks" in result

    @pytest.mark.asyncio
    async def test_shows_parent_title_in_header(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "P_WITH_TITLE"

        # Parent task must be present in the list so its title can be resolved
        service.tasks().list().execute.return_value = {
            "items": [
                _make_task(parent_id, "Q4 Launch"),
                _make_task("C1", "Write press release", parent=parent_id),
            ]
        }

        result = await manager.list_subtasks({"parent_task_id": parent_id})

        assert "Q4 Launch" in result

    @pytest.mark.asyncio
    async def test_shows_full_subtask_ids(self, mock_tasks_service):
        manager, service = mock_tasks_service
        parent_id = "P_FULL_IDS"
        child_id = "VERY_LONG_CHILD_TASK_ID_XYZ"

        service.tasks().get().execute.return_value = {
            "id": parent_id, "title": "Parent", "status": "needsAction"
        }
        service.tasks().list().execute.return_value = {
            "items": [_make_task(child_id, "Child Task", parent=parent_id)]
        }

        result = await manager.list_subtasks({"parent_task_id": parent_id})

        assert child_id in result


# ---------------------------------------------------------------------------
# move_task
# ---------------------------------------------------------------------------

class TestMoveTask:

    @pytest.mark.asyncio
    async def test_dry_run_shows_new_parent(self, mock_tasks_service):
        manager, service = mock_tasks_service

        # Both task and parent are resolved from a single tasks().list() call
        service.tasks().list().execute.return_value = {
            "items": [
                {"id": "TASK_ID", "title": "Fix bug", "status": "needsAction"},
                {"id": "PARENT_ID", "title": "Sprint 12", "status": "needsAction"},
            ]
        }

        result = await manager.move_task(
            {"task_id": "TASK_ID", "parent_task_id": "PARENT_ID"},
            dry_run=True,
        )

        assert "Move task preview" in result
        assert "Fix bug" in result
        assert "Sprint 12" in result
        assert "subtask of" in result.lower()

    @pytest.mark.asyncio
    async def test_dry_run_promote_to_top_level(self, mock_tasks_service):
        manager, service = mock_tasks_service

        service.tasks().list().execute.return_value = {
            "items": [{"id": "SUBTASK_ID", "title": "Old subtask", "status": "needsAction"}]
        }

        result = await manager.move_task(
            {"task_id": "SUBTASK_ID"},  # no parent_task_id → promote
            dry_run=True,
        )

        assert "Move task preview" in result
        assert "Old subtask" in result
        assert "top-level" in result.lower()

    @pytest.mark.asyncio
    async def test_real_execution_make_subtask_calls_move_api(self, mock_tasks_service):
        manager, service = mock_tasks_service

        service.tasks().get().execute.side_effect = [
            {"id": "TASK_ID", "title": "Fix bug"},
            {"id": "PARENT_ID", "title": "Sprint 12"},
        ]
        service.tasks().move().execute.return_value = {
            "id": "TASK_ID", "title": "Fix bug", "parent": "PARENT_ID"
        }

        result = await manager.move_task(
            {"task_id": "TASK_ID", "parent_task_id": "PARENT_ID"}
        )

        assert "✅" in result
        service.tasks().move.assert_called()

    @pytest.mark.asyncio
    async def test_real_execution_promote_to_top_level_no_parent_arg(self, mock_tasks_service):
        manager, service = mock_tasks_service

        service.tasks().get().execute.return_value = {
            "id": "SUBTASK_ID", "title": "Old subtask"
        }
        service.tasks().move().execute.return_value = {"id": "SUBTASK_ID", "title": "Old subtask"}

        result = await manager.move_task({"task_id": "SUBTASK_ID"})

        assert "✅" in result
        assert "top-level" in result.lower()

        # move() must NOT have been called with a parent keyword
        move_call = service.tasks().move.call_args
        kwargs = move_call[1] if move_call and move_call[1] else {}
        assert "parent" not in kwargs

    @pytest.mark.asyncio
    async def test_graceful_task_not_found_on_move(self, mock_tasks_service):
        """When the task to move is not found, should return error string, not raise."""
        manager, service = mock_tasks_service

        service.tasks().get().execute.side_effect = Exception("404 Not found")

        result = await manager.move_task(
            {"task_id": "GHOST_TASK", "parent_task_id": "PARENT"},
            dry_run=True,
        )

        # Must not raise; result may contain fallback ID or "preview"
        assert isinstance(result, str)
        assert "Move task preview" in result


# ---------------------------------------------------------------------------
# ToolExecutor – registration checks
# ---------------------------------------------------------------------------

class TestExecutorRegistration:

    def test_subtask_tools_are_in_sensitive_tools(self):
        assert "create_subtask" in SENSITIVE_TOOLS
        assert "move_task" in SENSITIVE_TOOLS

    def test_list_subtasks_is_NOT_sensitive(self):
        assert "list_subtasks" not in SENSITIVE_TOOLS

    def test_subtask_tools_are_in_google_tools(self):
        assert "create_subtask" in GOOGLE_TOOLS
        assert "list_subtasks" in GOOGLE_TOOLS
        assert "move_task" in GOOGLE_TOOLS

    def test_executor_knows_all_subtask_tools(self):
        executor = ToolExecutor()
        assert executor.is_known_tool("create_subtask")
        assert executor.is_known_tool("list_subtasks")
        assert executor.is_known_tool("move_task")

    def test_executor_has_progress_messages_for_subtask_tools(self):
        executor = ToolExecutor()
        assert executor.get_progress_message("create_subtask") is not None
        assert executor.get_progress_message("list_subtasks") is not None
        assert executor.get_progress_message("move_task") is not None
