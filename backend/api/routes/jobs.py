"""Owner-isolated ingestion job inspection and retry endpoints."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response

from api.dependencies import CurrentUser, protected
from core.job_progress import job_telemetry
from db import repository
from services.fetch_cache import fetch_cache

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], dependencies=protected)


@router.get("/{job_id}")
def get_job(user: CurrentUser, job_id: UUID, response: Response):
    def _load_job():
        job = repository.job_status(user.user_id, job_id)
        if not job:
            return None
        return {**job, **job_telemetry(job)}

    payload = fetch_cache.fetch(
        namespace="jobs",
        scope=user.user_id,
        key=f"job:{job_id}",
        loader=_load_job,
        ttl_fn=lambda j: 60 if isinstance(j, dict) and j.get("state") in {"succeeded", "failed"} else 2,
        response=response,
    )
    if not payload:
        raise HTTPException(404, "Job not found")
    return payload


@router.post("/{job_id}/retry", status_code=202)
def retry(user: CurrentUser, job_id: UUID):
    if not repository.retry_job(user.user_id, job_id):
        raise HTTPException(409, "Only your own failed job on an active document can be retried")
    fetch_cache.invalidate_many([("jobs", user.user_id), ("documents", user.user_id)])
    return {"job_id": job_id, "status": "queued"}
