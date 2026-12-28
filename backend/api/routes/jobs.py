"""Owner-isolated ingestion job inspection and retry endpoints."""

from uuid import UUID

from fastapi import APIRouter, HTTPException

from api.dependencies import CurrentUser, protected
from db import repository
from core.job_progress import job_telemetry

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], dependencies=protected)


@router.get("/{job_id}")
def get_job(user: CurrentUser, job_id: UUID):
    job = repository.job_status(user.user_id, job_id)
    if not job:
        raise HTTPException(404, "Job not found")
    return {**job, **job_telemetry(job)}


@router.post("/{job_id}/retry", status_code=202)
def retry(user: CurrentUser, job_id: UUID):
    if not repository.retry_job(user.user_id, job_id):
        raise HTTPException(409, "Only your own failed job on an active document can be retried")
    return {"job_id": job_id, "status": "queued"}
