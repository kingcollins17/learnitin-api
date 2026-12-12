from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded
from app.common.config import settings
from app.common.rate_limit import limiter, rate_limit_exceeded_handler
from app.common.database.session import init_db, close_db
from app.core.bootstrap import bootstrap_default_user
from app.common.events.bus import event_bus
from app.common.responses import ApiResponse, success_response
from app.features.users.routers.auth_router import router as auth_router
from app.features.users.routers.users_router import router as users_router
from app.features.courses.routers.courses_router import router as courses_router
from app.features.courses.routers.lessons_router import router as lessons_router
from app.core.notifications.router import router as notifications_router
from app.core.app_configs.router import router as app_configs_router
from app.core.logs.router import router as logs_router
from app.features.courses.routers.reviews_router import router as reviews_router
from app.features.admin.router import router as admin_router
from app.features.credits.router import router as credits_router
from app.features.billing.router import router as billing_router
from app.features.courses.routers.streaks_router import router as streaks_router
from app.core.background_jobs.router import router as background_jobs_router
from app.core.notifications.handlers import handle_in_app_push_for_fcm, handle_multicast_push_for_fcm
from app.core.notifications.ws_manager import notification_ws_manager
from app.core.logs.handlers import handle_log_event
from app.common.events import NotificationInAppPushEvent, NotificationMulticastPushEvent, LogEvent


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Startup: Initialize database and bootstrap default account
    await init_db()
    await bootstrap_default_user()

    # Register notification event handlers
    event_bus.on(
        NotificationInAppPushEvent, handle_in_app_push_for_fcm
    )  # ty:ignore[no-matching-overload]
    event_bus.on(
        NotificationInAppPushEvent, notification_ws_manager.handle_in_app_push_event
    )  # type: ignore

    # Register multicast notification handler (for admin broadcast/bulk)
    event_bus.on(
        NotificationMulticastPushEvent, handle_multicast_push_for_fcm
    )  # type: ignore
    event_bus.on(
        NotificationMulticastPushEvent, notification_ws_manager.handle_multicast_push_event
    )  # type: ignore

    # Register log event handler
    event_bus.on(LogEvent, handle_log_event)  # type: ignore

    yield
    # Shutdown: Close database connections and stop event bus
    await event_bus.stop(clear=True)
    await close_db()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="LearnItIn API - Educational platform backend",
    lifespan=lifespan,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore[arg-type]

# Configure CORS to allow access from any origin
app.add_middleware(
    CORSMiddleware,  # type: ignore
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers from feature modules
app.include_router(
    auth_router, prefix=f"{settings.API_V1_PREFIX}/auth", tags=["Authentication"]
)
app.include_router(
    users_router, prefix=f"{settings.API_V1_PREFIX}/users", tags=["Users"]
)
app.include_router(
    courses_router, prefix=f"{settings.API_V1_PREFIX}/courses", tags=["Courses"]
)
app.include_router(
    lessons_router, prefix=f"{settings.API_V1_PREFIX}/lessons", tags=["Lessons"]
)
app.include_router(
    notifications_router,
    prefix=f"{settings.API_V1_PREFIX}/notifications",
    tags=["Notifications"],
)
app.include_router(
    app_configs_router,
    prefix=f"{settings.API_V1_PREFIX}/app-configs",
    tags=["App Configurations"],
)
app.include_router(
    logs_router,
    prefix=f"{settings.API_V1_PREFIX}/logs",
    tags=["Logs"],
)
app.include_router(
    reviews_router,
    prefix=f"{settings.API_V1_PREFIX}/reviews",
    tags=["Reviews"],
)
app.include_router(
    admin_router,
    prefix=f"{settings.API_V1_PREFIX}/admin",
    tags=["Admin"],
)
app.include_router(
    credits_router,
    prefix=f"{settings.API_V1_PREFIX}/credits",
    tags=["Credits"],
)
app.include_router(
    billing_router,
    prefix=f"{settings.API_V1_PREFIX}/billing",
    tags=["Billing"],
)
app.include_router(
    streaks_router,
    prefix=f"{settings.API_V1_PREFIX}/streaks",
    tags=["Streaks"],
)
app.include_router(
    background_jobs_router,
    prefix=f"{settings.API_V1_PREFIX}/background-jobs",
    tags=["Background Jobs"],
)


@app.get("/", response_model=ApiResponse)
async def root():
    return success_response(
        data={
            "message": "Welcome to LearnItIn API",
            "version": settings.APP_VERSION,
            "docs": "/docs",
            "redoc": "/redoc",
        },
        details="Welcome to LearnItIn API",
    )


@app.get("/health", response_model=ApiResponse)
async def health_check():
    return success_response(data={"status": "healthy"}, details="Service is healthy")
