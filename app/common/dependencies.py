"""Shared dependencies for services."""

from functools import lru_cache
from typing import Optional
from fastapi import BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.config import Settings, settings
from app.common.database.session import get_async_session
from app.services.audio_conversion_service import AudioConversionService
from app.services.audio_generation_service import AudioGenerationService
from app.services.cloudflare_image_gen import CloudFlareImageGen
from app.services.deepgram_audio_service import DeepgramAudioService
from app.services.email_service import EmailService
from app.services.fcm_service import FirebaseFCMService
from app.services.langchain_service import LangChainService
from app.services.maintenance_service import DBMaintenanceService
from app.services.storage_service import (
    CloudFlareStorageService,
    FirebaseStorageService,
    GoogleDriveStorageService,
    StorageService,
)

# --- Core Services ---
from app.core.app_configs.app_config_service import AppConfigService
from app.core.background_jobs.background_job_service import BackgroundJobService
from app.core.notifications.notification_service import NotificationService

# --- Feature Services ---
from app.features.courses.services.course_draft_service import CourseDraftService
from app.features.courses.services.course_generation_service import CourseGenerationService
from app.features.courses.services.course_service import (
    CategoryService,
    CourseService,
    SubCategoryService,
)
from app.features.courses.services.lecture_conversion_service import LectureConversionService
from app.features.courses.services.lesson_generation_service import LessonGenerationService
from app.features.courses.services.lesson_service import LessonService
from app.features.courses.services.module_service import ModuleService
from app.features.courses.services.quiz_generation_service import QuizGenerationService
from app.features.courses.services.quiz_service import QuizService
from app.features.courses.services.review_service import ReviewService
from app.features.courses.services.streak_service import StreakService
from app.features.credits.credit_service import CreditService
from app.features.billing.billing_service import BillingService
from app.features.billing.google_play_service import GooglePlayService
from app.features.users.services.auth_service import AuthService
from app.features.users.services.otp_service import OTPService
from app.features.users.services.user_service import UserService
from app.features.admin.admin_service import AdminService

# ========== Singletons & Infrastructure ==========

_settings = settings
_langchain_service: Optional[LangChainService] = None
_firebase_storage_service = FirebaseStorageService(_settings)
_cloudflare_storage_service = CloudFlareStorageService(_settings)
_google_drive_storage_service = GoogleDriveStorageService(_settings)
_audio_conversion_service = AudioConversionService()
_audio_generation_service = AudioGenerationService(_audio_conversion_service, _settings)
_firebase_fcm_service = FirebaseFCMService(_settings)
_email_service = EmailService(_settings)
_image_generation_service = CloudFlareImageGen(_settings)
_google_play_service = GooglePlayService(_settings)


def get_settings() -> Settings:
    return _settings


def get_langchain_service() -> LangChainService:
    global _langchain_service
    if _langchain_service is None:
        _langchain_service = LangChainService(
            settings=_settings,
            model=_settings.LLM_MODEL,
            backend=_settings.DEFAULT_AI_PROVIDER,
        )
    return _langchain_service


def get_storage_service() -> StorageService:
    """Returns the storage service implementation configured in settings."""
    provider = (_settings.STORAGE_PROVIDER or "firebase").lower()
    if provider in ("r2", "cloudflare"):
        return _cloudflare_storage_service
    elif provider in ("gdrive", "googledrive", "google_drive"):
        return _google_drive_storage_service
    return _firebase_storage_service


def get_firebase_storage_service() -> FirebaseStorageService:
    return _firebase_storage_service


def get_cloudflare_storage_service() -> CloudFlareStorageService:
    return _cloudflare_storage_service


def get_google_drive_storage_service() -> GoogleDriveStorageService:
    return _google_drive_storage_service


def get_audio_generation_service() -> AudioGenerationService:
    return _audio_generation_service


@lru_cache()
def get_deepgram_audio_service() -> DeepgramAudioService:
    return DeepgramAudioService(settings)


def get_audio_conversion_service() -> AudioConversionService:
    return _audio_conversion_service


def get_fcm_service() -> FirebaseFCMService:
    return _firebase_fcm_service


def get_email_service() -> EmailService:
    return _email_service


def get_image_generation_service() -> CloudFlareImageGen:
    return _image_generation_service


# ========== AI / Generation Services ==========


def get_course_generation_service(
    ai_service: LangChainService = Depends(get_langchain_service),
) -> CourseGenerationService:
    return CourseGenerationService(ai_service)


def get_lesson_generation_service(
    ai_service: LangChainService = Depends(get_langchain_service),
) -> LessonGenerationService:
    return LessonGenerationService(ai_service)


def get_quiz_generation_service(
    ai_service: LangChainService = Depends(get_langchain_service),
) -> QuizGenerationService:
    return QuizGenerationService(ai_service)


def get_lecture_conversion_service(
    ai_service: LangChainService = Depends(get_langchain_service),
) -> LectureConversionService:
    return LectureConversionService(ai_service)


# ========== Feature & Core Services ==========


