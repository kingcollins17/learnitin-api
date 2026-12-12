import secrets
import string
import logging
from datetime import datetime, timezone
from typing import Optional, Literal

from fastapi import HTTPException, status
from app.core.models.otp import OTP
from app.core.models.user import User
from app.services.email_service import EmailService
from app.common.service import Commitable
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, delete, select


logger = logging.getLogger(__name__)
OTP_RESEND_COOLDOWN_SECONDS = 60


class OTPService(Commitable):
    """Service for OTP operations."""

    def __init__(self, session: AsyncSession, email_service: EmailService):
        self.session = session
        self.email_service = email_service

    async def commit_all(self) -> None:
        """Commit the active database session."""
        await self.session.commit()

    async def _delete_unused_otps(self, email: str) -> None:
        await self.session.execute(
            delete(OTP).where(
                col(OTP.email) == email,
                col(OTP.is_used) == False,  # noqa: E712
            )
        )

    async def _create_otp(self, otp: OTP) -> OTP:
        self.session.add(otp)
        await self.session.flush()
        await self.session.refresh(otp)
        return otp

    async def _get_valid_otp(self, code: str, email: str) -> Optional[OTP]:
        result = await self.session.execute(
            select(OTP).where(
                col(OTP.code) == code,
                col(OTP.email) == email,
                col(OTP.is_used) == False,  # noqa: E712
            )
        )
        otp = result.scalar_one_or_none()
        if otp and not otp.is_expired():
            return otp
        return None

    async def _ensure_user_exists(self, email: str) -> None:
        """Block OTP/magic-link requests if no user with this email exists."""
        result = await self.session.execute(
            select(User.id).where(func.lower(col(User.email)) == email.strip().lower())
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No account found with this email address.",
            )

    async def _enforce_email_cooldown(self, email: str) -> None:
        """Prevent sending multiple OTP/magic-link emails to the same address within cooldown."""
        result = await self.session.execute(
            select(OTP)
            .where(col(OTP.email) == email)
            .order_by(col(OTP.created_at).desc())
            .limit(1)
        )
        latest = result.scalar_one_or_none()
        if latest and latest.created_at is not None:
            created_at = (
                latest.created_at
                if latest.created_at.tzinfo is not None
                else latest.created_at.replace(tzinfo=timezone.utc)
            )
            elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
            if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
                retry_after = max(1, int(OTP_RESEND_COOLDOWN_SECONDS - elapsed))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Please wait {retry_after} seconds before requesting another email.",
                    headers={"Retry-After": str(retry_after)},
                )

    async def request_otp(self, email: str) -> OTP:
        """Generate and send an OTP code."""
        await self._ensure_user_exists(email)
        await self._enforce_email_cooldown(email)
        # Delete any existing unused OTPs for this recipient
        await self._delete_unused_otps(email=email)

        # Generate 6-digit code
        code = "".join(secrets.choice(string.digits) for _ in range(6))

        # Create OTP record
        otp = OTP(
            email=email,
            code=code,
            duration_minutes=10,
            created_at=datetime.now(timezone.utc),
        )

        created_otp = await self._create_otp(otp)

        # Send email
        try:
            email_sent = self.email_service.send_email(
                to_email=email,
                subject="Your Verification Code",
                template_name="otp_verification.html",
                context={"code": code, "user_email": email, "duration_minutes": 10},
            )
            if not email_sent:
                logger.warning(
                    f"Failed to send OTP email to {email}. Code: {code} (Logged for dev)"
                )
            else:
                logger.info(f"OTP sent to {email}")
        except Exception as e:
            logger.error(f"Error sending OTP email: {e}")
            # In dev, we log the code so we can still proceed
            logger.warning(f"DEV: OTP code for {email} is {code}")

        await self.session.commit()
        return created_otp

    async def request_password_reset_otp(self, email: str) -> OTP:
        """Generate and send an OTP for password reset via Magic Link."""
        await self._ensure_user_exists(email)
        await self._enforce_email_cooldown(email)
        # Delete any existing unused OTPs for this recipient
        await self._delete_unused_otps(email=email)

        # Generate 6-digit code
        code = "".join(secrets.choice(string.digits) for _ in range(6))

        # Create OTP record
        otp = OTP(
            email=email,
            code=code,
            duration_minutes=15,  # Increased for magic link
            created_at=datetime.now(timezone.utc),
        )

        created_otp = await self._create_otp(otp)

        # Send email
        try:
            magic_link = f"https://www.learnitin.online/app/reset-password?email={email}&otp={code}"

            email_sent = self.email_service.send_email(
                to_email=email,
                subject="Reset Your Password",
                template_name="magic_link_password_reset.html",
                context={
                    "magic_link": magic_link,
                    "user_email": email,
                    "duration_minutes": 15,
                },
            )
            if not email_sent:
                logger.warning(
                    f"Failed to send Password Reset email to {email}. Link: {magic_link}"
                )
            else:
                logger.info(f"Password Reset email sent to {email}")
        except Exception as e:
            logger.error(f"Error sending Password Reset email: {e}")
            logger.warning(f"DEV: Reset Link for {email} is {magic_link}")

        await self.session.commit()
        return created_otp

    async def request_magic_link(
        self,
        email: str,
        request_type: Literal["sign_in", "verification"] = "sign_in",
    ) -> OTP:
        """Generate and send an OTP via a Magic Link email."""
        await self._ensure_user_exists(email)
        await self._enforce_email_cooldown(email)
        # Delete any existing unused OTPs for this recipient
        await self._delete_unused_otps(email=email)

        # Generate 6-digit code
        code = "".join(secrets.choice(string.digits) for _ in range(6))

        # Create OTP record
        otp = OTP(
            email=email,
            code=code,
            duration_minutes=15,  # Give a bit more time for magic link
            created_at=datetime.now(timezone.utc),
        )

        created_otp = await self._create_otp(otp)

        # Send email
        try:
            # Different template and path based on request_type
            if request_type == "verification":
                path = "verify-account"
                subject = "Verify Your LearnItIn Account"
                template = "magic_link_verification.html"
            else:
                path = "passwordless-signin"
                subject = "Sign in to LearnItIn"
                template = "magic_link_signin.html"

            magic_link = (
                f"https://www.learnitin.online/app/{path}?email={email}&otp={code}"
            )

            email_sent = self.email_service.send_email(
                to_email=email,
                subject=subject,
                template_name=template,
                context={
                    "magic_link": magic_link,
                    "user_email": email,
                    "duration_minutes": 15,
                    "request_type": request_type,
                },
            )
            if not email_sent:
                logger.warning(
                    f"Failed to send Magic Link email to {email}. Link: {magic_link}"
                )
            else:
                logger.info(f"Magic Link sent to {email}")
        except Exception as e:
            logger.error(f"Error sending Magic Link email: {e}")
            logger.warning(f"DEV: Magic Link for {email} is {magic_link}")

        await self.session.commit()
        return created_otp

    async def verify_otp(self, code: str, email: str) -> bool:
        """Verify an OTP code (marks as used)."""
        otp = await self._get_valid_otp(code=code, email=email)

        if otp:
            otp.is_used = True
            self.session.add(otp)
            await self.session.flush()
            return True

        return False

    async def check_otp_validity(self, code: str, email: str) -> bool:
        """Check if an OTP code is valid without marking it as used."""
        otp = await self._get_valid_otp(code=code, email=email)
        return otp is not None

    async def cleanup_expired_otps(self) -> int:
        """Cleanup expired OTPs."""
        result = await self.session.execute(select(OTP).where(col(OTP.is_used) == False))  # noqa: E712
        expired = [o for o in result.scalars().all() if o.is_expired()]
        for o in expired:
            await self.session.delete(o)
        await self.session.flush()
        return len(expired)

    async def verify_and_validate_otp_for_user(
        self, code: str, user_email: str
    ) -> bool:
        """
        Verify that an OTP code exists and belongs to the specified user.
        """
        otp = await self._get_valid_otp(code=code, email=user_email)

        if not otp:
            raise ValueError("Invalid or expired OTP code")

        # Do not mark as used so it can be reused to sign-in (Improve user experience)
        # await self.otp_repository.mark_as_used(otp)

        return True
