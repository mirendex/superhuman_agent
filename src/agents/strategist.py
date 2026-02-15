import os
import json
import pendulum
from typing import List, Literal, Optional, Callable, Awaitable
from pydantic import BaseModel, Field
from loguru import logger
from tenacity import retry, stop_after_attempt, retry_if_exception_type
from openai import APIConnectionError, RateLimitError

from src.infrastructure.container import ServiceContainer, get_container
from src.agents.health_coach import HealthCoachAgent
from src.tools.calendar_tools import get_calendar_density_tool
from src.utils.structured_llm import StructuredLLMClient
from src.prompts import get_prompt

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
    def __init__(self, container: Optional[ServiceContainer] = None):
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        self.llm = StructuredLLMClient(
            model=self.model,
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Strategist"}
        )
        self._container = container or get_container()
        try:
            self.health_critic = self._container.health_coach
        except Exception:
            self.health_critic = HealthCoachAgent()

    @property
    def memory(self):
        return self._container.memory

    @property
    def messages_repo(self):
        return self._container.messages_repo

    @property
    def facts_repo(self):
        return self._container.facts_repo

    @property
    def system_state_repo(self):
        return self._container.system_state_repo

    @property
    def goals_repo(self):
        return self._container.goals_repo

    # --- ВСПОМОГАТЕЛЬНЫЕ МЕТОДЫ ---

    def _get_current_date(self) -> str:
        return pendulum.now(tz=self.user_tz).format("D MMMM YYYY", locale="ru")

    async def _get_full_context(self, query_text: str = "") -> str:
        base_ctx = await self.memory.get_profile_str()
        active_goals = await self.memory.get_active_goals_context()
        relevant_facts = ""
        if query_text:
            relevant_facts = await self.memory.search_relevant_facts(query_text)
        return f"{base_ctx.text}\n\n{active_goals.text}\n\n🧠 Доп. факты:\n{relevant_facts.text if query_text else ''}"
    
    async def _get_temp_fact_text(self, pattern: str) -> Optional[str]:
        return await self.facts_repo.get_temp_fact(pattern)

    async def _get_temp_goal_context(self) -> str:
        fact_text = await self._get_temp_fact_text("TEMP_GOAL_CONTEXT:")
        return fact_text.replace("TEMP_GOAL_CONTEXT: ", "") if fact_text else "Новая цель"

    async def _build_messages(self, system_prompt: str, user_text: str) -> List[dict]:
        """Формирует список сообщений для LLM с контекстом и историей."""
        date_str = self._get_current_date()
        full_system = f"СЕГОДНЯ: {date_str}. TZ: {self.user_tz}.\n{system_prompt}"
        msgs = [{"role": "system", "content": full_system}]
        msgs += await self.messages_repo.get_recent_history(10)
        msgs.append({"role": "user", "content": user_text})
        return msgs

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

    # --- LLM GENERATORS (Structured Outputs via instructor) ---

    @retry(retry=retry_if_exception_type((APIConnectionError, RateLimitError)), stop=stop_after_attempt(3))
    async def _ask_llm_text(self, system_prompt: str, user_text: str) -> str:
        """Получает текстовый ответ от LLM (без структурирования)."""
        msgs = await self._build_messages(system_prompt, user_text)
        return await self.llm.create_text(msgs)

    async def _analyze_intent(self, phase: str, user_text: str) -> UserIntent:
        """Классифицирует намерение пользователя с гарантированной схемой."""
        system = get_prompt("strategist.intent_classifier", phase=phase)
        msgs = await self._build_messages(system, user_text)
        return await self.llm.create(UserIntent, msgs)

    async def _summarize_interview(self, goal: str) -> str:
        """Создаёт структурированное резюме всех ответов из фазы интервью."""
        # Получаем расширенную историю (до 30 сообщений чтобы захватить всё интервью)
        history = await self.messages_repo.get_recent_history(30)
        
        # Форматируем историю в читаемый текст
        interview_lines = []
        for msg in history:
            role = "👤 Пользователь" if msg.get("role") == "user" else "🤖 Ассистент"
            content = msg.get("content", "")
            interview_lines.append(f"{role}: {content}")
        
        interview_history = "\n".join(interview_lines)
        
        # Генерируем саммари через LLM
        system_prompt = get_prompt("strategist.interview_summary_prompt",
                                   goal=goal,
                                   interview_history=interview_history)
        msgs = [{"role": "system", "content": system_prompt}]
        
        summary = await self.llm.create_text(msgs)
        return summary if summary else "Резюме недоступно"

    async def _gen_hierarchy(self, goal: str, feedback: str = "") -> GoalHierarchy:
        """Генерирует иерархию целей с гарантированной Pydantic схемой."""
        context = await self._get_full_context(goal)
        feedback_instr = get_prompt("strategist.feedback_instruction_template", feedback=feedback) if feedback else ""
        
        prompt = get_prompt("strategist.hierarchy_prompt", 
                           context=context, 
                           goal=goal, 
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.architect"), prompt)
        return await self.llm.create(GoalHierarchy, msgs)

    async def _gen_roadmap(self, hierarchy_json: str, feedback: str = "") -> StrategicRoadmap:
        """Генерирует дорожную карту с гарантированной Pydantic схемой."""
        context = await self._get_full_context("таймлайн")
        feedback_instr = get_prompt("strategist.feedback_instruction_short", feedback=feedback) if feedback else ""
        
        prompt = get_prompt("strategist.roadmap_prompt",
                           context=context,
                           hierarchy_json=hierarchy_json,
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.visionary"), prompt)
        return await self.llm.create(StrategicRoadmap, msgs)

    async def _gen_tactics(self, phase_obj: dict, feedback: str = "") -> TacticalMonth:
        """Генерирует тактический план с проверкой HealthCoach."""
        context = await self._get_full_context("план недели")
        current_date = pendulum.now(tz=self.user_tz).to_date_string()
        calendar_density = get_calendar_density_tool({"date": current_date})
        
        feedback_instr = get_prompt("strategist.feedback_instruction_short", feedback=feedback) if feedback else ""
        phase_info = f"ЭТАП: {phase_obj.get('phase_name')}. ЗАДАЧИ: {json.dumps(phase_obj.get('key_topics', []), ensure_ascii=False)}"
        
        prompt = get_prompt("strategist.tactics_prompt",
                           context=context,
                           calendar_density=calendar_density,
                           phase_info=phase_info,
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.tactician"), prompt)
        draft_obj = await self.llm.create(TacticalMonth, msgs)
        
        if not draft_obj: 
            return None 

        # Проверка HealthCoach (передаём JSON представление)
        draft_json = draft_obj.model_dump_json()
        audit_result = await self.health_critic.audit_plan(draft_json)
        if "APPROVED" in audit_result:
            return draft_obj
        
        logger.warning(f"Tactics rejected by Health Coach: {audit_result}")
        remedy_prompt = get_prompt("strategist.tactics_remedy_prompt",
                                  audit_result=audit_result,
                                  draft_json=draft_json)
        
        remedy_msgs = await self._build_messages(get_prompt("strategist.roles.tactician_fix"), remedy_prompt)
        final_obj = await self.llm.create(TacticalMonth, remedy_msgs)
        
        # Fallback: если исправление не удалось, возвращаем исходный черновик
        if final_obj:
            return final_obj
        else:
            logger.error("Failed to generate remedied tactics. Falling back to draft.")
            return draft_obj

    # ==========================================
    # MAIN CONVERSATION LOOP
    # ==========================================

    async def run_conversation(
        self, 
        user_text: str, 
        progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None
    ) -> str:
        """
        Главный цикл конверсации стратега.
        
        Args:
            user_text: Текст сообщения пользователя
            progress_callback: Функция для отправки прогресс-сообщений
        """
        # Вспомогательная функция для отправки прогресса
        async def report_progress(status: str, emoji: str = "⏳"):
            if progress_callback:
                await progress_callback(status, emoji)
        
        phase = await self.system_state_repo.get_state("planning_phase", "IDLE")
        force_approve = user_text == "APPROVE_CURRENT_STAGE"
        
        if user_text == "/reset_planning":
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            deleted = await self.facts_repo.delete_planning_artifacts()
            return f"❌ Планирование отменено. Все черновики удалены ({deleted} шт)."

        if force_approve and phase not in {"PHASE_1_HIERARCHY", "PHASE_2_ROADMAP", "PHASE_3_TACTICS"}:
            return "⚠️ Нечего утверждать сейчас."

        # --- PHASE 0: ИНТЕРВЬЮ (СБОР ДАННЫХ) ---
        if phase == "PHASE_0_INTERVIEW":
            draft_goal = await self._get_temp_goal_context()
            
            sys_prompt = get_prompt("strategist.interview_prompt", goal=draft_goal)
            
            await report_progress("💬 Анализирую ответ...", "🤔")
            resp = await self._ask_llm_text(sys_prompt, user_text)
            
            if "READY" in resp:
                # Создаём полное резюме всего интервью вместо сохранения только последнего сообщения
                await report_progress("📝 Сохраняю результаты интервью...", "✉️")
                interview_summary = await self._summarize_interview(draft_goal)
                await self.memory.save_fact(
                    f"Planning Context for '{draft_goal}':\n{interview_summary}", 
                    "planning_context"
                )
                logger.info(f"Interview summary saved: {interview_summary[:200]}...")
                await self.system_state_repo.set_state("planning_phase", "PHASE_1_HIERARCHY")
                return await self.run_conversation("Генерируй структуру", progress_callback)
            
            return resp

        # --- PHASE 1: ИЕРАРХИЯ (ДЕРЕВО ЦЕЛЕЙ) ---
        elif phase == "PHASE_1_HIERARCHY":
            if user_text == "Генерируй структуру":
                await report_progress("🎯 Формирую структуру целей...", "🏗️")
                draft_goal = await self._get_temp_goal_context()
                h = await self._gen_hierarchy(f"Цель: {draft_goal}. Создай структуру.")
                if h:
                    await self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"{report}Вот структура. Утверждаем структуру?"
                return "⚠️ Ошибка генерации. Попробуй уточнить цель."

            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Подтверждено кнопкой")
            else:
                await report_progress("🤔 Анализирую ваш ответ...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("🗺️ Строю дорожную карту...", "📅")
                await self.system_state_repo.set_state("planning_phase", "PHASE_2_ROADMAP")
                h_fact_text = await self._get_temp_fact_text("TEMP_HIERARCHY")
                h_json = h_fact_text.replace("TEMP_HIERARCHY: ", "") if h_fact_text else "{}"
                h_json = self._clean_json(h_json) 
                
                rmap = await self._gen_roadmap(h_json)
                if rmap:
                    await self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"{report}\nТаймлайн устраивает? Утверждаем план?"
            
            elif intent.action in ["REVISE", "INFO", "QUESTION"]:
                await report_progress("🔄 Перестраиваю структуру...", "🔧")
                h = await self._gen_hierarchy(f"Уточни цель.", feedback=intent.feedback_summary)
                if h:
                    await self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"🔄 <b>ОБНОВЛЕННАЯ СТРУКТУРА (v2)</b>\n\n{report}Внес правки ({intent.feedback_summary}). Теперь утверждаем?"

            return await self._ask_llm_text("Ответь на вопрос пользователя по поводу стратегии.", user_text)

        # --- PHASE 2: ROADMAP (ТАЙМЛАЙН) ---
        elif phase == "PHASE_2_ROADMAP":
            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Подтверждено кнопкой")
            else:
                await report_progress("🤔 Анализирую ваш ответ...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("⚡ Генерирую тактический план...", "📊")
                await self.system_state_repo.set_state("planning_phase", "PHASE_3_TACTICS")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                if rmap_fact_text:
                    raw_text = rmap_fact_text.replace("TEMP_ROADMAP: ", "")
                    clean_text = self._clean_json(raw_text)
                    try:
                        rmap_data = json.loads(clean_text)
                        first_phase = rmap_data['phases'][0]
                        await report_progress("🧠 Проверяю здоровье плана...", "🏥")
                        tactics = await self._gen_tactics(first_phase)
                        if tactics:
                            await self.memory.save_fact(f"TEMP_TACTICS: {tactics.model_dump_json()}", "planning_temp")
                            report = self._format_tactics(tactics)
                            return f"{report}\nЕсли ок — я зафиксирую эту цель в базе. Утверждаем?"
                    except json.JSONDecodeError:
                        return "⚠️ Ошибка данных Roadmap (JSON corrupted). Напиши /reset."
                return "⚠️ Ошибка данных Roadmap. Напиши /reset."

            elif intent.action in ["REVISE", "INFO"]:
                await report_progress("🔄 Перестраиваю дорожную карту...", "🗺️")
                h_fact_text = await self._get_temp_fact_text("TEMP_HIERARCHY")
                h_json = h_fact_text.replace("TEMP_HIERARCHY: ", "") if h_fact_text else "{}"
                h_json = self._clean_json(h_json)
                
                rmap = await self._gen_roadmap(h_json, feedback=intent.feedback_summary)
                if rmap:
                    await self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"🔄 <b>ОБНОВЛЕННЫЙ ПЛАН</b>\n\n{report}Внес правки. Утверждаем?"

        # --- PHASE 3: TACTICS (ФИНАЛИЗАЦИЯ) ---
        elif phase == "PHASE_3_TACTICS":
            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Подтверждено кнопкой")
            else:
                await report_progress("🤔 Анализирую ваш ответ...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("💾 Сохраняю стратегию в базу...", "✅")
                await self.system_state_repo.set_state("planning_phase", "IDLE")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                
                if rmap_fact_text:
                    clean_text = self._clean_json(rmap_fact_text.replace("TEMP_ROADMAP: ", ""))
                    final_roadmap = json.loads(clean_text)
                    goal_name = final_roadmap.get("goal_name", "Новая цель")
                    
                    # 🔥 Сохраняем тактику как отдельный факт для быстрого доступа
                    tactics_fact_text = await self._get_temp_fact_text("TEMP_TACTICS")
                    if tactics_fact_text:
                        clean_tactics = self._clean_json(tactics_fact_text.replace("TEMP_TACTICS: ", ""))
                        await self.memory.save_fact(
                            f"ACTIVE_TACTICS_JSON: {clean_tactics}",
                            category="strategy_tactics"
                        )
                        logger.info(f"Saved active tactics for goal: {goal_name}")
                    
                    await self.goals_repo.save_goal(goal_name, final_roadmap)
                    deleted = await self.facts_repo.delete_planning_artifacts()
                    return f"🚀 <b>Цель '{goal_name}' успешно запущена!</b>\n\nЯ создал стратегию и план на первый месяц. Буду напоминать о задачах и следить за прогрессом.\n(Временные файлы очищены: {deleted})"
                
                return "⚠️ Ошибка сохранения. Данные потеряны. /reset"
                
            elif intent.action == "REVISE":
                await report_progress("🔄 Перестраиваю тактику...", "⚡")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                if rmap_fact_text:
                    clean_text = self._clean_json(rmap_fact_text.replace("TEMP_ROADMAP: ", ""))
                    rmap_data = json.loads(clean_text)
                    first_phase = rmap_data['phases'][0]
                    await report_progress("🧠 Проверяю здоровье плана...", "🏥")
                    tactics = await self._gen_tactics(first_phase, feedback=intent.feedback_summary)
                    if tactics:
                        report = self._format_tactics(tactics)
                        return f"🔄 <b>ОБНОВЛЕННАЯ ТАКТИКА</b>\n\n{report}Теперь утверждаем?"

        return "Не понял статус. Напиши /reset_planning для сброса."

    # --- МЕТОДЫ РЕВЬЮ ---
    async def perform_weekly_review(self, plan: str, calendar_facts: str) -> ReviewResult:
        """Выполняет недельное ревью с гарантированной схемой."""
        prompt = get_prompt("strategist.weekly_review_prompt", plan=plan, calendar_facts=calendar_facts)
        msgs = await self._build_messages(get_prompt("strategist.roles.analyst"), prompt)
        return await self.llm.create(ReviewResult, msgs)

    async def perform_monthly_reflection(self, logs: str, roadmap: str) -> str:
        """Выполняет месячную рефлексия (текстовый ответ)."""
        prompt = get_prompt("strategist.monthly_review_prompt", logs=logs, roadmap=roadmap)
        return await self._ask_llm_text(get_prompt("strategist.roles.strategist"), prompt)
    
    # --- LEGACY: Очистка JSON для обратной совместимости с сохранёнными данными ---
    @staticmethod
    def _clean_json(text: str) -> str:
        """
        Минимальная очистка JSON для обратной совместимости.
        Новые данные генерируются через instructor и не требуют очистки.
        """
        import re
        text = text.strip()
        # Удаляем markdown обёртку если есть
        if "```" in text:
            match = re.search(r'```(?:json)?(.*?)```', text, re.DOTALL)
            if match:
                text = match.group(1).strip()
        # Отрезаем мусор после последней скобки
        last_brace = max(text.rfind('}'), text.rfind(']'))
        if last_brace != -1 and last_brace < len(text) - 1:
            text = text[:last_brace + 1]
        return text