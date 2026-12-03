"""H0–H4 金故事采集编排。"""

from __future__ import annotations

import logging
import copy
import json
import time
from pathlib import Path
from typing import Any, cast

import requests

from app.config import Config
from app.repositories import repo_gold_story
from app.services.gold_story.collect import llm as llm_steps
from app.services.gold_story.collect import review as gs_review
from app.services.gold_story.collect.funny import (
    audit_with_funny_rejection,
    compute_audience_funny_metrics,
    metrics_to_payload,
    passes_funny_gate_from_payload,
)
from app.services.gold_story.collect.search import (
    VideoCandidate,
    automatic_candidate_reject_reason,
    _bili_http,
    collect_candidates,
    engagement_norm,
    fetch_top_replies,
    fetch_video_meta,
    title_reject_reason,
    write_candidate_list,
)
from app.services.gold_story.export_story import export_story_files
from app.services.gold_story.scene import sanitize_banned_literals
from app.services.gold_story.structure_resolve import sync_h3_from_scene_contract
from app.services.gold_story.transcript.download import VideoTooLongError, normalize_bv

logger = logging.getLogger(__name__)

_COLLECT_MAX_ATTEMPTS = 3


def _execution_failure(exc: Exception, stage: str) -> dict[str, Any]:
    """网络临时故障和模型输出错误可重试；程序错误不能当内容驳回。"""
    from .source_media import SourceVideoProviderBlocked
    if isinstance(exc, SourceVideoProviderBlocked):
        return {"action": "error", "stage": stage, "error": str(exc), "retryable": False,
                "failure_kind": "provider_blocked", "diagnostics": exc.diagnostics}
    retryable = isinstance(exc, llm_steps.ModelOutputError) and exc.retryable
    service_failure = False
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        code = getattr(cause, "status_code", None)
        response = getattr(cause, "response", None)
        if code is None and response is not None:
            code = getattr(response, "status_code", None)
        service_failure |= isinstance(cause, (TimeoutError, ConnectionError, requests.RequestException)) or code is not None
        retryable |= isinstance(cause, (TimeoutError, ConnectionError, requests.Timeout, requests.ConnectionError))
        retryable |= isinstance(code, int) and (code == 429 or 500 <= code < 600)
        cause = cause.__cause__
    if isinstance(exc, llm_steps.ModelOutputError) and not exc.retryable:
        retryable = False
    return {"action": "error", "stage": stage, "error": str(exc), "retryable": retryable,
            "failure_kind": "model_output" if isinstance(exc, llm_steps.ModelOutputError) and not service_failure else "execution"}


def _allows_material_replay(outcome: dict[str, Any]) -> bool:
    """只重试素材获取；下游失败不得触发整条素材重放。"""
    return (outcome.get("action") == "error" and bool(outcome.get("retryable"))
            and not outcome.get("persisted") and outcome.get("stage") in {"H0", "H0b", "import", "reimport", "drain"})


def _stops_collection(outcome: dict[str, Any]) -> bool:
    """内容不可用可以换素材；服务、程序、存储故障不能靠加量掩盖。"""
    return (outcome.get("action") == "error"
            and outcome.get("reason") != "transcript_conflict"
            and outcome.get("failure_kind") != "model_output")




def _existing_source(source: str, source_id: str) -> bool:
    return repo_gold_story.has_source(source=source, source_id=source_id)


def _export_collection_result(row: dict[str, Any], config: Config) -> dict[str, Any]:
    """入库已经提交；导出失败须单独报告，不能重跑生成或伪装成并发跳过。"""
    try:
        return {"export": export_story_files(source_id=str(row["source_id"]), row=row, config=config)}
    except Exception as exc:
        logger.warning("gold_story export failed id=%s: %s", row["id"], exc)
        return {"action": "error", "stage": "export", "error": str(exc),
                "retryable": False, "persisted": True}


def _process_collection(candidate: VideoCandidate, *, config: Config,
                        existing_row: dict[str, Any] | None, overwrite_existing: bool) -> dict[str, Any]:
    from app.services.gold_story.transcript.transcript import collection_source, CollectionIndexUnavailable
    base = {"source_id": candidate.source_id, "title": candidate.title, "keyword": candidate.keyword}
    limit = config.gold_story_collection_max_duration_sec
    if limit <= 0 or candidate.duration_sec > limit:
        return {**base, "action": "error", "stage": "collection", "reason": "collection_resource_limit",
                "error": f"素材时长超出手动合集处理上限 {limit}s，不代表内容无可写点", "retryable": False}
    attempts: list[dict[str, Any]] = []
    active_clip: dict[str, Any] | None = None
    unresolved_error = False
    report = config.gold_story_media_workspace / "collection_clips" / candidate.source_id / "attempts.json"
    def record(result: dict[str, Any] | None = None) -> None:
        report.parent.mkdir(parents=True, exist_ok=True)
        summary = {key: value for key, value in (result or {}).items() if key != "clip_attempts"}
        report.write_text(json.dumps({**base, "attempts": attempts, "result": summary},
                                    ensure_ascii=False, indent=2), encoding="utf-8")
    def finish(result: dict[str, Any]) -> dict[str, Any]:
        record(result)
        return {**result, "clip_attempts": attempts}
    try:
        media = collection_source(candidate.source_id, config)
        clips = llm_steps.select_collection_clips(media["segments"], duration_sec=media["duration_sec"])
        record()
        for clip in clips:
            active_clip = clip
            # The timed index only selects a window. Prepare that original window once;
            # source_record reads its real frames/audio, without another ASR/OCR pass.
            start, end = float(clip["start_sec"]), float(clip["end_sec"])
            if not 0 <= start < end <= float(media["duration_sec"]) or end - start > 120:
                raise ValueError("invalid collection clip range")
            provenance = {"source_id": candidate.source_id, "start_sec": start, "end_sec": end,
                          "duration_sec": end - start, "time_basis": "original_video_seconds",
                          "localization": {"use": "boundary_only_not_story_evidence", **clip}}
            tx = {"transcript_path": str(config.gold_story_transcript_dir / (candidate.source_id + ".txt")),
                  "source_clip": provenance, "video_path": media["video_path"],
                  "event_window": {"start_sec": start, "end_sec": end}, "source_time_origin_sec": 0}
            outcome = process_candidate(candidate, config=config, overwrite_existing=overwrite_existing,
                existing_row=existing_row, clip_transcript=tx, verified_stage_cache={})
            attempts.append({"clip": tx["source_clip"], "attempt": 1, **outcome})
            record()
            if outcome.get("action") == "ok" or outcome.get("persisted"):
                return finish({**outcome, "source_clip": tx["source_clip"]})
            unresolved_error = unresolved_error or outcome.get("action") == "error"
            # 接口/程序故障不能当成素材不合格继续消耗后续候选。
            if _stops_collection(outcome):
                return finish(outcome)
        return finish({**base, "action": "error" if unresolved_error else "reject", "stage": "collection", "reason": "collection_no_verified_clip",
                "error": "本轮未选出审核合格的完整片段，请查看候选记录；不代表素材没有笑点", "retryable": False,
                "clip_attempts": attempts})
    except CollectionIndexUnavailable as exc:
        return finish({**base, "action": "error", "stage": "collection", "reason": "collection_index_unavailable",
                       "error": str(exc), "retryable": False})
    except VideoTooLongError as exc:
        return {**base, "action": "error", "stage": "collection", "reason": "collection_resource_limit",
                "error": str(exc), "retryable": False, "clip_attempts": attempts}
    except Exception as exc:
        failure = _execution_failure(exc, "collection")
        if active_clip is not None:
            attempts.append({"clip": active_clip, **failure})
            record()
        return finish({**base, **failure})


