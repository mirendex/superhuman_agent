import base64
from openai import AsyncOpenAI
import os

class NutritionExpert:
    def __init__(self, client: AsyncOpenAI = None):
        # Если клиент передан (из core_agent), используем его.
        # Если нет — создаем новый (для тестов).
        if client:
            self.client = client
        else:
            self.client = AsyncOpenAI(
                api_key=os.getenv("OPENROUTER_API_KEY"),
                base_url="https://openrouter.ai/api/v1",
                default_headers={
                    "HTTP-Referer": "https://github.com/LifeOS",
                    "X-Title": "LifeOS Nutrition"
                }
            )
        # Для Vision используем ту же модель, Gemini отлично видит
        # Проверь, поддерживает ли выбранная модель Vision. Gemini Flash - поддерживает.
        self.model = "google/gemini-3-flash-preview" 

    async def analyze_food(self, image_bytes: bytes) -> str:
        """Анализ фото еды через OpenRouter (Gemini Vision)."""
        base64_image = base64.b64encode(image_bytes).decode('utf-8')
        
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Ты нутрициолог. Оцени это блюдо: калории, БЖУ (примерно). Дай краткий совет. Отвечай на русском."},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{base64_image}"
                                }
                            }
                        ],
                    }
                ],
                max_tokens=500,
            )
            return response.choices[0].message.content
        except Exception as e:
            return f"Ошибка зрения (OpenRouter): {e}"