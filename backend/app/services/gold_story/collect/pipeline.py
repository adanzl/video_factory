"""H0–H4 金故事采集编排。"""

from __future__ import annotations

import logging
import hashlib
import copy
import json
import time
from pathlib import Path
from typing import Any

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
from app.services.gold_story.transcript import (
    repaired_transcript_path,
    save_repaired_transcript,
    format_dialogue_transcript,
    transcribe_bilibili,
)
from app.services.gold_story.transcript.download import VideoTooLongError, normalize_bv
from app.services.gold_story.transcript.aliyun import NoSpeechError, TEXT_FORMAT_VERSION
from app.services.gold_story.transcript.merge import ASR_QUALITY_VERSION

logger = logging.getLogger(__name__)

_COLLECT_MAX_ATTEMPTS = 3


def _execution_failure(exc: Exception, stage: str) -> dict[str, Any]:
    """网络临时故障和模型输出错误可重试；程序错误不能当内容驳回。"""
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


def _read_transcript(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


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
    from app.services.gold_story.transcript.transcript import collection_source, transcribe_collection_clip, CollectionIndexUnavailable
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
            tx = transcribe_collection_clip(candidate.source_id, media, clip, config)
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


def _verified_stage_key(stage: str, config: Config, *inputs: Any) -> str:
    models = (config.llm_provider, config.deepseek_model, config.deepseek_pro_model,
              config.agnes_llm_model, config.gold_story_transcript_repair_model)
    body = json.dumps(("literal_source_event_v2", stage, models, inputs), ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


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


def _repair_transcript_with_audit(*, title: str, transcript: str, description: str,
                                  feedback: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """语义返修仅重做整理，已完成的下载、识别和来源裁决不重复。"""
    for attempt in range(2):
        repaired = llm_steps.repair_transcript(
            title=title, transcript=transcript, description=description,
            require_complete_scene=True, feedback=feedback, source_guarded=True,
        )
        try:
            audit = llm_steps.review_transcript_repair(
                transcript=transcript, repaired=format_dialogue_transcript(repaired["lines"]),
                **({"event_plan": repaired["event_plan"]} if repaired.get("event_plan") else {}),
            )
            if repaired.get("event_plan"):
                discarded = set(audit.get("discardable_source_lines", []))
                plan = repaired["event_plan"]
                pairs = list(zip(plan.get("kept_lines", []), repaired["lines"]))
                removed = [idx for idx, _ in pairs if idx in discarded]
                if removed:
                    repaired["lines"] = [row for idx, row in pairs if idx not in discarded]
                    noise = {row["line"]: row for row in plan.get("noise_lines", [])}
                    noise.update({idx: {"line": idx, "reason": audit["noise_review_reason"]} for idx in removed})
                    repaired["event_plan"] = {**plan, "kept_lines": [idx for idx, _ in pairs if idx not in discarded],
                        "required_lines": [idx for idx in plan.get("required_lines", []) if idx not in discarded],
                        "noise_lines": list(noise.values())}
                    repaired["scene_line_indices"] = repaired["event_plan"]["kept_lines"]
                    repaired["unusable_lines"] = len(noise)
                    audit["independently_removed_noise_lines"] = removed
            if repaired.get("event_plan") and type(audit.get("closing_line")) is int:
                # 最终收束采用独立原文审核的定位，不让定位员较早的终点覆盖已保留的后续回应。
                repaired["event_plan"] = {**repaired["event_plan"],
                    "opening_line": audit["opening_line"], "closing_line": audit["closing_line"],
                    "required_lines": sorted(set(repaired["event_plan"].get("required_lines", []))
                                             | set(audit.get("required_source_lines", []))
                                             | {audit["opening_line"], audit["closing_line"]})}
            return repaired, audit
        except llm_steps.TranscriptRepairRejected as exc:
            if attempt:
                raise llm_steps.SourceRejected(
                    "H0c repair_unverified: 两次整理未通过独立来源审核：" + str(exc)
                ) from exc
            feedback = (
                "上一版整理未通过独立审核：" + str(exc)
                + "\n请对照完整原文重新确定所选事件及其边界，保留同一事项的后续回应和结果；"
                "不同独立事件不必串联，不得为了满足审核补造事实。\n" + feedback
            )
    raise RuntimeError("H0c semantic repair budget invalid")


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
    """单条 BV：H0b → H0c → H2 → H3 → H3a → H3b → H4a → H4。

    overwrite_existing=True 时走已入库回写，不插入新行。
    """
    cfg = config or Config()
    stage_cache = verified_stage_cache if verified_stage_cache is not None else {}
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

    transcript_path = cfg.gold_story_transcript_dir / f"{candidate.source_id}.txt"
    transcript_text = _read_transcript(transcript_path)
    tx: dict[str, Any] | None = clip_transcript
    if tx is not None:
        transcript_path = Path(str(tx["transcript_path"]))
        transcript_text = _read_transcript(transcript_path)

    need_transcript = tx is None and (force_transcript or (not transcript_text and not skip_transcript))
    if tx is None and transcript_text and not skip_transcript and cfg.gold_story_asr_provider == "fun-asr":
        from app.services.gold_story.transcript.transcript import read_transcript_metadata
        cached = read_transcript_metadata(cfg, candidate.source_id, transcript_path)
        if (cached.get("asr_provider") != "fun-asr" or
                (not cfg.gold_story_transcript_cross_check and
                  (cached.get("asr_text_format") != TEXT_FORMAT_VERSION
                   or cached.get("asr_quality_version") != ASR_QUALITY_VERSION))):
            need_transcript = True
    if need_transcript:
        try:
            tx = transcribe_bilibili(
                candidate.source_id,
                config=cfg,
                skip_existing=not force_transcript,
                **({"require_subtitles": True} if require_subtitles else {}),
            )
            if tx.get("action") in {"ok", "skip"}:
                transcript_path = Path(str(tx.get("transcript_path") or transcript_path))
                transcript_text = _read_transcript(transcript_path)
            else:
                return {**base, "action": "error", "stage": "H0b", "error": tx, "retryable": False}
        except VideoTooLongError as exc:
            if allow_collection:
                return _process_collection(candidate, config=cfg, existing_row=existing_row,
                                           overwrite_existing=overwrite_existing)
            logger.info(
                "gold_story h0b skip bvid=%s reason=too_long: %s",
                candidate.source_id,
                exc,
            )
            return {
                **base,
                "action": "reject",
                "stage": "H0b",
                "reason": "too_long",
                "error": str(exc),
            }
        except NoSpeechError as exc:
            return {**base, "action": "reject", "stage": "H0b", "reason": "source_unusable:no_speech", "error": str(exc)}
        except Exception as exc:
            logger.warning(
                "gold_story H0b failed bvid=%s: %s",
                candidate.source_id,
                exc,
            )
            return {**base, **_execution_failure(exc, "H0b")}

    if not transcript_text:
        return {**base, "action": "reject", "stage": "H0b", "reason": "source_unusable:empty_transcript"}

    transcript_for_h2 = transcript_text
    # 本轮未修复时不能继承上一轮成功的 confidence/path/notes。
    h0c_meta: dict[str, Any] = {
        "transcript_repaired_path": None,
        "transcript_repair_confidence": None,
        "transcript_speakers": [],
        "transcript_repair_notes": "",
        "transcript_repair_lines": [],
        "transcript_repair_audit": None,
        "transcript_unusable_lines": None,
        "transcript_scene_line_indices": None,
        "transcript_scene_evidence": None,
        "transcript_resolution": None,
        "transcript_resolution_repair_audit": None,
        "collection_stage_records": [],
        "source_clip": (tx or {}).get("source_clip"),
    }
    cross_check = (tx or {}).get("cross_check")
    if tx is None:
        from app.services.gold_story.transcript.transcript import read_transcript_metadata

        metadata = read_transcript_metadata(cfg, candidate.source_id, transcript_path)
        cross_check = metadata.get("cross_check")
        if not metadata and existing_row:
            cross_check = (existing_row.get("payload") or {}).get("transcript_cross_check")
    transcript_failure = ""
    transcript_failure_stage = "H0b"
    resolution: dict[str, Any] | None = None
    from app.services.gold_story.transcript.transcript import read_transcript_metadata
    source_candidates = (tx or {}).get("transcript_candidates") or read_transcript_metadata(
        cfg, candidate.source_id, transcript_path).get("transcript_candidates") or []
    source_kinds = {row.get("source") for row in source_candidates if isinstance(row, dict) and str(row.get("text") or "").strip()}
    if ((isinstance(cross_check, dict) and cross_check.get("available") and cross_check.get("passed") is False)
            or source_kinds == {"ocr", "asr"} or resolution_cache is not None):
        from app.services.gold_story.transcript.transcript import read_transcript_metadata

        candidates = source_candidates
        old_payload = (existing_row or {}).get("payload") or {}
        previous = resolution_cache or stage_cache.get("resolution") or old_payload.get("transcript_resolution") or (old_payload.get("collect_failure") or {}).get("transcript_resolution")
        try:
            resolution = llm_steps.reconcile_transcripts(candidates or [], previous=previous)
        except Exception as exc:
            return {**base, **_execution_failure(exc, "H0b reconciliation"), "transcript_cross_check": cross_check}
        h0c_meta["transcript_resolution"] = resolution
        if resolution.get("status") != "resolved":
            # 已完成来源审核但证据不足属于素材拒收；网络、模型格式与配置故障仍报 error。
            return {**base, "action": "reject", "stage": "H0b", "reason": "transcript_conflict",
                    "error": "来源审核未通过：" + str(resolution.get("reason") or "两路原文无法确认完整事件"),
                    "retryable": False, "transcript_cross_check": cross_check, "transcript_resolution": resolution}
        stage_cache["resolution"] = copy.deepcopy(resolution)
        if not cfg.gold_story_transcript_repair:
            return {**base, "action": "error", "stage": "H0b", "reason": "transcript_conflict",
                    "error": "来源已裁决，但未启用完整场景整理，无法继续采集", "retryable": False,
                    "transcript_cross_check": cross_check, "transcript_resolution": resolution}
        transcript_text = str(resolution["text"])
        transcript_for_h2 = transcript_text
    if transcript_for_h2 and cfg.gold_story_transcript_repair:
        try:
            repair_key = _verified_stage_key(
                "h0c", cfg, candidate.source_id, candidate.title, candidate.description,
                transcript_text, (clip_transcript or {}).get("source_clip"),
            )
            cached_repair = stage_cache.get("h0c")
            if cached_repair and cached_repair["key"] == repair_key:
                h0c, repair_audit = copy.deepcopy(cached_repair["value"])
                logger.info("gold_story reuse verified H0c bvid=%s", candidate.source_id)
            else:
                h0c, repair_audit = _repair_transcript_with_audit(
                    title=candidate.title, transcript=transcript_text,
                    description=candidate.description, feedback=repair_feedback,
                )
                stage_cache["h0c"] = {"key": repair_key, "value": copy.deepcopy((h0c, repair_audit))}
            h0c_meta["transcript_repair_audit"] = repair_audit
            h0c_meta["transcript_event_plan"] = h0c.get("event_plan")
            if resolution is not None:
                h0c_meta["transcript_resolution_repair_audit"] = repair_audit
            rep_path = (transcript_path.with_suffix(".repaired.txt") if clip_transcript is not None
                        else repaired_transcript_path(cfg, candidate.source_id))
            transcript_for_h2 = save_repaired_transcript(rep_path, h0c["lines"])
            h0c_meta.update({
                "transcript_repaired_path": str(rep_path),
                "transcript_repair_confidence": h0c.get("repair_confidence"),
                "transcript_speakers": h0c.get("speakers") or [],
                "transcript_repair_notes": h0c.get("repair_notes") or "",
                "transcript_unusable_lines": h0c.get("unusable_lines") or 0,
                "transcript_scene_line_indices": h0c.get("scene_line_indices"),
                "transcript_scene_evidence": h0c.get("scene_evidence"),
                "transcript_repair_lines": h0c["lines"],
            })
        except Exception as exc:
            logger.warning(
                "gold_story H0c failed bvid=%s: %s",
                candidate.source_id,
                exc,
            )
            if not isinstance(exc, llm_steps.SourceRejected):
                return {**base, **_execution_failure(exc, "H0c"), "transcript_resolution": resolution,
                        "transcript_cross_check": cross_check}
            recognition_uncertain = exc.recognition_uncertain or str(exc).startswith((
                "H0c low repair_confidence=", "H0c no usable transcript lines",
                "H0c source_unusable: scene contains uncertain lines",
                "H0c source_unusable: scene contains unintelligible lines",
            ))
            evidence = tx or {}
            if recognition_uncertain and not evidence:
                from app.services.gold_story.transcript.transcript import read_transcript_metadata
                evidence = read_transcript_metadata(cfg, candidate.source_id, transcript_path)
            # 已有两路原文而选中一路仍语义含混时，重新裁决一次；不重新识别，不拼接证据。
            if clip_transcript is None:
                from app.services.gold_story.transcript.transcript import read_transcript_metadata
                candidates = evidence.get("transcript_candidates") or read_transcript_metadata(
                    cfg, candidate.source_id, transcript_path).get("transcript_candidates") or []
                evidence_key = _verified_stage_key("source_reselection", cfg, candidates)
                available_sources = {row.get("source") for row in candidates if isinstance(row, dict) and str(row.get("text") or "").strip()}
                if available_sources == {"asr", "ocr"} and stage_cache.get("source_reselection") != evidence_key:
                    stage_cache["source_reselection"] = evidence_key
                    try:
                        reconsidered = llm_steps.reconcile_transcripts(candidates, selection_feedback=(
                            "上次选中" + str((resolution or {}).get("source") or evidence.get("transcript_backend") or "") + "，整理未通过：" + str(exc)),
                            _preferred_source="asr" if (resolution or {}).get("source") == "ocr" else "ocr")
                    except Exception as selection_exc:
                        return {**base, **_execution_failure(selection_exc, "H0b reconciliation")}
                    if (reconsidered.get("status") == "resolved"
                            and reconsidered.get("text") != transcript_text):
                        return process_candidate(candidate, config=cfg, overwrite_existing=overwrite_existing,
                            existing_row=existing_row, allow_collection=allow_collection,
                            verified_stage_cache=stage_cache, resolution_cache=reconsidered)
                    if reconsidered.get("status") != "resolved":
                        return {**base, "action": "reject", "stage": "H0b", "reason": "transcript_conflict",
                                "error": "两路转写未能确认一致的关键问答：" + str(reconsidered.get("reason") or "来源裁决未通过"),
                                "transcript_cross_check": cross_check, "transcript_resolution": reconsidered}
                    resolution = reconsidered
            asr_primary = isinstance(cross_check, dict) and cross_check.get("reason") == "asr_primary_subtitle_check_not_requested"
            # 双路已完成来源裁决时，OCR 已参与审核；重跑同份证据不能修复语义缺失。
            unused_ocr = evidence.get("transcript_backend") == "asr" and any(
                row.get("source") == "ocr" and str(row.get("text") or "").strip()
                for row in (evidence.get("transcript_candidates") or []) if isinstance(row, dict)
            )
            if (recognition_uncertain and not require_subtitles and not skip_transcript and clip_transcript is None
                    and cfg.gold_story_ocr_enabled and cfg.gold_story_asr_provider == "fun-asr"
                    and (asr_primary or unused_ocr) and resolution is None):
                from app.services.gold_story.transcript.ocr import ocr_models_ready

                video = cfg.gold_story_media_workspace / "downloads" / f"{candidate.source_id}.mp4"
                if video.is_file() and ocr_models_ready(cfg):
                    # 机读质量高不代表语义完整。只对识别含混的 ASR 补一次真实字幕证据，避免几何漏检；
                    # 显式恢复标记防止递归补救；双路仅限本任务，不改配置或跳过来源审核。
                    recovery_cfg = copy.copy(cfg)
                    recovery_cfg.gold_story_transcript_cross_check = True
                    logger.info("gold_story semantic ASR rejection retries subtitle evidence bvid=%s", candidate.source_id)
                    recovered = process_candidate(
                        candidate, config=recovery_cfg, overwrite_existing=overwrite_existing,
                        force_transcript=True, existing_row=existing_row, allow_collection=allow_collection,
                        require_subtitles=True, verified_stage_cache=stage_cache,
                    )
                    return {**recovered, "source_recovery": {"method": "subtitle_after_asr_rejection", "asr_rejection": str(exc)}}
            transcript_failure = str(exc)
            transcript_failure_stage = "H0c"
            transcript_for_h2 = ""

    source_inputs = []
    if transcript_for_h2:
        source_inputs.append("transcript")
    if str(candidate.description or "").strip():
        source_inputs.append("description")
    if any(str(reply or "").strip() for reply in candidate.top_replies):
        source_inputs.append("replies")
    if transcript_failure or not transcript_for_h2.strip():
        return {**base, "action": "reject", "stage": transcript_failure_stage,
                "reason": "source_unusable", "error": transcript_failure or "empty repaired transcript",
                "transcript_cross_check": cross_check, "transcript_resolution": resolution}
    h0c_meta.update({
        "transcript_status": "unusable" if transcript_failure else ("usable" if transcript_for_h2 else "missing"),
        "transcript_failure_reason": transcript_failure or None,
        "source_inputs": source_inputs,
    })

    try:
        summary_key = _verified_stage_key(
            "h2", cfg, candidate.source_id, candidate.title, candidate.description,
            list(candidate.top_replies), transcript_text, transcript_for_h2,
            (clip_transcript or {}).get("source_clip"), cfg.gold_story_audit_min_story_raw_chars,
        )
        cached_summary = stage_cache.get("h2")
        if cached_summary and cached_summary["key"] == summary_key:
            h2, source_audit = copy.deepcopy(cached_summary["value"])
            story_raw_text = str(h2["story_raw"])
            logger.info("gold_story reuse verified H2 bvid=%s", candidate.source_id)
        else:
            source_feedback = ""
            for source_attempt in range(2):
                literal_plan = h0c_meta.get("transcript_event_plan")
                if isinstance(literal_plan, dict) and len(transcript_for_h2) <= 4000:
                    h2 = {"story_raw": transcript_for_h2, "source_type": literal_plan["source_type"],
                          "perspective": "direct_dialogue", "extract_confidence": literal_plan["confidence"],
                          "has_complete_arc": True, "verification_method": "literal_source_event"}
                    source_audit = {"faithful": True, "speaker_attribution_supported": None,
                                    "speaker_attribution_status": "checked_in_actual_mapping_H4",
                                    "verification_method": "literal_identity_and_independent_event_review",
                                    "source_hash": literal_plan["source_hash"], "event_plan_version": literal_plan["version"],
                                    "age_requires_mapping_review": True, "age_audit_scope": "actual_mapping_in_H4"}
                    story_raw_text = transcript_for_h2
                    break
                h2 = llm_steps.extract_story_raw(
                    title=candidate.title, transcript=transcript_for_h2,
                    description=candidate.description, replies=list(candidate.top_replies),
                    source_feedback=source_feedback,
                    min_story_raw_chars=cfg.gold_story_audit_min_story_raw_chars,
                    source_grounded=True,
                )
                story_raw_text = str(h2["story_raw"])
                try:
                    source_audit = llm_steps.review_story_source(transcript=transcript_for_h2, story_raw=story_raw_text)
                    break
                except llm_steps.SourceRejected:
                    raise
                except llm_steps.StorySourceRejected as exc:
                    if source_attempt:
                        raise llm_steps.SourceRejected("H2 faithful_source_summary_unavailable: " + str(exc)) from exc
                    source_feedback = str(exc)
                except ValueError as exc:
                    if source_attempt or not str(exc).startswith("H2 source_unfaithful:"):
                        raise
                    source_feedback = str(exc)
            stage_cache["h2"] = {"key": summary_key, "value": copy.deepcopy((h2, source_audit))}
        self_id = int(existing_row["id"]) if existing_row and existing_row.get("id") else None
        near = repo_gold_story.find_near_duplicate(story_raw_text, exclude_id=self_id)
        if near:
            return {
                **base,
                "action": "skip",
                "reason": "duplicate_similar_story",
                **({"id": self_id} if self_id is not None else {}),
                "duplicate_id": near["id"],
                "similar_source_id": near["source_id"],
                "similar_ratio": near["ratio"],
                "similar_lcs": near["lcs"],
            }
        source_type = str(h2.get("source_type") or "field").strip().lower()
        role_ledger = None
        event_plan = h0c_meta.get("transcript_event_plan")
        if isinstance(event_plan, dict) and event_plan.get("version") == "literal_source_event_v2":
            from .source_roles import build_ledger
            from app.services.gold_story.transcript.aliyun import cached_speaker_evidence
            metadata = read_transcript_metadata(cfg, candidate.source_id, transcript_path)
            audio_value = metadata.get("audio_path")
            source_title = str((metadata.get("download") or {}).get("title") or "").strip()
            source_context = {"author_title": source_title} if source_title else None
            if source_context:
                h0c_meta["original_source_context"] = source_context
            speaker_evidence = None
            if audio_value:
                try:
                    speaker_evidence = cached_speaker_evidence(Path(audio_value), cfg)
                except (OSError, ValueError, KeyError, TypeError) as evidence_error:
                    logger.warning("gold_story acoustic hints unavailable bvid=%s: %s", candidate.source_id, evidence_error)
            if speaker_evidence:
                h0c_meta["source_acoustic_hints"] = speaker_evidence
            role_key = _verified_stage_key("literal_reference_compiler_v1", cfg, event_plan,
                                           h0c_meta["transcript_repair_lines"], speaker_evidence, source_context)
            cached_roles = stage_cache.get("source_roles")
            if cached_roles and cached_roles["key"] == role_key:
                role_ledger = copy.deepcopy(cached_roles["value"])
            else:
                role_ledger = _checkpoint_call(
                    h0c_meta["collection_stage_records"], "source_roles", build_ledger,
                    h0c_meta["transcript_repair_lines"], event_plan,
                    **({"speaker_evidence": speaker_evidence} if speaker_evidence else {}),
                    **({"source_context": source_context} if source_context else {}))
                stage_cache["source_roles"] = {"key": role_key, "value": copy.deepcopy(role_ledger)}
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
                return build_mapping(feedback, budget_replanned=budget_replanned, roles_replanned=True, previous_structure=h3)
            return h3, h3a, h3b

        h3, h3a, h3b = build_mapping()
    except ValueError as exc:
        if not isinstance(exc, llm_steps.SourceRejected):
            return {**base, **h0c_meta, **_execution_failure(exc, "LLM")}
        logger.info(
            "gold_story LLM reject bvid=%s reason=%s",
            candidate.source_id,
            exc,
        )
        return {**base, **h0c_meta, "action": "reject", "reason": str(exc), "stage": "LLM",
                "diagnostics": {"transcript": transcript_for_h2, "source_event_plan": h0c_meta.get("transcript_event_plan"),
                                **getattr(exc, "diagnostics", {})}}
    except Exception as exc:
        return {**base, **h0c_meta, **_execution_failure(exc, "LLM")}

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
        if (not audit.get("pass") and core_review.get("source_age_compatible") is True
                and (core_review.get("core_event_supported") is False
                     or core_review.get("mapped_roles_age_compatible") is False)):
            core_feedback = str(core_review.get("core_event_reason") or "核心事实与来源不符")
            feedback = ""
            if core_review.get("mapped_roles_age_compatible") is False:
                # 角色修复放在前面，避免较长事实理由占满下游反馈预算。
                feedback += "\n错误输出证据：" + str(core_review.get("mapped_age_evidence") or "")
                feedback += "\n保留来源中的家长/孩子关系和行为所有者，不得把家长训导转给姐弟；未知身份不得凭相邻句猜。"
                feedback += "\n角色映射失败：" + str(core_review.get("age_reason") or "角色行为不符合年龄身份")
                feedback += "\n来源证据：" + str(core_review.get("source_age_evidence") or "")
            feedback += "\n" + core_feedback
            repair_scope = "contract" if core_review.get("mapped_roles_age_compatible") is False else core_review.get("repair_scope")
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
        return {**base, **h0c_meta, "action": "reject", "stage": "H4a", "reason": str(exc)}
    except Exception as exc:
        return {**base, **h0c_meta, **_execution_failure(exc, "H4a")}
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
        "dialogue_confidence": h3b.get("dialogue_confidence"),
        "search_keyword": candidate.keyword,
        "engagement_norm": norm,
        "audit": audit,
        "source_fidelity_audit": source_audit,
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

    if clip_transcript is not None and insert_status != "active":
        return {**base, "action": "reject", "stage": "H4a", "reason": "audit_failed",
                "audit_reasons": audit.get("reject_reasons") or [], "source_clip": clip_transcript.get("source_clip")}

    transcript_backend = "faster-whisper"
    if tx:
        transcript_backend = str(
            tx.get("transcript_backend") or tx.get("engine") or "faster-whisper"
        )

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
            status=insert_status,
            expected_row=existing_row,
        )
        fresh = repo_gold_story.get_story(gid)
        insert_status = str(updated.get("status") or insert_status)
        if updated.get("reason") == "auto_score_below_threshold":
            audit = (fresh.get("payload") or {}).get("audit") or audit
        export_result = _export_collection_result(fresh, cfg)
        action = "ok" if insert_status == "active" else "reject"
        reason = updated.get("reason")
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
            "audit_pass": audit.get("pass"),
            "audit_reasons": audit.get("reject_reasons") or [],
            "transcript_chars": len(transcript_text),
            "transcript_repaired_chars": len(transcript_for_h2),
            "story_raw_chars": len(story_raw_text),
            "auto_score": updated.get("auto_score"),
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
        status=insert_status,
    )
    if result.get("action") == "insert" and result.get("id"):
        row = repo_gold_story.get_story(int(result["id"]))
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
    return {**base, **result, "audit_pass": audit.get("pass"), "status": insert_status}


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
        return {**merged, "status": status, "persisted": True}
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
            outcome = {**outcome, "id": stored["id"], "status": stored["status"], "persisted": True}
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
                outcome = {**outcome, "id": gid, "source_id": source_id, "status": "failed"}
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
                outcome = {**outcome, "status": "rejected", "id": gid}
                gate_rejected += 1
            else:
                outcome = _source_changed(gid, source_id, claim_id)
        elif action != "error" and (action == "ok" or status == "active"):
            inserted_active += 1
        elif action == "reject" or status == "rejected":
            inserted_rejected += 1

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
