from typing import Optional

from sqlalchemy import select

from src.database.models import GoogleIntegration
from .base import BaseRepository


class GoogleIntegrationRepository(BaseRepository):

    async def get_token(self, user_id: str) -> Optional[str]:
        async with self._session() as s:
            result = await s.execute(
                select(GoogleIntegration.token_json).where(
                    GoogleIntegration.user_id == user_id
                )
            )
            return result.scalar_one_or_none()

    async def save_token(self, user_id: str, token_json: str) -> None:
        async with self._session() as s:
            result = await s.execute(
                select(GoogleIntegration).where(
                    GoogleIntegration.user_id == user_id
                )
            )
            record = result.scalar_one_or_none()
            if record:
                record.token_json = token_json
            else:
                s.add(GoogleIntegration(user_id=user_id, token_json=token_json))
            await s.commit()

    async def delete_token(self, user_id: str) -> bool:
        async with self._session() as s:
            result = await s.execute(
                select(GoogleIntegration).where(
                    GoogleIntegration.user_id == user_id
                )
            )
            record = result.scalar_one_or_none()
            if record:
                await s.delete(record)
                await s.commit()
                return True
            return False
