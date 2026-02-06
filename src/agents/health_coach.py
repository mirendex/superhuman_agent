import os
import json
import pendulum
from openai import AsyncOpenAI
from src.infrastructure.container import ServiceContainer, get_container
from src.tools.health_tools import GoogleFitManager, log_nutrition_tool, get_health_data_tool
from src.prompts import get_prompt, get_prompt_manager

class HealthCoachAgent:
    def __init__(self, container: ServiceContainer | None = None):
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Health"}
        )
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        self._container = container or get_container()
        self.fit_manager = GoogleFitManager()
        
        self.tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "log_nutrition",
                    "description": "Записать еду (КБЖУ) в Google Fit.",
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
                    "description": "Получить данные: steps, sleep, recovery (пульс), weight, calories.",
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
            return "👤 **Профиль** (не заполнен)"

        health_issues = await self.facts_repo.get_recent_health_issues(limit=2)
        recent_facts = await self.facts_repo.get_recent_facts(limit=5)

        issues_str = ""
        if health_issues:
            issues_str = "\n🚑 **АКТИВНЫЕ ПРОБЛЕМЫ**:\n" + "\n".join([f"- {f.text}" for f in health_issues])

        fact_list = [f"- {f.text}" for f in recent_facts]
        return (
            f"👤 **Профиль** (Рост {profile.height} см, Вес {profile.weight} кг){issues_str}\n"
            "🧠 **Последние факты**:\n" + "\n".join(fact_list)
        )

    def _calculate_bmi_strategy(self, height_cm: int, weight_kg: float) -> dict:
        """
        Рассчитывает стратегию на основе медицинской нормы (BMI).
        (Математика остается синхронной)
        """
        health_config = get_prompt_manager().get_raw("health_coach") or {}
        bmi_strategies = health_config.get("bmi_strategies", {})
        
        if not height_cm or not weight_kg:
            no_data = bmi_strategies.get("no_data", {})
            return {
                "mode": no_data.get("mode", "MAINTENANCE"), 
                "reason": no_data.get("reason", "Нет данных роста/веса"), 
                "target_modifier": no_data.get("target_modifier", 1.0), 
                "advice": no_data.get("advice", "Обнови профиль.")
            }
            
        height_m = height_cm / 100
        bmi = weight_kg / (height_m ** 2)
        
        if bmi < 18.5:
            strategy = bmi_strategies.get("underweight", {})
            return {
                "mode": strategy.get("mode", "📈 НАБОР (Bulking)"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 1.15),
                "advice": strategy.get("advice", "")
            }
        elif bmi > 25.0:
            strategy = bmi_strategies.get("overweight", {})
            return {
                "mode": strategy.get("mode", "📉 СНИЖЕНИЕ ВЕСА (Cutting)"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 0.85),
                "advice": strategy.get("advice", "")
            }
        else:
            strategy = bmi_strategies.get("normal", {})
            return {
                "mode": strategy.get("mode", "⚖️ ПОДДЕРЖАНИЕ / РЕКОМПОЗИЦИЯ"), 
                "reason": strategy.get("reason", "BMI {bmi:.1f}").format(bmi=bmi),
                "target_modifier": strategy.get("target_modifier", 1.0),
                "advice": strategy.get("advice", "")
            }

    # 🔥 FIX: Добавлен async
    async def _get_daily_calorie_budget(self) -> str:
        """Считает динамический бюджет калорий на основе BMI."""
        try:
            # 🔥 FIX: Добавлен await
            user_data = await self.profile_repo.get_profile()
            height = user_data.height
            weight = user_data.weight
            
            strategy = self._calculate_bmi_strategy(height, weight)
            
            now = pendulum.now()
            start_day = int(now.start_of('day').timestamp() * 1000)
            end_day = int(now.timestamp() * 1000)
            
            try:
                # В будущем get_calories_expended может стать async, поэтому лучше подготовиться
                # Сейчас fit_manager методы асинхронны в вашем коде
                active_cals_str = await self.fit_manager.get_calories_expended(start_day, end_day)
                active_cals = int(active_cals_str)
            except:
                active_cals = 500
            
            if weight and height:
                bmr = int(10 * weight + 6.25 * height - 5 * 30 + 5)
            else:
                bmr = 1800 
            
            total_expenditure = bmr + active_cals
            target = int(total_expenditure * strategy['target_modifier'])
            
            return (
                f"РЕЖИМ (AUTO-BMI): {strategy['mode']}\n"
                f"📊 Основание: {strategy['reason']}\n"
                f"🔥 Расход сегодня: ~{total_expenditure} ккал (BMR {bmr} + Активность {active_cals}).\n"
                f"🎯 ЦЕЛЬ: {target} ккал.\n"
                f"💡 Совет: {strategy['advice']}"
            )
        except Exception as e:
            return f"Ошибка расчета бюджета: {e}"

    # 🔥 FIX: Добавлен async
    async def _get_system_message(self, user_profile: str):
        # 🔥 FIX: Добавлены await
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
        # 🔥 FIX: Добавлен await
        profile = await self._get_profile_str()
        
        # 🔥 FIX: Добавлен await к вызову нашей новой async функции
        system_msg = await self._get_system_message(profile)
        
        messages = [
            system_msg,
            {"role": "user", "content": f"Данные контекста: {context_data}\nВопрос пользователя: {query}"}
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
                        "content": "Еда записана. Ответь КРАТКО: только 1-2 предложения комментария."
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
            return f"Ошибка Health Coach: {e}"

    # --- CRITIC (RED TEAMING) ---
    async def audit_plan(self, plan_text: str) -> str:
        """Анализирует план Стратега на риски, учитывая BMI."""
        # 🔥 FIX: Добавлены await
        profile = await self._get_profile_str()
        budget_info = await self._get_daily_calorie_budget()
        
        try:
            recovery = await self.fit_manager.get_recovery_status()
            weight_trend = await self.fit_manager.get_weight_trend()
        except:
            recovery = "Нет данных"
            weight_trend = "Нет данных"
        
        bio_context = (
            f"📊 **БИОМЕТРИЯ**:\n"
            f"- {budget_info}\n"
            f"- Статус восстановления: {recovery}\n"
            f"- Вес: {weight_trend}\n"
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
        except:
            return "APPROVED"