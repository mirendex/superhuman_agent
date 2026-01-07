import os
import json
import pendulum
from typing import List, Any, Literal
from pydantic import BaseModel, Field
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.database.memory import AgentMemory, UserFact
from src.agents.health_coach import HealthCoachAgent
from src.tools.calendar_tools import get_calendar_density_tool

# ==========================================
# МОДЕЛИ ДАННЫХ
# ==========================================

class PhaseSubGoal(BaseModel):
    title: str = Field(..., description="Название задачи")
    description: str = Field(..., description="Критерий успеха")
    estimated_hours: int = Field(..., description="Оценка времени (часы)")

class GoalNodeL2(BaseModel):
    category_name: str = Field(..., description="Название направления")
    objectives: List[PhaseSubGoal] = Field(..., description="Список задач")

class GoalHierarchy(BaseModel):
    main_goal: str
    pillars: List[GoalNodeL2]

class RoadmapPhase(BaseModel):
    phase_name: str = Field(..., description="Название фазы (Месяц Год: Название)")
    description: str = Field(..., description="Главная цель этапа")
    key_topics: List[str] = Field(..., description="Список ключевых задач")
    duration_weeks: int = Field(default=4)

class StrategicRoadmap(BaseModel):
    goal_name: str
    total_duration_months: int
    phases: List[RoadmapPhase]

class WeeklyFocus(BaseModel):
    week_dates: str
    week_goal: str
    key_tasks: List[str]

class TacticalMonth(BaseModel):
    month_name: str
    weeks: List[WeeklyFocus]

class ReviewResult(BaseModel):
    completion_percentage: int
    summary: str = Field(..., description="Текстовое описание")
    key_wins: str
    blockers: str
    suggested_changes_for_next_week: str

class UserIntent(BaseModel):
    action: Literal["APPROVE", "REVISE", "QUESTION", "INFO", "WAIT"] = Field(..., description="Тип действия")
    feedback_summary: str = Field(..., description="Суть требования")

