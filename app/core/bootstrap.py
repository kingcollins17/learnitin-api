"""Bootstrap script for creating a default activated user account on startup."""

import asyncio
import logging
from sqlmodel import select

from app.common.config import settings
from app.common.database.session import AsyncSessionLocal
from app.common.security import get_password_hash
from app.core.models.credit import CreditTransactionType
from app.core.models.user import User
from app.features.credits.credit_service import CreditService

logger = logging.getLogger(__name__)

BOOTSTRAP_EMAIL = "collins123@yopmail.com"
BOOTSTRAP_USERNAME = "collins123"
BOOTSTRAP_PASSWORD = "Password123"


async def bootstrap_default_user() -> User:
    """Ensure the default activated user account exists in the database."""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(User).where(User.email == BOOTSTRAP_EMAIL)
        )
        user = result.scalar_one_or_none()

        if user:
            if not user.is_active:
                user.is_active = True
                session.add(user)
                await session.commit()
                await session.refresh(user)
                logger.info(f"Activated existing bootstrap user: {BOOTSTRAP_EMAIL}")
            return user

        user = User(
            email=BOOTSTRAP_EMAIL,
            username=BOOTSTRAP_USERNAME,
            full_name="Collins",
            hashed_password=get_password_hash(BOOTSTRAP_PASSWORD),
            is_active=True,
        )
        session.add(user)
        await session.flush()
        await session.refresh(user)

        if user.id is not None and settings.NEW_USER_WELCOME_CREDITS > 0:
            credit_service = CreditService(session)
            await credit_service.add_credits(
                user_id=user.id,
                amount=settings.NEW_USER_WELCOME_CREDITS,
                transaction_type=CreditTransactionType.WELCOME,
                description="Welcome credits for bootstrapped account",
                idempotency_key=f"bootstrap_welcome_{user.id}",
            )

        await session.commit()
        logger.info(f"Created bootstrap user: {BOOTSTRAP_EMAIL}")
        return user


if __name__ == "__main__":
    asyncio.run(bootstrap_default_user())

