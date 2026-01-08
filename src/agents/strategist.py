import os
import json
import re
import pendulum
from typing import List, Any, Literal, Optional
from pydantic import BaseModel, Field
from openai import AsyncOpenAI, APIConnectionError, RateLimitError
from loguru import logger
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type

from src.database.memory import AgentMemory, UserFact
from src.agents.health_coach import HealthCoachAgent
from src.tools.calendar_tools import get_calendar_density_tool

# ==========================================
# МОДЕЛИ ДАННЫХ (PYDANTIC)
# ==========================================

class PhaseSubGoal(BaseModel):
    title: str = Field(..., description="Название задачи")
    description: str = Field(..., description="Критерий успеха (Definition of Done)")
    estimated_hours: int = Field(..., description="Оценка времени (часы)")

class GoalNodeL2(BaseModel):
    category_name: str = Field(..., description="Название направления (Stellar/Objective)")
    objectives: List[PhaseSubGoal] = Field(..., description="Список конкретных задач")

class GoalHierarchy(BaseModel):
    main_goal: str = Field(..., description="Четкое название главной цели")
    pillars: List[GoalNodeL2] = Field(..., description="Основные столпы (направления) достижения цели")

class RoadmapPhase(BaseModel):
    phase_name: str = Field(..., description="Название этапа (Например: 'Месяц 1: База')")
    description: str = Field(..., description="Главный фокус этого этапа")
    key_topics: List[str] = Field(..., description="Список тем/задач, которые закрываются в этот этап")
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
    summary: str
    key_wins: str
    blockers: str
    suggested_changes_for_next_week: str

class UserIntent(BaseModel):
    action: Literal["APPROVE", "REVISE", "QUESTION", "INFO", "WAIT"] = Field(..., description="Тип действия пользователя")
    feedback_summary: str = Field(..., description="Краткая суть правок или вопроса")

