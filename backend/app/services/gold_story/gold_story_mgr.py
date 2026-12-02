"""金故事对外入口（对齐 daily_story_mgr）。"""

from __future__ import annotations

import logging
import threading
import time
import os
import uuid
from typing import Any, cast

from app.config import Config
from app.repositories import repo_gold_story
from app.services.gold_story.gold_chat.batch import run_gold_chat_batch
from app.services.gold_story.gold_chat.convert import convert_gold_chat
from app.services.gold_story.gold_chat.export import (
    gold_chat_summary,
    load_gold_chat,
    load_gold_chat_for_row,
)
from app.services.gold_story.gold_chat.status import (
    gold_chat_converting_from_payload,
    gold_chat_error_from_payload,
    gold_chat_failed_candidate_from_payload,
    gold_chat_review_pending_from_payload,
    list_gold_chat_converting,
    record_gold_chat_failure,
    gold_chat_recovery,
)
from app.services.gold_story.gold_chat.import_story import (
    import_gold_chat_daily_story,
)
from app.services.gold_story.export_story import (
    cleanup_gold_story_files,
    load_transcript_for_row,
)
from app.services.gold_story.collect.pipeline import (
    drain_pending_stories,
    reimport_stories,
    run_collect_pipeline,
)
from app.utils.async_util import run_in_os_thread
from app.utils.async_util import run_in_background

logger = logging.getLogger(__name__)


def _hub_safe_lock() -> Any:
    """gevent hub 上可让出的锁。

    main.py 使用 ``monkey.patch_all(..., thread=False)``，``threading.Lock``
    是真实 OS 锁。请求 greenlet A 持锁并 yield 后，greenlet B 再
    ``acquire()`` 会堵死整个 hub（接口全部无响应）。必须用 gevent 锁。
    """
    try:
        from gevent.lock import Semaphore

        return Semaphore(1)
    except ImportError:
        return threading.Lock()


_COLLECT_LOCK = _hub_safe_lock()
_COLLECT_STATE: dict[str, Any] = {
    "workflow": "gold_story_collect",
    "status": "idle",
}
_REIMPORT_LOCK = _hub_safe_lock()
_REIMPORT_STATE: dict[str, Any] = {
    "workflow": "gold_story_reimport",
    "status": "idle",
}
_CONVERT_LOCK = _hub_safe_lock()


def _ensure_schema() -> None:
    from app.repositories.db_obj import db
    from app.repositories.schema import apply_gold_story_schema
    from app.repositories import sql_exec as sql

    conn = db.session.connection().connection.dbapi_connection
    apply_gold_story_schema(conn)  # type: ignore[arg-type]
    sql.commit()


def _collect_snapshot() -> dict[str, Any]:
    with _COLLECT_LOCK:
        return dict(_COLLECT_STATE)


def _reimport_snapshot() -> dict[str, Any]:
    with _REIMPORT_LOCK:
        return dict(_REIMPORT_STATE)


def reset_collect_state() -> None:
    with _COLLECT_LOCK:
        _COLLECT_STATE.clear()
        _COLLECT_STATE.update(
            {
                "workflow": "gold_story_collect",
                "status": "idle",
            }
        )
    with _REIMPORT_LOCK:
        _REIMPORT_STATE.clear()
        _REIMPORT_STATE.update(
            {
                "workflow": "gold_story_reimport",
                "status": "idle",
            }
        )


def _summarize_collect_report(
    report: dict[str, Any],
    *,
    max_candidates: int,
) -> dict[str, Any]:
    results = report.get("results") or []
    skipped = int(
        report.get("skipped")  # type: ignore[arg-type]
        if report.get("skipped") is not None
        else sum(1 for r in results if r.get("action") == "skip")
    )
    failed = int(
        report.get("failed")  # type: ignore[arg-type]
        if report.get("failed") is not None
        else sum(1 for r in results if r.get("action") == "error")
    )
    gate_rejected = int(report.get("gate_rejected") or 0)
    if not gate_rejected:
        gate_rejected = sum(
            1
            for r in results
            if r.get("action") == "reject" and not r.get("id")
        )
    return {
        "workflow": "gold_story_collect",
        "max": max_candidates,
        "target": report.get("target"),
        "sample_limit": report.get("sample_limit"),
        "rounds": report.get("rounds", 0),
        "shortfall": report.get("shortfall"),
        "stop_reason": report.get("stop_reason"),
        "phase": report.get("phase") or "running",
        "candidates": report.get("candidates", 0),
        "enqueued": report.get("enqueued", 0),
        "processed": report.get("processed", 0),
        "inserted": report.get("inserted", 0),
        "inserted_rejected": report.get("inserted_rejected", 0),
        "gate_rejected": gate_rejected,
        "skipped": skipped,
        "failed": failed,
        "results": results,
        "candidates_file": report.get("candidates_file"),
    }


def _publish_collect_progress(partial: dict[str, Any], *, max_candidates: int) -> None:
    summary = _summarize_collect_report(partial, max_candidates=max_candidates)
    with _COLLECT_LOCK:
        if _COLLECT_STATE.get("status") != "running":
            return
        _COLLECT_STATE.update(
            {
                **summary,
                "status": "running",
                "error": None,
            }
        )


