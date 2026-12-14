import os
import json
import pendulum
from loguru import logger
from openai import AsyncOpenAI
from src.infrastructure.container import ServiceContainer, get_container
from src.tools.health_tools import GoogleFitManager, log_nutrition_tool, get_health_data_tool
from src.prompts import get_prompt, get_prompt_manager

class HealthCoachAgent:
    def __init__(self, container: ServiceContainer | None = None):
        _api_key = os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY")
        _base_url = (
            "https://openrouter.ai/api/v1"
            if os.getenv("OPENROUTER_API_KEY")
            else "https://api.openai.com/v1"
        )
        self.client = AsyncOpenAI(
            api_key=_api_key,
            base_url=_base_url,
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Health"}
        )
        self.model = os.environ["LLM_MODEL_NAME"]
        self._container = container or get_container()
        self.fit_manager = GoogleFitManager()
        
        self.tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "log_nutrition",
                    "description": "Log nutrition (calories/macros) to Google Fit.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "food_item_name": {"type": "string"}, 
                            "calories": {"type": "integer"}, 
                            "protein": {"type": "integer"}, 
                            "fat": {"type": "integer"}, 
                            "carbs": {"type": "integer"}, 
                            "meal_type": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]}
                        }, 
                        "required": ["food_item_name", "calories"]
                    }
                }
            },
            {
                "type": "function",
                "function": {
                    "name": "get_health_data",
                    "description": "Get data: steps, sleep, recovery (heart rate), weight, calories.",
                    "parameters": {
                        "type": "object", 
                        "properties": {
                            "metric_type": {"type": "string", "enum": ["steps", "sleep", "recovery", "weight", "calories"]}, 
                            "date": {"type": "string", "description": "YYYY-MM-DD or 'today'"}
                        }, 
                        "required": ["metric_type", "date"]
                    }
                }
            }
        ]

    @property
    def memory(self):
        return self._container.memory

    @property
    def profile_repo(self):
        return self._container.profile_repo

    @property
    def facts_repo(self):
        return self._container.facts_repo

    async def _get_profile_str(self) -> str:
        profile = await self.profile_repo.get_profile()
        if not profile:
            return "👤 **Profile** (not filled)"

        health_issues = await self.facts_repo.get_recent_health_issues(limit=2)
        recent_facts = await self.facts_repo.get_recent_facts(limit=5)

        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **ACTIVE ISSUES**:\n" + "\n".join([f"- {f.text}" for f in health_issues])

        fact_list = [f"- {f.text}" for f in recent_facts]
        return (
            f"👤 **Profile** (Height {profile.height} cm, Weight {profile.weight} kg){issues_str}\n"
            "🧠 **Recent facts**:\n" + "\n".join(fact_list)
        )

    def _calculate_bmi_strategy(self, height_cm: int, weight_kg: float) -> dict:
        """
        Calculates strategy based on medical BMI ranges.
        (Math stays synchronous)
        """
        health_config = get_prompt_manager().get_raw("health_coach") or {}
        bmi_strategies = health_config.get("bmi_strategies", {})
        
        if not height_cm or not weight_kg:
            no_data = bmi_strategies.get("no_data", {})
            return {
                "mode": no_data.get("mode", "MAINTENANCE"), 
                "reason": no_data.get("reason", "No height/weight data"), 
                "target_modifier": no_data.get("target_modifier", 1.0), 
                "advice": no_data.get("advice", "Update your profile.")
            }
            
        height_m = height_cm / 100
        bmi = weight_kg / (height_m ** 2)
        
        if bmi < 18.5:
            strategy = bmi_strategies.get("underweight", {})
            return {
                "mode": strategy.get("mode", "📈 BULKING"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 1.15),
                "advice": strategy.get("advice", "")
            }
        elif bmi > 25.0:
            strategy = bmi_strategies.get("overweight", {})
            return {
                "mode": strategy.get("mode", "📉 CUTTING"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 0.85),
                "advice": strategy.get("advice", "")
            }
        else:
            strategy = bmi_strategies.get("normal", {})
            return {
                "mode": strategy.get("mode", "⚖️ MAINTENANCE / RECOMPOSITION"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 1.0),
                "advice": strategy.get("advice", "")
            }

    # 🔥 FIX: Added async
    async def _get_daily_calorie_budget(self) -> str:
        """Calculates dynamic calorie budget based on BMI."""
        try:
            # 🔥 FIX: Added await
            user_data = await self.profile_repo.get_profile()
            height = user_data.height
            weight = user_data.weight
            
            strategy = self._calculate_bmi_strategy(height, weight)
            
            now = pendulum.now()
            start_day = int(now.start_of('day').timestamp() * 1000)
            end_day = int(now.timestamp() * 1000)
            
            try:
                # Keep async-compatible if implementation changes
                active_cals_str = await self.fit_manager.get_calories_expended(start_day, end_day)
                active_cals = int(active_cals_str)
            except Exception:
                active_cals = 500
            
            if weight and height:
                bmr = int(10 * weight + 6.25 * height - 5 * 30 + 5)
            else:
                bmr = 1800 
            
            total_expenditure = bmr + active_cals
            target = int(total_expenditure * strategy['target_modifier'])
            
            return (
                f"MODE (AUTO-BMI): {strategy['mode']}\n"
                f"📊 Basis: {strategy['reason']}\n"
                f"🔥 Today's expenditure: ~{total_expenditure} kcal (BMR {bmr} + Activity {active_cals}).\n"
                f"🎯 TARGET: {target} kcal.\n"
                f"💡 Advice: {strategy['advice']}"
            )
        except Exception as e:
            return f"Budget calculation error: {e}"

    # 🔥 FIX: Added async
    async def _get_system_message(self, user_profile: str):
        # 🔥 FIX: Added await
        active_goal = await self.memory.get_active_goals_context()
        calorie_context = await self._get_daily_calorie_budget()
        
        return {
            "role": "system",
            "content": get_prompt("health_coach.system_prompt",
                                 calorie_context=calorie_context,
                                 active_goal=active_goal.text,
                                 user_profile=user_profile)
        }

    async def run_consultation(self, query: str, context_data: str = "") -> str:
        # 🔥 FIX: Added await
        profile = await self._get_profile_str()
        
        # 🔥 FIX: Added await for async method call
        system_msg = await self._get_system_message(profile)
        
        messages = [
            system_msg,
            {"role": "user", "content": f"Context data: {context_data}\nUser question: {query}"}
        ]

        try:
            response = await self.client.chat.completions.create(
                model=self.model, messages=messages, tools=self.tools_schema, tool_choice="auto"
            )
            ai_msg = response.choices[0].message
            
            if ai_msg.tool_calls:
                messages.append(ai_msg)
                nutrition_result = None
                
                for tool_call in ai_msg.tool_calls:
                    fn_name = tool_call.function.name
                    args = json.loads(tool_call.function.arguments)
                    
                    result_str = ""
                    try:
                        if fn_name == "log_nutrition":
                            result_str = await log_nutrition_tool(args)
                            nutrition_result = result_str
                        elif fn_name == "get_health_data":
                            result_str = str(await get_health_data_tool(args))
                    except Exception as tool_err:
                        result_str = f"Error in tool {fn_name}: {tool_err}"
                    
                    messages.append({
                        "role": "tool", "tool_call_id": tool_call.id, 
                        "name": fn_name, "content": result_str
                    })
                
                if nutrition_result:
                    messages.append({
                        "role": "system",
                        "content": "Food was logged. Reply BRIEFLY: only 1-2 sentences of commentary."
                    })
                    
                    final_resp = await self.client.chat.completions.create(
                        model=self.model, messages=messages, max_tokens=150
                    )
                    comment = final_resp.choices[0].message.content.strip()
                    return f"{nutrition_result}\n\n💬 {comment}"
                
                final_resp = await self.client.chat.completions.create(
                    model=self.model, messages=messages
                )
                return final_resp.choices[0].message.content
            
            return ai_msg.content
        except Exception as e:
            return f"Health Coach error: {e}"

    # --- CRITIC (RED TEAMING) ---
    async def audit_plan(self, plan_text: str) -> str:
        """Reviews Strategist plan for risks, considering BMI."""
        # 🔥 FIX: Added await
        profile = await self._get_profile_str()
        budget_info = await self._get_daily_calorie_budget()
        
        try:
            recovery = await self.fit_manager.get_recovery_status()
            weight_trend = await self.fit_manager.get_weight_trend()
        except Exception:
            recovery = "No data"
            weight_trend = "No data"
        
        bio_context = (
            f"📊 **BIOMETRICS**:\n"
            f"- {budget_info}\n"
            f"- Recovery status: {recovery}\n"
            f"- Weight: {weight_trend}\n"
        )
        
        prompt = get_prompt("health_coach.audit_prompt",
                   bio_context=bio_context,
                   profile=profile,
                   plan_text=plan_text)
        
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}]
            )
            return resp.choices[0].message.content
        except Exception as e:
            # Fail open: a critic outage should not block planning, but it must be visible.
            logger.warning(f"Health audit unavailable, plan passed without review: {e}")
            return "APPROVED"