def _collection_usage(function):
    from functools import wraps
    from app.services.llm.llm_mgr import llm_call_context

    @wraps(function)
    def wrapped(candidate, *args, **kwargs):
        row = kwargs.get("existing_row") or {}
        with llm_call_context(stage="gold_collection", resource=candidate.source_id,
                              gold_story_id=row.get("id"),
                              retry_reason="source_repair" if kwargs.get("repair_feedback") else None):
            return function(candidate, *args, **kwargs)
    return wrapped




def _checkpoint_call(records: list[dict[str, Any]], stage: str, function, *args, **kwargs):
    """协议返修仅重跑本阶段，保存每次尝试；语义/预算返修由调用层处理。"""
    from .source_roles import RoleBindingError
    options = dict(kwargs)
    for attempt in range(1, 3):
        record: dict[str, Any] = {"stage": stage, "attempt": attempt, "state": "running"}
        records.append(record)
        started = time.monotonic()
        try:
            result = function(*args, **options)
            record.update(state="done", result=copy.deepcopy(result))
            return result
        except Exception as exc:
            record.update(state="error", error=str(exc), error_type=type(exc).__name__)
            seed = getattr(exc, "seed", None)
            if seed is not None:
                record["rejected_dialogue_seed"] = copy.deepcopy(seed)
            if (attempt != 1 or stage not in {"H3", "H3a", "H3b"}
                    or not isinstance(exc, llm_steps.ModelOutputError) or not exc.retryable
                    or isinstance(exc, (RoleBindingError, llm_steps.ContractBudgetReplanRequired,
                                        llm_steps.StorySourceRejected))):
                raise
            options["source_feedback"] = (str(kwargs.get("source_feedback") or "")
                                          + "\n本阶段输出协议返修，来源与上游不变：" + str(exc))
        finally:
            record["elapsed_sec"] = round(time.monotonic() - started, 3)
    raise AssertionError("unreachable stage retry")