class StrategistAgent:
    def __init__(self):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Strategist"}
        )
        self.model = "google/gemini-3-flash-preview"
        self.memory = AgentMemory()
        self.health_critic = HealthCoachAgent()

    def _get_current_date(self) -> str:
        return pendulum.now(tz=self.user_tz).format("D MMMM YYYY", locale="ru")

    def _get_full_context(self, query_text: str = "") -> str:
        base_ctx = self.memory.get_profile_str()
        relevant_facts = ""
        if query_text:
            relevant_facts = self.memory.search_relevant_facts(query_text)
        return f"{base_ctx}\n\nДоп. контекст (Memory):\n{relevant_facts}"

    def _clean_json(self, text: str) -> str:
        text = text.strip()
        if "```" in text:
            import re
            match = re.search(r'```(?:json)?(.*?)```', text, re.DOTALL)
            if match: text = match.group(1)
        return text.strip()

    def _fix_keys(self, data: Any) -> Any:
        if isinstance(data, list): return [self._fix_keys(i) for i in data]
        if isinstance(data, dict):
            new_data = {}
            for k, v in data.items():
                k_lower = k.lower()
                key_map = {
                    'name': 'category_name', 'goalname': 'goal_name',
                    'phasename': 'phase_name', 'weekdates': 'week_dates',
                    'weekgoal': 'week_goal', 'keytasks': 'key_tasks',
                    'maingoal': 'main_goal'
                }
                final_key = key_map.get(k_lower, k_lower)
                new_data[final_key] = self._fix_keys(v)
            return new_data
        return data

    def _parse(self, text: str, model):
        try:
            cleaned = self._clean_json(text)
            data = json.loads(cleaned)
            if isinstance(data, list):
                if len(data) > 0: data = data[0]
                else: return None
            data = self._fix_keys(data)
            return model.model_validate(data)
        except Exception as e:
            logger.error(f"Strategist Parse Error: {e} | Text: {text[:100]}")
            return None

    @retry(
        retry=retry_if_exception_type((APIConnectionError, RateLimitError)), 
        stop=stop_after_attempt(3), 
        wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    async def _safe_api_call(self, **kwargs):
        return await self.client.chat.completions.create(**kwargs)

    async def _ask_llm(self, system_prompt: str, user_text: str, json_mode=False) -> str:
        date_str = self._get_current_date()
        full_system = f"СЕГОДНЯ: {date_str}. TZ: {self.user_tz}.\n{system_prompt}"
        msgs = [{"role": "system", "content": full_system}]
        msgs += self.memory.get_recent_history(15) 
        msgs.append({"role": "user", "content": user_text})
        kwargs = {"model": self.model, "messages": msgs}
        if json_mode: kwargs["response_format"] = {"type": "json_object"}
        try:
            resp = await self._safe_api_call(**kwargs)
            return resp.choices[0].message.content
        except Exception as e:
            logger.error(f"LLM Error: {e}")
            return "{}" if json_mode else "⚠️ Ошибка API. Попробуй позже."

    async def _analyze_intent(self, phase: str, user_text: str) -> UserIntent:
        system = f"Ты — классификатор намерений в фазе {phase}. JSON: {{ 'action': 'APPROVE'|'REVISE'|'QUESTION'|'INFO', 'feedback_summary': '...' }}"
        resp = await self._ask_llm(system, user_text, json_mode=True)
        return self._parse(resp, UserIntent)

    async def _gen_hierarchy(self, goal: str, feedback: str = "") -> GoalHierarchy:
        context = self._get_full_context(goal)
        feedback_instr = f"⚠️ ОБРАТНАЯ СВЯЗЬ: '{feedback}'." if feedback else ""
        
        # УСИЛЕННЫЙ ПРОМПТ
        prompt = f"""
        Контекст: {context}. ЦЕЛЬ: "{goal}". {feedback_instr}
        
        Твоя задача — ТОЛЬКО создать структуру стратегии.
        ЗАПРЕЩЕНО возвращать статусы ('status': 'active') или просто обновленные данные профиля.
        Ты должен вернуть СТРОГО иерархию целей.
        
        JSON SCHEMA:
        {{
            "main_goal": "Название главной цели",
            "pillars": [
                {{
                    "category_name": "Направление (Спорт/Питание/Сон)",
                    "objectives": [
                        {{"title": "Задача", "description": "Критерий", "estimated_hours": 4}}
                    ]
                }}
            ]
        }}
        """
        resp = await self._ask_llm("Архитектор.", prompt, json_mode=True)
        return self._parse(resp, GoalHierarchy)

    async def _gen_roadmap(self, hierarchy_json: str, feedback: str = "") -> StrategicRoadmap:
        context = self._get_full_context("таймлайн")
        feedback_instr = f"⚠️ ПРАВКА: '{feedback}'." if feedback else ""
        prompt = f"""
        Контекст: {context}. Иерархия: {hierarchy_json}. {feedback_instr}
        Разложи по месяцам. JSON: {{"goal_name": "...", "total_duration_months": int, "phases": [{{"phase_name": "...", "description": "...", "key_topics": ["..."]}}]}}
        """
        resp = await self._ask_llm("Визионер.", prompt, json_mode=True)
        return self._parse(resp, StrategicRoadmap)

    async def _gen_tactics(self, phase_obj: dict, feedback: str = "") -> TacticalMonth:
        """
        Генерация тактики с 'Red Teaming' проверкой.
        """
        context = self._get_full_context("план недели")
        current_date = pendulum.now(tz=self.user_tz).to_date_string()
        calendar_density = get_calendar_density_tool({"date": current_date})
        
        feedback_instr = f"⚠️ ПРАВКА: '{feedback}'." if feedback else ""
        phase_info = f"МЕСЯЦ: {phase_obj.get('phase_name')}. ЗАДАЧИ: {json.dumps(phase_obj.get('key_topics', []), ensure_ascii=False)}"
        
        prompt = f"""
        Контекст: {context}.
        📅 ЗАГРУЗКА: {calendar_density}
        {phase_info} {feedback_instr}
        Распредели по 4 неделям.
        JSON: {{"month_name": "...", "weeks": [{{"week_dates": "...", "week_goal": "...", "key_tasks": ["..."]}}]}}
        """
        draft_resp = await self._ask_llm("Тактик.", prompt, json_mode=True)
        
        # --- RED TEAMING (Скептик) ---
        # Вызываем HealthCoachAgent для проверки на реалистичность
        audit_result = await self.health_critic.audit_plan(draft_resp)
        
        if "APPROVED" in audit_result:
            return self._parse(draft_resp, TacticalMonth)
        
        # Если есть критика, перегенерируем
        logger.info(f"Plan Rejected by Critic: {audit_result}")
        remedy_prompt = f"""
        Твой план был отвергнут Медицинским Критиком (Red Team).
        КРИТИКА: "{audit_result}"
        
        Перепиши план (JSON), устранив риски (уменьши нагрузку, добавь отдых).
        """
        final_resp = await self._ask_llm("Тактик (Исправление).", remedy_prompt, json_mode=True)
        return self._parse(final_resp, TacticalMonth)

    async def run_conversation(self, user_text: str) -> str:
        phase = self.memory.get_planning_phase()
        
        if phase == "PHASE_0_INTERVIEW":
            sys = "Ты — Аналитик LifeOS. Если данных достаточно -> 'READY'."
            resp = await self._ask_llm(sys, user_text)
            if "READY" in resp:
                self.memory.save_fact(f"Context: {user_text}", "planning_context")
                self.memory.set_planning_phase("PHASE_1_HIERARCHY")
                h = await self._gen_hierarchy(user_text)
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "temp")
                    return f"🌳 <b>СТРАТЕГИЯ: {h.main_goal}</b>\n\nВот структура. Что скажешь?"
            return resp

        elif phase == "PHASE_1_HIERARCHY":
            intent = await self._analyze_intent(phase, user_text)
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("PHASE_2_ROADMAP")
                s = self.memory.Session()
                last_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_HIERARCHY%")).order_by(UserFact.id.desc()).first()
                h_json = last_fact.fact_text.replace("TEMP_HIERARCHY: ", "") if last_fact else "{}"
                s.close()
                rmap = await self._gen_roadmap(h_json)
                if rmap:
                    self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "temp")
                    return f"🗓 <b>ROADMAP ({rmap.total_duration_months} мес)</b>\n\nТаймлайн устраивает?"
            elif intent.action in ["REVISE", "INFO"]:
                h = await self._gen_hierarchy(f"Уточни цель на основе: {user_text}", feedback=intent.feedback_summary)
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "temp")
                    return f"🌳 <b>СТРАТЕГИЯ (v2)</b>\n\nВнес правки. Утверждаем?"
            return await self._ask_llm("Ответь на вопрос.", user_text)

        elif phase == "PHASE_2_ROADMAP":
            intent = await self._analyze_intent(phase, user_text)
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("PHASE_3_TACTICS")
                s = self.memory.Session()
                roadmap_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                if roadmap_fact:
                    roadmap_data = json.loads(roadmap_fact.fact_text.replace("TEMP_ROADMAP: ", ""))
                    tactics = await self._gen_tactics(roadmap_data['phases'][0])
                    if tactics:
                        self.memory.save_goal(tactics.month_name, tactics.model_dump())
                        return f"⚡️ <b>ТАКТИКА: {tactics.month_name}</b>\n\nЕсли ок — я зафиксирую."
                s.close()
            elif intent.action in ["REVISE", "INFO"]:
                 pass # Реализовать регенерацию Roadmap по аналогии с выше

        elif phase == "PHASE_3_TACTICS":
            intent = await self._analyze_intent(phase, user_text)
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("IDLE")
                return "🚀 План зафиксирован."

        return "Не понял статус. Напиши /reset."

    async def perform_weekly_review(self, plan: str, calendar_facts: str) -> ReviewResult:
        prompt = f"Ревью недели. ПЛАН: {plan}. ФАКТ: {calendar_facts}."
        resp = await self._ask_llm("Аналитик.", prompt, json_mode=True)
        return self._parse(resp, ReviewResult)

    async def perform_monthly_reflection(self, logs: str, roadmap: str) -> str:
        prompt = f"Ревью месяца. Логи: {logs}. Roadmap: {roadmap}."
        return await self._ask_llm("Стратег.", prompt)