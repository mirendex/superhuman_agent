"""
Tools for strategic planning.

Architecture:
- Dependency Injection: services are fetched from ServiceContainer
- All dependencies (memory, strategist) are registered in main.py
- This avoids globals and improves testability
"""

from __future__ import annotations

import json
import pendulum
from typing import TYPE_CHECKING

from src.utils.logger import logger
from src.tools.calendar_tools import GoogleCalendarManager
from src.infrastructure.container import get_container

if TYPE_CHECKING:
    from src.agents.strategist import StrategistAgent
    from src.database.memory import AgentMemory


def get_strategist() -> "StrategistAgent":
    """Get StrategistAgent from dependency container."""
    return get_container().strategist


def get_memory() -> "AgentMemory":
    """Get AgentMemory from dependency container."""
    return get_container().memory


def _get_repos():
    container = get_container()
    return container.facts_repo, container.goals_repo, container.reviews_repo

# --- HELPER CLEANUP FUNCTION ---
async def _clean_planning_artifacts() -> int:
    """
    Remove temporary JSON dumps (drafts) to prevent them from becoming
    stale "zombie facts" that conflict with approved strategy.
    """
    memory = get_memory()
    facts_repo, _, _ = _get_repos()
    try:
        return await facts_repo.delete_planning_artifacts()
    except Exception as e:
        logger.warning("Planning artifacts cleanup error", error=str(e))
        return 0

# --- 1. CREATE HIERARCHY ---
async def create_goal_hierarchy_tool(args: dict):
    """
    Step 1: Generate goal tree.
    """
    goal = args.get("goal")
    memory = get_memory()
    strategist = get_strategist()
    
    # First clear old drafts to avoid mixed contexts
    await _clean_planning_artifacts()
    
    hierarchy = strategist.create_goal_hierarchy(goal)
    if not hierarchy.pillars:
        return "⚠️ Failed to create structure. Try clarifying the goal."
    
    # Save new draft
    await memory.save_fact(f"TEMP_HIERARCHY_JSON: {hierarchy.model_dump_json()}", category="planning_temp")

    report = f"🌳 <b>GOAL TREE: {hierarchy.main_goal}</b>\n\n"
    for pillar in hierarchy.pillars:
        report += f"🔹 <b>{pillar.category_name}</b>\n"
        for obj in pillar.objectives:
            report += f"   • {obj.title}\n"
        report += "\n"
        
    report += "❓ <b>Approve this structure?</b> (Reply 'Yes' or suggest edits)"
    return report

# --- 2. CREATE ROADMAP ---
async def create_strategy_tool(args: dict):
    """
    Step 2: Generate monthly roadmap.
    """
    memory = get_memory()
    strategist = get_strategist()
    
    facts_repo, _, _ = _get_repos()
    fact_text = await facts_repo.get_temp_fact("TEMP_HIERARCHY_JSON:")
    hierarchy_json = fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact_text else ""
    roadmap = strategist.create_long_term_roadmap(hierarchy_json)
    
    if not roadmap.phases:
        return "⚠️ Roadmap generation error."
    
    # Save roadmap draft
    await memory.save_fact(f"TEMP_ROADMAP: {roadmap.model_dump_json()}", category="planning_temp")

    report = f"🗓 <b>ROADMAP (Monthly Plan)</b>\n\n"
    for phase in roadmap.phases:
        report += f"🗓 <b>{phase.phase_name}</b>\n"
        report += f"   🎯 <i>{phase.description}</i>\n"
        for topic in phase.key_topics:
            report += f"   • {topic}\n"
        report += "\n"
    return report + "❓ <b>Approve the monthly roadmap?</b>"

# --- 3. SAVE ---
async def save_strategy_tool(args: dict):
    """
    Step 3: Finalize and save.
    """
    goal_name = args.get("goal_name")
    memory = get_memory()
    strategist = get_strategist()
    
    # Get hierarchy for final generation
    facts_repo, goals_repo, _ = _get_repos()
    fact_text = await facts_repo.get_temp_fact("TEMP_HIERARCHY_JSON:")
    hierarchy_json = fact_text.replace("TEMP_HIERARCHY_JSON: ", "") if fact_text else ""
    
    # Generate and save
    roadmap = strategist.create_long_term_roadmap(hierarchy_json)
    await goals_repo.save_goal(roadmap.goal_name, roadmap.model_dump())
    
    # 🔥 IMPORTANT: Remove all drafts after strategy approval
    deleted_count = await _clean_planning_artifacts()
    
    return (
        f"✅ <b>Strategy '{roadmap.goal_name}' saved!</b>\n"
        f"🧹 Temporary artifacts cleared: {deleted_count}.\n"
        f"Switching to execution mode."
    )

