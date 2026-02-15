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
# DATA MODELS (PYDANTIC)
# ==========================================

class PhaseSubGoal(BaseModel):
    title: str = Field(..., description="Task title")
    description: str = Field(..., description="Success criteria (Definition of Done)")
    estimated_hours: int = Field(..., description="Estimated time (hours)")

class GoalNodeL2(BaseModel):
    category_name: str = Field(..., description="Pillar name (Stellar/Objective)")
    objectives: List[PhaseSubGoal] = Field(..., description="List of concrete objectives")

class GoalHierarchy(BaseModel):
    main_goal: str = Field(..., description="Clear name of primary goal")
    pillars: List[GoalNodeL2] = Field(..., description="Core pillars for achieving the goal")

class RoadmapPhase(BaseModel):
    phase_name: str = Field(..., description="Phase name (e.g. 'Month 1: Foundation')")
    description: str = Field(..., description="Main focus of this phase")
    key_topics: List[str] = Field(..., description="Topics/tasks completed in this phase")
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
    action: Literal["APPROVE", "REVISE", "QUESTION", "INFO", "WAIT"] = Field(..., description="User action type")
    feedback_summary: str = Field(..., description="Short summary of edit request or question")

# ==========================================
# AGENT CLASS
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

    # --- HELPER METHODS ---

    def _get_current_date(self) -> str:
        return pendulum.now(tz=self.user_tz).format("D MMMM YYYY", locale="ru")

    async def _get_full_context(self, query_text: str = "") -> str:
        base_ctx = await self.memory.get_profile_str()
        active_goals = await self.memory.get_active_goals_context()
        relevant_facts = ""
        if query_text:
            relevant_facts = await self.memory.search_relevant_facts(query_text)
        return f"{base_ctx.text}\n\n{active_goals.text}\n\n🧠 Extra facts:\n{relevant_facts.text if query_text else ''}"
    
    async def _get_temp_fact_text(self, pattern: str) -> Optional[str]:
        return await self.facts_repo.get_temp_fact(pattern)

    async def _get_temp_goal_context(self) -> str:
        fact_text = await self._get_temp_fact_text("TEMP_GOAL_CONTEXT:")
        return fact_text.replace("TEMP_GOAL_CONTEXT: ", "") if fact_text else "New goal"

    async def _build_messages(self, system_prompt: str, user_text: str) -> List[dict]:
        """Build LLM messages with context and recent history."""
        date_str = self._get_current_date()
        full_system = f"TODAY: {date_str}. TZ: {self.user_tz}.\n{system_prompt}"
        msgs = [{"role": "system", "content": full_system}]
        msgs += await self.messages_repo.get_recent_history(10)
        msgs.append({"role": "user", "content": user_text})
        return msgs

    # --- OUTPUT FORMATTING (HTML) ---
    def _format_hierarchy(self, h: GoalHierarchy) -> str:
        """Format hierarchy with visual markers."""
        report = f"🏰 <b>STRATEGIC ARCHITECTURE: {h.main_goal}</b>\n\n"
        for pillar in h.pillars:
            report += f"🏛 <b>{pillar.category_name}</b>\n"
            for obj in pillar.objectives:
                report += f"   🔸 {obj.title} (⏱ <i>{obj.estimated_hours}h</i>)\n"
            report += "\n"
        return report

    def _format_roadmap(self, r: StrategicRoadmap) -> str:
        """Format roadmap with phases."""
        report = f"🗺 <b>ROADMAP ({r.total_duration_months} months)</b>\n"
        report += f"🏔 Goal: {r.goal_name}\n\n"
        for i, phase in enumerate(r.phases, 1):
            icon = "🚀" if i == 1 else "⚓️" if i == len(r.phases) else "📍"
            
            report += f"{icon} <b>{phase.phase_name}</b>\n"
            report += f"   🎯 <i>Focus: {phase.description}</i>\n"
            for topic in phase.key_topics[:3]: 
                report += f"      ▫️ {topic}\n"
            report += "\n"
        return report

    def _format_tactics(self, t: TacticalMonth) -> str:
        """Format tactical plan."""
        report = f"⚔️ <b>TACTICAL PLAN: {t.month_name}</b>\n\n"
        for week in t.weeks:
            report += f"📆 <b>{week.week_dates}</b>\n"
            report += f"   🔥 <i>Main goal: {week.week_goal}</i>\n"
            for task in week.key_tasks:
                report += f"      ✅ {task}\n"
            report += "\n"
        return report

    # --- LLM GENERATORS (Structured Outputs via instructor) ---

    @retry(retry=retry_if_exception_type((APIConnectionError, RateLimitError)), stop=stop_after_attempt(3))
    async def _ask_llm_text(self, system_prompt: str, user_text: str) -> str:
        """Get plain text response from LLM (without structuring)."""
        msgs = await self._build_messages(system_prompt, user_text)
        return await self.llm.create_text(msgs)

    async def _analyze_intent(self, phase: str, user_text: str) -> UserIntent:
        """Classify user intent with guaranteed schema."""
        system = get_prompt("strategist.intent_classifier", phase=phase)
        msgs = await self._build_messages(system, user_text)
        return await self.llm.create(UserIntent, msgs)

    async def _summarize_interview(self, goal: str) -> str:
        """Create structured summary of all interview-phase responses."""
        # Get expanded history (up to 30 messages to capture whole interview)
        history = await self.messages_repo.get_recent_history(30)
        
        # Format history into readable text
        interview_lines = []
        for msg in history:
            role = "👤 User" if msg.get("role") == "user" else "🤖 Assistant"
            content = msg.get("content", "")
            interview_lines.append(f"{role}: {content}")
        
        interview_history = "\n".join(interview_lines)
        
        # Generate summary via LLM
        system_prompt = get_prompt("strategist.interview_summary_prompt",
                                   goal=goal,
                                   interview_history=interview_history)
        msgs = [{"role": "system", "content": system_prompt}]
        
        summary = await self.llm.create_text(msgs)
        return summary if summary else "Summary unavailable"

    async def _gen_hierarchy(self, goal: str, feedback: str = "") -> GoalHierarchy:
        """Generate goal hierarchy with guaranteed Pydantic schema."""
        context = await self._get_full_context(goal)
        feedback_instr = get_prompt("strategist.feedback_instruction_template", feedback=feedback) if feedback else ""
        
        prompt = get_prompt("strategist.hierarchy_prompt", 
                           context=context, 
                           goal=goal, 
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.architect"), prompt)
        return await self.llm.create(GoalHierarchy, msgs)

    async def _gen_roadmap(self, hierarchy_json: str, feedback: str = "") -> StrategicRoadmap:
        """Generate roadmap with guaranteed Pydantic schema."""
        context = await self._get_full_context("timeline")
        feedback_instr = get_prompt("strategist.feedback_instruction_short", feedback=feedback) if feedback else ""
        
        prompt = get_prompt("strategist.roadmap_prompt",
                           context=context,
                           hierarchy_json=hierarchy_json,
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.visionary"), prompt)
        return await self.llm.create(StrategicRoadmap, msgs)

    async def _gen_tactics(self, phase_obj: dict, feedback: str = "") -> TacticalMonth:
        """Generate tactical plan with HealthCoach audit."""
        context = await self._get_full_context("weekly plan")
        current_date = pendulum.now(tz=self.user_tz).to_date_string()
        calendar_density = get_calendar_density_tool({"date": current_date})
        
        feedback_instr = get_prompt("strategist.feedback_instruction_short", feedback=feedback) if feedback else ""
        phase_info = f"PHASE: {phase_obj.get('phase_name')}. TASKS: {json.dumps(phase_obj.get('key_topics', []), ensure_ascii=False)}"
        
        prompt = get_prompt("strategist.tactics_prompt",
                           context=context,
                           calendar_density=calendar_density,
                           phase_info=phase_info,
                           feedback_instruction=feedback_instr)
        msgs = await self._build_messages(get_prompt("strategist.roles.tactician"), prompt)
        draft_obj = await self.llm.create(TacticalMonth, msgs)
        
        if not draft_obj: 
            return None 

        # HealthCoach audit (pass JSON representation)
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
        
        # Fallback: if remediation fails, return original draft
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
        Main strategist conversation loop.
        
        Args:
            user_text: User message text
            progress_callback: Progress callback function
        """
        # Helper for progress updates
        async def report_progress(status: str, emoji: str = "⏳"):
            if progress_callback:
                await progress_callback(status, emoji)
        
        phase = await self.system_state_repo.get_state("planning_phase", "IDLE")
        force_approve = user_text == "APPROVE_CURRENT_STAGE"
        
        if user_text == "/reset_planning":
            await self.system_state_repo.set_state("planning_phase", "IDLE")
            deleted = await self.facts_repo.delete_planning_artifacts()
            return f"❌ Planning cancelled. All drafts removed ({deleted})."

        if force_approve and phase not in {"PHASE_1_HIERARCHY", "PHASE_2_ROADMAP", "PHASE_3_TACTICS"}:
            return "⚠️ Nothing to approve right now."

        # --- PHASE 0: INTERVIEW (DATA COLLECTION) ---
        if phase == "PHASE_0_INTERVIEW":
            draft_goal = await self._get_temp_goal_context()
            
            sys_prompt = get_prompt("strategist.interview_prompt", goal=draft_goal)
            
            await report_progress("💬 Analyzing response...", "🤔")
            resp = await self._ask_llm_text(sys_prompt, user_text)
            
            if "READY" in resp:
                # Save complete interview summary instead of only last message
                await report_progress("📝 Saving interview results...", "✉️")
                interview_summary = await self._summarize_interview(draft_goal)
                await self.memory.save_fact(
                    f"Planning Context for '{draft_goal}':\n{interview_summary}", 
                    "planning_context"
                )
                logger.info(f"Interview summary saved: {interview_summary[:200]}...")
                await self.system_state_repo.set_state("planning_phase", "PHASE_1_HIERARCHY")
                return await self.run_conversation("Generate structure", progress_callback)
            
            return resp

        # --- PHASE 1: HIERARCHY (GOAL TREE) ---
        elif phase == "PHASE_1_HIERARCHY":
            if user_text == "Generate structure":
                await report_progress("🎯 Building goal structure...", "🏗️")
                draft_goal = await self._get_temp_goal_context()
                h = await self._gen_hierarchy(f"Goal: {draft_goal}. Create structure.")
                if h:
                    await self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"{report}Here is the structure. Approve it?"
                return "⚠️ Generation error. Try clarifying the goal."

            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Approved via button")
            else:
                await report_progress("🤔 Analyzing your reply...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("🗺️ Building roadmap...", "📅")
                await self.system_state_repo.set_state("planning_phase", "PHASE_2_ROADMAP")
                h_fact_text = await self._get_temp_fact_text("TEMP_HIERARCHY")
                h_json = h_fact_text.replace("TEMP_HIERARCHY: ", "") if h_fact_text else "{}"
                h_json = self._clean_json(h_json) 
                
                rmap = await self._gen_roadmap(h_json)
                if rmap:
                    await self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"{report}\nDoes the timeline work? Approve plan?"
            
            elif intent.action in ["REVISE", "INFO", "QUESTION"]:
                await report_progress("🔄 Rebuilding structure...", "🔧")
                h = await self._gen_hierarchy("Refine the goal.", feedback=intent.feedback_summary)
                if h:
                    await self.memory.save_fact(f"TEMP_HIERARCHY: {h.model_dump_json()}", "planning_temp")
                    report = self._format_hierarchy(h)
                    return f"🔄 <b>UPDATED STRUCTURE (v2)</b>\n\n{report}Applied edits ({intent.feedback_summary}). Approve now?"

            return await self._ask_llm_text("Answer the user's strategy-related question.", user_text)

        # --- PHASE 2: ROADMAP (TIMELINE) ---
        elif phase == "PHASE_2_ROADMAP":
            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Approved via button")
            else:
                await report_progress("🤔 Analyzing your reply...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("⚡ Generating tactical plan...", "📊")
                await self.system_state_repo.set_state("planning_phase", "PHASE_3_TACTICS")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                if rmap_fact_text:
                    raw_text = rmap_fact_text.replace("TEMP_ROADMAP: ", "")
                    clean_text = self._clean_json(raw_text)
                    try:
                        rmap_data = json.loads(clean_text)
                        first_phase = rmap_data['phases'][0]
                        await report_progress("🧠 Running health audit on plan...", "🏥")
                        tactics = await self._gen_tactics(first_phase)
                        if tactics:
                            await self.memory.save_fact(f"TEMP_TACTICS: {tactics.model_dump_json()}", "planning_temp")
                            report = self._format_tactics(tactics)
                                return f"{report}\nIf this looks good, I will store this goal in DB. Approve?"
                    except json.JSONDecodeError:
                            return "⚠️ Roadmap data error (JSON corrupted). Run /reset."
                        return "⚠️ Roadmap data error. Run /reset."

            elif intent.action in ["REVISE", "INFO"]:
                await report_progress("🔄 Rebuilding roadmap...", "🗺️")
                h_fact_text = await self._get_temp_fact_text("TEMP_HIERARCHY")
                h_json = h_fact_text.replace("TEMP_HIERARCHY: ", "") if h_fact_text else "{}"
                h_json = self._clean_json(h_json)
                
                rmap = await self._gen_roadmap(h_json, feedback=intent.feedback_summary)
                if rmap:
                    await self.memory.save_fact(f"TEMP_ROADMAP: {rmap.model_dump_json()}", "planning_temp")
                    report = self._format_roadmap(rmap)
                    return f"🔄 <b>UPDATED PLAN</b>\n\n{report}Edits applied. Approve?"

        # --- PHASE 3: TACTICS (FINALIZATION) ---
        elif phase == "PHASE_3_TACTICS":
            if force_approve:
                intent = UserIntent(action="APPROVE", feedback_summary="Approved via button")
            else:
                await report_progress("🤔 Analyzing your reply...", "💭")
                intent = await self._analyze_intent(phase, user_text)
            
            if intent.action == "APPROVE":
                await report_progress("💾 Saving strategy to database...", "✅")
                await self.system_state_repo.set_state("planning_phase", "IDLE")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                
                if rmap_fact_text:
                    clean_text = self._clean_json(rmap_fact_text.replace("TEMP_ROADMAP: ", ""))
                    final_roadmap = json.loads(clean_text)
                    goal_name = final_roadmap.get("goal_name", "New goal")
                    
                    # 🔥 Save tactics as separate fact for fast access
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
                    return f"🚀 <b>Goal '{goal_name}' launched successfully!</b>\n\nI created the strategy and first-month plan. I will remind you about tasks and track progress.\n(Temporary artifacts cleared: {deleted})"
                
                return "⚠️ Save error. Data lost. /reset"
                
            elif intent.action == "REVISE":
                await report_progress("🔄 Rebuilding tactics...", "⚡")
                rmap_fact_text = await self._get_temp_fact_text("TEMP_ROADMAP")
                if rmap_fact_text:
                    clean_text = self._clean_json(rmap_fact_text.replace("TEMP_ROADMAP: ", ""))
                    rmap_data = json.loads(clean_text)
                    first_phase = rmap_data['phases'][0]
                    await report_progress("🧠 Running health audit on plan...", "🏥")
                    tactics = await self._gen_tactics(first_phase, feedback=intent.feedback_summary)
                    if tactics:
                        report = self._format_tactics(tactics)
                        return f"🔄 <b>UPDATED TACTICS</b>\n\n{report}Approve now?"

        return "Unknown status. Use /reset_planning to reset."

    # --- REVIEW METHODS ---
    async def perform_weekly_review(self, plan: str, calendar_facts: str) -> ReviewResult:
        """Run weekly review with guaranteed schema."""
        prompt = get_prompt("strategist.weekly_review_prompt", plan=plan, calendar_facts=calendar_facts)
        msgs = await self._build_messages(get_prompt("strategist.roles.analyst"), prompt)
        return await self.llm.create(ReviewResult, msgs)

    async def perform_monthly_reflection(self, logs: str, roadmap: str) -> str:
        """Run monthly reflection (text response)."""
        prompt = get_prompt("strategist.monthly_review_prompt", logs=logs, roadmap=roadmap)
        return await self._ask_llm_text(get_prompt("strategist.roles.strategist"), prompt)
    
    # --- LEGACY: JSON cleanup for backward compatibility with stored data ---
    @staticmethod
    def _clean_json(text: str) -> str:
        """
        Minimal JSON cleanup for backward compatibility.
        New data is generated via instructor and usually needs no cleanup.
        """
        import re
        text = text.strip()
        # Remove markdown wrapper if present
        if "```" in text:
            match = re.search(r'```(?:json)?(.*?)```', text, re.DOTALL)
            if match:
                text = match.group(1).strip()
        # Cut trailing garbage after last closing brace
        last_brace = max(text.rfind('}'), text.rfind(']'))
        if last_brace != -1 and last_brace < len(text) - 1:
            text = text[:last_brace + 1]
        return text