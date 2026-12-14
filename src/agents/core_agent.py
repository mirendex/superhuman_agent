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

# Use Protocol for type hints to avoid cyclic imports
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
# CORE AGENT
# ==========================================

class LifeOSAgent:
    """
    Main LifeOS agent.

    Receives dependencies via ServiceContainer and does not create them itself.
    If dependencies are missing, it fails with a clear error.
    """
    
    # Token-oriented history management
    # Aggressive limits to reduce token usage
    CONTEXT_WINDOW_TOKENS = 32_000  # Conservative limit to avoid degradation
    TOKEN_COMPRESSION_THRESHOLD = 0.30  # Compress early (30% fill ~= 9600 tokens)
    HISTORY_KEEP_RECENT = 4  # Last 4 messages (2 user/assistant pairs)
    RESERVED_TOKENS_FOR_RESPONSE = 4_000  # Reserved for model response
    MAX_HISTORY_MESSAGES = 10  # Hard cap (was 15)
    
    # Background history compression
    _compression_lock: asyncio.Lock = None  # Initialized in __init__
    _compression_task: Optional[asyncio.Task] = None
    
    def __init__(self, container: ServiceContainer):
        """
        Agent initialization.

        Args:
            container: ServiceContainer with dependencies. REQUIRED.

        Raises:
            ValueError: If container is not provided.
        """
        if container is None:
            raise ValueError(
                "LifeOSAgent requires a ServiceContainer. "
                "Pass container=init_container() from main.py."
            )
        
        self._container = container
        self.user_tz = os.getenv("USER_TIMEZONE", "UTC")
        self.model = os.environ["LLM_MODEL_NAME"]
        self.llm = StructuredLLMClient(
            model=self.model,
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Agent"}
        )
        
        self._calendar_manager: Optional[GoogleCalendarManager] = None
        self.security = SecurityGuardrails()
        
        # ToolExecutor for tool execution
        # Lazily initialized on first use (after full container init)
        self._tool_executor: Optional[ToolExecutor] = None
        
        # Background history compression (non-blocking for user response)
        self._compression_lock = asyncio.Lock()
        self._compression_task: Optional[asyncio.Task] = None
        self._compression_needed = False  # Flag: compression needed after response
    
    @property
    def memory(self) -> "MemoryProtocol":
        """
        Return Memory from container.

        Raises:
            RuntimeError: If Memory is not registered in container.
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
        Backward-compatible access to LLM client.
        Needed for components expecting `agent.client`.
        """
        return self.llm.base_client
    
    @property
    def health_coach(self) -> "HealthCoachProtocol":
        """
        Return HealthCoach from container.

        Raises:
            RuntimeError: If HealthCoach is not registered in container.
        """
        return self._container.health_coach
    
    @property
    def strategist(self) -> "StrategistProtocol":
        """
        Return Strategist from container.

        Raises:
            RuntimeError: If Strategist is not registered in container.
        """
        return self._container.strategist
    
    @property
    def calendar_manager(self) -> GoogleCalendarManager:
        """Return GoogleCalendarManager (lazy-initialized on first access)."""
        if self._calendar_manager is None:
            self._calendar_manager = GoogleCalendarManager()
        return self._calendar_manager

    @calendar_manager.setter
    def calendar_manager(self, value) -> None:
        self._calendar_manager = value

    @property
    def tool_executor(self) -> ToolExecutor:
        """Return ToolExecutor (lazy-initialized on first access)."""
        if self._tool_executor is None:
            self._tool_executor = ToolExecutor(health_coach=self.health_coach)
        return self._tool_executor

    # ==========================================
    # BACKGROUND HISTORY COMPRESSION
    # ==========================================
    
    async def _check_compression_needed(self) -> None:
        """
        Fast non-blocking check whether compression is needed.
        Only sets a flag; compression starts separately.
        """
        try:
            message_count = await self.messages_repo.get_message_count()
            if message_count >= self.MAX_HISTORY_MESSAGES:
                self._compression_needed = True
                logger.info(f"📊 History: {message_count} messages — compression scheduled (background)")
                return
            
            # Token-based check (fast operation)
            history_tokens = await self.messages_repo.count_history_tokens(self.token_service.count_tokens)
            max_history_tokens = int(
                (self.CONTEXT_WINDOW_TOKENS - self.RESERVED_TOKENS_FOR_RESPONSE) 
                * self.TOKEN_COMPRESSION_THRESHOLD
            )
            
            if history_tokens >= max_history_tokens:
                self._compression_needed = True
                logger.info(f"📊 History: {history_tokens:,} tokens (limit: {max_history_tokens:,}) — compression scheduled (background)")
        except Exception as e:
            logger.warning(f"Compression check error: {e}")
    
    async def schedule_background_compression(self) -> None:
        """
        Start history compression in background mode.
        Call AFTER sending response to user.

        Features:
        - Non-blocking main flow
        - Uses lock to prevent parallel compression
        - Logs result
        """
        if not self._compression_needed:
            return
        
        # Reset flag immediately
        self._compression_needed = False
        
        # If compression task is already active, do not start another
        if self._compression_task and not self._compression_task.done():
            logger.debug("Compression already running, skipping")
            return
        
        # Start background task
        self._compression_task = asyncio.create_task(
            self._do_background_compression(),
            name="history_compression"
        )
    
    async def _do_background_compression(self) -> None:
        """
        Execute history compression (internal method).
        Uses lock for thread-safety.
        """
        async with self._compression_lock:
            try:
                logger.info("🗜️ Starting background history compression...")
                start_time = asyncio.get_event_loop().time()
                
                success = await self.memory.compress_history(
                    llm_client=self.llm,
                    model=self.model,
                    keep_recent=self.HISTORY_KEEP_RECENT
                )
                
                elapsed = asyncio.get_event_loop().time() - start_time
                
                if success:
                    logger.info(f"✅ Background compression finished in {elapsed:.1f}s")
                else:
                    logger.debug("Compression not required (few messages)")
                    
            except Exception as e:
                logger.warning(f"❌ Background compression error: {e}")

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
            intent = data.get("intent", "CHAT")
            logger.debug(f"📌 Intent classified: {intent!r} for {user_text[:60]!r}")
            return intent
        except Exception:
            return "CHAT"

    # --- Updated method in LifeOSAgent ---
    async def _construct_context(self) -> str:
        now = pendulum.now(self.user_tz)
        
        # 1. Load data in parallel
        profile_task = self.memory.get_profile_str()
        goals_task = self.memory.get_active_goals_context()
        summary_task = self.memory.get_last_conversation_summary()
        
        profile, goals, summary = await asyncio.gather(profile_task, goals_task, summary_task)
        
        if 0 <= now.hour < 5: part_of_day = "DEEP NIGHT"
        elif 5 <= now.hour < 12: part_of_day = "MORNING"
        elif 12 <= now.hour < 18: part_of_day = "DAY"
        elif 18 <= now.hour < 23: part_of_day = "EVENING"
        else: part_of_day = "NIGHT"
        
        time_str = f"{now.to_datetime_string()} | {now.format('h:mm A')} | {part_of_day}"

        try:
            today_ev = await self.calendar_manager.get_compact_events(
                now.to_date_string(), 
                days=2, 
                max_events=12
            )
        except Exception:
            today_ev = "No data."

        # 2. Energy Score — inject once per day, starting from 5:00 AM
        energy_block = ""
        if now.hour >= 5:
            today_str = now.to_date_string()
            shown_date = await self.system_state_repo.get_state("energy_score_shown_date", "")
            if shown_date != today_str:
                try:
                    fit = GoogleFitManager()
                    energy_text = await fit.get_energy_score()
                    energy_block = f"⚡ ENERGY SCORE (first message today):\n{energy_text}"
                    await self.system_state_repo.set_state("energy_score_shown_date", today_str)
                except Exception as e:
                    logger.warning(f"Energy Score context fetch error: {e}")

        # 3. Build context. Place summary near top to preserve prior narrative.
        context_parts = [
            f"📅 NOW: {time_str} (Weekday: {now.format('dddd', locale='en')})",
            f"TZ: {self.user_tz}",
            summary.text,
            profile.text,
            goals.text,
            f"📆 CALENDAR (Next 48h):{today_ev}",
            energy_block,
        ]
        
        return "\n".join([p for p in context_parts if p])

    @trace_span("agent_run")
    async def run(self, user_text: str, progress_callback: Optional[Callable[[str, str], Awaitable[None]]] = None):
        """
        Main entry point for handling user messages.

        Args:
            user_text: User message text
            progress_callback: Async callback for progress updates.
                                Signature: async def callback(status: str, emoji: str) -> None
        """
        
        # Helper function for progress updates
        async def report_progress(status: str, emoji: str = "⏳"):
            if progress_callback:
                await progress_callback(status, emoji)

        logger.info(f"💬 User: {user_text[:120]!r}")

        # 0. Save user message into history
        await self.messages_repo.add_message({
            "role": "user", 
            "content": user_text,
            "timestamp": pendulum.now().to_iso8601_string()
        })
        
        # 0a. Check if background compression is needed (NON-BLOCKING)
        # Compression will run AFTER responding via schedule_background_compression()
        await self._check_compression_needed()
        
        # 1. Safety check
        if not self.security.check_input_safety(user_text):
            return "⚠️ Blocked by safety filters."

        # 2. INTERCEPT SYSTEM RESET COMMANDS
        if user_text.strip() == "/reset_planning":
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            deleted_count = await self.facts_repo.delete_planning_artifacts()
            return f"❌ Strategy creation cancelled. All temporary data removed ({deleted_count}). Calendar was not changed."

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
                "🧹 Full reset completed.\n"
                "— Settings and memory cleared\n"
                "— Google disconnected\n"
                "— Strategies and global goals preserved\n"
                f"(Facts removed: {deleted_facts})"
            )
            
        if user_text.strip() == "/reset":
            await self.messages_repo.clear_history()
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            return "🧹 Chat cleared."
            
        # 3. Handle system events
        if user_text.startswith("SYSTEM_EVENT:") or user_text.startswith("SYSTEM_WAKEUP:"):
            return await self._handle_chat_mode(user_text, report_progress, intent="CALENDAR")
        
        # 4. Intent classification and phase detection
        intent = await self._classify_intent(user_text)
        current_phase = await self.system_state_repo.get_state("planning_phase", "IDLE")

        # --- ROUTING LOGIC ---
        
        # If planning is active, route ANY message (except explicit cancel) to Strategist.
        if current_phase != "IDLE":
             await report_progress("🧠 Working on your strategy...", "🎯")
             return sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))

        # New goal flow -> hand over to Strategist
        if intent == "NEW_GOAL":
            await report_progress("🎯 Starting goal planning...", "🚀")
            await self.system_state_repo.set_state("planning_phase", "PHASE_0_INTERVIEW")
            await self.memory.save_fact(f"TEMP_GOAL_CONTEXT: {user_text}", "planning_temp")
            return sanitize_html(await self.strategist.run_conversation(user_text, progress_callback))
            
        # Regular chat / command flow
        extra_instruction = ""
        if intent == "STRATEGY_UPDATE":
            extra_instruction = "\n\nSYSTEM ENFORCEMENT: User is updating long-term plans. Call update_strategy and clear draft artifacts from memory."
        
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
        Smart assistant mode with tool access.

        Args:
            user_text: User text
            report_progress: Progress callback
            intent: Classified intent for dynamic tool loading
        """
        context_str = await self._construct_context()
        
        # Load system prompt from YAML
        system_prompt = get_prompt("core_agent.system_prompt", context=context_str)

        messages = [
            {"role": "system", "content": system_prompt},
        ] + await self.messages_repo.get_recent_history(10) + [{"role": "user", "content": user_text}]
        
        # 💡 Dynamic tool loading based on intent
        # Saves ~60-70% of tool description tokens
        tools = get_tools_for_intent(intent)
        logger.info(f"Intent: {intent} -> loaded {len(tools)} tools (instead of {len(IDLE_TOOLS)})")

        turn_count = 0
        max_turns = 10
        tool_usage: dict[str, int] = {}

        approval_ids: list[int] = []
        current_batch_id: str | None = None

        while turn_count < max_turns:
            logger.debug(f"🔄 LLM turn {turn_count + 1}/{max_turns} | messages={len(messages)} | tools={len(tools)}")
            try:
                response = await self._safe_api_call(
                    model=self.model, messages=messages, tools=tools, tool_choice="auto"
                )
            except Exception as e: return f"⚠️ Error: {e}"

            ai_msg = response.choices[0].message
            
            if not ai_msg.tool_calls:
                content = ai_msg.content or "Done."
                logger.debug(f"💬 Final response ({len(content)} chars): {content[:120]!r}")
                content, inline_checkins = self._extract_inline_checkins(content)
                for checkin in inline_checkins:
                    try:
                        await self.tool_executor.execute("schedule_checkin", checkin)
                    except Exception as e:
                        logger.warning(f"Inline check-in scheduling failed: {e}")
                await self.messages_repo.add_message({"role": "assistant", "content": content})
                return sanitize_html(content)

            messages.append(ai_msg)
            
            # Stuck detector (loop safeguard)
            if turn_count == 5:
                logger.warning("Agent is stuck loop > 5. Injecting guidance.")
                messages.append({
                    "role": "system", 
                    "content": get_prompt("core_agent.stuck_warning")
                })

            for tool in ai_msg.tool_calls:
                fn_name = tool.function.name
                logger.debug(f"🔧 Tool call requested: {fn_name} | args={tool.function.arguments[:200]}")

                # Detect repeated tool usage within one response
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
                    try:
                        args = json.loads(tool.function.arguments or "{}")
                    except json.JSONDecodeError as e:
                        # Let the model fix its own arguments instead of failing the whole reply.
                        logger.warning(f"Invalid JSON arguments for {fn_name}: {e}")
                        messages.append({
                            "role": "tool", "tool_call_id": tool.id, "name": fn_name,
                            "content": f"Error: arguments are not valid JSON ({e}). Call the tool again with valid JSON.",
                        })
                        continue

                    if self.tool_executor.is_sensitive_tool(fn_name) and current_batch_id is None:
                        current_batch_id = uuid.uuid4().hex
                    
                    # 🔄 Progress updates via ToolExecutor
                    if report_progress:
                        progress_msg = self.tool_executor.get_progress_message(fn_name)
                        if progress_msg:
                            msg, emoji = progress_msg
                            await report_progress(msg, emoji)
                    
                    # ✨ Execute via ToolExecutor (instead of bulky if/elif)
                    exec_result = await self.tool_executor.execute(fn_name, args, batch_id=current_batch_id)

                    # --- NEW: HANDLE CONFIRMATION REQUEST ---
                    if exec_result.requires_approval:
                        if exec_result.approval_id not in approval_ids:
                            approval_ids.append(exec_result.approval_id)
                        continue

                    res = exec_result.result
                    
                    # Special handling for log_nutrition (requires short comment)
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
                            comment = (final_resp.choices[0].message.content or "").strip()
                        except Exception as e:
                            logger.warning(f"Nutrition comment failed: {e}")
                            comment = ""
                        full_response = f"{res}\n\n💬 {comment}" if comment else res
                        await self.messages_repo.add_message({"role": "assistant", "content": full_response})
                        return sanitize_html(full_response)
                
                if exec_result is None or not exec_result.requires_approval:
                    content = self.security.mark_untrusted_tool_output(fn_name, str(res))
                    messages.append({"role": "tool", "tool_call_id": tool.id, "name": fn_name, "content": content})

            if approval_ids:
                logger.info("⏸️ Stopping agent loop for user confirmation.")
                container = get_container()

                if current_batch_id:
                    await container.system_state_repo.set_state(
                        f"approval_batch:{current_batch_id}",
                        json.dumps({"approved": [], "rejected": []}, ensure_ascii=False),
                    )


                summary_text = ""

                batch_suffix = f";BATCH:{current_batch_id}" if current_batch_id else ""
                approval_tag = f"[APPROVAL_REQUIRED:{','.join(str(i) for i in approval_ids)}{batch_suffix}]"
                return f"{summary_text}\n\n{approval_tag}".strip()
            
            turn_count += 1

        return "⚠️ Too many steps."


    def _extract_inline_checkins(self, text: str) -> tuple[str, list[dict]]:
        """
        Extract inline check-in tags and return cleaned text.
        Tag format: [schedule_checkin(YYYY-MM-DD HH:MM, "context")]
        or [scheduled_checkin(...)].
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
    
