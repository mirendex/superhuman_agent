from src.infrastructure.container import get_container


def _get_repo():
    return get_container().checkins_repo


async def list_checkins_tool(args: dict):
    repo = _get_repo()
    checkins = await repo.get_all()

    if not checkins:
        return "🔕 No scheduled activities."

    report = "⏰ <b>Scheduled activities (Check-ins):</b>\n"
    for checkin in checkins:
        status = "✅" if checkin.is_active else "❌"
        report += f"{status} [ID: {checkin.id}] <b>{checkin.cron_schedule}</b>: {checkin.context}\n"

    return report


async def create_checkin_tool(args: dict):
    repo = _get_repo()
    schedule = (args.get("schedule") or "").strip()
    context = (args.get("context") or "").strip()

    if not schedule:
        return "⚠️ schedule is required."
    if not context:
        return "⚠️ context is required."

    # Show existing check-ins as context before creating
    existing = await repo.get_all()
    if existing:
        existing_info = "📋 <b>Current check-ins:</b>\n"
        for ch in existing:
            status = "✅" if ch.is_active else "❌"
            existing_info += f"{status} [ID: {ch.id}] <b>{ch.cron_schedule}</b>: {ch.context}\n"
        existing_info += "\n"
    else:
        existing_info = ""

    # Duplicate schedule guard: prevent two check-ins with the same time/schedule
    active_existing = [ch for ch in existing if ch.is_active]
    schedule_normalized = schedule.lower().strip()
    for ch in active_existing:
        if ch.cron_schedule.lower().strip() == schedule_normalized:
            return (
                existing_info +
                f"⚠️ A check-in with schedule <b>{ch.cron_schedule}</b> already exists "
                f"[ID: {ch.id}]: {ch.context}\n"
                f"Use <b>update_checkin</b> to change it or <b>delete_checkin</b> to remove it first."
            )

    new_checkin = await repo.add_checkin(schedule, context)
    return (
        existing_info +
        f"✅ New check-in created [ID: {new_checkin.id}] with schedule <b>{schedule}</b>.\n"
        f"Context: {context}"
    )


async def delete_checkin_tool(args: dict, dry_run: bool = False):
    repo = _get_repo()

    try:
        checkin_id = int(args.get("checkin_id"))
    except (TypeError, ValueError):
        return "⚠️ checkin_id must be an integer."

    if dry_run:
        checkin = await repo.get_checkin(checkin_id)
        if checkin is None:
            return f"⚠️ Check-in {checkin_id} not found."
        return (
            f"🗑 Delete check-in #{checkin_id}\n"
            f"⏰ {checkin.cron_schedule}\n"
            f"💬 {checkin.context}"
        )

    success = await repo.delete_checkin(checkin_id)
    if success:
        return f"🗑 Check-in {checkin_id} deleted."
    return f"⚠️ Check-in {checkin_id} not found."


async def update_checkin_tool(args: dict):
    repo = _get_repo()

    try:
        checkin_id = int(args.get("checkin_id"))
    except (TypeError, ValueError):
        return "⚠️ checkin_id must be an integer."

    updates = {}

    if "new_schedule" in args and args.get("new_schedule"):
        updates["cron_schedule"] = args["new_schedule"]
    if "new_context" in args and args.get("new_context"):
        updates["context"] = args["new_context"]
    if "is_active" in args:
        updates["is_active"] = bool(args["is_active"])

    if not updates:
        return "⚠️ No update data provided."

    success = await repo.update_checkin(checkin_id, **updates)
    if success:
        return f"✏️ Check-in {checkin_id} updated."
    return f"⚠️ Failed to update check-in {checkin_id}."