# ==========================================
# КЛАСС АГЕНТА
# ==========================================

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

    # --- ВСПОМОГАТЕЛЬНЫЕ МЕТОДЫ ---

    def _get_current_date(self) -> str:
        return pendulum.now(tz=self.user_tz).format("D MMMM YYYY", locale="ru")

    def _get_full_context(self, query_text: str = "") -> str:
        base_ctx = self.memory.get_profile_str()
        active_goals = self.memory.get_active_goals_context()
        relevant_facts = ""
        if query_text:
            relevant_facts = self.memory.search_relevant_facts(query_text)
        return f"{base_ctx}\n\n{active_goals}\n\n🧠 Доп. факты:\n{relevant_facts}"
    
    def _get_temp_goal_context(self) -> str:
        s = self.memory.Session()
        fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_GOAL_CONTEXT:%")).order_by(UserFact.id.desc()).first()
        s.close()
        return fact.fact_text.replace("TEMP_GOAL_CONTEXT: ", "") if fact else "Новая цель"

    def _clean_json(self, text: str) -> str:
        """Очищает JSON от markdown и возможного мусора в конце."""
        text = text.strip()
        # Удаляем markdown
        if "```" in text:
            match = re.search(r'```(?:json)?(.*?)```', text, re.DOTALL)
            if match: text = match.group(1)
        
        text = text.strip()
        
        # 🔥 FIX: Если в конце прилипли теги типа #work, отрезаем их.
        # Ищем последнюю закрывающую скобку } или ]
        last_brace = text.rfind('}')
        last_bracket = text.rfind(']')
        cut_point = max(last_brace, last_bracket)
        
        if cut_point != -1 and cut_point < len(text) - 1:
            text = text[:cut_point+1]
            
        return text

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
                    'maingoal': 'main_goal', 'subgoals': 'objectives'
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

    # --- ФОРМАТИРОВАНИЕ ВЫВОДА (HTML) ---
    def _format_hierarchy(self, h: GoalHierarchy) -> str:
        """Форматирование иерархии с визуальными маркерами"""
        report = f"🏰 <b>СТРАТЕГИЧЕСКАЯ АРХИТЕКТУРА: {h.main_goal}</b>\n\n"
        for pillar in h.pillars:
            report += f"🏛 <b>{pillar.category_name}</b>\n"
            for obj in pillar.objectives:
                report += f"   🔸 {obj.title} (⏱ <i>{obj.estimated_hours}ч</i>)\n"
            report += "\n"
        return report

    def _format_roadmap(self, r: StrategicRoadmap) -> str:
        """Форматирование дорожной карты с фазами"""
        report = f"🗺 <b>ДОРОЖНАЯ КАРТА ({r.total_duration_months} мес)</b>\n"
        report += f"🏔 Цель: {r.goal_name}\n\n"
        for i, phase in enumerate(r.phases, 1):
            icon = "🚀" if i == 1 else "⚓️" if i == len(r.phases) else "📍"
            
            report += f"{icon} <b>{phase.phase_name}</b>\n"
            report += f"   🎯 <i>Фокус: {phase.description}</i>\n"
            for topic in phase.key_topics[:3]: 
                report += f"      ▫️ {topic}\n"
            report += "\n"
        return report

    def _format_tactics(self, t: TacticalMonth) -> str:
        """Форматирование тактического плана"""
        report = f"⚔️ <b>ТАКТИЧЕСКИЙ ПЛАН: {t.month_name}</b>\n\n"
        for week in t.weeks:
            report += f"📆 <b>{week.week_dates}</b>\n"
            report += f"   🔥 <i>Главная цель: {week.week_goal}</i>\n"
            for task in week.key_tasks:
                report += f"      ✅ {task}\n"
            report += "\n"
        return report

    # --- LLM GENERATORS ---

    @retry(retry=retry_if_exception_type((APIConnectionError, RateLimitError)), stop=stop_after_attempt(3))
    async def _ask_llm(self, system_prompt: str, user_text: str, json_mode=False) -> str:
        date_str = self._get_current_date()
        full_system = f"СЕГОДНЯ: {date_str}. TZ: {self.user_tz}.\n{system_prompt}"
        msgs = [{"role": "system", "content": full_system}]
        msgs += self.memory.get_recent_history(10)
        msgs.append({"role": "user", "content": user_text})
        
        kwargs = {"model": self.model, "messages": msgs}
        if json_mode: kwargs["response_format"] = {"type": "json_object"}
        
        try:
            resp = await self.client.chat.completions.create(**kwargs)
            return resp.choices[0].message.content
        except Exception as e:
            logger.error(f"LLM Error: {e}")
            return "{}" if json_mode else "⚠️ Ошибка API."

    async def _analyze_intent(self, phase: str, user_text: str) -> UserIntent:
        system = f"""
        Ты — классификатор намерений на этапе {phase}.
        Если пользователь пишет 'Да', 'Ок', 'Утверждаю' или жмет кнопку -> APPROVE.
        Если пользователь просит изменить, добавить, убрать -> REVISE.
        ВЕРНИ JSON: {{ 'action': 'APPROVE'|'REVISE'|'QUESTION', 'feedback_summary': 'суть слов пользователя' }}
        """
        resp = await self._ask_llm(system, user_text, json_mode=True)
        return self._parse(resp, UserIntent)

    async def _gen_hierarchy(self, goal: str, feedback: str = "") -> GoalHierarchy:
        context = self._get_full_context(goal)
        feedback_instr = f"⚠️ УЧТИ ПРАВКИ ПОЛЬЗОВАТЕЛЯ: '{feedback}'." if feedback else ""
        
        prompt = f"""
        Контекст пользователя: {context}.
        ЦЕЛЬ: "{goal}". 
        {feedback_instr}
        
        Твоя задача: Декомпозировать эту цель на логические направления (Pillars) и задачи (Objectives).
        Сделай это РЕАЛИСТИЧНО. Не нужно "учить теорию" 100 часов. Практика важнее.
        
        JSON SCHEMA:
        {{
            "main_goal": "Четкое название",
            "pillars": [
                {{
                    "category_name": "Направление (Техника / Теория / Оборудование / Здоровье / Бизнес-часть)",
                    "objectives": [{{"title": "Конкретное действие", "description": "Критерий успеха", "estimated_hours": 5}}]
                }}
            ]
        }}
        """
        resp = await self._ask_llm("Архитектор Систем.", prompt, json_mode=True)
        return self._parse(resp, GoalHierarchy)

    async def _gen_roadmap(self, hierarchy_json: str, feedback: str = "") -> StrategicRoadmap:
        context = self._get_full_context("таймлайн")
        feedback_instr = f"⚠️ ПРАВКА: '{feedback}'." if feedback else ""
        prompt = f"""
        Контекст: {context}. 
        Иерархия целей (JSON): {hierarchy_json}. 
        {feedback_instr}
        
        Задача: Разложить эти задачи во времени (Roadmap).
        Создай последовательные фазы (месяцы или этапы).
        
        JSON SCHEMA:
        {{
            "goal_name": "...", 
            "total_duration_months": int, 
            "phases": [
                {{
                    "phase_name": "Месяц 1: ...", 
                    "description": "Главный фокус", 
                    "key_topics": ["тема 1", "тема 2"]
                }}
            ]
        }}
        """
        resp = await self._ask_llm("Визионер.", prompt, json_mode=True)
        return self._parse(resp, StrategicRoadmap)

    async def _gen_tactics(self, phase_obj: dict, feedback: str = "") -> TacticalMonth:
        context = self._get_full_context("план недели")
        current_date = pendulum.now(tz=self.user_tz).to_date_string()
        calendar_density = get_calendar_density_tool({"date": current_date})
        
        feedback_instr = f"⚠️ ПРАВКА: '{feedback}'." if feedback else ""
        phase_info = f"ЭТАП: {phase_obj.get('phase_name')}. ЗАДАЧИ: {json.dumps(phase_obj.get('key_topics', []), ensure_ascii=False)}"
        
        prompt = f"""
        Контекст: {context}.
        📅 ЗАГРУЗКА КАЛЕНДАРЯ: {calendar_density} (если перегружен, ставь меньше задач).
        {phase_info} 
        {feedback_instr}
        
        Задача: Разбить задачи этапа на 4 недели.
        
        JSON SCHEMA:
        {{
            "month_name": "...", 
            "weeks": [
                {{
                    "week_dates": "DD.MM - DD.MM", 
                    "week_goal": "...", 
                    "key_tasks": ["Задача 1", "Задача 2"]
                }}
            ]
        }}
        """
        draft_resp = await self._ask_llm("Тактик.", prompt, json_mode=True)
        draft_obj = self._parse(draft_resp, TacticalMonth)
        
        if not draft_obj: return None 

        audit_result = await self.health_critic.audit_plan(draft_resp)
        if "APPROVED" in audit_result:
            return draft_obj
        
        logger.warning(f"Tactics rejected by Health Coach: {audit_result}")
        remedy_prompt = f"""
        Твой план был отвергнут Врачом (Red Team). 
        КРИТИКА: "{audit_result}". 
        
        ЗАДАЧА: Исправь план, устранив риски.
        
        ОЧЕНЬ ВАЖНО:
        1. ВЕРНИ ТОЛЬКО JSON, СТРОГО ПО СХЕМЕ TacticalMonth.
        2. НЕ ДОБАВЛЯЙ никаких полей типа "status", "analysis" или "verification".
        3. Структура: {{ "month_name": "...", "weeks": [...] }}
        """
        
        final_resp = await self._ask_llm("Тактик (Исправление).", remedy_prompt, json_mode=True)
        final_obj = self._parse(final_resp, TacticalMonth)
        
        # Fallback: если исправление сломало JSON, возвращаем исходный черновик, чтобы не падать с ошибкой
        if final_obj:
            return final_obj
        else:
            logger.error("Failed to parse remedied tactics. Falling back to draft.")
            return draft_obj

    # ==========================================
    # MAIN CONVERSATION LOOP
    # ==========================================

    async def run_conversation(self, user_text: str) -> str:
        phase = self.memory.get_planning_phase()
        
        if user_text == "/reset_planning":
            self.memory.set_planning_phase("IDLE")
            deleted = self.memory._clean_planning_artifacts()
            return f"❌ Планирование отменено. Все черновики удалены ({deleted} шт)."

        if user_text == "APPROVE_CURRENT_STAGE":
            if phase == "PHASE_1_HIERARCHY": user_text = "Все отлично, утверждаю структуру."
            elif phase == "PHASE_2_ROADMAP": user_text = "План по месяцам устраивает."
            elif phase == "PHASE_3_TACTICS": user_text = "Тактика супер, сохраняй."
            else: return "⚠️ Нечего утверждать сейчас."

        # --- PHASE 0: ИНТЕРВЬЮ (СБОР ДАННЫХ) ---
        if phase == "PHASE_0_INTERVIEW":
            draft_goal = self._get_temp_goal_context()
            
            sys_prompt = f"""
            Ты — Стратегический Интервьюер LifeOS.
            ВАЖНО: Мы обсуждаем цель: "{draft_goal}".
            
            Твоя задача: Проверить ИСТОРИЮ ЧАТА ниже. 
            Если данные (Текущий уровень, Время, Бюджет/Ресурсы) УЖЕ ЕСТЬ в истории (даже если пользователь ответил "Да" на твое предложение) -> ВЕРНИ 'READY'.
            
            НЕ ЗАДАВАЙ ВОПРОСЫ ПОВТОРНО!
            
            КРИТЕРИИ ДЛЯ 'READY':
            1. Понятен уровень.
            2. Понятно время.
            3. Понятен бюджет/инструмент.
            
            ЕСЛИ ВСЕ ЕСТЬ (или Юзер сказал "Да"):
            - ВЕРНИ ТОЛЬКО СЛОВО 'READY'.
            """
            
            resp = await self._ask_llm(sys_prompt, user_text)
            
            if "READY" in resp:
                self.memory.save_fact(f"Planning Context: {user_text} (Goal: {draft_goal})", "planning_context")
                self.memory.set_planning_phase("PHASE_1_HIERARCHY")
                return await self.run_conversation("Генерируй структуру")
            
            return resp

        # --- PHASE 1: ИЕРАРХИЯ (ДЕРЕВО ЦЕЛЕЙ) ---
        elif phase == "PHASE_1_HIERARCHY":
            if user_text == "Генерируй структуру":
                draft_goal = self._get_temp_goal_context()
                h = await self._gen_hierarchy(f"Цель: {draft_goal}. Создай структуру.")
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"{report}Вот структура. Утверждаем структуру?"
                return "⚠️ Ошибка генерации. Попробуй уточнить цель."

            intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("PHASE_2_ROADMAP")
                s = self.memory.Session()
                fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_HIERARCHY%")).order_by(UserFact.id.desc()).first()
                h_json = fact.fact_text.replace("TEMP_HIERARCHY: ", "") if fact else "{}"
                # 🔥 FIX: Защита от мусора при чтении
                h_json = self._clean_json(h_json) 
                s.close()
                
                rmap = await self._gen_roadmap(h_json)
                if rmap:
                    self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"{report}\nТаймлайн устраивает? Утверждаем план?"
            
            elif intent.action in ["REVISE", "INFO", "QUESTION"]:
                h = await self._gen_hierarchy(f"Уточни цель.", feedback=intent.feedback_summary)
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"🔄 <b>ОБНОВЛЕННАЯ СТРУКТУРА (v2)</b>\n\n{report}Внес правки ({intent.feedback_summary}). Теперь утверждаем?"

            return await self._ask_llm("Ответь на вопрос пользователя по поводу стратегии.", user_text)

        # --- PHASE 2: ROADMAP (ТАЙМЛАЙН) ---
        elif phase == "PHASE_2_ROADMAP":
            intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("PHASE_3_TACTICS")
                s = self.memory.Session()
                fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                if fact:
                    raw_text = fact.fact_text.replace("TEMP_ROADMAP: ", "")
                    # 🔥 FIX: Защита от мусора при чтении
                    clean_text = self._clean_json(raw_text)
                    try:
                        rmap_data = json.loads(clean_text)
                        first_phase = rmap_data['phases'][0]
                        tactics = await self._gen_tactics(first_phase)
                        if tactics:
                            self.memory.save_fact(f"TEMP_TACTICS: {tactics.model_dump_json()}", "planning_temp")
                            report = self._format_tactics(tactics)
                            return f"{report}\nЕсли ок — я зафиксирую эту цель в базе. Утверждаем?"
                    except json.JSONDecodeError:
                        return "⚠️ Ошибка данных Roadmap (JSON corrupted). Напиши /reset."
                s.close()
                return "⚠️ Ошибка данных Roadmap. Напиши /reset."

            elif intent.action in ["REVISE", "INFO"]:
                s = self.memory.Session()
                h_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_HIERARCHY%")).order_by(UserFact.id.desc()).first()
                h_json = h_fact.fact_text.replace("TEMP_HIERARCHY: ", "") if h_fact else "{}"
                # 🔥 FIX
                h_json = self._clean_json(h_json)
                s.close()
                
                rmap = await self._gen_roadmap(h_json, feedback=intent.feedback_summary)
                if rmap:
                    self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"🔄 <b>ОБНОВЛЕННЫЙ ПЛАН</b>\n\n{report}Внес правки. Утверждаем?"

        # --- PHASE 3: TACTICS (ФИНАЛИЗАЦИЯ) ---
        elif phase == "PHASE_3_TACTICS":
            intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                self.memory.set_planning_phase("IDLE")
                s = self.memory.Session()
                rmap_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                
                if rmap_fact:
                    clean_text = self._clean_json(rmap_fact.fact_text.replace("TEMP_ROADMAP: ", ""))
                    final_roadmap = json.loads(clean_text)
                    goal_name = final_roadmap.get("goal_name", "Новая цель")
                    self.memory.save_goal(goal_name, final_roadmap)
                    deleted = self.memory._clean_planning_artifacts()
                    s.close()
                    return f"🚀 <b>Цель '{goal_name}' успешно запущена!</b>\n\nЯ создал стратегию и план на первый месяц. Буду напоминать о задачах и следить за прогрессом.\n(Временные файлы очищены: {deleted})"
                
                s.close()
                return "⚠️ Ошибка сохранения. Данные потеряны. /reset"
                
            elif intent.action == "REVISE":
                s = self.memory.Session()
                rmap_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                if rmap_fact:
                    clean_text = self._clean_json(rmap_fact.fact_text.replace("TEMP_ROADMAP: ", ""))
                    rmap_data = json.loads(clean_text)
                    first_phase = rmap_data['phases'][0]
                    tactics = await self._gen_tactics(first_phase, feedback=intent.feedback_summary)
                    if tactics:
                        report = self._format_tactics(tactics)
                        return f"🔄 <b>ОБНОВЛЕННАЯ ТАКТИКА</b>\n\n{report}Теперь утверждаем?"
                s.close()

        return "Не понял статус. Напиши /reset_planning для сброса."

    # --- МЕТОДЫ РЕВЬЮ (Без изменений) ---
    async def perform_weekly_review(self, plan: str, calendar_facts: str) -> ReviewResult:
        prompt = f"Ревью недели. ПЛАН: {plan}. ФАКТ: {calendar_facts}."
        resp = await self._ask_llm("Аналитик.", prompt, json_mode=True)
        return self._parse(resp, ReviewResult)

    async def perform_monthly_reflection(self, logs: str, roadmap: str) -> str:
        prompt = f"Ревью месяца. Логи: {logs}. Roadmap: {roadmap}."
        return await self._ask_llm("Стратег.", prompt)