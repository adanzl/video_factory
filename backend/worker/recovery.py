"""自动恢复：服务重启后恢复卡住的任务。"""

from __future__ import annotations

import logging

from app.repositories import repo_job, repo_job_log
from app.repositories import sql_exec as sql
from app.repositories.sql_exec import atomic
from app.utils.job_info import job_abort_hold

logger = logging.getLogger(__name__)

_TERMINAL_STAGES: frozenset[str] = frozenset({"done"})


def _recovery_error_message(job: dict) -> str | None:
    """回 pending 时保留 chat 矛盾类型信息栏，勿清空成 None（#98）。"""
    from app.services.daily_story.story_types import job_chat_type_info

    return job_chat_type_info(job, success=False)


def recover_stuck_jobs() -> int:
    from app.services.job.job_mgr import job_mgr

    job_mgr.recover_pipeline_queue()
    recovered: list[tuple[int, str]] = []

    with atomic():
        rows = sql.fetchall(
            """
            SELECT id, stage, pipeline, title
            FROM video_job
            WHERE status = 'running'
            ORDER BY id
            """,
        )

        for row in rows:
            stage: str = row["stage"] or ""
            if stage in _TERMINAL_STAGES:
                logger.info(
                    "job %s stage=%s skipped (terminal)",
                    row["id"],
                    stage,
                )
                continue

            job_id = int(row["id"])
            if job_mgr.is_worker_active(job_id):
                logger.info("recovery skipped active job %s: worker lock is held", job_id)
                continue
            job = repo_job.get_job(job_id)
            type_msg = _recovery_error_message(job)
            if job_abort_hold(job):
                logger.warning(
                    "recovery skipped job %s: user aborted (abort_hold)",
                    job_id,
                )
                repo_job.update_job(
                    job_id, status="pending", error_message=type_msg
                )
                repo_job_log.append_log(
                    job_id,
                    stage,
                    "skipped auto-recover: user aborted",
                    level="warning",
                )
                continue

            title_preview = (row["title"] or "")[:40]
            logger.warning(
                "recovering stuck job %s (stage=%s, pipeline=%s, title=%s...)",
                job_id,
                stage,
                row["pipeline"],
                title_preview,
            )

            repo_job.update_job(
                job_id, status="pending", error_message=type_msg
            )
            repo_job_log.append_log(
                job_id,
                stage,
                "auto-recovered after service restart, reset to pending",
                level="warning",
            )
            recovered.append((job_id, stage))

    if recovered:
        logger.warning(
            "recovered %d stuck job(s), re-running via job_mgr",
            len(recovered),
        )
        from app.services.job.job_mgr import JobBusyError, job_mgr
        from app.utils.job_cancel import job_cancel

        for job_id, _stage in recovered:
            if job_cancel.is_cancelled(job_id):
                logger.warning(
                    "recovery skipped job %s: user aborted (cancel pending)",
                    job_id,
                )
                continue
            if job_abort_hold(repo_job.get_job(job_id)):
                logger.warning(
                    "recovery skipped job %s: user aborted (abort_hold)",
                    job_id,
                )
                continue
            try:
                job_mgr.continue_job(job_id, sync=False, allow_running=False)
            except JobBusyError:
                logger.warning(
                    "recovery skipped job %s: already locked",
                    job_id,
                )
    else:
        logger.info("no stuck jobs to recover")

    return len(recovered)


def recover_stuck_daily_stories() -> int:
    from app.services.daily_story.daily_story_mgr import daily_story_mgr

    return daily_story_mgr.recover_processing_stories()


def recover_stuck_gold_story_pending() -> int:
    from app.services.gold_story.gold_story_mgr import gold_story_mgr

    return gold_story_mgr.recover_stuck_pending_stories()
