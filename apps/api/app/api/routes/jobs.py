"""
On-demand job management.

GET  /api/v1/jobs/{job_id}             — check status of an enqueued ARQ job
POST /api/v1/jobs/precompute-metrics   — recompute rolling metrics now

Price data is not fetched on demand: the IBKR price sync (apps/trading/data_sync)
is the only writer of the Nautilus catalog. To add a symbol, put it in
config/nautilus_sync.yaml; the next sync run downloads its full history.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.auth.dependencies import CurrentUser, get_current_user
from app.lib.arq_pool import get_arq_pool, get_job_status

router = APIRouter(prefix="/jobs", tags=["jobs"])


class JobStatusResponse(BaseModel):
    job_id: str
    status: str      # queued | in_progress | complete | failed | not_found | unknown
    result: dict | None = None
    error: str | None = None


@router.post(
    "/precompute-metrics",
    response_model=JobStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_precompute_metrics(
    request: Request,
    _: CurrentUser = Depends(get_current_user),
) -> JobStatusResponse:
    """
    Enqueue a rolling-metrics recomputation (normally run nightly by cron).

    Returns 202 Accepted with a job_id immediately; poll GET /jobs/{job_id}.
    """
    pool = await get_arq_pool(request)
    if pool is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Job queue is unavailable. Check Redis connection.",
        )
    job = await pool.enqueue_job("precompute_metrics_task")
    return JobStatusResponse(job_id=job.job_id, status="queued")


@router.get("/{job_id}", response_model=JobStatusResponse)
async def get_job(
    job_id: str,
    request: Request,
    _: CurrentUser = Depends(get_current_user),
) -> JobStatusResponse:
    """
    Poll the status of an enqueued job.

    status values:
      queued       — job is waiting in the queue
      in_progress  — worker is actively executing the job
      complete     — job finished successfully; result contains the output
      failed       — job raised an exception; error contains the message
      not_found    — job_id is unknown (expired or never existed)
    """
    pool = await get_arq_pool(request)
    info = await get_job_status(pool, job_id)
    return JobStatusResponse(**info)
