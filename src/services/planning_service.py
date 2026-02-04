from __future__ import annotations

from typing import Optional, Tuple


async def cancel_planning(agent) -> str:
    """Cancel current planning flow and return agent response."""
    return await agent.run("/reset_planning")


async def approve_current_stage(agent, memory, progress_callback=None) -> Tuple[str, Optional[str]]:
    """Approve current stage and return response + current planning phase."""
    response = await agent.run("APPROVE_CURRENT_STAGE", progress_callback=progress_callback)
    phase = await memory.get_planning_phase()
    return response, phase
