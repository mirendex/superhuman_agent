import os
import json
import uuid
import re
import asyncio
import pendulum
from openai import AsyncOpenAI
from typing import Optional, Callable, Awaitable, TYPE_CHECKING
from src.utils.structured_llm import StructuredLLMClient

from src.infrastructure.telemetry import logger, trace_span
from src.infrastructure.security import SecurityGuardrails
from src.infrastructure.container import get_container, ServiceContainer
from src.prompts import get_prompt
from src.tools.calendar_tools import GoogleCalendarManager, GoogleTasksManager
from src.tools.health_tools import GoogleFitManager
from src.tools.executor import ToolExecutor
from src.tools.definitions import get_tools_for_intent, IDLE_TOOLS
from src.utils.html_cleaner import sanitize_html

# Используем Protocol для type hints - избегаем циклических импортов
if TYPE_CHECKING:
    from src.protocols import (
        MemoryProtocol,
        HealthCoachProtocol,
        StrategistProtocol,
    )
    from src.database.repositories import (
        MessagesRepository,
        PendingActionsRepository,
        SystemStateRepository,
        FactsRepository,
    )
    from src.services.token_service import TokenService

# ==========================================
# ОСНОВНОЙ АГЕНТ
# ==========================================

class LifeOSAgent:
    """
    Основной агент LifeOS.
    
    Принимает зависимости через ServiceContainer. Не создаёт их самостоятельно.
    Если зависимости не внедрены - падает с понятной ошибкой.
    """
    
    # Токен-ориентированное управление историей
    # Агрессивные лимиты для экономии токенов
    CONTEXT_WINDOW_TOKENS = 32_000  # Консервативный лимит для избежания "тупления"
    TOKEN_COMPRESSION_THRESHOLD = 0.30  # Сжимаем рано (при 30% заполнении ~9600 токенов)
    HISTORY_KEEP_RECENT = 4  # Последние 4 сообщения (2 пары user/assistant)
    RESERVED_TOKENS_FOR_RESPONSE = 4_000  # Резерв для ответа модели
    MAX_HISTORY_MESSAGES = 10  # Жёсткий лимит (было 15)
    
    # Фоновое сжатие истории
    _compression_lock: asyncio.Lock = None  # Инициализируется в __init__
    _compression_task: Optional[asyncio.Task] = None
    
    def __init__(self, container: ServiceContainer):
        """
        Инициализация агента.
        
        Args:
            container: ServiceContainer с зависимостями. ОБЯЗАТЕЛЕН.
            
        Raises:
            ValueError: Если container не передан.
        """
        if container is None:
            raise ValueError(
                "LifeOSAgent requires a ServiceContainer. "
                "Pass container=init_container() from main.py."
            )
        
        self._container = container
        self.user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        self.llm = StructuredLLMClient(
            model=self.model,
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        
        self.calendar_manager = GoogleCalendarManager()
        self.security = SecurityGuardrails()
        
        # ToolExecutor для выполнения инструментов
        # Инициализируется лениво при первом вызове (после полной инициализации контейнера)
        self._tool_executor: Optional[ToolExecutor] = None
        
        # Фоновое сжатие истории (не блокирует ответ пользователю)
        self._compression_lock = asyncio.Lock()
        self._compression_task: Optional[asyncio.Task] = None
        self._compression_needed = False  # Флаг: нужно ли сжатие после ответа
    
    @property
    def memory(self) -> "MemoryProtocol":
        """
        Возвращает Memory из контейнера.
        
        Raises:
            RuntimeError: Если Memory не зарегистрирован в контейнере.
        """
        return self._container.memory

    @property
    def messages_repo(self) -> "MessagesRepository":
        return self._container.messages_repo

    @property
    def pending_actions_repo(self) -> "PendingActionsRepository":
        return self._container.pending_actions_repo

    @property
    def system_state_repo(self) -> "SystemStateRepository":
        return self._container.system_state_repo

    @property
    def facts_repo(self) -> "FactsRepository":
        return self._container.facts_repo

    @property
    def token_service(self) -> "TokenService":
        return self._container.token_service

    @property
    def client(self) -> AsyncOpenAI:
        """
        Backward-compatible доступ к LLM клиенту.
        Нужен для компонентов, ожидающих `agent.client`.
        """
        return self.llm.base_client
    
    @property
    def health_coach(self) -> "HealthCoachProtocol":
        """
        Возвращает HealthCoach из контейнера.
        
        Raises:
            RuntimeError: Если HealthCoach не зарегистрирован в контейнере.
        """
        return self._container.health_coach
    
    @property
    def strategist(self) -> "StrategistProtocol":
        """
        Возвращает Strategist из контейнера.
        
        Raises:
            RuntimeError: Если Strategist не зарегистрирован в контейнере.
        """
        return self._container.strategist
    
    @property
    def tool_executor(self) -> ToolExecutor:
        """
        Возвращает ToolExecutor (создаётся лениво при первом обращении).
        """
        if self._tool_executor is None:
            self._tool_executor = ToolExecutor(health_coach=self.health_coach)
        return self._tool_executor

    # ==========================================
    # ФОНОВОЕ СЖАТИЕ ИСТОРИИ (Background Compression)
    # ==========================================
    
    async def _check_compression_needed(self) -> None:
        """
        Быстрая проверка нужно ли сжатие (не блокирует).
        Только устанавливает флаг - сжатие запускается отдельно.
        """
        try:
            message_count = await self.messages_repo.get_message_count()
            if message_count >= self.MAX_HISTORY_MESSAGES:
                self._compression_needed = True
                logger.info(f"📊 История: {message_count} сообщений — сжатие запланировано (фоновое)")
                return
            
            # Проверка по токенам (быстрая операция)
            history_tokens = await self.messages_repo.count_history_tokens(self.token_service.count_tokens)
            max_history_tokens = int(
                (self.CONTEXT_WINDOW_TOKENS - self.RESERVED_TOKENS_FOR_RESPONSE) 
                * self.TOKEN_COMPRESSION_THRESHOLD
            )
            
            if history_tokens >= max_history_tokens:
                self._compression_needed = True
                logger.info(f"📊 История: {history_tokens:,} токенов (лимит: {max_history_tokens:,}) — сжатие запланировано (фоновое)")
        except Exception as e:
            logger.warning(f"Ошибка проверки сжатия: {e}")
    
    async def schedule_background_compression(self) -> None:
        """
        Запускает сжатие истории в фоновом режиме.
        Вызывать ПОСЛЕ отправки ответа пользователю.
        
        Особенности:
        - Не блокирует основной поток
        - Использует lock для предотвращения параллельных сжатий
        - Логирует результат
        """
        if not self._compression_needed:
            return
        
        # Сбрасываем флаг сразу
        self._compression_needed = False
        
        # Если уже есть активная задача сжатия — не запускаем новую
        if self._compression_task and not self._compression_task.done():
            logger.debug("Сжатие уже выполняется, пропускаем")
            return
        
        # Запускаем фоновую задачу
        self._compression_task = asyncio.create_task(
            self._do_background_compression(),
            name="history_compression"
        )
    
    async def _do_background_compression(self) -> None:
        """
        Выполняет сжатие истории (внутренний метод).
        Использует lock для thread-safety.
        """
        async with self._compression_lock:
            try:
                logger.info("🗜️ Запуск фонового сжатия истории...")
                start_time = asyncio.get_event_loop().time()
                
                success = await self.memory.compress_history(
                    llm_client=self.llm,
                    model=self.model,
                    keep_recent=self.HISTORY_KEEP_RECENT
                )
                
                elapsed = asyncio.get_event_loop().time() - start_time
                
                if success:
                    logger.info(f"✅ Фоновое сжатие завершено за {elapsed:.1f}с")
                else:
                    logger.debug(f"Сжатие не требуется (мало сообщений)")
                    
            except Exception as e:
                logger.warning(f"❌ Ошибка фонового сжатия: {e}")

    @trace_span("llm_call")
    async def _safe_api_call(self, **kwargs):
        return await self.llm.create_chat(**kwargs)

    @trace_span("classify_intent")
    async def _classify_intent(self, user_text: str) -> str:
        try:
            resp = await self._safe_api_call(
                model=self.model,
                messages=[{
                    "role": "system", 
                    "content": get_prompt("core_agent.intent_classifier")
                }, {"role": "user", "content": user_text}],
                response_format={"type": "json_object"}
            )
            data = json.loads(resp.choices[0].message.content)
            return data.get("intent", "CHAT")
        except: return "CHAT"

    # --- ОБНОВЛЕННЫЙ МЕТОД В КЛАССЕ LifeOSAgent ---
    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        
        # 1. Загружаем данные параллельно
        profile_task = self.memory.get_profile_str()
        goals_task = self.memory.get_active_goals_context()
        summary_task = self.memory.get_last_conversation_summary() # <--- Читаем сводку
        
        profile, goals, summary = await asyncio.gather(profile_task, goals_task, summary_task)
        
        if 0 <= now.hour < 5: part_of_day = "ГЛУБОКАЯ НОЧЬ"
        elif 5 <= now.hour < 12: part_of_day = "УТРО"
        elif 12 <= now.hour < 18: part_of_day = "ДЕНЬ"
        elif 18 <= now.hour < 23: part_of_day = "ВЕЧЕР"
        else: part_of_day = "НОЧЬ"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            today_ev = await self.calendar_manager.get_compact_events(
                now.to_date_string(), 
                days=2, 
                max_events=12
            )
        except: 
            today_ev = "Нет данных."
        
        # 2. Собираем контекст. Сводку ставим высоко, чтобы задать предысторию.
        context_parts = [
            f"📅 СЕЙЧАС: {time_str} (День недели: {now.format('dddd', locale='ru')})",
            f"TZ: {self.user_tz}",
            summary.text,      # <--- Вставляем "РАНЕЕ В ДИАЛОГЕ"
            profile.text,
            goals.text,
            f"📆 КАЛЕНДАРЬ (Ближайшие 48ч):{today_ev}"
        ]
        
        return "\n".join([p for p in context_parts if p])

    @trace_span("agent_run")
    async def run(self, user_text: str, progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None):
        """
        Основная точка входа для обработки сообщения пользователя.
        
        Args:
            user_text: Текст сообщения пользователя
            progress_callback: Асинхронная функция для отправки прогресс-сообщений.
                                Сигнатура: async def callback(status: str, emoji: str) -> None
        """
        
        # Вспомогательная функция для отправки прогресса
        async def report_progress(status: str, emoji: str = "⏳"):
            if progress_callback:
                await progress_callback(status, emoji)
        
        # 0. Сохраняем сообщение пользователя в историю
        await self.messages_repo.add_message({
            "role": "user", 
            "content": user_text,
            "timestamp": pendulum.now().to_iso8601_string()
        })
        
        # 0a. Проверяем нужно ли фоновое сжатие (БЕЗ БЛОКИРОВКИ)
        # Сжатие будет выполнено ПОСЛЕ ответа пользователю через schedule_background_compression()
        await self._check_compression_needed()
        
        # 1. Проверка безопасности
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. ПЕРЕХВАТ СИСТЕМНЫХ КОМАНД СБРОСА
        if user_text.strip() == "/reset_planning":
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            deleted_count = await self.facts_repo.delete_planning_artifacts()
            return f"❌ Создание стратегии отменено. Все временные данные удалены ({deleted_count}). Календарь не затронут."

        if user_text.strip() == "/full_reset":
            await self._container.ensure_db_initialized()

            await self.messages_repo.clear_history()
            await self.system_state_repo.reset_all({"planning_phase": "IDLE"})

            deleted_facts = 0
            if self.facts_repo:
                deleted_facts = await self.facts_repo.delete_all_except_categories(["strategy_tactics"])

            await self._container.profile_repo.reset_profile()
            await self.pending_actions_repo.clear_all()
            await self._container.nutrition_repo.clear_all()
            await self._container.reviews_repo.clear_all()

            if self._container.has_auth_service():
                self._container.auth_service.reset_google_connection()

            GoogleCalendarManager.disable_connection()
            GoogleTasksManager.disable_connection()
            GoogleFitManager.disable_connection()

            return (
                "🧹 Полный сброс выполнен.\n"
                "— Настройки и память очищены\n"
                "— Google отключён\n"
                "— Стратегии и глобальные цели сохранены\n"
                f"(Удалено фактов: {deleted_facts})"
            )
            
        if user_text.strip() == "/reset":
            await self.messages_repo.clear_history()
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            return "🧹 Чат очищен."
            
        # 3. Обработка системных событий
        if user_text.startswith("SYSTEM_EVENT:") or user_text.startswith("SYSTEM_WAKEUP:"):  # <--- Добавлено SYSTEM_WAKEUP
            return await self._handle_chat_mode(user_text, report_progress, intent="CALENDAR")
        
        # 4. Классификация намерения и определение фазы
        intent = await self._classify_intent(user_text)
        current_phase = await self.system_state_repo.get_state("planning_phase", "IDLE")

        # --- ЛОГИКА МАРШРУТИЗАЦИИ ---
        
        # Если мы в процессе планирования, ЛЮБОЕ сообщение (кроме явной отмены) отправляем Стратегу.
        if current_phase != "IDLE":
             await report_progress("🧠 Работаю над стратегией...", "🎯")
             return sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))

        # Запуск новой цели -> переход к Стратегу
        if intent == "NEW_GOAL":
            await report_progress("🎯 Запускаю планирование цели...", "🚀")
            await self.system_state_repo.set_state("planning_phase", "PHASE_0_INTERVIEW")
            await self.memory.save_fact(f"TEMP_GOAL_CONTEXT: {user_text}", "planning_temp")
            return sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))
            
        # Обычный чат / Команды
        extra_instruction = ""
        if intent == "STRATEGY_UPDATE":
            extra_instruction = "\n\nSYSTEM ENFORCEMENT: Пользователь меняет долгосрочные планы. Вызови update_strategy и почисти память от черновиков."
        
        return self.security.sanitize_output(
            await self._handle_chat_mode(user_text + extra_instruction, report_progress, intent=intent)
        )

    async def _handle_chat_mode(
        self, 
        user_text: str, 
        report_progress: Optional[Callable[[str, str], Awaitable[None]]] = None,
        intent: str = "CALENDAR"
    ) -> str:
        """
        Режим 'Умного помощника' с доступом к инструментам.
        
        Args:
            user_text: Текст пользователя
            report_progress: Callback для прогресса
            intent: Классифицированный intent для динамической загрузки инструментов
        """
        context_str = await self._construct_context()
        
        # Загружаем системный промпт из YAML
        system_prompt = get_prompt("core_agent.system_prompt", context=context_str)

        messages = [
            {"role": "system", "content": system_prompt},
        ] + await self.messages_repo.get_recent_history(10) + [{"role": "user", "content": user_text}]
        
        # 💡 Динамическая загрузка инструментов на основе intent
        # Экономит ~60-70% токенов на описание инструментов
        tools = get_tools_for_intent(intent)
        logger.info(f"Intent: {intent} -> загружено {len(tools)} инструментов (вместо {len(IDLE_TOOLS)})")

        turn_count = 0
        max_turns = 10
        tool_usage: dict[str, int] = {}

        approval_ids: list[int] = []
        current_batch_id: str | None = None

        while turn_count < max_turns:
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=tools, tool_choice="auto"
                )
            except Exception as e: return f"⚠️ Error: {e}"

            ai_msg = response.choices[0].message
            
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Готово."
                content, inline_checkins = self._extract_inline_checkins(content)
                for checkin in inline_checkins:
                    try:
                        await self.tool_executor.execute("schedule_checkin", checkin)
                    except Exception as e:
                        logger.warning(f"Inline check-in scheduling failed: {e}")
                await self.messages_repo.add_message({"role": "assistant", "content": content})
                return sanitize_html(content)

            messages.append(ai_msg)
            
            # Stuck Detector (Предохранитель от зацикливания)
            if turn_count == 5:
                logger.warning("Agent is stuck loop > 5. Injecting guidance.")
                messages.append({
                    "role": "system", 
                    "content": get_prompt("core_agent.stuck_warning")
                })

            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name

                # Детектор повторного использования инструмента в рамках одного ответа
                tool_usage[fn_name] = tool_usage.get(fn_name, 0) + 1
                if tool_usage[fn_name] == 3:
                    logger.warning(f"Tool loop detected for {fn_name}. Injecting warning.")
                    messages.append({
                        "role": "system",
                        "content": (
                            f"SYSTEM WARNING: You are using tool '{fn_name}' for the 3rd time in this turn. "
                            "If previous attempts failed, STOP trying the same parameters. "
                            "Ask the user for clarification or use 'find_calendar_slots'."
                        )
                    })

                exec_result = None
                if not self.security.validate_tool_usage(fn_name):
                    res = "Circuit Breaker Blocked: Too many requests."
                else:
                    args = json.loads(tool.function.arguments)

                    if self.tool_executor.is_sensitive_tool(fn_name) and current_batch_id is None:
                        current_batch_id = uuid.uuid4().hex
                    
                    # 🔄 Прогресс-сообщения через ToolExecutor
                    if report_progress:
                        progress_msg = self.tool_executor.get_progress_message(fn_name)
                        if progress_msg:
                            msg, emoji = progress_msg
                            await report_progress(msg, emoji)
                    
                    # ✨ Выполнение через ToolExecutor (вместо громоздкого if/elif)
                    exec_result = await self.tool_executor.execute(fn_name, args, batch_id=current_batch_id)

                    # --- NEW: HANDLE CONFIRMATION REQUEST ---
                    if exec_result.requires_approval:
                        if exec_result.approval_id not in approval_ids:
                            approval_ids.append(exec_result.approval_id)
                        continue

                    res = exec_result.result
                    
                    # Специальная обработка для log_nutrition (требует короткий комментарий)
                    if exec_result.requires_short_response:
                        messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})
                        messages.append({
                            "role": "system", 
                            "content": exec_result.short_response_prompt or ""
                        })
                        try:
                            final_resp = await self._safe_api_call(
                                model=self.model, messages=messages, max_tokens=100
                            )
                            comment = final_resp.choices[0].message.content.strip()
                        except:
                            comment = ""
                        full_response = f"{res}\n\n💬 {comment}" if comment else res
                        await self.messages_repo.add_message({"role": "assistant", "content": full_response})
                        return sanitize_html(full_response)
                
                if exec_result is None or not exec_result.requires_approval:
                    messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": str(res)})

            if approval_ids:
                logger.info("⏸️ Stopping agent loop for user confirmation.")
                container = get_container()
                previews: list[str] = []
                for action_id in approval_ids:
                    action = await container.pending_actions_repo.get_action(action_id)
                    if action and action.preview_text:
                        previews.append(action.preview_text)

                if current_batch_id:
                    await container.system_state_repo.set_state(
                        f"approval_batch:{current_batch_id}",
                        json.dumps({"approved": [], "rejected": []}, ensure_ascii=False),
                    )

                summary_header = f"Нужно подтверждение для {len(approval_ids)} действий."
                if previews:
                    preview_block = "\n\n".join([f"{i+1}. {p}" for i, p in enumerate(previews)])
                    summary_text = f"{summary_header}\n\n{preview_block}"
                else:
                    summary_text = summary_header

                batch_suffix = f";BATCH:{current_batch_id}" if current_batch_id else ""
                approval_tag = f"[APPROVAL_REQUIRED:{','.join(str(i) for i in approval_ids)}{batch_suffix}]"
                return f"{summary_text}\n\n{approval_tag}"
            
            turn_count += 1

        return "⚠️ Слишком много шагов."


    def _extract_inline_checkins(self, text: str) -> tuple[str, list[dict]]:
        """
        Извлекает inline-теги чек-инов из текста и возвращает очищенный текст.
        Формат тега: [schedule_checkin(YYYY-MM-DD HH:MM, "контекст")]
        или [scheduled_checkin(...)].
        """
        if not text:
            return text, []

        pattern = re.compile(r"\[(?:schedule|scheduled)_checkin\((.*?)\)\]", re.DOTALL)
        matches = pattern.findall(text)
        if not matches:
            return text, []

        checkins: list[dict] = []
        for inner in matches:
            inner = inner.strip()
            if "," not in inner:
                continue
            time_part, context_part = inner.split(",", 1)
            time_str = time_part.strip().strip("\"").strip("'")
            context_str = context_part.strip().strip("\"").strip("'")
            if time_str and context_str:
                checkins.append({"time": time_str, "context": context_str})

        cleaned_text = pattern.sub("", text)
        cleaned_text = re.sub(r"\n{3,}", "\n\n", cleaned_text).strip()
        return cleaned_text, checkins
    
