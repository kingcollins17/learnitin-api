# LearnItIn API - Architecture & Code Style Guide

## Project Architecture

### Architecture Pattern: Core + Feature-First (Vertical Slice)

This project separates **global/infrastructure modules** (`app/core/`) from **business feature modules** (`app/features/`).

**Technology Stack:**
- **FastAPI** + **Python 3.13** - Modern async web framework
- **SQLModel** + **PostgreSQL (asyncpg)** - Type-safe ORM with async support
- **Argon2** - Modern password hashing (OWASP recommended)
- **JWT** - Stateless authentication
- **pytest** - Async testing with coverage

**Project Structure:**
```
app/
├── common/              # Shared utilities (config, security, database, dependencies, events)
├── core/                # App-wide / global modules (not tied to a single feature)
│   ├── models/          # Global SQLModel database models (re-exported in __init__.py)
│   ├── app_configs/     # Global app configuration
│   ├── background_jobs/ # Background job tracking
│   ├── logs/            # Event-driven application logging
│   └── notifications/   # Notifications & WebSocket/FCM delivery
├── features/            # Business feature modules
│   ├── admin/           # Admin management
│   ├── courses/         # Courses, modules, lessons, quizzes, streaks, reviews
│   │   ├── routers/     # Feature sub-routers (courses_router.py, lessons_router.py, ...)
│   │   ├── services/    # Write/business-logic services (course_service.py, ...)
│   │   ├── schemas/     # Pydantic request/response schemas
│   │   └── tasks/       # Background task runners
│   ├── credits/         # Credit ledger & balance
│   └── users/           # Users, authentication, and OTP
│       ├── routers/     # users_router.py, auth_router.py
│       └── services/    # user_service.py, auth_service.py, otp_service.py
├── services/            # External/infrastructure service integrations (AI, storage, email, audio)
└── main.py              # Application entry point
```

## Data Access & Service Layer Guidelines

- **No Repository Layer:** Do not create `Repository` classes. Both routers and services access `AsyncSession` directly via `Depends(get_async_session)`.
- **Global Models:** All SQLModel database tables live in `app/core/models/` (not inside feature folders).
- **Reads in Endpoints, Writes in Services:**
  - **Endpoints (`router.py`)** should query `AsyncSession` directly for read/fetch operations (`select(...)`) instead of routing simple fetches through a service method.
  - **Services (`*_service.py`)** are for business logic involving **writes/mutations** to the database, multi-step orchestration, or external service integrations.
- **Service Naming:** Name each service file after the service it contains (e.g., `credit_service.py`, `course_service.py`, `auth_service.py`), and group multiple services in a `services/` subfolder.

## Coding Standards

- **Type hints required** for all functions
- **Async/await** for all I/O operations
- **Dependency injection** for `AsyncSession`, auth, and services
- **Pydantic validation** for all inputs
- **Argon2** for password hashing
- **Pagination:** Always use `page` (1-indexed) and `per_page` for endpoint pagination query parameters, not `skip` and `limit`.

## Development

```bash
make dev        # Start development server
make test       # Run tests
make test-cov   # Run tests with coverage
```
