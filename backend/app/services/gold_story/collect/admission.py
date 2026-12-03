"""Publish a collected source only after its one reusable script passes native gates."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from time import monotonic
from typing import Any

from app.config import Config
from app.repositories import repo_gold_story
from app.repositories.sql_exec import locked_atomic
from app.services.gold_story.gold_chat.source_guard import collection_admission_execution

VERSION = "native_collection_admission_v1"


def admission_pending(record: dict[str, Any]) -> dict[str, Any]:
    from uuid import uuid4
    if any(key not in record for key in ("record_hash", "event_window", "input_video_sha256")):
        raise ValueError("Native collection admission requires explicit canonical source identity")
    return {"version": VERSION, "phase": "pending", "run_id": uuid4().hex,
            "source_record_hash": record["record_hash"], "event_window": record.get("event_window"),
            "input_video_sha256": record["input_video_sha256"], "at": datetime.now(timezone.utc).isoformat()}


def defers_composite_score(payload: dict[str, Any], status: str) -> bool:
    """A ranking signal cannot veto the stronger native admission still to run."""
    meta = payload.get("collection_production_admission") or {}
    record = payload.get("source_fact_record") or {}
    return (status == "processing" and isinstance(meta, dict)
            and meta.get("version") == VERSION and meta.get("phase") == "pending"
            and bool(meta.get("run_id")) and bool(record.get("record_hash"))
            and meta.get("source_record_hash") == record.get("record_hash")
            and (payload.get("audit") or {}).get("pass") is True)


def admit_collected_story(gold_story_id: int, *, config: Config) -> dict[str, Any]:
    from app.services.gold_story.collect.llm import SourceRejected
    from app.services.gold_story.gold_chat.convert import convert_gold_chat
    from app.services.gold_story.gold_chat.export import load_gold_chat_for_row
    from app.services.gold_story.gold_chat.status import record_gold_chat_failure
    from app.services.gold_story.gold_chat.repair import GoldChatHumorBelowMin
    from app.services.gold_story.gold_chat.repair import reject_completed_low_humor
    from app.services.gold_story.gold_chat.import_story import gold_chat_production_eligibility
    from app.services.daily_story.quality import gold_story_review_contract
    from app.repositories import repo_daily_story

    started = monotonic()
    gid = int(gold_story_id)
    row = repo_gold_story.get_story(gid)
    payload = row.get("payload") or {}
    admission = deepcopy(payload.get("collection_production_admission") or {})
    if row.get("status") != "processing" or not admission.get("run_id"):
        raise RuntimeError("Collection admission requires its persisted processing row")
    if (payload.get("audit") or {}).get("pass") is not True:
        raise RuntimeError("Source audit must pass before native collection admission")
    def eligibility_for(loaded: dict[str, Any], source_row: dict[str, Any]) -> dict[str, Any]:
        chat = loaded.get("daily_story") or loaded
        reject_completed_low_humor(chat, review_contract=gold_story_review_contract(source_row, chat))
        own = int(source_row.get("gold_chat_daily_story_id") or 0) or None
        return gold_chat_production_eligibility(chat, source_row,
            candidates=repo_daily_story.list_all_stories(exclude_id=own),
            exclude_story_id=own, for_export=True)

    def eligible_export(source_row: dict[str, Any]) -> dict[str, Any] | None:
        loaded = load_gold_chat_for_row(source_row, config=config)
        if loaded is not None and eligibility_for(loaded, source_row).get("ok"):
            return loaded
        return None

    try:
        with collection_admission_execution(gid):
            loaded = eligible_export(row)
            reused = loaded is not None
            if loaded is None:
                convert_gold_chat(row, config=config)
                row = repo_gold_story.get_story(gid)
                loaded = eligible_export(row)
            if loaded is None:
                raise RuntimeError("Native conversion returned without an eligible published script")
            fresh = repo_gold_story.get_story(gid)
            current = fresh.get("payload") or {}
            if (fresh.get("status") != "processing"
                    or (current.get("collection_production_admission") or {}).get("run_id") != admission["run_id"]):
                raise RuntimeError("Collection admission owner changed during native conversion")
            chat = loaded.get("daily_story") or loaded
            quality = chat.get("quality") or {}
            admission.update(phase="passed", reused_eligible_script=reused,
                reviewed_content_hash=quality.get("reviewed_content_hash"),
                final_source_record_hash=(current.get("source_fact_record") or {}).get("record_hash"),
                passed_at=datetime.now(timezone.utc).isoformat(), elapsed_sec=round(monotonic()-started, 3))
            with locked_atomic():
                locked = repo_gold_story.get_story(gid)
                if (locked.get("status") != "processing" or
                        ((locked.get("payload") or {}).get("collection_production_admission") or {}).get("run_id") != admission["run_id"]):
                    raise RuntimeError("Collection admission changed before activation")
                final_gate = eligibility_for(loaded, locked)
                if not final_gate.get("ok"):
                    raise RuntimeError("Current script no longer meets production eligibility: " + str(final_gate.get("reasons")))
                admission["production_eligibility"] = final_gate
                repo_gold_story.patch_story_payload(gid, {"collection_production_admission": admission})
                repo_gold_story.update_story_status(gid, status="active", audit=current["audit"])
            return {"action": "ok", "status": "active", "reason": None, "stage": "production_admission",
                    "production_admission": admission}
    except Exception as exc:
        fresh = repo_gold_story.get_story(gid);current = fresh.get("payload") or {}
        if (fresh.get("status") != "processing"
                    or (current.get("collection_production_admission") or {}).get("run_id") != admission["run_id"]):
            raise RuntimeError("Stale collection admission cannot change a newer source") from exc
        record_gold_chat_failure(gid, exc, source_id=str(row.get("source_id") or ""), stage="collection_production_admission")
        fresh = repo_gold_story.get_story(gid);current = fresh.get("payload") or {}
        # Transport/protocol/repair-budget failures remain execution errors, not proof
        # that the source has no legal adaptation. Explicit native content verdicts
        # and completed humor scores are the only terminal content rejection here.
        rejected = isinstance(exc, (GoldChatHumorBelowMin, SourceRejected))
        status = "rejected" if rejected else "failed"
        phase = "rejected" if rejected else "failed"
        message = str(exc)
        from .pipeline import _execution_failure
        execution = {} if rejected else _execution_failure(exc, "production_admission")
        admission.update(phase=phase, reason=message,
            reason_code=getattr(exc, "reason_code", None) or ("source_inapplicable" if isinstance(exc, SourceRejected) else "admission_execution_failed"),
            error_type=type(exc).__name__, retryable=bool(execution.get("retryable", False)),
            finished_at=datetime.now(timezone.utc).isoformat(), elapsed_sec=round(monotonic()-started, 3))
        audit = deepcopy(current.get("audit") or {})
        patch: dict[str, Any] = {"collection_production_admission": admission}
        if rejected:
            patch["collection_source_audit_before_production_rejection"] = deepcopy(audit)
            audit.update({"pass": False, "stage": "collection_production_admission",
                          "reject_reasons": [message], "reason_code": admission["reason_code"]})
        with locked_atomic():
            locked = repo_gold_story.get_story(gid)
            if (locked.get("status") != "processing" or
                    ((locked.get("payload") or {}).get("collection_production_admission") or {}).get("run_id") != admission["run_id"]):
                raise RuntimeError("Collection admission changed before recording failure") from exc
            repo_gold_story.patch_story_payload(gid, patch)
            repo_gold_story.update_story_status(gid, status=status, audit=audit)
        return {**execution, "action": "reject" if rejected else "error", "status": status,
                "retryable": bool(execution.get("retryable", False)), "persisted": True,
                "reason": message, "reason_code": admission["reason_code"], "stage": "production_admission",
                "production_admission": admission}


def persist_admission_stages(gold_story_id: int, outcome: dict[str, Any], records: list[dict[str, Any]]) -> None:
    """Do not let an older collector replace a newer source's stage history."""
    admission = outcome.get("production_admission") or {}
    if not admission.get("run_id"):
        return
    with locked_atomic():
        row = repo_gold_story.get_story(gold_story_id)
        current = ((row.get("payload") or {}).get("collection_production_admission") or {})
        if current.get("run_id") == admission["run_id"]:
            repo_gold_story.patch_story_payload(gold_story_id, {"collection_stage_records": records})


def resume_completed_admission(row: dict[str, Any], *, config: Config) -> dict[str, Any] | None:
    """Recover the publish-before-active crash window without repeating any model."""
    payload = row.get("payload") or {}
    admission = payload.get("collection_production_admission") or {}
    record = payload.get("source_fact_record") or {}
    if (not isinstance(admission, dict) or admission.get("version") != VERSION
            or admission.get("phase") not in {"pending", "failed"}
            or row.get("status") != "processing" or (payload.get("audit") or {}).get("pass") is not True
            or admission.get("source_record_hash") != record.get("record_hash")):
        return None
    from app.services.gold_story.gold_chat.export import load_gold_chat_for_row
    from app.services.gold_story.gold_chat.import_story import gold_chat_production_eligibility
    from app.repositories import repo_daily_story
    loaded = load_gold_chat_for_row(row, config=config)
    if loaded is None:
        return None
    own = int(row.get("gold_chat_daily_story_id") or 0) or None
    gate = gold_chat_production_eligibility(loaded.get("daily_story") or loaded, row,
        candidates=repo_daily_story.list_all_stories(exclude_id=own), exclude_story_id=own, for_export=True)
    if not gate.get("ok"):
        return None
    return admit_collected_story(int(row["id"]), config=config)
