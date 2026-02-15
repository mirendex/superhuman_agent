import base64
import json
import os
import pendulum
from openai import AsyncOpenAI
from pydantic import BaseModel

from src.prompts import get_prompt


class NutritionData(BaseModel):
    summary: str
    calories: int
    protein: int
    fat: int
    carbs: int
    dish_name: str

class NutritionExpert:
    def __init__(self, client: AsyncOpenAI):
        self.client = client
        self.model = os.getenv("LLM_MODEL_NAME", "google/gemini-3-flash-preview") 

    async def analyze_food(self, image_bytes: bytes, user_comment: str = "") -> str:
        base64_image = base64.b64encode(image_bytes).decode('utf-8')
        
        # Load prompt from YAML (supports hot reload)
        prompt = get_prompt("nutrition.food_analysis_prompt")
        
        # Add current time to improve meal_type detection
        user_tz = os.getenv("USER_TIMEZONE", "Europe/Berlin")
        now = pendulum.now(user_tz)
        prompt += f"\n\nCURRENT TIME: {now.format('HH:mm')} (consider this when inferring meal_type)"
        
        # Add optional user context
        if user_comment:
            prompt += f"\n\nADDITIONAL USER CONTEXT: '{user_comment}'. Use it in your estimation."

        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}}
                        ],
                    }
                ],
                response_format={"type": "json_object"}
            )
            return response.choices[0].message.content
        except Exception as e:
            return json.dumps({"summary": f"Error: {e}", "calories": 0})