def _run_recovery_drain_job(pending_count: int) -> None:
    """仅 drain 队列（服务重启恢复用）。"""
    from app.repositories.database import get_app

    with get_app().app_context():
        try:
            _ensure_schema()

            def _on_progress(partial: dict[str, Any]) -> None:
                summary = _summarize_collect_report(
                    {
                        **partial,
                        "phase": "process",
                        "candidates": pending_count,
                        "enqueued": pending_count,
                    },
                    max_candidates=pending_count,
                )
                with _COLLECT_LOCK:
                    if _COLLECT_STATE.get("status") != "running":
                        return
                    _COLLECT_STATE.update(
                        {
                            **summary,
                            "status": "running",
                            "recovered": True,
                            "error": None,
                        }
                    )

            report = drain_pending_stories(
                skip_transcript=False,
                dry_run=False,
                on_progress=_on_progress,
            )
            summary = _summarize_collect_report(
                {
                    **report,
                    "phase": "done",
                    "candidates": pending_count,
                    "enqueued": pending_count,
                },
                max_candidates=pending_count,
            )
            with _COLLECT_LOCK:
                _COLLECT_STATE.update(
                    {
                        **summary,
                        "status": "done",
                        "recovered": True,
                        "error": None,
                        "finished_at": time.time(),
                    }
                )
            logger.info(
                "[GOLD_CHAT] recovery drain done pending=%d processed=%s inserted=%s failed=%s",
                pending_count,
                summary.get("processed"),
                summary.get("inserted"),
                summary.get("failed"),
            )
        except Exception as exc:
            logger.exception(
                "[GOLD_CHAT] recovery drain failed pending=%d",
                pending_count,
            )
            with _COLLECT_LOCK:
                _COLLECT_STATE.update(
                    {
                        "status": "error",
                        "recovered": True,
                        "error": str(exc),
                        "finished_at": time.time(),
                    }
                )


def _run_collect_job(max_candidates: int) -> None:
    from app.repositories.database import get_app

    with get_app().app_context():
        try:
            _ensure_schema()
            report = run_collect_pipeline(
                max_candidates=max_candidates,
                skip_transcript=False,
                dry_run=False,
                write_list=True,
                on_progress=lambda p: _publish_collect_progress(
                    p, max_candidates=max_candidates
                ),
            )
            summary = _summarize_collect_report(
                report,
                max_candidates=max_candidates,
            )
            with _COLLECT_LOCK:
                _COLLECT_STATE.update(
                    {
                        **summary,
                        "status": "done",
                        "error": None,
                        "finished_at": time.time(),
                    }
                )
            logger.info(
                "[GOLD_CHAT] collect done max=%d enqueued=%s inserted=%s failed=%s",
                max_candidates,
                summary.get("enqueued"),
                summary.get("inserted"),
                summary.get("failed"),
            )
        except Exception as exc:
            logger.exception("[GOLD_CHAT] collect failed max=%d", max_candidates)
            with _COLLECT_LOCK:
                _COLLECT_STATE.update(
                    {
                        "status": "error",
                        "error": str(exc),
                        "finished_at": time.time(),
                    }
                )


def _publish_reimport_progress(partial: dict[str, Any]) -> None:
    with _REIMPORT_LOCK:
        if _REIMPORT_STATE.get("status") != "running":
            return
        _REIMPORT_STATE.update(partial)


def _run_reimport_job(
    gold_story_ids: list[int],
    source_ids: list[str],
    force_transcript: bool,
) -> None:
    from app.repositories.database import get_app

    with get_app().app_context():
        try:
            _ensure_schema()
            report = reimport_stories(
                gold_story_ids=gold_story_ids or None,
                source_ids=source_ids or None,
                force_transcript=force_transcript,
                on_progress=_publish_reimport_progress,
            )
            with _REIMPORT_LOCK:
                _REIMPORT_STATE.update(
                    {
                        "workflow": "gold_story_reimport",
                        **report,
                        "status": "done",
                        "processing_id": None,
                        "processing_source_id": None,
                        "queued_ids": [],
                        "queued_source_ids": [],
                        "error": None,
                        "finished_at": time.time(),
                    }
                )
            logger.info(
                "[GOLD_CHAT] reimport done requested=%s ok=%s failed=%s",
                report.get("requested"),
                report.get("ok"),
                report.get("failed"),
            )
        except Exception as exc:
            logger.exception("[GOLD_CHAT] reimport failed")
            with _REIMPORT_LOCK:
                _REIMPORT_STATE.update(
                    {
                        "status": "error",
                        "error": str(exc),
                        "finished_at": time.time(),
                    }
                )


def _row_to_collection_error(row: dict[str, Any]) -> dict[str, Any] | None:
    payload = row.get("payload") or {}
    failure = payload.get("collect_failure")
    if row.get("status") != "failed" or not isinstance(failure, dict):
        return None
    error = failure.get("error") or failure.get("reason") or "采集未完成"
    if isinstance(error, dict):
        error = error.get("error") or error.get("reason") or str(error)
    return {"error": str(error)[:2000], "stage": failure.get("stage"),
            "attempts": int(payload.get("collect_attempts") or 0)}