def _saved_clip_input(candidate: VideoCandidate, config: Config, row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Recheck the same selected event, rather than silently choosing a different scene from the BV."""
    import math
    clip=((row or {}).get("payload") or {}).get("source_clip")
    if not clip:
        return None
    if not isinstance(clip,dict) or clip.get("source_id",candidate.source_id)!=candidate.source_id:
        raise ValueError("saved source clip identity mismatch")
    start,end=clip.get("start_sec"),clip.get("end_sec")
    if type(start) not in (int,float) or type(end) not in (int,float):
        raise ValueError("saved source clip range invalid")
    start,end=cast(float,start),cast(float,end)
    if (not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end or end-start>120):
        raise ValueError("saved source clip range invalid")
    workspace=config.gold_story_media_workspace
    candidates=[workspace/"downloads"/(candidate.source_id+".mp4"),
                workspace/"collection_index/downloads"/(candidate.source_id+".mp4")]
    video=next((path for path in candidates if path.is_file()),candidates[0])
    return {"transcript_path":str(config.gold_story_transcript_dir/(candidate.source_id+".txt")),
            "video_path":str(video),"source_clip":copy.deepcopy(clip),
            "event_window":{"start_sec":float(start),"end_sec":float(end)},"source_time_origin_sec":0,"existing_scope":True}

@_collection_usage
def process_candidate(
    candidate: VideoCandidate,
    *,
    config: Config | None = None,
    skip_transcript: bool = False,
    dry_run: bool = False,
    overwrite_existing: bool = False,
    force_transcript: bool = False,
    existing_row: dict[str, Any] | None = None,
    repair_feedback: str = "",
    resolution_cache: dict[str, Any] | None = None,
    verified_stage_cache: dict[str, Any] | None = None,
    allow_collection: bool = False,
    clip_transcript: dict[str, Any] | None = None,
    require_subtitles: bool = False,
) -> dict[str, Any]:
    """单条 BV：原片事实缓存 → H3 → H3a → H3b → H4a → H4。

    overwrite_existing=True 时走已入库回写，不插入新行。
    """
    cfg = config or Config()
    base: dict[str, Any] = {
        "source_id": candidate.source_id,
        "title": candidate.title,
        "keyword": candidate.keyword,
    }

    if existing_row is None and _existing_source(candidate.source, candidate.source_id):
        existing_row = repo_gold_story.get_by_source_id(
            source_id=candidate.source_id,
            source=candidate.source,
        )
    if existing_row and not overwrite_existing:
        return {**base, "action": "skip", "reason": "already_in_db"}
    if existing_row:
        from app.services.gold_story.gold_chat.status import gold_chat_converting_from_payload
        if gold_chat_converting_from_payload(existing_row.get("payload") or {}):
            return {**base, "action": "error", "stage": "reimport", "error": "对话转换进行中，不能重导素材", "retryable": False}

    if dry_run:
        return {**base, "action": "dry_run"}

    if clip_transcript is None:
        try:
            clip_transcript=_saved_clip_input(candidate,cfg,existing_row)
        except (ValueError,TypeError) as exc:
            return {**base,**_execution_failure(exc,"source_material")}

    metadata_reason = automatic_candidate_reject_reason(candidate)
    if metadata_reason and not allow_collection and clip_transcript is None:
        return {**base, "action": "reject", "stage": "H1", "reason": metadata_reason}

    # H1 标题门控：孕产/分娩、育儿课、游戏 IP 这类题材，标题就能判死。
    # 队列里早已入队（或手工重导）的 BV 也走这里，避免继续白下载+转写。
    title_reason = title_reject_reason(candidate.title)
    if title_reason and title_reason != "empty_title":
        logger.info(
            "gold_story h1 skip bvid=%s reason=%s title=%r",
            candidate.source_id,
            title_reason,
            candidate.title[:40],
        )
        return {
            **base,
            "action": "reject",
            "stage": "H1",
            "reason": title_reason,
        }

    if (existing_row and not force_transcript
            and (clip_transcript is None or clip_transcript.get("existing_scope") is True)):
        from .admission import resume_completed_admission
        resumed = resume_completed_admission(existing_row, config=cfg)
        if resumed is not None:
            gid = int(existing_row["id"])
            fresh = repo_gold_story.get_story(gid)
            return {**base, **resumed, "id": gid, "audit_pass": True,
                    "resumed_completed_admission": True, "persisted": True,
                    **_export_collection_result(fresh, cfg)}

    # 自动搜索保留资源门控；手动长素材先选连续片段再识别，不以时长判断内容价值。
    max_duration = int(getattr(cfg, "gold_story_max_duration_sec", 0) or 0)
    duration_sec = int(candidate.duration_sec or 0)
    if clip_transcript is None and max_duration > 0 and duration_sec > max_duration:
        if allow_collection:
            return _process_collection(candidate, config=cfg, existing_row=existing_row,
                                       overwrite_existing=overwrite_existing)
        logger.info(
            "gold_story h1 skip bvid=%s reason=too_long duration=%ss max=%ss title=%r",
            candidate.source_id,
            duration_sec,
            max_duration,
            candidate.title[:40],
        )
        return {
            **base,
            "action": "reject",
            "stage": "H1",
            "reason": "too_long",
            "duration_sec": duration_sec,
        }

    from . import source_record
    from app.services.gold_story.transcript.transcript import read_transcript_metadata
    transcript_path = cfg.gold_story_transcript_dir / f"{candidate.source_id}.txt"
    tx = clip_transcript
    if tx is not None:
        transcript_path = Path(str(tx["transcript_path"]))
    metadata = read_transcript_metadata(cfg, candidate.source_id, transcript_path)
    video_path = (tx or {}).get("video_path") or metadata.get("video_path") or (
        str(transcript_path.parent / "clip.mp4") if clip_transcript is not None else
        str(cfg.gold_story_media_workspace / "downloads" / (candidate.source_id + ".mp4")))
    descriptor = {"source_id": candidate.source_id, "platform": candidate.source,
                  "video_path": video_path, "source_clip": (tx or {}).get("source_clip"),
                  "original_title": str((metadata.get("download") or {}).get("title") or candidate.title)}
    if tx and tx.get("event_window") is not None:
        descriptor.update(event_window=tx["event_window"], source_time_origin_sec=tx.get("source_time_origin_sec", 0))
    h0c_meta: dict[str, Any] = {
        "collection_stage_records": [], "source_clip": (tx or {}).get("source_clip"),
        # Reimport must not leave an old repaired transcript as an apparent new source.
        "transcript_repaired_path": None, "transcript_repair_confidence": None,
        "transcript_speakers": [], "transcript_repair_notes": "", "transcript_repair_lines": [],
        "transcript_repair_audit": None, "transcript_unusable_lines": None,
        "transcript_scene_line_indices": None, "transcript_scene_evidence": None,
        "transcript_resolution": None, "transcript_resolution_repair_audit": None,
        "transcript_event_plan": None, "source_acoustic_hints": None,
        "original_source_context": {"author_title": descriptor["original_title"]},
        "source_inputs": ["original_video_audio"], "source_flow_version": source_record.VERSION,
        "source_fact_record": None, "transcript_status": "unusable",
        "transcript_failure_reason": "尚未获得可用的原片事实",
    }
    cross_check = None
    transcript_text = ""
    transcript_for_h2 = ""
    try:
        record = _checkpoint_call(h0c_meta["collection_stage_records"], "source_facts",
                                  source_record.get_record, descriptor, force=force_transcript)
        h0c_meta["source_fact_record"] = record
        source = source_record.require_usable(record)
        h0c_meta.update(transcript_status="source_video_facts", transcript_failure_reason=None)
        role_ledger = source_record.compile_ledger(record)
        # This is a source record, not a newly inferred summary. Each fact keeps its own identity.
        story_raw_text = source_record.story_text(record)
        transcript_for_h2 = source_record.format_source(record)
        h0c_meta.update(source_fact_record=record, transcript_status="source_video_facts",
                        transcript_failure_reason=None)
        h2 = {"story_raw": story_raw_text, "source_type": source["source_type"],
              "perspective": "source_facts", "extract_confidence": source["confidence"]}
        source_type = source["source_type"]
        source_audit = {"verification_method": source_record.VERSION,
                        "source_record_hash": record["record_hash"],
                        "speaker_attribution_status": "source_record_then_actual_mapping_H4",
                        "source_evidence": record["evidence"]}
        self_id = int(existing_row["id"]) if existing_row and existing_row.get("id") else None
        near = repo_gold_story.find_near_duplicate(story_raw_text, exclude_id=self_id, source_fact_record=record)
        if near:
            return {**base, **h0c_meta, "action": "skip", "reason": "duplicate_similar_story",
                    **({"id": self_id} if self_id is not None else {}),
                    "duplicate_id": near["id"], "similar_source_id": near["source_id"],
                    "similar_ratio": near["ratio"], "similar_lcs": near["lcs"],
                    **({"duplicate_evidence": near["duplicate_evidence"]} if near.get("duplicate_evidence") else {})}
        def build_mapping(source_feedback: str = "", *, budget_replanned: bool = False, roles_replanned: bool = False, previous_structure: dict[str, Any] | None = None, previous_contract: dict[str, Any] | None = None):
            h3 = copy.deepcopy(previous_structure) if previous_structure is not None else _checkpoint_call(
                h0c_meta["collection_stage_records"], "H3", llm_steps.structurize_story,
                title=candidate.title,
                story_raw=h2["story_raw"],
                source_feedback=source_feedback,
                source_transcript=transcript_for_h2,
                source_role_ledger=role_ledger,
            )
            h3a = copy.deepcopy(previous_contract) if previous_contract is not None else _checkpoint_call(
                h0c_meta["collection_stage_records"], "H3a", llm_steps.build_scene_contract,
                story_raw=h2["story_raw"],
                h3=h3,
                source_type=source_type,
                video_title=candidate.title,
                source_feedback=source_feedback,
                source_transcript=transcript_for_h2,
                source_grounded=True,
                source_role_ledger=role_ledger,
                material_plan=True,
            )
            h3, sync_notes = sync_h3_from_scene_contract(
                h3, h3a, story_raw=str(h2.get("story_raw") or "")
            )
            if sync_notes:
                note = str(h3.get("structure_mapping_note") or "").strip()
                suffix = ";".join(sync_notes)
                h3["structure_mapping_note"] = (
                    f"{note};{suffix}".strip(";") if note else suffix
                )
                # 契约字母与列对齐
                h3a = dict(h3a)
                h3a["story_type"] = str(h3.get("structure_type") or h3a.get("story_type"))
            try:
                h3b = _checkpoint_call(
                    h0c_meta["collection_stage_records"], "H3b", llm_steps.build_dialogue_seed,
                    story_raw=h2["story_raw"],
                    h3=h3,
                    scene_contract=h3a,
                    video_title=candidate.title,
                    source_feedback=source_feedback,
                    source_transcript=transcript_for_h2,
                )
            except llm_steps.ContractBudgetReplanRequired as exc:
                if budget_replanned:
                    raise llm_steps.SourceRejected(
                        "H3b source_budget_unavailable: 局部重建后仍无法在契约预算内保留完整来源事件"
                    ) from exc
                logger.info("gold_story rebuilding contract budget bvid=%s", candidate.source_id)
                feedback = source_feedback + (
                    "\n家长额度返修失败：请依据完整来源重新分配契约节拍与家长台词预算。"
                    "必须保留独立问答、事实和收束，不能仅抬高额度来接纳旧种子。"
                    "保持行为所有者，不得把家长权威移给孩子，也不得把旁白或评论改成家长现场台词。"
                )
                return build_mapping(feedback, budget_replanned=True, roles_replanned=roles_replanned, previous_structure=h3)
            except llm_steps.ModelOutputError as exc:
                from .source_roles import RoleBindingError
                if not isinstance(exc, RoleBindingError):
                    raise
                if roles_replanned:
                    exc.retryable = False
                    raise
                feedback = source_feedback + "\n原文角色/引用绑定错误，按同一来源账本局部重建契约与种子：" + str(exc)
                reference_only = all("缺少有效source_refs" in error or "缺少原文关键发言引用" in error
                                     or "最后一条来源台词" in error for error in exc.errors)
                return build_mapping(feedback, budget_replanned=budget_replanned, roles_replanned=True,
                                     previous_structure=h3, previous_contract=h3a if reference_only else None)
            return h3, h3a, h3b

        h3, h3a, h3b = build_mapping()
    except ValueError as exc:
        if not isinstance(exc, llm_steps.SourceRejected):
            return {**base, **h0c_meta, **_execution_failure(exc, next((row["stage"] for row in reversed(h0c_meta["collection_stage_records"]) if row.get("state") == "error"), "LLM"))}
        logger.info(
            "gold_story LLM reject bvid=%s reason=%s",
            candidate.source_id,
            exc,
        )
        return {**base, **h0c_meta, "action": "reject", "reason": str(exc), "stage": "LLM",
                "diagnostics": {"transcript": transcript_for_h2, "source_event_plan": h0c_meta.get("transcript_event_plan"),
                                **getattr(exc, "diagnostics", {})}}
    except Exception as exc:
        return {**base, **h0c_meta, **_execution_failure(exc, next((row["stage"] for row in reversed(h0c_meta["collection_stage_records"]) if row.get("state") == "error"), "LLM"))}

    try:
        audit = _checkpoint_call(
            h0c_meta["collection_stage_records"], "H4a", gs_review.audit_story,
            title=str(h3.get("title") or candidate.title),
            video_title=candidate.title,
            story_raw=story_raw_text,
            conflict_core=str(h3.get("conflict_core") or ""),
            transcript=transcript_for_h2,
            description=candidate.description,
            h3=h3,
            h3a=h3a,
            h3b=h3b,
            config=cfg,
        )
        core_review = audit.get("llm") or {}
        if (not audit.get("pass")
                and (core_review.get("core_event_supported") is False
                     or core_review.get("mapped_roles_age_compatible") is False
                     or (core_review.get("source_age_compatible") is True and
                         float(core_review.get("mapping_fit", 1)) < cfg.gold_story_audit_min_mapping_fit))):
            core_feedback = str(core_review.get("core_event_reason") or "核心事实与来源不符")
            feedback = ""
            if core_review.get("mapped_roles_age_compatible") is False:
                # 角色修复放在前面，避免较长事实理由占满下游反馈预算。
                feedback += "\n错误输出证据：" + str(core_review.get("mapped_age_evidence") or "")
                feedback += "\n保留来源中的家长/孩子关系和行为所有者，不得把家长训导转给姐弟；未知身份不得凭相邻句猜。"
                feedback += "\n角色映射失败：" + str(core_review.get("age_reason") or "角色行为不符合年龄身份")
                feedback += "\n来源证据：" + str(core_review.get("source_age_evidence") or "")
            feedback += "\n" + core_feedback
            feedback += "\n本轮需修复的适配或事实问题：" + json.dumps(audit.get("reject_reasons") or [], ensure_ascii=False)
            repair_scope = core_review.get("repair_scope")
            if core_review.get("mapped_roles_age_compatible") is False and repair_scope == "seed":
                repair_scope = "contract"
            h3, h3a, h3b = build_mapping(
                feedback, previous_structure=h3 if repair_scope in {"seed", "contract"} else None,
                previous_contract=h3a if repair_scope == "seed" else None)
            audit = _checkpoint_call(
                h0c_meta["collection_stage_records"], "H4a", gs_review.audit_story,
                title=str(h3.get("title") or candidate.title),
                video_title=candidate.title,
                story_raw=story_raw_text,
                conflict_core=str(h3.get("conflict_core") or ""),
                transcript=transcript_for_h2,
                description=candidate.description,
                h3=h3,
                h3a=h3a,
                h3b=h3b,
                config=cfg,
            )
    except llm_steps.SourceRejected as exc:
        diagnostics = getattr(exc, "diagnostics", {})
        failed_stage = diagnostics.get("stage") or next(
            (row["stage"] for row in reversed(h0c_meta["collection_stage_records"]) if row.get("state") == "error"), "H4a")
        return {**base, **h0c_meta, "action": "reject", "stage": failed_stage,
                "reason": str(exc), **({"diagnostics": diagnostics} if diagnostics else {})}
    except Exception as exc:
        failed_stage = next((row["stage"] for row in reversed(h0c_meta["collection_stage_records"])
                             if row.get("state") == "error"), "H4a")
        return {**base, **h0c_meta, **_execution_failure(exc, failed_stage)}
    insert_status = "active" if audit.get("pass") else "rejected"

    norm = engagement_norm(candidate.view_count, candidate.reply_count)
    funny_payload = dict(candidate.funny_metrics or {})
    old_payload: dict[str, Any] = {}
    if overwrite_existing and existing_row:
        raw_old = existing_row.get("payload")
        if isinstance(raw_old, dict):
            old_payload = dict(raw_old)
    banned = sanitize_banned_literals(
        h3.get("banned_literals") or h3a.get("banned_literals"),
        scene_contract=h3a,
        beat=h3.get("beat") if isinstance(h3.get("beat"), list) else [],
    )
    payload: dict[str, Any] = {
        **old_payload,
        "perspective": h2.get("perspective"),
        "source_type": source_type,
        "story_raw": story_raw_text,
        # 站外原视频标题：H3 会把库内 title 换成短标题，原题是角色分工/抱怨方向
        # 的最强线索，重转（H3a/H3b rebuild）时必须还能拿到
        "source_title": candidate.title,
        "scene_contract": h3a,
        "contract_confidence": h3a.get("contract_confidence"),
        "funny_why": h3.get("funny_why"),
        "beat": h3.get("beat") or [],
        "banned_literals": banned,
        "dialogue_seed": h3b.get("dialogue_seed") or [],
        "closing_intent": h3b.get("closing_intent") or h3a.get("closing_intent"),
        "speaker_map_note": h3b.get("speaker_map_note") or h3a.get("remap_note"),
        "setting": h3b.get("setting") or h3a.get("location"),
        "structure_mapping_note": h3.get("structure_mapping_note"),
        "extract_confidence": h2.get("extract_confidence"),
        "structure_confidence": h3.get("structure_confidence"),
        "structure_review_required": h3.get("structure_review_required", False),
        "dialogue_confidence": h3b.get("dialogue_confidence"),
        "search_keyword": candidate.keyword,
        "engagement_norm": norm,
        "audit": audit,
        "source_fidelity_audit": source_audit,
        "candidate_generation_state": "current_attempt",
        **funny_payload,
        **h0c_meta,
        # 两路转写交叉验证结果（缺失即未做验证，不是失败）。
        # 保留在 payload 里，便于日后回看这条 seed 的原始素材可信度。
        "transcript_cross_check": cross_check,
    }
    funny_ok, funny_reason = passes_funny_gate_from_payload(payload, level="l2")
    if not funny_ok:
        insert_status = "rejected"
        audit = audit_with_funny_rejection(audit, funny_reason)
        payload["audit"] = audit

    if clip_transcript is not None and not clip_transcript.get("existing_scope") and insert_status != "active":
        return {**base, "action": "reject", "stage": "H4a", "reason": "audit_failed",
                "audit_reasons": audit.get("reject_reasons") or [], "source_clip": clip_transcript.get("source_clip")}

    transcript_backend = "qwen-omni-source-facts"
    from .admission import admission_pending, admit_collected_story, persist_admission_stages
    persist_status = insert_status
    if insert_status == "active":
        payload["collection_production_admission"] = admission_pending(record)
        persist_status = "processing"

    if overwrite_existing and existing_row:
        gid = int(existing_row["id"])
        updated = repo_gold_story.update_story_from_pipeline(
            gid,
            mechanism=str(h3["mechanism"]),
            structure_type=str(h3["structure_type"]),
            title=str(h3.get("title") or candidate.title),
            conflict_core=str(h3.get("conflict_core") or ""),
            story_raw=story_raw_text,
            payload=payload,
            transcript_backend=transcript_backend,
            transcript_path=str(transcript_path) if transcript_text else None,
            engagement_score=float(norm),
            engagement_norm=norm,
            status=persist_status,
            expected_row=existing_row,
        )
        fresh = repo_gold_story.get_story(gid)
        insert_status = str(updated.get("status") or insert_status)
        if updated.get("reason") == "auto_score_below_threshold":
            audit = (fresh.get("payload") or {}).get("audit") or audit
        admission_result = {}
        if insert_status == "processing":
            admission_result = _checkpoint_call(
                h0c_meta["collection_stage_records"], "production_admission",
                admit_collected_story, gid, config=cfg)
            persist_admission_stages(gid, admission_result, h0c_meta["collection_stage_records"])
            fresh = repo_gold_story.get_story(gid)
            insert_status = str(admission_result["status"])
            audit = (fresh.get("payload") or {}).get("audit") or audit
        export_result = _export_collection_result(fresh, cfg)
        action = admission_result.get("action") or ("ok" if insert_status == "active" else "reject")
        reason = admission_result.get("reason") or updated.get("reason")
        if action == "reject" and reason is None:
            reason = (
                "low_audience_laugh"
                if funny_reason.startswith("low_") or funny_reason == "cute_not_funny"
                else "audit_failed"
            )
        return {
            **base,
            "id": gid,
            "action": action,
            "reason": reason,
            "status": insert_status,
            "audit_pass": insert_status == "active" and audit.get("pass"),
            "audit_reasons": audit.get("reject_reasons") or [],
            "transcript_chars": len(transcript_text),
            "transcript_repaired_chars": len(transcript_for_h2),
            "story_raw_chars": len(story_raw_text),
            "auto_score": updated.get("auto_score"),
            **({"production_admission": admission_result["production_admission"], "stage": "production_admission", "persisted": True}
               if admission_result else {}),
            **{key: admission_result[key] for key in ("error", "retryable", "failure_kind", "reason_code")
               if key in admission_result},
            **export_result,
        }

    result = repo_gold_story.insert_or_skip(
        source=candidate.source,
        source_id=candidate.source_id,
        url=candidate.url,
        mechanism=str(h3["mechanism"]),
        structure_type=str(h3["structure_type"]),
        story_raw=story_raw_text,
        payload=payload,
        title=str(h3.get("title") or candidate.title),
        conflict_core=str(h3.get("conflict_core") or ""),
        theme_family=str(h3.get("theme_family") or "") or None,
        engagement_score=float(norm),
        engagement_norm=norm,
        transcript_backend=transcript_backend,
        transcript_path=str(transcript_path) if transcript_text else None,
        status=persist_status,
    )
    if result.get("action") == "insert" and result.get("id"):
        row = repo_gold_story.get_story(int(result["id"]))
        if persist_status == "processing":
            admission_result = _checkpoint_call(
                h0c_meta["collection_stage_records"], "production_admission",
                admit_collected_story, int(result["id"]), config=cfg)
            persist_admission_stages(int(result["id"]), admission_result, h0c_meta["collection_stage_records"])
            insert_status = str(admission_result["status"])
            result.update(status=insert_status, production_admission=admission_result["production_admission"],
                          stage="production_admission", persisted=True)
            if admission_result["action"] != "ok":
                result.update(action=admission_result["action"], reason=admission_result["reason"])
                result.update({key: admission_result[key] for key in ("error", "retryable", "failure_kind", "reason_code")
                               if key in admission_result})
            row = repo_gold_story.get_story(int(result["id"]))
            audit = (row.get("payload") or {}).get("audit") or audit
        result.update(_export_collection_result(row, cfg))
    action = result.get("action")
    if action == "insert" and insert_status == "rejected":
        result["action"] = "reject"
        result["reason"] = (
            "low_audience_laugh"
            if funny_reason.startswith("low_") or funny_reason == "cute_not_funny"
            else "audit_failed"
        )
        result["audit_reasons"] = audit.get("reject_reasons") or []
    if action == "skip":
        if result.get("reason") in {"duplicate_content_hash", "duplicate_similar_story"}:
            result["duplicate_id"] = result.pop("id", None)
        return {**base, **result, "audit_pass": audit.get("pass")}
    return {**base, **result, "audit_pass": insert_status == "active" and audit.get("pass"), "status": insert_status}


def _build_candidate_from_bvid(
    source_id: str,
    *,
    config: Config,
    existing_row: dict[str, Any] | None = None,
) -> VideoCandidate:
    """拉取真实元数据；故障向队列上报，不能用零分伪装成内容驳回。"""
    meta = fetch_video_meta(source_id, config=config)
    replies = fetch_top_replies(int(meta.get("aid") or 0), config=config, limit=8)

    http = _bili_http(config)
    funny = compute_audience_funny_metrics(
        source_id=source_id,
        cid=int(meta.get("cid") or 0),
        view_count=int(meta.get("view_count") or 0),
        reply_count=int(meta.get("reply_count") or 0),
        replies=replies,
        session=http,
        strict=True,
    )
    source = "bili"
    if existing_row:
        source = str(existing_row.get("source") or "bili")
    return VideoCandidate(
        source=source,
        source_id=source_id,
        url=str(meta.get("url") or (existing_row or {}).get("url") or ""),
        title=str(meta.get("title") or (existing_row or {}).get("title") or ""),
        description=str(meta.get("description") or ""),
        view_count=int(meta.get("view_count") or 0),
        reply_count=int(meta.get("reply_count") or 0),
        keyword="",
        top_replies=tuple(replies),
        cid=int(meta.get("cid") or 0),
        funny_metrics=metrics_to_payload(funny),
        duration_sec=int(meta.get("duration") or 0),
        selection_signals=((existing_row or {}).get("payload") or {}).get("candidate_screening", {})
        if str(meta.get("title") or "") == str(((existing_row or {}).get("payload") or {}).get("bili_title") or "") else {},
    )


def _run_reimport_attempts(
    source_id: str, *, config: Config, force_transcript: bool,
    existing_row: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], VideoCandidate | None]:
    """手动导入共用有限重试；不重复处理已提交结果，不覆盖期间发生的修改。"""
    candidate: VideoCandidate | None = None
    refresh_transcript = force_transcript
    repair_feedback = ""
    resolution_cache: dict[str, Any] | None = None
    verified_stage_cache: dict[str, Any] = {}
    for attempt in range(1, _COLLECT_MAX_ATTEMPTS + 1):
        if attempt > 1 and existing_row:
            fresh = repo_gold_story.get_story(int(existing_row["id"]), include_payload_snapshot=True)
            fields = ("_payload_json_snapshot", "status", "mechanism", "structure_type",
                      "conflict_core", "title", "gold_chat_daily_story_id")
            if any(fresh.get(key) != existing_row.get(key) for key in fields):
                return {"action": "error", "stage": "reimport", "reason": "source_changed",
                        "error": "采集期间素材已被修改，请刷新后重新导入", "retryable": False,
                        "attempts": attempt - 1}, candidate
        stage = "H0"
        try:
            candidate = _build_candidate_from_bvid(source_id, config=config, existing_row=existing_row)
            stage = "reimport" if existing_row else "import"
            outcome = process_candidate(
                candidate, config=config, overwrite_existing=existing_row is not None,
                force_transcript=refresh_transcript, existing_row=existing_row,
                repair_feedback=repair_feedback, resolution_cache=resolution_cache,
                verified_stage_cache=verified_stage_cache, allow_collection=True,
            )
        except Exception as exc:
            from app.repositories import sql_exec as sql
            sql.rollback()
            outcome = _execution_failure(exc, stage)
        outcome = {**outcome, "attempts": attempt}
        if not _allows_material_replay(outcome) or attempt == _COLLECT_MAX_ATTEMPTS:
            return outcome, candidate
        # 已完成转写后的模型失败复用本轮转写，避免重下原视频。
        if outcome.get("stage") in {"H0b reconciliation", "H0c", "LLM", "H4a"}:
            refresh_transcript = False
        if outcome.get("stage") == "H0c":
            repair_feedback = str(outcome.get("error") or "")
            resolution_cache = outcome.get("transcript_resolution")
        time.sleep(min(2 ** (attempt - 1), 4))
    raise RuntimeError("采集重试预算无效")


def overwrite_existing_story(
    gold_story_id: int,
    *,
    config: Config | None = None,
    force_transcript: bool = True,
) -> dict[str, Any]:
    """已入库条目再跑 H0b–H4，回写同一行。"""
    cfg = config or Config()
    row = repo_gold_story.get_story(int(gold_story_id), include_payload_snapshot=True)
    source_id = str(row.get("source_id") or "").strip()
    base = {
        "id": gold_story_id,
        "source_id": source_id,
        "title": row.get("title"),
    }
    if not source_id:
        return {**base, "action": "error", "error": "missing source_id"}
    from app.services.gold_story.gold_chat.status import gold_chat_converting_from_payload
    if gold_chat_converting_from_payload(row.get("payload") or {}):
        return {**base, "action": "error", "stage": "reimport",
                "error": "对话转换进行中，不能重导素材", "retryable": False}

    outcome, _ = _run_reimport_attempts(
        source_id, config=cfg, force_transcript=force_transcript, existing_row=row,
    )
    merged = {**base, **outcome, "id": gold_story_id, "source_id": source_id}
    # 跑完 H3 的结果已在 process_candidate 里写过 status。早退没有 status，要在这里收口，
    # 否则失败条目会一直停在旧的「采集失败」。
    if merged.get("status") or merged.get("action") not in {"reject", "skip", "error"}:
        return merged
    if repo_gold_story.apply_reimport_gate(gold_story_id, merged, expected_row=row):
        status = "rejected" if merged.get("action") in {"reject", "skip"} else "failed"
        fresh = repo_gold_story.get_story(gold_story_id)
        return {**merged, "status": status, "persisted": True, **_export_collection_result(fresh, cfg)}
    logger.warning(
        "gold_story reimport gate not saved id=%s action=%s",
        gold_story_id,
        merged.get("action"),
    )
    return {**merged, "persisted": False}


def import_or_overwrite_source(
    source_id: str,
    *,
    config: Config | None = None,
    force_transcript: bool = True,
) -> dict[str, Any]:
    """按 BV 导入：已有则覆盖，没有则走 H0b–H4 新入库。"""
    cfg = config or Config()
    try:
        bvid = normalize_bv(source_id)
    except ValueError as exc:
        return {
            "source_id": str(source_id or "").strip(),
            "action": "error",
            "error": str(exc),
        }

    existing = repo_gold_story.get_by_source_id(source_id=bvid)
    if existing:
        return overwrite_existing_story(
            int(existing["id"]),
            config=cfg,
            force_transcript=force_transcript,
        )

    base = {"source_id": bvid}
    outcome, candidate = _run_reimport_attempts(bvid, config=cfg, force_transcript=force_transcript)
    terminal = outcome.get("action") in {"reject", "error"} or (
        outcome.get("action") == "skip"
        and outcome.get("reason") in {"duplicate_similar_story", "duplicate_content_hash", "auto_score_below_threshold"}
    )
    # 先写终态再展示失败/驳回；不把失败请求加入自动队列。
    if terminal and not outcome.get("status") and not outcome.get("persisted"):
        stored = repo_gold_story.insert_pending(
            source=candidate.source if candidate else "bili", source_id=bvid,
            url=candidate.url if candidate else f"https://www.bilibili.com/video/{bvid}",
            title=candidate.title if candidate else bvid,
            payload={"source_title": candidate.title if candidate else bvid}, outcome=outcome,
        )
        if stored.get("action") == "insert":
            outcome = {**outcome, "id": stored["id"], "status": stored["status"], "persisted": True,
                       **_export_collection_result(repo_gold_story.get_story(int(stored["id"])), cfg)}
        else:
            outcome = {**stored, "persisted": False}
    return {**base, **outcome}


def overwrite_existing_stories(
    gold_story_ids: list[int],
    *,
    config: Config | None = None,
    force_transcript: bool = True,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for gid in gold_story_ids:
        try:
            results.append(
                overwrite_existing_story(
                    int(gid),
                    config=config,
                    force_transcript=force_transcript,
                )
            )
        except KeyError:
            results.append(
                {"id": gid, "action": "error", "error": f"gold_story {gid} not found"}
            )
    return results


def reimport_stories(
    *,
    gold_story_ids: list[int] | None = None,
    source_ids: list[str] | None = None,
    force_transcript: bool = True,
    config: Config | None = None,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """从 BV 重新导入金稿：已有覆盖，没有则新入库。"""
    cfg = config or Config()
    results: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    seen_bvs: set[str] = set()

    work: list[tuple[str, int | str]] = []
    for gid in dict.fromkeys(gold_story_ids or []):
        work.append(("id", int(gid)))
    for raw in source_ids or []:
        work.append(("bv", str(raw or "").strip()))

    total = len(work)

    def _counts() -> dict[str, int]:
        updated = sum(r.get("action") == "ok" for r in results)
        inserted = sum(r.get("action") == "insert" for r in results)
        return {
            "updated": updated, "inserted": inserted, "ok": updated + inserted,
            "rejected": sum(r.get("action") != "error" and
                            (r.get("action") == "reject" or r.get("status") == "rejected") for r in results),
            "skipped": sum(r.get("action") == "skip" and r.get("status") != "rejected" for r in results),
            "failed": sum(r.get("action") == "error" for r in results),
        }

    def _emit_progress(idx: int, *, processing: tuple[str, int | str] | None) -> None:
        if on_progress is None:
            return
        queued_ids: list[int] = []
        queued_bvs: list[str] = []
        for kind, value in work[idx + 1 :]:
            if kind == "id":
                queued_ids.append(int(value))
            elif kind == "bv" and value:
                queued_bvs.append(str(value))
        proc_id: int | None = None
        proc_bv: str | None = None
        if processing is not None:
            p_kind, p_val = processing
            if p_kind == "id":
                proc_id = int(p_val)
                try:
                    row = repo_gold_story.get_story(proc_id)
                    proc_bv = str(row.get("source_id") or "").strip() or None
                except KeyError:
                    proc_bv = None
            elif p_kind == "bv" and p_val:
                try:
                    proc_bv = normalize_bv(str(p_val))
                except ValueError:
                    proc_bv = str(p_val).strip() or None
        try:
            on_progress({
                **_counts(),
                "processed": len(results),
                "requested": total,
                "processing_id": proc_id,
                "processing_source_id": proc_bv,
                "queued_ids": queued_ids,
                "queued_source_ids": queued_bvs,
                "results": list(results),
            })
        except Exception:
            logger.exception("gold_story reimport on_progress failed")

    for idx, (kind, value) in enumerate(work):
        _emit_progress(idx, processing=(kind, value))
        if kind == "id":
            gid = int(value)
            if gid in seen_ids:
                continue
            seen_ids.add(gid)
            try:
                outcome = overwrite_existing_story(
                    gid,
                    config=cfg,
                    force_transcript=force_transcript,
                )
            except KeyError:
                outcome = {
                    "id": gid,
                    "action": "error",
                    "error": f"gold_story {gid} not found",
                }
            except Exception as exc:
                from app.repositories import sql_exec as sql
                sql.rollback()
                outcome = {"id": gid, **_execution_failure(exc, "reimport")}
            sid = str(outcome.get("source_id") or "").strip()
            if sid:
                seen_bvs.add(sid)
            results.append(outcome)
            continue

        raw = str(value or "").strip()
        if not raw:
            continue
        try:
            bvid = normalize_bv(raw)
        except ValueError as exc:
            results.append(
                {
                    "source_id": raw,
                    "action": "error",
                    "error": str(exc),
                }
            )
            continue
        if bvid in seen_bvs:
            continue
        existing = repo_gold_story.get_by_source_id(source_id=bvid)
        if existing and int(existing["id"]) in seen_ids:
            continue
        try:
            outcome = import_or_overwrite_source(
                bvid,
                config=cfg,
                force_transcript=force_transcript,
            )
        except Exception as exc:
            from app.repositories import sql_exec as sql
            sql.rollback()
            outcome = {"source_id": bvid, **_execution_failure(exc, "import")}
        if outcome.get("id"):
            seen_ids.add(int(outcome["id"]))
        seen_bvs.add(bvid)
        results.append(outcome)

    _emit_progress(total, processing=None)
    return {"requested": len(results), "processed": len(results), **_counts(), "results": results}



def enqueue_collect_candidates(
    *,
    config: Config | None = None,
    max_candidates: int | None = None,
    keywords: list[str] | None = None,
    write_list: bool = True,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """H0/H1：搜索后立刻 pending 入库（不做 OCR）。"""
    from app.repositories.schema import apply_gold_story_schema
    from app.repositories import sql_exec as sql
    from app.repositories.db_obj import db

    conn = db.session.connection().connection.dbapi_connection
    apply_gold_story_schema(conn)  # type: ignore[union-attr]
    sql.commit()

    cfg = config or Config()
    candidates = collect_candidates(
        config=cfg,
        max_candidates=max_candidates,
        keywords=keywords,
    )
    if write_list:
        write_candidate_list(candidates, cfg.gold_story_candidates_file)

    results: list[dict[str, Any]] = []
    enqueued = 0
    skipped = 0
    failed = 0

    def _snapshot() -> dict[str, Any]:
        return {
            "phase": "enqueue",
            "candidates": len(candidates),
            "enqueued": enqueued,
            "skipped": skipped,
            "failed": failed,
            "processed": 0,
            "inserted": 0,
            "inserted_rejected": 0,
            "gate_rejected": 0,
            "results": list(results),
            "candidates_file": str(cfg.gold_story_candidates_file),
        }

    if on_progress is not None:
        try:
            on_progress(_snapshot())
        except Exception:
            logger.exception("gold_story enqueue on_progress failed")

    for row in candidates:
        payload = {
            "bili_title": row.title,
            "search_keyword": row.keyword,
            "pipeline_stage": "queued",
            "duration_sec": int(row.duration_sec or 0),
            "candidate_screening": row.selection_signals,
            **(row.funny_metrics or {}),
        }
        try:
            outcome = repo_gold_story.insert_pending(
                source=row.source,
                source_id=row.source_id,
                url=row.url,
                title=row.title,
                engagement_score=float(engagement_norm(row.view_count, row.reply_count)),
                payload=payload,
            )
        except Exception as exc:
            sql.rollback()
            failed += 1
            logger.exception("gold_story enqueue failed bvid=%s", row.source_id)
            outcome = {
                "source_id": row.source_id,
                "title": row.title,
                "action": "error",
                "error": str(exc),
            }
            results.append(outcome)
            if on_progress is not None:
                try:
                    on_progress(_snapshot())
                except Exception:
                    logger.exception("gold_story enqueue on_progress failed")
            continue

        item = {
            "source_id": row.source_id,
            "title": row.title,
            "keyword": row.keyword,
            **outcome,
        }
        results.append(item)
        if outcome.get("action") == "insert":
            enqueued += 1
        else:
            skipped += 1
        if on_progress is not None:
            try:
                on_progress(_snapshot())
            except Exception:
                logger.exception("gold_story enqueue on_progress failed")

    return _snapshot()


def drain_pending_stories(
    *,
    config: Config | None = None,
    skip_transcript: bool = False,
    force_transcript: bool = False,
    dry_run: bool = False,
    limit: int | None = None,
    story_ids: list[int] | None = None,
    stop_on_error: bool = False,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """异步队列：pending → OCR/H0c/H2–H4 → active|rejected。"""
    cfg = config or Config()
    if dry_run:
        rows = repo_gold_story.list_stories(status="pending", limit=100000)
        if story_ids is not None:
            rows = [row for row in rows if row["id"] in story_ids]
        if limit is not None:
            rows = rows[:max(0, limit)]
        return {"phase": "done", "processed": 0, "inserted": 0, "inserted_rejected": 0,
                "gate_rejected": 0, "failed": 0,
                "results": [{"id": row["id"], "source_id": row["source_id"], "action": "dry_run"} for row in rows]}
    results: list[dict[str, Any]] = []
    inserted_active = 0
    inserted_rejected = 0
    gate_rejected = 0
    failed = 0
    processed = 0

    def _snapshot() -> dict[str, Any]:
        return {
            "phase": "process",
            "processed": processed,
            "inserted": inserted_active,
            "inserted_rejected": inserted_rejected,
            "gate_rejected": gate_rejected,
            "failed": failed,
            "results": list(results),
        }

    def _source_changed(gid: int, source_id: str, claim_id: str) -> dict[str, Any]:
        nonlocal failed
        outcome = {"id": gid, "source_id": source_id, "action": "error", "stage": "drain",
                   "reason": "source_changed", "error": "采集期间素材已被修改，本次执行已停止，请重新导入",
                   "retryable": False}
        if repo_gold_story.release_changed_collect_claim(gid, claim_id=claim_id, outcome=outcome):
            failed += 1
            return {**outcome, "status": "failed"}
        return {"id": gid, "source_id": source_id, "action": "superseded", "reason": "source_changed"}

    while True:
        if limit is not None and processed >= max(0, int(limit)):
            break
        row = (repo_gold_story.claim_next_pending() if story_ids is None
               else repo_gold_story.claim_next_pending(story_ids=story_ids))
        if row is None:
            break
        gid = int(row["id"])
        source_id = str(row.get("source_id") or "")
        claim_id = str((row.get("payload") or {}).get("collect_claim_id") or "")
        refresh_transcript = force_transcript
        verified_stage_cache: dict[str, Any] = {}
        while True:
            attempt_row = repo_gold_story.begin_collect_attempt(gid, max_attempts=_COLLECT_MAX_ATTEMPTS, claim_id=claim_id)
            if attempt_row is None:
                outcome = {"action": "error", "stage": "drain", "error": "采集尝试次数已耗尽", "retryable": False}
            else:
                row = attempt_row
                previous_failure = (row.get("payload") or {}).get("collect_failure") or {}
                repair_feedback = (str(previous_failure.get("error") or "")
                                   if previous_failure.get("stage") == "H0c" else "")
                try:
                    candidate = _build_candidate_from_bvid(source_id, config=cfg, existing_row=row)
                    outcome = process_candidate(candidate, config=cfg, skip_transcript=skip_transcript,
                                                overwrite_existing=True, force_transcript=refresh_transcript, existing_row=row,
                                                repair_feedback=repair_feedback, verified_stage_cache=verified_stage_cache)
                except Exception as exc:
                    outcome = _execution_failure(exc, "drain")
            if outcome.get("action") != "error":
                break
            if outcome.get("persisted"):
                failed += 1
                break
            attempts = int((row.get("payload") or {}).get("collect_attempts") or 0)
            retry = _allows_material_replay(outcome) and attempts < _COLLECT_MAX_ATTEMPTS
            if not repo_gold_story.record_collect_failure(gid, outcome, retry=retry, expected_row=row):
                outcome = _source_changed(gid, source_id, claim_id)
                break
            logger.warning("gold_story collect failed id=%s attempt=%s retry=%s: %s", gid, attempts, retry, outcome.get("error"))
            if not retry:
                outcome = {**outcome, "id": gid, "source_id": source_id, "status": "failed", "persisted": True}
                failed += 1
                break
            # 转写后的模型失败复用本轮素材，与手动导入重试一致。
            if outcome.get("stage") in {"H0b reconciliation", "H0c", "LLM", "H4a"}:
                refresh_transcript = False
            time.sleep(min(2 ** max(0, attempts - 1), 4))

        action = str(outcome.get("action") or "")
        status = str(outcome.get("status") or "")
        # 早退（OCR/LLM 软拒）未回写 status 时，收口为 rejected
        if action in {"reject", "skip"} and status not in {"active", "rejected"}:
            if repo_gold_story.record_collect_failure(gid, outcome, retry=False, expected_row=row):
                outcome = {**outcome, "status": "rejected", "id": gid, "persisted": True}
                gate_rejected += 1
            else:
                outcome = _source_changed(gid, source_id, claim_id)
        elif action != "error" and (action == "ok" or status == "active"):
            inserted_active += 1
        elif action == "reject" or status == "rejected":
            inserted_rejected += 1

        if outcome.get("persisted") and not outcome.get("export") and outcome.get("stage") != "export":
            exported = _export_collection_result(repo_gold_story.get_story(gid), cfg)
            if exported.get("action") == "error" and outcome.get("action") != "error":
                failed += 1
            outcome = {**outcome, **exported}
        results.append(outcome)
        processed += 1
        if on_progress is not None:
            try:
                on_progress(_snapshot())
            except Exception:
                logger.exception("gold_story drain on_progress failed")
        if stop_on_error and _stops_collection(outcome):
            break

    return _snapshot()


def run_collect_pipeline(
    *,
    config: Config | None = None,
    max_candidates: int | None = None,
    keywords: list[str] | None = None,
    skip_transcript: bool = False,
    dry_run: bool = False,
    write_list: bool = True,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """H0/H1 先 pending 入库，再异步队列跑 OCR→结构化。"""
    cfg = config or Config()
    if dry_run:
        candidates = collect_candidates(config=cfg, max_candidates=max_candidates,
                                        keywords=keywords, advance_cursor=False)
        return {"phase": "done", "candidates": len(candidates), "enqueued": 0,
                "processed": 0, "inserted": 0, "inserted_rejected": 0, "failed": 0,
                "results": [{"source_id": item.source_id, "title": item.title,
                             "action": "dry_run"} for item in candidates]}

    def _emit(partial: dict[str, Any]) -> None:
        if on_progress is None:
            return
        try:
            on_progress(partial)
        except Exception:
            logger.exception("gold_story collect on_progress failed")

    target = max(1, min(int(max_candidates if max_candidates is not None else cfg.gold_story_cron_max), 50))
    sample_limit = target * 3
    total: dict[str, Any] = {
        "phase": "enqueue", "target": target, "sample_limit": sample_limit,
        "rounds": 0, "shortfall": target, "stop_reason": None,
        "candidates": 0, "enqueued": 0, "skipped": 0, "processed": 0,
        "inserted": 0, "inserted_rejected": 0, "gate_rejected": 0, "failed": 0,
        "results": [], "candidates_file": str(cfg.gold_story_candidates_file),
    }
    counters = ("candidates", "enqueued", "skipped", "processed", "inserted",
                "inserted_rejected", "gate_rejected", "failed")
    empty_rounds = 0

    def _merged(partial: dict[str, Any]) -> dict[str, Any]:
        merged = {**total, "phase": partial.get("phase", "process")}
        for key in counters:
            merged[key] = total[key] + int(partial.get(key) or 0)
        merged["results"] = total["results"] + list(partial.get("results") or [])
        merged["shortfall"] = max(0, target - merged["inserted"])
        return merged

    # 同时限制素材数量和搜索轮数：空搜索也不能无限轮换。
    while total["inserted"] < target and total["candidates"] < sample_limit and total["rounds"] < sample_limit:
        total["rounds"] += 1
        total["phase"] = "enqueue"
        _emit(dict(total))
        enq = enqueue_collect_candidates(
            config=cfg,
            max_candidates=min(target - total["inserted"], sample_limit - total["candidates"]),
            keywords=keywords, write_list=False,
            on_progress=lambda partial: _emit(_merged(partial)),
        )
        total = _merged(enq)
        total["phase"] = "enqueued"
        # 候选清单保留整次采集，而非只剩最后一轮；所有行均来自真实搜索结果。
        if write_list:
            ids = dict.fromkeys(str(item["source_id"]) for item in total["results"]
                                if item.get("source_id"))
            cfg.gold_story_candidates_file.parent.mkdir(parents=True, exist_ok=True)
            cfg.gold_story_candidates_file.write_text(
                "# gold_story candidates generated\n" + "".join(sid + "\n" for sid in ids), encoding="utf-8")
        _emit(dict(total))
        batch_ids = [int(item["id"]) for item in enq["results"]
                     if item.get("action") == "insert" and item.get("id")]
        if batch_ids:
            empty_rounds = 0
            drain = drain_pending_stories(
                config=cfg, skip_transcript=skip_transcript, story_ids=batch_ids,
                stop_on_error=True, on_progress=lambda partial: _emit(_merged(partial)),
            )
            total = _merged(drain)
            if any(_stops_collection(item) for item in drain["results"]):
                total["stop_reason"] = "execution_error"
                break
        else:
            empty_rounds += 1
        if enq["failed"]:
            total["stop_reason"] = "execution_error"
            break
        if empty_rounds >= 3:
            total["stop_reason"] = "no_new_candidates"
            break
    if total["stop_reason"] is None:
        total["stop_reason"] = ("target_reached" if total["inserted"] >= target else
                                "sample_limit" if total["candidates"] >= sample_limit else "search_limit")
    total["phase"] = "done"
    total["shortfall"] = max(0, target - total["inserted"])
    _emit(dict(total))
    return total
