"""ARQ WorkerSettings configuration."""

from __future__ import annotations

import os

from arq.connections import RedisSettings

from app.workers.tasks import KEEP_RESULT_SECONDS, process_batch


class WorkerSettings:
    """ARQ worker configuration for batch compliance verification."""

    functions = [process_batch]
    redis_settings = RedisSettings.from_dsn(os.environ["REDIS_URL"])
    max_jobs = 10
    job_timeout = 300
    keep_result = KEEP_RESULT_SECONDS
    allow_abort_jobs = True
