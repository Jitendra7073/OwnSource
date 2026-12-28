"""Derive truthful job activity without querying the broker on every poll."""

from datetime import datetime, timezone


def job_telemetry(job, *, now=None):
    now = now or datetime.now(timezone.utc)

    def age(value, end=now):
        if not value:
            return 0
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return max(0, int((end - value).total_seconds()))

    state = job.get("state", "queued")
    terminal = state in {"succeeded", "failed"}
    end = job.get("updated_at") if terminal else now
    if isinstance(end, str):
        end = datetime.fromisoformat(end.replace("Z", "+00:00"))
    end = end or now
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    heartbeat_age = age(job.get("heartbeat_at"))
    if state == "queued":
        activity = "Waiting for a worker" if job.get("dispatched_at") else "Waiting for dispatch"
    elif state == "running":
        activity = "Worker active" if job.get("heartbeat_at") and heartbeat_age < 90 else "Worker heartbeat delayed"
    else:
        activity = "Completed" if state == "succeeded" else "Failed"
    return {
        "activity": activity,
        "elapsed_seconds": age(job.get("created_at"), end),
        "stage_elapsed_seconds": age(job.get("stage_started_at"), end),
        "heartbeat_age_seconds": heartbeat_age,
    }