def _row_to_list_item(row: dict[str, Any], *, config: Config) -> dict[str, Any]:
    sid = str(row.get("source_id") or "").strip()
    payload = cast(dict[str, Any], row.get("payload") or {})
    summary = gold_chat_summary(sid, config=config, row=row)
    bili_title = payload.get("bili_title")
    out: dict[str, Any] = {
        "id": row.get("id"),
        "source_id": sid,
        "url": payload.get("bili_url") or row.get("url"),
        "title": row.get("title"),
        "bili_title": bili_title,
        "status": row.get("status"),
        "mechanism": row.get("mechanism"),
        "structure_type": row.get("structure_type"),
        "conflict_core": row.get("conflict_core"),
        "auto_score": row.get("auto_score"),
        "gold_chat_daily_story_id": row.get("gold_chat_daily_story_id"),
        "updated_at": row.get("updated_at"),
        **summary,
    }
    # 列表「对话稿」列：失败与未导出需可区分（详情已有 gold_chat_error）
    gold_chat_error = gold_chat_error_from_payload(
        payload,
        has_gold_chat=bool(summary.get("has_gold_chat")),
    )
    if gold_chat_error is not None:
        out["gold_chat_error"] = gold_chat_error
    collect_error = _row_to_collection_error(row)
    if collect_error is not None:
        out["collect_error"] = collect_error
    out["gold_chat_converting"] = gold_chat_converting_from_payload(payload)
    if row.get("status") == "rejected":
        from .review_outcome import review_outcome
        out["review_outcome"] = review_outcome(payload)
    return out


def _row_to_dump(row: dict[str, Any]) -> dict[str, Any]:
    """金故事 dump（story_raw + 结构化抽取）。"""
    payload = cast(dict[str, Any], row.get("payload") or {})
    dump: dict[str, Any] = {}
    for key in (
        "story_raw",
        "perspective",
        "funny_why",
        "beat",
        "banned_literals",
        "dialogue_seed",
        "setting",
        "closing_intent",
        "speaker_map_note",
        "scene_contract",
        "candidate_generation_state",
        "source_type",
    ):
        val = payload.get(key)
        if val not in (None, "", [], {}):
            dump[key] = val
    story_raw = str(row.get("story_raw") or payload.get("story_raw") or "").strip()
    if story_raw:
        dump["story_raw"] = story_raw
    transcript_path = row.get("transcript_path")
    if transcript_path:
        dump["transcript_path"] = transcript_path
    return dump


