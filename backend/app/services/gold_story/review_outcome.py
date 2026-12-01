"""Describe why a candidate was not selected, without declaring the source bad."""
from __future__ import annotations

from typing import Any


def review_outcome(payload: dict[str, Any]) -> dict[str, str] | None:
    audit = payload.get("audit") or {}
    if not isinstance(audit, dict) or audit.get("pass") is True:
        return None
    reasons = audit.get("reject_reasons") or audit.get("rule_reasons") or []
    reason = str(reasons or audit.get("reason_code") or "")
    if "source_video_provider_blocked" in reason:
        kind, label = "supplier_blocked", "模型服务拦截"
    elif "auto_score_below_threshold" in reason:
        kind, label = "below_selection_score", "未达选用分"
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