# --- EDITING TOOLS ---
async def get_current_strategy_json_tool(args):
    """Return full raw JSON of active strategy."""
    _, goals_repo, _ = _get_repos()
    data = await goals_repo.get_active_goal()
    if not data:
        return "No active strategy."
    return json.dumps(data.to_dict(), ensure_ascii=False)

async def update_strategy_tool(args: dict):
    """Tool for OVERWRITING active strategy."""
    _, goals_repo, _ = _get_repos()
    new_json_str = args.get("new_roadmap_json")
    try:
        if isinstance(new_json_str, str):
            roadmap = json.loads(new_json_str)
        else:
            roadmap = new_json_str
            
        success = await goals_repo.update_active_goal_roadmap(roadmap)
        if not success:
            return "⚠️ Error: Active goal not found in DB."
        
        # 🔥 IMPORTANT: Manual strategy edits make old drafts stale and risky.
        # Remove them.
        deleted_count = await _clean_planning_artifacts()
        
        return f"✅ Strategy updated. Old drafts ({deleted_count}) removed to keep memory clean."
    except Exception as e:
        return f"⚠️ Strategy update error: {e}"

# --- 4. TACTICS ---
def create_tactical_plan_tool(args: dict):
    """
    Step 4: 4-week tactical plan.
    """
    strategist = get_strategist()
    focus = args.get("current_month_focus", "Current goals")
    tactical = strategist.create_tactical_month(focus)
    if not tactical.weeks: return "⚠️ Tactics generation error."
    
    report = f"⚡️ <b>TACTICAL PLAN (4 WEEKS)</b>\nFocus: {tactical.month_name}\n\n"
    for week in tactical.weeks:
        report += f"📆 <b>{week.week_dates}</b>\n   🚩 <i>{week.week_goal}</i>\n"
        for task in week.key_tasks:
            report += f"   ▫️ {task}\n"
        report += "\n"
        
    return report + "❓ <b>Approve this plan?</b>"

# --- 5. REVIEW ---
async def perform_weekly_review_tool(args: dict):
    memory = get_memory()
    strategist = get_strategist()
    _, _, reviews_repo = _get_repos()
    
    now = pendulum.now()
    start_of_week = now.subtract(days=7).to_date_string()
    
    try:
        calendar_data = await GoogleCalendarManager().list_events(start_of_week, days=7)
    except:
        calendar_data = "No calendar access."

    current_focus = await memory.get_active_goals_context()
    result = strategist.perform_weekly_review(current_focus.text, calendar_data)
    
    await reviews_repo.save_weekly_review(
        start=start_of_week,
        end=now.to_date_string(),
        focus=current_focus.text[:100],
        percent=result.completion_percentage,
        summary=result.summary,
        wins=result.key_wins,
        blockers=result.blockers,
    )
    
    score_10 = max(1, min(10, round(result.completion_percentage / 10)))

    return (
        f"📊 <b>WEEKLY RESULTS</b>\n"
        f"⭐ <b>Week score:</b> {score_10}/10\n"
        f"Progress: {result.completion_percentage}%\n"
        f"🏆 <b>Wins:</b> {result.key_wins}\n"
        f"⚠️ <b>Issues:</b> {result.blockers}\n\n"
        f"Advice: {result.suggested_changes_for_next_week}"
    )

async def perform_monthly_review_tool(args: dict):
    memory = get_memory()
    strategist = get_strategist()
    
    logs = await memory.get_month_reviews()
    roadmap = await memory.get_active_goals_context()
    analysis = strategist.perform_monthly_reflection(logs.text, roadmap.text)
    return f"📅 <b>MONTHLY REFLECTION</b>\n\n{analysis}"

async def get_my_goals_tool(args):
    memory = get_memory()
    return await memory.get_active_goals_context()