from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class TextResult:
    text: str

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class ProfileDTO:
    height: int
    weight: int
    equipment: Optional[str] = None
    preferences: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "height": self.height,
            "weight": self.weight,
        }
        if self.equipment is not None and self.equipment not in ("", "[]"):
            data["equipment"] = self.equipment
        if self.preferences:
            data["preferences"] = dict(self.preferences)
        return data


@dataclass(frozen=True)
class FactDTO:
    id: int
    category: str
    text: str


@dataclass(frozen=True)
class FactsListDTO:
    items: List[FactDTO]
    text: str

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class GoalRoadmapDTO:
    goal_name: str
    roadmap: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.roadmap)


@dataclass(frozen=True)
class WeeklyReviewDTO:
    week_start_date: str
    week_end_date: str
    completion_percentage: int
    key_wins: str
    blockers: str
    summary_text: str
