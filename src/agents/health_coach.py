import os
import json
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
        
        # --- Инициализация менеджера для доступа к реальным данным ---
        self.fit_manager = GoogleFitManager()
        
        self.tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "log_nutrition",
                    "description": "Записать еду (КБЖУ).",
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
                    "description": "Получить шаги или данные о сне.",
                    "parameters": {
                        "type": "object", 
                        "properties": {
                            "metric_type": {"type": "string", "enum": ["steps", "sleep"]}, 
                            "date": {"type": "string", "description": "YYYY-MM-DD"}
                        }, 
                        "required": ["metric_type", "date"]
                    }
                }
            }
        ]

    def _get_system_message(self, user_profile: str):
        # ВАЖНО: Читаем активную цель
        active_goal = self.memory.get_active_goals_context()
        
        return {
            "role": "system",
            "content": f"""
            Ты — LifeOS Health Coach, профессиональный спортивный врач.
            
            🎯 **ГЛАВНАЯ ЦЕЛЬ ПОЛЬЗОВАТЕЛЯ**:
            {active_goal}
            (Все твои советы должны помогать достичь этой цели. Если цель 'Марафон' — одобряй углеводы. Если 'Похудение' — ограничивай.)
            
            👤 **ПРОФИЛЬ**:
            {user_profile}
            
            🧠 **ПРИНЦИПЫ**:
            1. Научный подход (Evidence-based).
            2. Персонализация (учитывай рост/вес).
            3. Если пользователь мало спал — советуй отдых, а не тренировку.
            """
        }

    async def run_consultation(self, query: str, context_data: str = "") -> str:
        profile = self.memory.get_profile_str()
        messages = [
            self._get_system_message(profile),
            {"role": "user", "content": f"Данные: {context_data}\nВопрос: {query}"}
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
                    if fn_name == "log_nutrition":
                        result_str = log_nutrition_tool(args)
                    elif fn_name == "get_health_data":
                        result_str = str(get_health_data_tool(args))
                    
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

    # --- НОВАЯ ФУНКЦИЯ: CRITIC ---
    async def audit_plan(self, plan_text: str) -> str:
        """
        Анализирует план Стратега на предмет рисков для здоровья,
        используя РЕАЛЬНЫЕ исторические данные.
        """
        profile = self.memory.get_profile_str()
        
        # 1. Получаем реальную статистику
        try:
            avg_steps = self.fit_manager.get_avg_steps(7)
            avg_sleep = self.fit_manager.get_avg_sleep(7)
        except Exception as e:
            avg_steps = "Ошибка данных"
            avg_sleep = "Ошибка данных"
        
        bio_context = (
            f"📊 **БИОМЕТРИЯ ПОЛЬЗОВАТЕЛЯ (среднее за 7 дней)**:\n"
            f"- Активность: {avg_steps}\n"
            f"- Сон: {avg_sleep}\n"
        )
        
        prompt = f"""
        Ты — Критик Здоровья (Critic Agent).
        Твоя задача: Проверить план тренировок/диеты на безопасность.
        
        ПРОФИЛЬ: {profile}
        {bio_context}
        
        ПЛАН НА ПРОВЕРКУ:
        {plan_text}
        
        ИНСТРУКЦИЯ:
        1. Сравни нагрузку в плане с реальной биометрией. 
           - Если он ходит 3000 шагов, а в плане "бег 10 км" — ЭТО ОПАСНО.
           - Если он спит 5 часов, а в плане "интенсивная тренировка" — ЭТО РИСК.
        2. Если план выглядит опасным (слишком резкий старт, нет дней отдыха, голод) — НАПИШИ КРИТИКУ.
        3. Если план адекватный — напиши ТОЛЬКО слово 'APPROVED'.
        """
        
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}]
            )
            return resp.choices[0].message.content
        except:
            return "APPROVED" # Fallback