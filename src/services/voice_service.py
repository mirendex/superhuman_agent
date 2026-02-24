from __future__ import annotations

import base64
import os
from io import BytesIO
from openai import AsyncOpenAI

from src.utils.logger import logger

MAX_VOICE_SECONDS = 60

# Maps MIME sub-types to formats accepted by the API
_MIME_TO_FORMAT: dict[str, str] = {
    "mpeg": "mp3",
    "oga": "ogg",
    "opus": "ogg",
    "x-m4a": "mp4",
}


class VoiceService:
    def __init__(self, client: AsyncOpenAI, model: str | None = None):
        self._client = client
        self._model = model or os.environ["VOICE_TRANSCRIPTION_MODEL"]

    def _trim_audio(self, audio_bytes: bytes, max_seconds: int) -> bytes:
        """Trim audio to max_seconds via pydub. Falls back to original on any error."""
        try:
            from pydub import AudioSegment

            audio = AudioSegment.from_file(BytesIO(audio_bytes))
            buf = BytesIO()
            audio[: max_seconds * 1000].export(buf, format="ogg", codec="libopus")
            return buf.getvalue()
        except Exception as exc:
            logger.warning("Audio trim failed, sending original", error=str(exc))
            return audio_bytes

    async def transcribe(
        self,
        audio_bytes: bytes,
        *,
        duration_seconds: int = 0,
        mime_type: str = "audio/ogg",
    ) -> str:
        """
        Transcribe audio to text.

        If duration_seconds > MAX_VOICE_SECONDS, trims to the first minute before sending.
        Returns the transcribed text.
        """
        if duration_seconds > MAX_VOICE_SECONDS:
            logger.info(
                "Trimming voice message",
                original_seconds=duration_seconds,
                limit=MAX_VOICE_SECONDS,
            )
            audio_bytes = self._trim_audio(audio_bytes, MAX_VOICE_SECONDS)

        raw_fmt = mime_type.split("/")[-1]
        audio_fmt = _MIME_TO_FORMAT.get(raw_fmt, raw_fmt)
        audio_b64 = base64.b64encode(audio_bytes).decode()

        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": audio_b64, "format": audio_fmt},
                        },
                        {
                            "type": "text",
                            "text": (
                                "Transcribe this voice message exactly as spoken. "
                                "Return only the transcription, no additional commentary."
                            ),
                        },
                    ],
                }
            ],
            temperature=0,
        )
        return response.choices[0].message.content.strip()
