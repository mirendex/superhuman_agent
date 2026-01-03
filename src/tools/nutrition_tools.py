import base64
import json
import os
from openai import AsyncOpenAI
from pydantic import BaseModel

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
        self.model = "google/gemini-3-flash-preview" 

    async def analyze_food(self, image_bytes: bytes) -> str:
        base64_image = base64.b64encode(image_bytes).decode('utf-8')
        
        prompt = """
        Проанализируй фото еды.
        ВЕРНИ СТРОГИЙ JSON:
        {
            "summary": "Краткое описание на русском с советом",
            "dish_name": "Название блюда (например 'Овсянка с ягодами')",
            "calories": 350,
            "protein": 12,
            "fat": 8,
            "carbs": 45
        }
        """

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
            return json.dumps({"summary": f"Ошибка: {e}", "calories": 0})