"""Describe why a candidate was not selected, without declaring the source bad."""
from __future__ import annotations

from typing import Any
import hashlib
import json


def audit_signature(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload.get("audit") or {}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def candidate_signature(payload: dict[str, Any]) -> str:
    candidate = {key: payload.get(key) for key in ("story_raw", "scene_contract", "dialogue_seed", "beat", "speaker_map_note", "closing_intent")}
    return hashlib.sha256(json.dumps(candidate, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def current_content_review(payload: dict[str, Any]) -> dict[str, Any] | None:
    review = payload.get("content_review")
    if (not isinstance(review, dict) or review.get("audit_signature") != audit_signature(payload)
            or review.get("candidate_signature") != candidate_signature(payload)
            or review.get("source_record_hash") != (payload.get("source_fact_record") or {}).get("record_hash")):
        return None
    return review


def review_outcome(payload: dict[str, Any]) -> dict[str, str] | None:
    failure = payload.get("collect_failure") or {}
    if isinstance(failure, dict) and failure.get("failure_kind") == "provider_blocked":
        return {"kind": "supplier_blocked", "label": "模型服务拦截"}
    audit = payload.get("audit") or {}
    if not isinstance(audit, dict) or audit.get("pass") is True:
        return None
    reasons = audit.get("reject_reasons") or audit.get("rule_reasons") or []
    reason = str(reasons or audit.get("reason_code") or "")
    content = current_content_review(payload)
    group = (content or {}).get("final_group")
    if "source_video_provider_blocked" in reason:
        kind, label = "supplier_blocked", "模型服务拦截"
    elif "auto_score_below_threshold" in reason:
        kind, label = "below_selection_score", "未达选用分"
    elif "duplicate_similar_story" in reason:
        kind, label = "duplicate_source", "重复素材"
    elif "no_danmaku_laugh" in reason:
        kind, label = "audience_signal_below_threshold", "弹幕指标未达标"
    elif group == "insufficient_to_decide_source":
        kind, label = "source_review_pending", "来源待复核"
    elif group == "source_usable_requires_pipeline_repair":
        kind, label = "adaptation_incomplete", "来源可用，待改编"
    elif group == "supports_source_exclusion":
        kind, label = "source_unsuitable", "不适配当前用途"
    elif "source_cast_capacity_unavailable" in reason:
        kind, label = "cast_unavailable", "演员数量不适配"
    elif "source_mapping_unavailable" in reason or "source_budget_unavailable" in reason:
        kind, label = "adaptation_incomplete", "改编未完成"
    elif "H3 rejected structure_confidence" in reason:
        kind, label = "structure_unmatched", "结构匹配未通过"
    else:
        llm = audit.get("llm") or {}
        if isinstance(llm, dict) and llm.get("source_age_compatible") is False:
            kind, label = "age_review_rejected", "年龄适配未通过"
        elif isinstance(llm, dict) and (llm.get("core_event_supported") is False or llm.get("mapped_roles_age_compatible") is False):
            kind, label = "adaptation_incomplete", "改编未完成"
        elif audit.get("pass") is False or reasons:
            kind, label = "review_rejected", "审核未通过"
        else:
            return None
    return {"kind": kind, "label": label}
