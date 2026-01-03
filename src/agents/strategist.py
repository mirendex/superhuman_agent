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

# ==========================================
# МОДЕЛИ ДАННЫХ
# ==========================================

class PhaseSubGoal(BaseModel):
    title: str = Field(..., description="Название задачи")
    description: str = Field(..., description="Критерий успеха / Зачем это нужно")
    estimated_hours: int = Field(..., description="Оценка времени (часы)")

class GoalNodeL2(BaseModel):
    category_name: str = Field(..., description="Название направления (Столп/Pillar)")
    objectives: List[PhaseSubGoal] = Field(..., description="Список конкретных задач")

class GoalHierarchy(BaseModel):
    main_goal: str
    pillars: List[GoalNodeL2]

class RoadmapPhase(BaseModel):
    phase_name: str = Field(..., description="Название фазы (строго формат 'Месяц Год: Название')")
    description: str = Field(..., description="Главная цель этапа")
    key_topics: List[str] = Field(..., description="Список ключевых задач на этот этап")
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
    summary: str = Field(..., description="Текстовое описание итогов (строка)")
    key_wins: str
    blockers: str
    suggested_changes_for_next_week: str

class UserIntent(BaseModel):
    action: Literal["APPROVE", "REVISE", "QUESTION", "INFO", "WAIT"] = Field(..., description="Тип действия")
    feedback_summary: str = Field(..., description="ВАЖНО: Суть требования пользователя из контекста (например, 'Хочет продлить план до августа')")

