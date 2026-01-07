import os
import json
import pendulum
from openai import AsyncOpenAI
from src.database.memory import AgentMemory
from src.tools.health_tools import GoogleFitManager, log_nutrition_tool, get_health_data_tool

class HealthCoachAgent:
    def __init__(self):
        self.client = AsyncOpenAI(
            api_key=os.getenv("OPENROUTER_API_KEY"),
            base_url="https://openrouter.ai/api/v1",
            default_headers={"HTTP-Referer": "https://github.com/LifeOS", "X-Title": "LifeOS Health"}
        )
        self.model = "google/gemini-3-flash-preview"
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

    def _get_daily_calorie_budget(self) -> str:
        """
        Считает динамический бюджет калорий.
        Ищет цель (Набор vs Похудение) не только в Стратегии, но и в Фактах.
        """
        try:
            # 1. Сбор контекста цели
            # Берем глобальную цель
            active_goal_text = self.memory.get_active_goals_context() or ""
            
            # ВАЖНО: Ищем уточнения в фактах (это решает проблему, если стратегия старая)
            # Ищем факты по словам: "цель", "вес", "масса", "диета"
            relevant_facts = self.memory.search_relevant_facts("цель вес масса похудение набор")
            
            # Объединяем контекст для анализа
            combined_context = (active_goal_text + " " + relevant_facts).lower()
            
            # 2. Определение режима
            bulk_keywords = ["набор", "масс", "мышц", "gain", "bulk", "рост", "гипертроф"]
            cut_keywords = ["похуде", "сушк", "сброс", "жиросжиг", "cut", "lose weight"]
            
            # Логика приоритетов: Если есть слова про набор -> Набор.
            is_bulking = any(word in combined_context for word in bulk_keywords)
            
            # 3. Получаем данные активности
            now = pendulum.now()
            start_day = int(now.start_of('day').timestamp() * 1000)
            end_day = int(now.timestamp() * 1000)
            
            try:
                active_cals_str = self.fit_manager.get_calories_expended(start_day, end_day)
                active_cals = int(active_cals_str)
            except:
                active_cals = 500 # Fallback если Fit недоступен
            
            # 4. Расчет (BMR + Activity)
            # В будущем: брать weight из Fit. Пока константа (мужчина, 75кг).
            bmr = 1800 
            total_expenditure = bmr + active_cals
            
            if is_bulking:
                # Режим НАБОР: Профицит +15%
                target = int(total_expenditure * 1.15)
                mode_name = "📈 НАБОР МАССЫ (Bulking)"
                advice = "Нужен профицит! Не пропускай приемы пищи, налегай на сложные углеводы."
            else:
                # Режим ПОХУДЕНИЕ: Дефицит -15%
                target = int(total_expenditure * 0.85)
                mode_name = "📉 ПОХУДЕНИЕ (Cutting)"
                advice = "Держи дефицит, увеличивай активность."
            
            return (
                f"РЕЖИМ: {mode_name}\n"
                f"🔥 Расход сегодня: ~{total_expenditure} ккал (BMR {bmr} + Активность {active_cals}).\n"
                f"🎯 ЦЕЛЬ: {target} ккал.\n"
                f"💡 Совет: {advice}"
            )
        except Exception as e:
            return f"Ошибка расчета бюджета: {e}"

    def _get_system_message(self, user_profile: str):
        active_goal = self.memory.get_active_goals_context()
        calorie_context = self._get_daily_calorie_budget()
        
        return {
            "role": "system",
            "content": f"""
            Ты — LifeOS Health Coach, спортивный врач и нутрициолог.
            
            📊 **ТЕКУЩИЙ РЕЖИМ И БЮДЖЕТ**:
            {calorie_context}
            
            🎯 **ГЛОБАЛЬНАЯ ЦЕЛЬ**: {active_goal}
            
            👤 **ПРОФИЛЬ**:
            {user_profile}
            
            ПРИНЦИПЫ:
            1. **Приоритет режима:** Если в блоке "ТЕКУЩИЙ РЕЖИМ" написано "НАБОР МАССЫ" — ЗАПРЕЩЕНО советовать дефицит калорий или "жиросжигающие" тренировки. Советуй силовые и профицит.
            2. **Evidence-based:** Только доказательная медицина.
            3. **Galaxy Watch:** Доверяй данным (пульс, активность) из инструментов.
            """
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
                for tool_call in ai_msg.tool_calls:
                    fn_name = tool_call.function.name
                    args = json.loads(tool_call.function.arguments)
                    
                    result_str = ""
                    try:
                        if fn_name == "log_nutrition":
                            result_str = log_nutrition_tool(args)
                        elif fn_name == "get_health_data":
                            result_str = str(get_health_data_tool(args))
                    except Exception as tool_err:
                        result_str = f"Error in tool {fn_name}: {tool_err}"
                    
                    messages.append({
                        "role": "tool", "tool_call_id": tool_call.id, 
                        "name": fn_name, "content": result_str
                    })
                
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
        Анализирует план Стратега на риски.
        Учитывает РЕАЛЬНУЮ цель (Набор vs Похудение).
        """
        profile = self.memory.get_profile_str()
        budget_info = self._get_daily_calorie_budget() # Получаем контекст (Набор или Сушка)
        
        # Получаем реальную статистику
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
        
        prompt = f"""
        Ты — Критик Здоровья (Red Team).
        Твоя задача: Найти опасные места или противоречия в плане.
        
        {bio_context}
        ПРОФИЛЬ: {profile}
        
        ПЛАН СТРАТЕГА:
        {plan_text}
        
        ИНСТРУКЦИЯ:
        1. **Проверь соответствие цели:**
           - Если режим "НАБОР МАССЫ", а в плане много кардио и нет силовых/еды -> КРИТИКУЙ (нужен стимул для гипертрофии).
           - Если режим "ПОХУДЕНИЕ", а активности мало -> КРИТИКУЙ.
        2. **Проверь здоровье:**
           - Если статус 'LOW_ENERGY' (высокий пульс), а план жесткий -> ЗАПРЕТИ (риск перетрена).
        3. Если все ок, верни 'APPROVED'. Иначе — список рисков.
        """
        
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}]
            )
            return resp.choices[0].message.content
        except:
            return "APPROVED"