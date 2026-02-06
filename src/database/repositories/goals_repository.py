from __future__ import annotations

import json
from typing import List, Optional

from sqlalchemy import select

from src.database.models import StrategicGoal
from src.database.dto import GoalRoadmapDTO
from src.database.repositories.base import BaseRepository
from src.utils.logger import logger


class GoalsRepository(BaseRepository):
    def __init__(self, session_maker) -> None:
        super().__init__(session_maker)

    async def save_goal(self, name: str, roadmap: dict) -> None:
        async with self._session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(goal_name=name, status="active"))
            existing = result.scalars().first()
            if existing:
                existing.roadmap_json = json.dumps(roadmap, ensure_ascii=False)
            else:
                s.add(StrategicGoal(goal_name=name, status="active", roadmap_json=json.dumps(roadmap, ensure_ascii=False)))
            await s.commit()

    async def update_active_goal_roadmap(self, new_roadmap: dict) -> bool:
        async with self._session() as s:
            name = new_roadmap.get("goal_name")
            if name:
                result = await s.execute(select(StrategicGoal).filter_by(goal_name=name, status="active"))
                goal = result.scalars().first()
            else:
                result = await s.execute(select(StrategicGoal).filter_by(status="active"))
                goal = result.scalars().first()

            if goal:
                goal.roadmap_json = json.dumps(new_roadmap, ensure_ascii=False)
                if "goal_name" in new_roadmap:
                    goal.goal_name = new_roadmap["goal_name"]
                await s.commit()
                return True
            return False

    async def get_active_goal(self) -> Optional[GoalRoadmapDTO]:
        async with self._session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(status="active"))
            goal = result.scalars().first()
            if not goal:
                return None
            try:
                roadmap = json.loads(goal.roadmap_json)
                return GoalRoadmapDTO(goal_name=goal.goal_name, roadmap=roadmap)
            except (json.JSONDecodeError, TypeError) as e:
                logger.error(
                    "Failed to parse active goal roadmap JSON",
                    goal_name=goal.goal_name,
                    error=str(e),
                )
                return None

    async def get_active_goals(self) -> List[GoalRoadmapDTO]:
        async with self._session() as s:
            result = await s.execute(select(StrategicGoal).filter_by(status="active"))
            goals = result.scalars().all()

        data: List[GoalRoadmapDTO] = []
        for goal in goals:
            try:
                roadmap = json.loads(goal.roadmap_json)
                data.append(GoalRoadmapDTO(goal_name=goal.goal_name, roadmap=roadmap))
            except (json.JSONDecodeError, TypeError) as e:
                logger.error(
                    "Failed to parse goal roadmap JSON",
                    goal_name=goal.goal_name,
                    error=str(e),
                )
                data.append(GoalRoadmapDTO(goal_name=goal.goal_name, roadmap={"goal_name": goal.goal_name}))
        return data
