"""Router for background jobs API endpoints."""

import traceback
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.database.session import get_async_session
from app.common.deps import get_current_active_user
from app.common.responses import ApiResponse, success_response
from app.core.models.background_job import BackgroundJob
from app.core.models.user import User
from .schemas import BackgroundJobResponse

router = APIRouter()


@router.get("/{job_id}", response_model=ApiResponse[BackgroundJobResponse])
async def get_background_job_detail(
    job_id: int,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_async_session),
):
    """Get details and status of a background generation job by ID."""
    try:
        job = await session.get(BackgroundJob, job_id)
        if not job:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Background job not found",
            )

        if job.user_id is not None and job.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Not authorized to access this background job",
            )

        return success_response(
            data=BackgroundJobResponse.model_validate(job),
            details="Background job retrieved successfully",
        )
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch background job details: {str(e)}",
        )