def get_credit_service(
    session: AsyncSession = Depends(get_async_session),
) -> CreditService:
    return CreditService(session)


def get_google_play_service() -> GooglePlayService:
    return _google_play_service


def get_billing_service(
    credit_service: CreditService = Depends(get_credit_service),
    google_play_service: GooglePlayService = Depends(get_google_play_service),
    app_settings: Settings = Depends(get_settings),
) -> BillingService:
    return BillingService(
        credit_service=credit_service,
        google_play_service=google_play_service,
        settings=app_settings,
    )


def get_user_service(
    session: AsyncSession = Depends(get_async_session),
) -> UserService:
    return UserService(session)


def get_otp_service(
    session: AsyncSession = Depends(get_async_session),
    email_service: EmailService = Depends(get_email_service),
) -> OTPService:
    return OTPService(session, email_service)


def get_auth_service(
    user_service: UserService = Depends(get_user_service),
    otp_service: OTPService = Depends(get_otp_service),
    credit_service: CreditService = Depends(get_credit_service),
) -> AuthService:
    return AuthService(user_service, otp_service, credit_service)


def get_review_service(
    session: AsyncSession = Depends(get_async_session),
) -> ReviewService:
    return ReviewService(session)


def get_category_service(
    session: AsyncSession = Depends(get_async_session),
    storage_service: StorageService = Depends(get_storage_service),
) -> CategoryService:
    return CategoryService(session, storage_service)


def get_subcategory_service(
    session: AsyncSession = Depends(get_async_session),
    storage_service: StorageService = Depends(get_storage_service),
) -> SubCategoryService:
    return SubCategoryService(session, storage_service)


def get_course_service(
    session: AsyncSession = Depends(get_async_session),
    storage_service: StorageService = Depends(get_storage_service),
    image_gen_service: CloudFlareImageGen = Depends(get_image_generation_service),
) -> CourseService:
    return CourseService(
        session=session,
        storage_service=storage_service,
        image_gen_service=image_gen_service,
    )


def get_module_service(
    session: AsyncSession = Depends(get_async_session),
) -> ModuleService:
    return ModuleService(session)


def get_lesson_service(
    session: AsyncSession = Depends(get_async_session),
    lecture_service: LectureConversionService = Depends(get_lecture_conversion_service),
    audio_gen_service: AudioGenerationService = Depends(get_audio_generation_service),
    deepgram_audio_service: DeepgramAudioService = Depends(get_deepgram_audio_service),
    storage_service: StorageService = Depends(get_storage_service),
    audio_conversion_service: AudioConversionService = Depends(get_audio_conversion_service),
    settings: Settings = Depends(get_settings),
    module_service: ModuleService = Depends(get_module_service),
) -> LessonService:
    return LessonService(
        session=session,
        lecture_service=lecture_service,
        audio_gen_service=audio_gen_service,
        deepgram_audio_service=deepgram_audio_service,
        storage_service=storage_service,
        audio_conversion_service=audio_conversion_service,
        settings=settings,
        module_service=module_service,
    )


def get_notification_service(
    session: AsyncSession = Depends(get_async_session),
) -> NotificationService:
    return NotificationService(session)


def get_db_maintenance_service(
    session: AsyncSession = Depends(get_async_session),
    storage_service: StorageService = Depends(get_storage_service),
) -> DBMaintenanceService:
    return DBMaintenanceService(session=session, storage_service=storage_service)


def get_quiz_service(
    session: AsyncSession = Depends(get_async_session),
    generation_service: QuizGenerationService = Depends(get_quiz_generation_service),
) -> QuizService:
    return QuizService(session, generation_service)


def run_db_maintenance_in_bg(
    bg: BackgroundTasks,
    maintenance_service: DBMaintenanceService = Depends(get_db_maintenance_service),
):
    bg.add_task(maintenance_service.run_all_maintenance)


def get_admin_service(
    session: AsyncSession = Depends(get_async_session),
    user_service: UserService = Depends(get_user_service),
    notification_service: NotificationService = Depends(get_notification_service),
    storage_service: StorageService = Depends(get_storage_service),
    maintenance_service: DBMaintenanceService = Depends(get_db_maintenance_service),
) -> AdminService:
    return AdminService(
        session=session,
        user_service=user_service,
        notification_service=notification_service,
        storage_service=storage_service,
        maintenance_service=maintenance_service,
    )


def get_app_config_service(
    session: AsyncSession = Depends(get_async_session),
) -> AppConfigService:
    return AppConfigService(session)


def get_streak_service(
    session: AsyncSession = Depends(get_async_session),
    credit_service: CreditService = Depends(get_credit_service),
) -> StreakService:
    return StreakService(session, credit_service)


def get_background_job_service(
    session: AsyncSession = Depends(get_async_session),
) -> BackgroundJobService:
    return BackgroundJobService(session)


def get_course_draft_service(
    session: AsyncSession = Depends(get_async_session),
) -> CourseDraftService:
    return CourseDraftService(session)
