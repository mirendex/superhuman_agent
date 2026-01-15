import os
import json
import pendulum
from openai import AsyncOpenAI
from src.database.memory import AgentMemory
from src.tools.health_tools import GoogleFitManager, log_nutrition_tool, get_health_data_tool
from src.prompts import get_prompt, get_prompt_manager

class HealthCoachAgent:
    def __init__(self):
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Health"}
        )
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview")
        self.memory = AgentMemory()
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

    def _calculate_bmi_strategy(self, height_cm: int, weight_kg: float) -> dict:
        """
        Рассчитывает стратегию на основе медицинской нормы (BMI).
        """
        # Получаем стратегии из YAML как словарь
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

    def _get_daily_calorie_budget(self) -> str:
        """
        Считает динамический бюджет калорий на основе BMI.
        """
        try:
            # 1. Получаем данные из профиля напрямую
            user_data = self.memory.get_profile_data()
            height = user_data.get('height', 0)
            weight = user_data.get('weight', 0.0)
            
            # 2. Определяем автоматическую стратегию
            strategy = self._calculate_bmi_strategy(height, weight)
            
            # 3. Получаем данные активности
            now = pendulum.now()
            start_day = int(now.start_of('day').timestamp() * 1000)
            end_day = int(now.timestamp() * 1000)
            
            try:
                active_cals_str = self.fit_manager.get_calories_expended(start_day, end_day)
                active_cals = int(active_cals_str)
            except:
                active_cals = 500
            
            # 4. Расчет BMR (Mifflin-St Jeor) - для мужчин
            # BMR = 10*weight + 6.25*height - 5*age + 5
            # Предполагаем возраст 30, если нет данных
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

    def _get_system_message(self, user_profile: str):
        active_goal = self.memory.get_active_goals_context()
        calorie_context = self._get_daily_calorie_budget()
        
        return {
            "role": "system",
            "content": get_prompt("health_coach.system_prompt",
                                 calorie_context=calorie_context,
                                 active_goal=active_goal,
                                 user_profile=user_profile)
        }

    async def run_consultation(self, query: str, context_data: str = "") -> str:
        profile = self.memory.get_profile_str()
        messages = [
            self._get_system_message(profile),
            {"role": "user", "content": f"Данные контекста: {context_data}\nВопрос пользователя: {query}"}
        ]

        try:
            response = await self.client.chat.completions.create(
                model=self.model, messages=messages, tools=self.tools_schema, tool_choice="auto"
            )
            ai_msg = response.choices[0].message
            
            if ai_msg.tool_calls:
                messages.append(ai_msg)
                nutrition_result = None  # Для отслеживания записи еды
                
                for tool_call in ai_msg.tool_calls:
                    fn_name = tool_call.function.name
                    args = json.loads(tool_call.function.arguments)
                    
                    result_str = ""
                    try:
                        if fn_name == "log_nutrition":
                            result_str = log_nutrition_tool(args)
                            nutrition_result = result_str  # Сохраняем результат
                        elif fn_name == "get_health_data":
                            result_str = str(get_health_data_tool(args))
                    except Exception as tool_err:
                        result_str = f"Error in tool {fn_name}: {tool_err}"
                    
                    messages.append({
                        "role": "tool", "tool_call_id": tool_call.id, 
                        "name": fn_name, "content": result_str
                    })
                
                # Если записали еду — возвращаем только результат log_nutrition + краткий комментарий
                if nutrition_result:
                    # Добавляем инструкцию для краткого комментария
                    messages.append({
                        "role": "system",
                        "content": "Еда записана. Ответь КРАТКО: только 1-2 предложения комментария (вписывается ли в цель дня). Не повторяй КБЖУ - оно уже показано пользователю."
                    })
                    
                    final_resp = await self.client.chat.completions.create(
                        model=self.model, messages=messages, max_tokens=150
                    )
                    comment = final_resp.choices[0].message.content.strip()
                    
                    # Возвращаем результат записи + краткий комментарий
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
        """
        Анализирует план Стратега на риски, учитывая BMI.
        """
        profile = self.memory.get_profile_str()
        budget_info = self._get_daily_calorie_budget()
        
        try:
            recovery = self.fit_manager.get_recovery_status()
            weight_trend = self.fit_manager.get_weight_trend()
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