# ==========================================
# STRATEGIST AGENT (SYNCED & CONTEXT-AWARE)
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

    # --- HELPERS ---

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

    # --- INTENT ANALYZER (CONTEXT-AWARE) ---
    
    async def _analyze_intent(self, phase: str, user_text: str) -> UserIntent:
        system = f"""
        Ты — классификатор намерений. Твоя задача — понять, что хочет пользователь, ИСХОДЯ ИЗ КОНТЕКСТА БЕСЕДЫ.
        Текущая фаза: {phase}.
        
        1. APPROVE: Согласие ("Ок", "Да", "Утверждаю", "Погнали").
        2. REVISE: Критика/Правки ("Не то", "Убери это", "Измени", "Добавь X").
        3. QUESTION: Вопрос ("А почему?", "Что значит?").
        4. INFO: Просто информация или нейтральный ответ.
        
        ВАЖНО: Поле 'feedback_summary' должно содержать СУТЬ правки, даже если в последнем сообщении её нет явно.
        Пример: Если пользователь раньше писал "Хочу в августе", а сейчас пишет "Переделай", то summary = "Пользователь требует переделать план, чтобы он заканчивался в августе".
        ЧИТАЙ ИСТОРИЮ СООБЩЕНИЙ!
        
        JSON: {{ "action": "...", "feedback_summary": "..." }}
        """
        resp = await self._ask_llm(system, user_text, json_mode=True)
        return self._parse(resp, UserIntent)

    # --- GENERATORS ---

    async def _gen_hierarchy(self, goal: str, feedback: str = "") -> GoalHierarchy:
        context = self._get_full_context(goal)
        feedback_instr = f"⚠️ ОБРАТНАЯ СВЯЗЬ: '{feedback}'. Внеси правки, но СОХРАНИ остальные важные части плана." if feedback else ""
        
        prompt = f"""
        Ты — Универсальный Архитектор Целей.
        Контекст пользователя: {context}
        ЦЕЛЬ: "{goal}"
        {feedback_instr}
        
        ЗАДАЧА: Создай структурное Дерево Целей (MECE).
        1. Определи ДОМЕН цели (Здоровье / Бизнес / IT / Релокация и т.д.).
        2. Выдели 3-5 фундаментальных столпов (Pillars).
        3. Детализируй задачи.
        
        JSON: {{"main_goal": "...", "pillars": [{{"category_name": "...", "objectives": [{{"title": "...", "description": "...", "estimated_hours": 4}}]}}]}}
        """
        resp = await self._ask_llm("Ты — Архитектор.", prompt, json_mode=True)
        return self._parse(resp, GoalHierarchy)

    async def _gen_roadmap(self, hierarchy_json: str, feedback: str = "") -> StrategicRoadmap:
        context = self._get_full_context("таймлайн")
        months = [pendulum.now().add(months=i).format("MMMM YYYY", locale="ru") for i in range(12)]
        months_list = ", ".join(months)
        
        feedback_instr = ""
        if feedback:
            feedback_instr = (
                f"⚠️ КРИТИЧЕСКАЯ ПРАВКА: '{feedback}'.\n"
                "Если пользователь указал конкретный месяц финиша (например, Август), план ОБЯЗАН заканчиваться в этом месяце.\n"
                "Игнорируй свои внутренние предположения, если они противоречат прямой просьбе пользователя."
            )
        
        prompt = f"""
        Контекст: {context}. 
        Иерархия целей: {hierarchy_json}.
        ДОСТУПНЫЕ МЕСЯЦЫ: {months_list}.
        {feedback_instr}
        
        ЗАДАЧА: Разложи задачи по месяцам (Roadmap).
        1. Учитывай любые дедлайны из контекста (сезоны, даты экзаменов, визы).
        2. В поле "phase_name" используй СТРОГО формат: "Месяц Год: Название этапа".
        
        JSON: {{"goal_name": "...", "total_duration_months": int, "phases": [{{"phase_name": "Месяц Год: Название", "description": "...", "key_topics": ["..."]}}]}}
        """
        resp = await self._ask_llm("Ты — Визионер.", prompt, json_mode=True)
        return self._parse(resp, StrategicRoadmap)

    async def _gen_tactics(self, phase_obj: dict, feedback: str = "") -> TacticalMonth:
        context = self._get_full_context("план недели")
        weeks = [f"Неделя {i+1}" for i in range(4)]
        
        feedback_instr = ""
        if feedback:
            feedback_instr = f"⚠️ ПРАВКА ТАКТИКИ: '{feedback}'. Обнови план, не теряя фокус Roadmap."
        
        phase_focus = f"""
        ЦЕЛЕВОЙ МЕСЯЦ: {phase_obj.get('phase_name')}
        ГЛАВНАЯ ЦЕЛЬ: {phase_obj.get('description')}
        ЗАДАЧИ ИЗ ROADMAP (ОБЯЗАТЕЛЬНЫЕ):
        {json.dumps(phase_obj.get('key_topics', []), ensure_ascii=False)}
        """
        
        draft_prompt = f"""
        Контекст пользователя: {context}.
        Даты: {weeks}.
        {feedback_instr}
        
        ВХОДНЫЕ ДАННЫЕ (ЭТОТ МЕСЯЦ):
        {phase_focus}
        
        ЗАДАЧА: Распредели задачи по 4 неделям.
        
        ⚠️ СТРОГИЕ ЗАПРЕТЫ:
        1. ЗАПРЕЩЕНО добавлять задачи, которых НЕТ в списке Roadmap для этого месяца.
        2. ЗАПРЕЩЕНО брать задачи из будущего.
        3. Работай только с тем, что дали.
        
        JSON: {{"month_name": "...", "weeks": [{{"week_dates": "...", "week_goal": "...", "key_tasks": ["..."]}}]}}
        """
        draft_resp = await self._ask_llm("Ты — Тактик.", draft_prompt, json_mode=True)
        
        audit_result = await self.health_critic.audit_plan(draft_resp)
        if "APPROVED" in audit_result:
            return self._parse(draft_resp, TacticalMonth)
        else:
            # [FIX] Жестко требуем вернуть ПОЛНЫЙ план, а не список правок
            remedy_prompt = f"""
            КРИТИКА ОТ ВРАЧА: "{audit_result}".
            
            ЗАДАЧА: Перепиши план так, чтобы устранить эти риски (снизь нагрузку, добавь отдых, убери лишнее).
            ВАЖНО: Верни ИСПРАВЛЕННЫЙ ПОЛНЫЙ ПЛАН в том же JSON формате.
            
            JSON: {{"month_name": "...", "weeks": [{{"week_dates": "...", "week_goal": "...", "key_tasks": ["..."]}}]}}
            """
            final_resp = await self._ask_llm("Ты — Тактик.", remedy_prompt, json_mode=True)
            return self._parse(final_resp, TacticalMonth)

    # --- MAIN LOGIC ---

    async def run_conversation(self, user_text: str) -> str:
        phase = self.memory.get_planning_phase()
        
        if phase == "PHASE_0_INTERVIEW":
            sys = """
            Ты — Умный Аналитик (LifeOS). 
            Твоя цель — понять, готовы ли мы планировать.
            
            АЛГОРИТМ:
            1. Определи Домен Цели (о чем речь?).
            2. Выдели 2-3 критических ресурса для ЭТОГО домена (Например, для переезда -> Деньги/Статус; для спорта -> Здоровье).
            3. Оцени текст пользователя.
            
            ПРАВИЛА ПРИНЯТИЯ РЕШЕНИЙ:
            - СИТУАЦИЯ А (Данные есть): Пользователь написал детали (цифры, сроки, текущий статус) -> Ответь 'READY'.
            - СИТУАЦИЯ Б (Данных мало): Пользователь написал только "Хочу X" (без подробностей) -> ЗАДАЙ ВОПРОСЫ про ресурсы.
            
            ВАЖНО:
            - Используй дедукцию для очевидных вещей (Студент -> сессия; Есть бизнес -> есть доход). Не спрашивай очевидное.
            - Не придумывай за пользователя критические ресурсы (деньги, визы), если их нет в тексте.
            """
            resp = await self._ask_llm(sys, user_text)
            
            if "READY" in resp:
                self.memory.save_fact(f"Context: {user_text}", "planning_context")
                self.memory.set_planning_phase("PHASE_1_HIERARCHY")
                h = await self._gen_hierarchy("Цель из контекста")
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "temp")
                    report = f"🌳 <b>СТРАТЕГИЯ: {h.main_goal}</b>\n\n"
                    for p in h.pillars:
                        report += f"🏗 <b>{p.category_name}</b>\n" + "\n".join([f"   ▫️ {o.title}" for o in p.objectives]) + "\n\n"
                    return report + "Я проанализировал вводные. Вот структура. Что скажешь?"
            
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
                    report = f"🗓 <b>ROADMAP ({rmap.total_duration_months} мес)</b>\n\n"
                    for ph in rmap.phases:
                        report += f"📍 <b>{ph.phase_name}</b>\n   {ph.description}\n" + "\n".join([f"   • {t}" for t in ph.key_topics]) + "\n\n"
                    return report + "Таймлайн устраивает?"

            elif intent.action in ["REVISE", "INFO"]:
                h = await self._gen_hierarchy("Цель из контекста", feedback=intent.feedback_summary)
                if h:
                    self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "temp")
                    report = f"🌳 <b>СТРАТЕГИЯ (v2): {h.main_goal}</b>\n\n"
                    for p in h.pillars:
                        report += f"🏗 <b>{p.category_name}</b>\n" + "\n".join([f"   ▫️ {o.title}" for o in p.objectives]) + "\n\n"
                    return report + "Внес правки. Утверждаем?"
            
            return await self._ask_llm("Ответь на вопрос по структуре.", user_text)

        elif phase == "PHASE_2_ROADMAP":
            intent = await self._analyze_intent(phase, user_text)

            if intent.action == "APPROVE":
                self.memory.set_planning_phase("PHASE_3_TACTICS")
                s = self.memory.Session()
                roadmap_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                if roadmap_fact:
                    roadmap_data = json.loads(roadmap_fact.fact_text.replace("TEMP_ROADMAP: ", ""))
                    first_phase = roadmap_data['phases'][0]
                    tactics = await self._gen_tactics(first_phase)
                    if tactics:
                        self.memory.save_goal(tactics.month_name, tactics.model_dump())
                        report = f"⚡️ <b>ТАКТИКА: {tactics.month_name}</b>\n\n"
                        for w in tactics.weeks:
                            report += f"📅 <b>{w.week_dates}</b>: {w.week_goal}\n" + "\n".join([f"   ▫️ {t}" for t in w.key_tasks]) + "\n\n"
                        return report + "Если ок — я сохраню."
                s.close()

            elif intent.action in ["REVISE", "INFO"]:
                s = self.memory.Session()
                last_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_HIERARCHY%")).order_by(UserFact.id.desc()).first()
                h_json = last_fact.fact_text.replace("TEMP_HIERARCHY: ", "") if last_fact else "{}"
                s.close()
                
                # Передаем intent.feedback_summary, который теперь содержит "Хочу до августа"
                rmap = await self._gen_roadmap(h_json, feedback=intent.feedback_summary)
                if rmap:
                    self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "temp")
                    report = f"🗓 <b>ROADMAP (v2)</b>\n\n"
                    for ph in rmap.phases:
                        report += f"📍 <b>{ph.phase_name}</b>\n   {ph.description}\n" + "\n".join([f"   • {t}" for t in ph.key_topics]) + "\n\n"
                    return report + "Обновил таймлайн. Утверждаем?"

            return await self._ask_llm("Ответь на вопрос по таймлайну.", user_text)

        elif phase == "PHASE_3_TACTICS":
            intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                 self.memory.set_planning_phase("IDLE")
                 return "Отлично! План зафиксирован. 🚀"

            if intent.action in ["REVISE", "INFO"]:
                s = self.memory.Session()
                roadmap_fact = s.query(UserFact).filter(UserFact.fact_text.like("TEMP_ROADMAP%")).order_by(UserFact.id.desc()).first()
                if roadmap_fact:
                    roadmap_data = json.loads(roadmap_fact.fact_text.replace("TEMP_ROADMAP: ", ""))
                    first_phase = roadmap_data['phases'][0]
                    tactics = await self._gen_tactics(first_phase, feedback=intent.feedback_summary)
                    if tactics:
                        self.memory.save_goal(tactics.month_name, tactics.model_dump())
                        report = f"⚡️ <b>ТАКТИКА (v2): {tactics.month_name}</b>\n\n"
                        for w in tactics.weeks:
                            report += f"📅 <b>{w.week_dates}</b>: {w.week_goal}\n" + "\n".join([f"   ▫️ {t}" for t in w.key_tasks]) + "\n\n"
                        return report + "Сохраняем?"
                s.close()

        return "Не понял статус. Напиши /reset."

    async def perform_weekly_review(self, plan: str, calendar_facts: str, health_facts: str) -> ReviewResult:
        prompt = f"""
        Ревью недели. ПЛАН: {plan}. ФАКТ: {calendar_facts}. ЗДОРОВЬЕ: {health_facts}.
        ВАЖНО: summary - строка.
        JSON: {{"completion_percentage": int, "summary": "Текст...", "key_wins": "Текст...", "blockers": "Текст...", "suggested_changes_for_next_week": "Текст..."}}
        """
        resp = await self._ask_llm("Ты — Аналитик.", prompt, json_mode=True)
        return self._parse(resp, ReviewResult)

    async def perform_monthly_reflection(self, logs: str, roadmap: str) -> str:
        prompt = f"Ревью месяца HTML. Логи: {logs}. Roadmap: {roadmap}."
        return await self._ask_llm("Ты — Стратег.", prompt)