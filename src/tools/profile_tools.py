import pendulum
from apscheduler.triggers.cron import CronTrigger
from src.infrastructure.container import get_container
from src.utils.logger import logger

async def update_user_profile_tool(args: dict):
    """Tool for updating structured profile data."""
    container = get_container()
    profile_repo = container.profile_repo
    
    updates = []
    if 'height' in args: updates.append(f"Height: {args['height']}")
    if 'weight' in args: updates.append(f"Weight: {args['weight']}")
    if 'equipment' in args: updates.append(f"Equipment: {args['equipment']}")
    
    # Handle nested preferences
    pref_key = args.get('preference_key')
    pref_val = args.get('preference_val')
    
    if pref_key:
        updates.append(f"Preference {pref_key}={pref_val}")
        
        # --- SPECIAL LOGIC FOR BRIEFING TIME ---
        if pref_key == 'evening_review_time':
            try:
                # Expected format: HH:MM
                dt = pendulum.parse(pref_val)
                hour, minute = dt.hour, dt.minute
                
                # Check whether scheduler is available
                if container.has_scheduler():
                    scheduler = container.scheduler
                    if scheduler.get_job("daily_review"):
                        scheduler.reschedule_job(
                            "daily_review",
                            trigger=CronTrigger(hour=hour, minute=minute, timezone=container.user_tz)
                        )
                        updates.append(f"⏰ daily_review moved to {hour:02d}:{minute:02d}")
                    else:
                        updates.append("⚠️ daily_review task not found in scheduler (will apply after restart)")
                else:
                    logger.warning("Scheduler not available, skipping job reschedule")
                    
            except Exception as e:
                logger.error(f"Failed to reschedule daily review: {e}")
                return f"⚠️ Invalid time format: {e}. Use HH:MM."
    
    await profile_repo.update_profile_fields(args)
    return f"✅ Profile updated: {', '.join(updates)}"

async def save_user_fact_tool(args: dict):
    """Tool for saving a fact."""
    memory = get_container().memory
    fact = args.get('fact')
    category = args.get('category', 'general')
    await memory.save_fact(fact, category)
    return f"💾 Saved fact: {fact}"

async def get_knowledge_base_tool(args: dict):
    """Show facts list to check IDs before delete/edit."""
    memory = get_container().memory
    return await memory.get_all_facts_with_ids()

async def manage_memory_tool(args: dict):
    """Tool for deleting or editing facts by ID."""
    memory = get_container().memory
    action = args.get("action") # delete / edit
    fact_id = args.get("fact_id")
    
    # Guard against non-numeric IDs
    try:
        f_id = int(fact_id)
    except Exception:
        return "⚠️ Error: fact ID must be a number."

    if action == "delete":
        return await memory.delete_fact(f_id)
    
    elif action == "edit":
        new_text = args.get("new_text")
        if not new_text:
            return "⚠️ new_text is required for edit."
        return await memory.edit_fact(f_id, new_text)
    
    return "⚠️ Unknown action. Use 'delete' or 'edit'."

FORGET_PREVIEW_LIMIT = 5


async def forget_topic_tool(args: dict, dry_run: bool = False):
    """
    Strong forgetting tool. Deletes all memories related to a topic.
    Use when a user cancels a goal (e.g., "I don't want to learn guitar anymore").

    Deletion can't be undone, so it goes through approval. The dry run finds the
    matching facts and stores their ids in args, so the confirmed action deletes
    exactly what the preview showed, even if new facts were saved in between.
    """
    memory = get_container().memory
    topic = args.get("topic")
    if not topic:
        return "⚠️ Provide topic."

    if dry_run:
        facts = await memory.find_facts_by_topic(topic)
        if not facts:
            return f"⚠️ No facts found for topic '{topic}'."
        args["fact_ids"] = [fid for fid, _ in facts]
        lines = [f"🧠 Forget {len(facts)} facts about '{topic}'"]
        lines += [f"• {text}" for _, text in facts[:FORGET_PREVIEW_LIMIT]]
        if len(facts) > FORGET_PREVIEW_LIMIT:
            lines.append(f"…and {len(facts) - FORGET_PREVIEW_LIMIT} more")
        return "\n".join(lines)

    fact_ids = args.get("fact_ids")
    if fact_ids:
        return await memory.delete_facts_by_ids([int(i) for i in fact_ids], topic)
    return await memory.delete_facts_by_topic(topic)

async def get_full_profile_tool(args):
    memory = get_container().memory
    return await memory.get_profile_str()