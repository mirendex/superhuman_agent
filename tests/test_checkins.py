import pytest

from src.tools.checkin_tools import (
    create_checkin_tool,
    delete_checkin_tool,
    list_checkins_tool,
    update_checkin_tool,
)


@pytest.mark.asyncio
async def test_checkins_repository_crud(memory):
    repo = memory.checkins_repo

    created = await repo.add_checkin("0 9 * * *", "Спросить про планы на день")
    assert created.id is not None

    all_items = await repo.get_all()
    assert len(all_items) == 1
    assert all_items[0].cron_schedule == "0 9 * * *"

    updated = await repo.update_checkin(created.id, context="Новый контекст", is_active=False)
    assert updated is True

    active_items = await repo.get_all_active()
    assert active_items == []

    deleted = await repo.delete_checkin(created.id)
    assert deleted is True


@pytest.mark.asyncio
async def test_checkin_tools_flow(container):
    created_text = await create_checkin_tool({
        "schedule": "every day at 10:00",
        "context": "Спросить, как идет фокус-блок",
    })
    assert "Создан новый чекин" in created_text

    listed_text = await list_checkins_tool({})
    assert "Запланированные активности" in listed_text

    checkins = await container.checkins_repo.get_all()
    checkin_id = checkins[0].id

    updated_text = await update_checkin_tool({
        "checkin_id": checkin_id,
        "new_context": "Проверить прогресс",
        "is_active": False,
    })
    assert "обновлен" in updated_text

    deleted_text = await delete_checkin_tool({"checkin_id": checkin_id})
    assert "удален" in deleted_text