def _row_to_audit_summary(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """详情 API 用：从 payload.audit 提取可展示的机审摘要。"""
    if not isinstance(payload, dict):
        return None
    audit = payload.get("audit")
    if not isinstance(audit, dict):
        return None
    reasons_raw = audit.get("reject_reasons") or audit.get("rule_reasons") or []
    reasons = [str(r).strip() for r in reasons_raw if str(r).strip()]
    llm_raw = audit.get("llm")
    llm = llm_raw if isinstance(llm_raw, dict) else {}
    note = str(llm.get("audit_notes") or "").strip()
    stage = str(audit.get("stage") or "").strip() or None
    passed = audit.get("pass")
    scores: dict[str, Any] = {}
    for key in ("sibling_fit", "age_fit", "conflict_usable", "mapping_fit"):
        val = llm.get(key)
        if val is not None:
            scores[key] = val
    if passed is None and not reasons and not note and not stage:
        return None
    summary: dict[str, Any] = {}
    from .review_outcome import review_outcome, current_content_review
    content_review = current_content_review(payload)
    if content_review:
        summary["content_review"] = {key: content_review.get(key) for key in
            ("assessment", "next_action", "source_usable", "final_group", "reviewed_at")}
    outcome = review_outcome(payload)
    if outcome:
        summary["reason_category"] = outcome["kind"]
        summary["reason_label"] = outcome["label"]
    if passed is not None:
        summary["pass"] = bool(passed)
    if stage:
        summary["stage"] = stage
    if reasons:
        summary["reject_reasons"] = reasons
    if note:
        summary["audit_notes"] = note
    if scores:
        summary["llm_scores"] = scores
    return summary or None


def _row_to_detail_header(row: dict[str, Any]) -> dict[str, Any]:
    raw_payload = row.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    sid = str(row.get("source_id") or "").strip()
    out = {
        "id": row.get("id"),
        "source_id": sid,
        "url": payload.get("bili_url") or row.get("url"),
        "title": row.get("title"),
        "bili_title": payload.get("bili_title"),
        "status": row.get("status"),
        "mechanism": row.get("mechanism"),
        "structure_type": row.get("structure_type"),
        "conflict_core": row.get("conflict_core"),
        "auto_score": row.get("auto_score"),
        "gold_chat_daily_story_id": row.get("gold_chat_daily_story_id"),
    }
    audit = _row_to_audit_summary(payload)
    if audit is not None:
        out["audit"] = audit
    collect_error = _row_to_collection_error(row)
    if collect_error is not None:
        out["collect_error"] = collect_error
    return out


class GoldStoryMgr:
    def list_items(
        self,
        *,
        status: str | None = None,
        has_story: bool | None = None,
        exclude_archived: bool = False,
        limit: int = 15,
        offset: int = 0,
    ) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        limit = max(1, min(limit, 200))
        offset = max(0, offset)
        rows = repo_gold_story.list_stories(
            status=status or None,
            has_story=has_story,
            exclude_archived=exclude_archived,
            limit=limit,
            offset=offset,
        )
        total = repo_gold_story.count_stories(
            status=status or None,
            has_story=has_story,
            exclude_archived=exclude_archived,
        )
        items = [_row_to_list_item(row, config=cfg) for row in rows]
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def get_chat(
        self,
        *,
        gold_story_id: int | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        row: dict[str, Any] | None = None
        if gold_story_id is not None:
            row = repo_gold_story.get_story(int(gold_story_id))
            source_id = str(row.get("source_id") or "").strip()
        elif source_id:
            row = repo_gold_story.get_by_source_id(source_id=str(source_id).strip())
        else:
            raise ValueError("id 或 source_id 必填")

        if row is None:
            raise KeyError("金故事不存在")
        if not source_id:
            raise KeyError("gold_story missing source_id")

        payload = cast(dict[str, Any], row.get("payload") or {})
        export = load_gold_chat_for_row(row, config=cfg)
        gold_chat: dict[str, Any] | None = None
        has_gold_chat = export is not None

        if export is not None:
            gold_chat = {
                "chat_chars": export.get("chat_chars"),
                "chat_lines": export.get("chat_lines"),
                "exported_at": export.get("exported_at"),
                "daily_story": export.get("daily_story"),
                "gold_meta": export.get("gold_meta"),
            }
        elif payload.get("gold_chat_exported_at"):
            gold_chat = {
                "export_missing": True,
                "exported_at": payload.get("gold_chat_exported_at"),
                "chat_chars": payload.get("gold_chat_chars"),
                "chat_lines": payload.get("gold_chat_lines"),
                "scene_title": payload.get("gold_chat_scene_title"),
            }

        gold_chat_error = gold_chat_error_from_payload(
            payload,
            has_gold_chat=has_gold_chat,
        )
        out = {
            **_row_to_detail_header(row),
            "dump": _row_to_dump(row),
            "has_gold_chat": has_gold_chat,
            "gold_chat": gold_chat,
            "gold_chat_recovery": gold_chat_recovery(row),
        }
        if gold_chat_error is not None:
            out["gold_chat_error"] = gold_chat_error
        out["gold_chat_converting"] = gold_chat_converting_from_payload(payload)
        gold_chat_review_pending = gold_chat_review_pending_from_payload(payload)
        if gold_chat_review_pending is not None:
            out["gold_chat_review_pending"] = gold_chat_review_pending
        gold_chat_failed = gold_chat_failed_candidate_from_payload(payload)
        if gold_chat_failed is not None:
            out["gold_chat_failed_candidate"] = gold_chat_failed
        return out

    def get_transcript(
        self,
        *,
        gold_story_id: int | None = None,
        source_id: str | None = None,
    ) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        row: dict[str, Any] | None = None
        if gold_story_id is not None:
            row = repo_gold_story.get_story(int(gold_story_id))
        elif source_id:
            row = repo_gold_story.get_by_source_id(source_id=str(source_id).strip())
        else:
            raise ValueError("id 或 source_id 必填")

        if row is None:
            raise KeyError("金故事不存在")

        return load_transcript_for_row(row, config=cfg)

    def convert_status(self) -> dict[str, Any]:
        _ensure_schema()
        return list_gold_chat_converting()

    def conversion_task(self, gold_story_id: int, task_id: str) -> dict[str, Any]:
        row = repo_gold_story.get_story(gold_story_id)
        if row is None:
            raise KeyError("金故事不存在")
        task = dict((row.get("payload") or {}).get("gold_chat_task") or {})
        if task.get("task_id") != task_id:
            raise KeyError("转换任务不存在或已被后续任务替换")
        if task.get("status") in {"queued", "running"} and time.time() > task["expires_at"]:
            task.update(status="failed", code="task_interrupted",
                        error="转换任务已中断或超时，已保留原导出稿，请重新提交。",
                        finished_at=time.time())
            repo_gold_story.expire_chat_task(gold_story_id, task)
            fresh = repo_gold_story.get_story(gold_story_id)
            task = dict((fresh.get("payload") or {}).get("gold_chat_task") or {})
        return task

    def submit_conversion(
        self, *, gold_story_id: int | None = None,
        source_id: str | None = None, force: bool = False,
        batch_ids: list[int] | None = None,
        review_revision: str | None = None,
    ) -> dict[str, Any]:
        """先持久化任务再启动后台执行；重复提交接回同一运行任务。"""
        from flask.globals import app_ctx

        _ensure_schema()
        row = (repo_gold_story.get_story(gold_story_id) if gold_story_id is not None
               else repo_gold_story.get_by_source_id(source_id=str(source_id or "")))
        if row is None:
            raise KeyError("金故事不存在")
        gid = int(row["id"])
        if review_revision is not None:
            recovery = gold_chat_recovery(row)
            if not recovery or not recovery.get("revision") or recovery["revision"] != review_revision:
                raise ValueError("候选或来源契约已变化，请刷新后重新审核")
        previous = (row.get("payload") or {}).get("gold_chat_task") or {}
        if (previous.get("status") in {"queued", "running"}
                and time.time() < float(previous.get("expires_at") or 0)):
            if previous.get("batch_ids") != batch_ids or previous.get("review_revision") != review_revision:
                raise RuntimeError("转换进行中")
            return previous
        budget = float(os.environ.get("GOLD_CHAT_TIME_BUDGET_S") or 180)
        if not _CONVERT_LOCK.acquire(blocking=False):
            raise RuntimeError("转换进行中")
        now = time.time()
        task: dict[str, Any] = {"task_id": uuid.uuid4().hex, "gold_story_id": gid,
                "source_id": row.get("source_id"), "status": "queued",
                "batch_ids": batch_ids,
                "review_revision": review_revision,
                "started_at": now,
                "expires_at": now + (budget if budget > 0 else 21600) * len(batch_ids or [gid]) + 60}
        try:
            if not repo_gold_story.claim_chat_task(gid, task):
                raise RuntimeError("转换进行中")
            app = app_ctx.app

            def run() -> None:
                try:
                    with app.app_context():
                        task["status"] = "running"
                        repo_gold_story.update_chat_task(gid, task)
                        try:
                            if review_revision is not None:
                                from app.services.gold_story.gold_chat.convert import review_gold_chat_candidate

                                result = review_gold_chat_candidate(
                                    repo_gold_story.get_story(gid), review_revision,
                                    task_id=str(task["task_id"]),
                                )
                            elif batch_ids:
                                result = run_gold_chat_batch(
                                    gold_story_ids=batch_ids, max_items=len(batch_ids),
                                    skip_existing=not force,
                                    task_id=str(task["task_id"]), task_owner_id=gid,
                                )
                            else:
                                result = self._convert_one_unlocked(
                                    gold_story_id=gid, force=force, task_id=str(task["task_id"]),
                                )
                            task.update(status="succeeded", result=result)
                        except Exception as exc:
                            from app.services.gold_story.gold_chat.repair import GoldChatContractError
                            from app.services.gold_story.gold_chat.finalize import GoldChatAcceptanceIncomplete
                            from app.services.llm.llm_mgr import LLMTimeBudgetExceeded

                            code = ("contract_invalid" if isinstance(exc, GoldChatContractError)
                                    else "acceptance_incomplete" if isinstance(exc, GoldChatAcceptanceIncomplete)
                                    else "time_budget_exceeded" if isinstance(exc, LLMTimeBudgetExceeded)
                                    else "conversion_failed")
                            task.update(status="failed", error=str(exc), code=code)
                        task["finished_at"] = time.time()
                        repo_gold_story.update_chat_task(gid, task)
                except Exception:
                    logger.exception("[GOLD_CHAT] task persistence failed id=%s", gid)
                finally:
                    _CONVERT_LOCK.release()

            run_in_background(run)
        except Exception as exc:
            try:
                task.update(status="failed", code="task_start_failed", error=str(exc), finished_at=time.time())
                repo_gold_story.update_chat_task(gid, task)
            finally:
                _CONVERT_LOCK.release()
            raise
        return dict(task)

    def submit_batch_conversion(
        self, *, max_items: int = 10, status: str = "active",
        gold_story_ids: list[int] | None = None,
        source_ids: list[str] | None = None, force: bool = False,
    ) -> dict[str, Any]:
        _ensure_schema()
        if gold_story_ids:
            ids = list(dict.fromkeys(gold_story_ids))[:max_items]
        elif source_ids:
            rows = []
            for sid in list(dict.fromkeys(source_ids))[:max_items]:
                row = repo_gold_story.get_by_source_id(source_id=sid)
                if row is None:
                    raise KeyError(f"金故事不存在：{sid}")
                rows.append(row)
            ids = [int(row["id"]) for row in rows if row]
        else:
            ids = [int(row["id"]) for row in repo_gold_story.list_stories(status=status or None, limit=max_items)]
        if not ids:
            return {"workflow": "gold_chat", "requested": max_items, "selected": 0,
                    "ok": 0, "failed": 0, "skipped": 0, "results": []}
        for gid in ids:
            try:
                repo_gold_story.get_story(gid)
            except KeyError:
                continue
            return self.submit_conversion(gold_story_id=gid, force=force, batch_ids=ids)
        raise KeyError("请求的金故事均不存在")

    def convert_one(
        self, *, gold_story_id: int | None = None,
        source_id: str | None = None, force: bool = False,
    ) -> dict[str, Any]:
        if not _CONVERT_LOCK.acquire(blocking=False):
            raise RuntimeError("转换进行中")
        try:
            return self._convert_one_unlocked(
                gold_story_id=gold_story_id, source_id=source_id, force=force,
            )
        finally:
            _CONVERT_LOCK.release()

    def _convert_one_unlocked(
        self,
        *,
        gold_story_id: int | None = None,
        source_id: str | None = None,
        force: bool = False,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        row: dict[str, Any] | None = None
        if gold_story_id is not None:
            row = repo_gold_story.get_story(int(gold_story_id))
        elif source_id:
            row = repo_gold_story.get_by_source_id(source_id=str(source_id).strip())
        else:
            raise ValueError("id 或 source_id 必填")

        if row is None:
            raise KeyError("金故事不存在")

        from app.services.gold_story.gold_chat.source_guard import require_convertible_source
        require_convertible_source(row)

        sid = str(row.get("source_id") or "").strip()
        export = load_gold_chat_for_row(row, config=cfg) if not force else None
        if export is not None:
            return {
                "action": "skip",
                "reason": "already_exported",
                "source_id": sid,
                "gold_story_id": row.get("id"),
                "export": export,
            }

        logger.info(
            "[GOLD_CHAT] convert_one start id=%s source_id=%s force=%s",
            gold_story_id,
            source_id,
            force,
        )
        try:
            if task_id:
                row = {**row, "_gold_chat_task_id": task_id}
            outcome = convert_gold_chat(row, config=cfg)
            logger.info(
                "[GOLD_CHAT] convert_one ok source_id=%s lines=%s chars=%s score=%s",
                sid,
                outcome.get("chat_lines"),
                outcome.get("chat_chars"),
                outcome.get("structure_score"),
            )
            return {"action": "ok", **outcome}
        except ValueError as exc:
            gid = int(row.get("id") or 0)
            if gid > 0:
                record_gold_chat_failure(
                    gid,
                    exc,
                    source_id=sid,
                    stage="convert",
                )
            raise
        except Exception as exc:
            gid = int(row.get("id") or 0)
            if gid > 0:
                record_gold_chat_failure(
                    gid,
                    exc,
                    source_id=sid,
                    stage="convert",
                )
            logger.exception("[GOLD_CHAT] convert_one failed source_id=%s: %s", sid, exc)
            raise
    def resolve_story_block(
        self,
        *,
        theme: str,
        story_type: str | None,
        theme_family: str | None = None,
        config: Config | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        from app.services.gold_story.story_block import (
            resolve_gold_story_block,
        )

        return resolve_gold_story_block(
            theme=theme,
            story_type=story_type,
            theme_family=theme_family,
            config=config,
        )

    def build_story_block(self, story: dict[str, Any]) -> str:
        from app.services.gold_story.story_block import (
            build_gold_story_block,
        )

        return build_gold_story_block(story)

    def import_one(
        self,
        *,
        gold_story_id: int | None = None,
        source_id: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        row: dict[str, Any] | None = None
        if gold_story_id is not None:
            row = repo_gold_story.get_story(int(gold_story_id))
        elif source_id:
            row = repo_gold_story.get_by_source_id(source_id=str(source_id).strip())
        else:
            raise ValueError("id 或 source_id 必填")

        if row is None:
            raise KeyError("金故事不存在")

        return import_gold_chat_daily_story(row, config=cfg, force=force)

    def batch_convert(
        self,
        *,
        max_items: int = 10,
        status: str = "active",
        gold_story_ids: list[int] | None = None,
        source_ids: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        if not _CONVERT_LOCK.acquire(blocking=False):
            raise RuntimeError("转换进行中")
        try:
            return run_gold_chat_batch(
                max_items=max_items,
                status=status,
                gold_story_ids=gold_story_ids,
                source_ids=source_ids,
                skip_existing=not force,
            )
        finally:
            _CONVERT_LOCK.release()

    def collect(
        self,
        *,
        max_candidates: int = 10,
    ) -> dict[str, Any]:
        """H0–H4：排队后台采集，立刻返回 running。"""
        max_candidates = max(1, min(int(max_candidates), 50))
        with _COLLECT_LOCK:
            if _COLLECT_STATE.get("status") == "running":
                raise RuntimeError("采集进行中")
            _COLLECT_STATE.clear()
            _COLLECT_STATE.update(
                {
                    "workflow": "gold_story_collect",
                    "status": "running",
                    "max": max_candidates,
                    "target": max_candidates,
                    "sample_limit": max_candidates * 3,
                    "shortfall": max_candidates,
                    "phase": "enqueue",
                    "started_at": time.time(),
                    "candidates": 0,
                    "enqueued": 0,
                    "processed": 0,
                    "inserted": 0,
                    "inserted_rejected": 0,
                    "skipped": 0,
                    "failed": 0,
                    "results": [],
                    "error": None,
                }
            )
            snapshot = dict(_COLLECT_STATE)
        run_in_os_thread(lambda n=max_candidates: _run_collect_job(n))
        logger.info("[GOLD_CHAT] collect queued max=%d", max_candidates)
        return snapshot

    def collect_status(self) -> dict[str, Any]:
        return _collect_snapshot()

    def recover_stuck_pending_stories(self) -> int:
        """服务重启后恢复卡在 pending/processing 的采集入库队列。"""
        _ensure_schema()
        reset_count = repo_gold_story.reset_processing_to_pending()
        pending_count = repo_gold_story.count_stories(status="pending")
        if pending_count <= 0:
            if reset_count:
                logger.info(
                    "[GOLD_CHAT] reset %d processing row(s), no pending left",
                    reset_count,
                )
            else:
                logger.info("[GOLD_CHAT] no stuck pending gold stories to recover")
            return 0

        with _COLLECT_LOCK:
            if _COLLECT_STATE.get("status") == "running":
                logger.warning(
                    "[GOLD_CHAT] recovery skipped: collect drain already running"
                )
                return 0
            _COLLECT_STATE.clear()
            _COLLECT_STATE.update(
                {
                    "workflow": "gold_story_collect",
                    "status": "running",
                    "recovered": True,
                    "phase": "process",
                    "max": pending_count,
                    "started_at": time.time(),
                    "candidates": pending_count,
                    "enqueued": pending_count,
                    "processed": 0,
                    "inserted": 0,
                    "inserted_rejected": 0,
                    "gate_rejected": 0,
                    "skipped": 0,
                    "failed": 0,
                    "results": [],
                    "error": None,
                }
            )

        run_in_os_thread(lambda n=pending_count: _run_recovery_drain_job(n))
        logger.warning(
            "[GOLD_CHAT] recovering %d pending gold story/stories "
            "(reset %d processing)",
            pending_count,
            reset_count,
        )
        return pending_count

    def reimport(
        self,
        *,
        gold_story_ids: list[int] | None = None,
        source_ids: list[str] | None = None,
        force_transcript: bool = True,
    ) -> dict[str, Any]:
        """从 BV 后台重跑 H0b–H4，立刻返回 running。"""
        ids = sorted({int(x) for x in (gold_story_ids or []) if int(x) > 0})
        bvs: list[str] = []
        seen: set[str] = set()
        for raw in source_ids or []:
            text = str(raw or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            bvs.append(text)
        if not ids and not bvs:
            raise ValueError("ids 或 source_id 必填")
        if len(ids) + len(bvs) > 20:
            raise ValueError("一次最多重新导入 20 条")

        with _REIMPORT_LOCK:
            if _REIMPORT_STATE.get("status") == "running":
                raise RuntimeError("重新导入进行中")
            total = len(ids) + len(bvs)
            first_id = ids[0] if ids else None
            first_bv = bvs[0] if (not ids and bvs) else None
            _REIMPORT_STATE.clear()
            _REIMPORT_STATE.update(
                {
                    "workflow": "gold_story_reimport",
                    "status": "running",
                    "ids": ids,
                    "source_ids": bvs,
                    "force_transcript": bool(force_transcript),
                    "started_at": time.time(),
                    "requested": total,
                    "processed": 0,
                    "processing_id": first_id,
                    "processing_source_id": first_bv,
                    "queued_ids": ids[1:] if len(ids) > 1 else [],
                    "queued_source_ids": bvs if ids else bvs[1:],
                    "updated": 0,
                    "inserted": 0,
                    "rejected": 0,
                    "failed": 0,
                    "ok": 0,
                    "results": [],
                    "error": None,
                }
            )
            snapshot = dict(_REIMPORT_STATE)
        run_in_os_thread(
            lambda: _run_reimport_job(ids, bvs, bool(force_transcript)),
        )
        logger.info(
            "[GOLD_CHAT] reimport queued ids=%s source_ids=%s force_transcript=%s",
            ids,
            bvs,
            force_transcript,
        )
        return snapshot

    def reimport_status(self) -> dict[str, Any]:
        return _reimport_snapshot()

    def archive_stories(self, gold_story_ids: list[int]) -> dict[str, Any]:
        """人工归档：仅改 status=archived，不删文件。"""
        _ensure_schema()
        ids = sorted({int(x) for x in gold_story_ids if int(x) > 0})
        if not ids:
            raise ValueError("ids 不能为空")
        ok_ids: list[int] = []
        skipped: list[int] = []
        results: list[dict[str, Any]] = []
        for gid in ids:
            try:
                row = repo_gold_story.get_story(gid)
            except KeyError:
                results.append({"id": gid, "action": "error", "error": "not_found"})
                continue
            sid = str(row.get("source_id") or "").strip()
            old = str(row.get("status") or "").strip()
            if old == "archived":
                skipped.append(gid)
                results.append(
                    {
                        "id": gid,
                        "source_id": sid,
                        "action": "skip",
                        "reason": "already_archived",
                    }
                )
                continue
            repo_gold_story.update_story_status(
                gid,
                status="archived",
                audit={
                    "stage": "manual",
                    "archive_reason": "manual_archive",
                    "prev_status": old or None,
                    "previous_audit": (row.get("payload") or {}).get("audit") or {},
                },
            )
            ok_ids.append(gid)
            results.append(
                {
                    "id": gid,
                    "source_id": sid,
                    "action": "ok",
                    "status": "archived",
                    "prev_status": old or None,
                }
            )
        return {
            "archived": len(ok_ids),
            "skipped": len(skipped),
            "ids": ok_ids,
            "results": results,
        }

    def reject_stories(self, gold_story_ids: list[int]) -> dict[str, Any]:
        """人工驳回：仅改 status=rejected，不删文件。"""
        _ensure_schema()
        ids = sorted({int(x) for x in gold_story_ids if int(x) > 0})
        if not ids:
            raise ValueError("ids 不能为空")
        ok_ids: list[int] = []
        skipped: list[int] = []
        results: list[dict[str, Any]] = []
        for gid in ids:
            try:
                row = repo_gold_story.get_story(gid)
            except KeyError:
                results.append({"id": gid, "action": "error", "error": "not_found"})
                continue
            sid = str(row.get("source_id") or "").strip()
            old = str(row.get("status") or "").strip()
            if old == "rejected":
                skipped.append(gid)
                results.append(
                    {
                        "id": gid,
                        "source_id": sid,
                        "action": "skip",
                        "reason": "already_rejected",
                    }
                )
                continue
            repo_gold_story.update_story_status(
                gid,
                status="rejected",
                audit={
                    "pass": False,
                    "stage": "manual",
                    "reject_reasons": ["manual_reject"],
                    "prev_status": old or None,
                    "previous_audit": (row.get("payload") or {}).get("audit") or {},
                },
            )
            ok_ids.append(gid)
            results.append(
                {
                    "id": gid,
                    "source_id": sid,
                    "action": "ok",
                    "status": "rejected",
                    "prev_status": old or None,
                }
            )
        return {
            "rejected": len(ok_ids),
            "skipped": len(skipped),
            "ids": ok_ids,
            "results": results,
        }

    def restore_stories(
        self,
        gold_story_ids: list[int],
        *,
        from_status: str,
    ) -> dict[str, Any]:
        """仅撤销人工状态操作；采集未完成的素材须明确重新导入。"""
        _RESTORABLE = frozenset({"archived", "rejected"})
        from_st = str(from_status or "").strip()
        if from_st not in _RESTORABLE:
            raise ValueError("from_status 无效")
        _ensure_schema()
        ids = sorted({int(x) for x in gold_story_ids if int(x) > 0})
        if not ids:
            raise ValueError("ids 不能为空")
        ok_ids: list[int] = []
        skipped: list[int] = []
        results: list[dict[str, Any]] = []
        for gid in ids:
            try:
                row = repo_gold_story.get_story(gid)
            except KeyError:
                results.append({"id": gid, "action": "error", "error": "not_found"})
                continue
            sid = str(row.get("source_id") or "").strip()
            old = str(row.get("status") or "").strip()
            if old != from_st:
                skipped.append(gid)
                results.append(
                    {
                        "id": gid,
                        "source_id": sid,
                        "action": "skip",
                        "reason": f"not_{from_st}",
                    }
                )
                continue
            payload = cast(dict[str, Any], row.get("payload") or {})
            audit = cast(dict[str, Any], payload.get("audit") or {})
            prev = str(audit.get("prev_status") or "").strip()
            manual = audit.get("stage") == "manual"
            previous_audit = audit.get("previous_audit")
            restored_audit = dict(previous_audit) if isinstance(previous_audit, dict) else {}
            incomplete = (
                row.get("mechanism") == repo_gold_story.PENDING_MECHANISM
                or not payload.get("story_raw") or not payload.get("dialogue_seed")
                or not payload.get("beat")
            )
            blocked = (
                not manual or prev not in {"active", "promoted", "retired", "failed", "rejected", "archived"}
                or (prev in {"active", "promoted"} and (incomplete or restored_audit.get("pass") is False))
            )
            if blocked:
                skipped.append(gid)
                results.append({"id": gid, "source_id": sid, "action": "error",
                                "reason": "reimport_required",
                                "error": "素材尚未完成采集或审核未通过，请从 BV 重新导入，不能直接恢复为正常"})
                continue
            next_status = prev
            repo_gold_story.update_story_status(gid, status=next_status, audit=restored_audit)
            ok_ids.append(gid)
            results.append(
                {
                    "id": gid,
                    "source_id": sid,
                    "action": "ok",
                    "status": next_status,
                    "prev_status": old,
                }
            )
        return {
            "restored": len(ok_ids),
            "skipped": len(skipped),
            "ids": ok_ids,
            "results": results,
        }

    def delete_stories(self, gold_story_ids: list[int]) -> dict[str, Any]:
        _ensure_schema()
        cfg = Config()
        ids = sorted({int(x) for x in gold_story_ids if int(x) > 0})
        if not ids:
            raise ValueError("ids 不能为空")
        ok_ids: list[int] = []
        results: list[dict[str, Any]] = []
        files_removed = 0
        for gid in ids:
            try:
                row = repo_gold_story.get_story(gid)
            except KeyError:
                results.append({"id": gid, "action": "error", "error": "not_found"})
                continue
            sid = str(row.get("source_id") or "").strip()
            files_removed += len(cleanup_gold_story_files(sid, config=cfg))
            ok_ids.append(gid)
            results.append({"id": gid, "source_id": sid, "action": "ok"})
        deleted = repo_gold_story.delete_stories_by_ids(ok_ids) if ok_ids else 0
        return {
            "deleted": deleted,
            "ids": ok_ids,
            "results": results,
            "files_removed": files_removed,
        }


gold_story_mgr = GoldStoryMgr()
