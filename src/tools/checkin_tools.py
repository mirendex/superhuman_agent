from src.infrastructure.container import get_container


def _get_repo():
    return get_container().checkins_repo


async def list_checkins_tool(args: dict):
    repo = _get_repo()
    checkins = await repo.get_all()

    if not checkins:
        return "🔕 Нет запланированных активностей."

    report = "⏰ <b>Запланированные активности (Check-ins):</b>\n"
    for checkin in checkins:
        status = "✅" if checkin.is_active else "❌"
        report += f"{status} [ID: {checkin.id}] <b>{checkin.cron_schedule}</b>: {checkin.context}\n"

    return report


async def create_checkin_tool(args: dict):
    repo = _get_repo()
    schedule = (args.get("schedule") or "").strip()
    context = (args.get("context") or "").strip()

    if not schedule:
        return "⚠️ Нужно указать schedule."
    if not context:
        return "⚠️ Нужно указать context."

    new_checkin = await repo.add_checkin(schedule, context)
    return (
        f"✅ Создан новый чекин [ID: {new_checkin.id}] на <b>{schedule}</b>.\n"
        f"Задача: {context}"
    )


async def delete_checkin_tool(args: dict):
    repo = _get_repo()

    try:
        checkin_id = int(args.get("checkin_id"))
    except (TypeError, ValueError):
        return "⚠️ checkin_id должен быть целым числом."

    success = await repo.delete_checkin(checkin_id)
    if success:
        return f"🗑 Чекин {checkin_id} удален."
    return f"⚠️ Чекин {checkin_id} не найден."


async def update_checkin_tool(args: dict):
    repo = _get_repo()

    try:
        checkin_id = int(args.get("checkin_id"))
    except (TypeError, ValueError):
        return "⚠️ checkin_id должен быть целым числом."

    updates = {}

    if "new_schedule" in args and args.get("new_schedule"):
        updates["cron_schedule"] = args["new_schedule"]
    if "new_context" in args and args.get("new_context"):
        updates["context"] = args["new_context"]
    if "is_active" in args:
        updates["is_active"] = bool(args["is_active"])

    if not updates:
        return "⚠️ Нет данных для обновления."

    success = await repo.update_checkin(checkin_id, **updates)
    if success:
        return f"✏️ Чекин {checkin_id} обновлен."
    return f"⚠️ Ошибка обновления чекина {checkin_id}."
