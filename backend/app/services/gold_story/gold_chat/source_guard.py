"""Reject stopped collection sources before conversion or any model side effect."""
from __future__ import annotations

from typing import Any
from contextlib import contextmanager
from contextvars import ContextVar


_collection_admission_id: ContextVar[int | None] = ContextVar("collection_admission_id", default=None)


@contextmanager
def collection_admission_execution(gold_story_id: int):
    """Only the current collector may complete its unpublished admission draft."""
    if int(gold_story_id) <= 0:
        raise ValueError("Collection admission requires a positive source id")
    token = _collection_admission_id.set(int(gold_story_id))
    try:
        yield
    finally:
        _collection_admission_id.reset(token)


class GoldChatSourceNotEligible(ValueError):
    retryable = False
    reason_code = "source_not_eligible"


def require_convertible_source(row: dict[str, Any]) -> None:
    payload = row.get("payload") or {}
    disposition = payload.get("source_context_disposition") or {}
    if isinstance(disposition, dict) and disposition.get("accepted") is False:
        raise GoldChatSourceNotEligible("source_not_eligible: " + str(disposition.get("reason") or "原故事年龄或家庭背景不适配"))
    from app.services.gold_story.collect.search import title_reject_reason
    if any(title_reject_reason(str(title or "")) == "exclude_birth"
           for title in [row.get("title"), payload.get("bili_title"), payload.get("source_title")]):
        raise GoldChatSourceNotEligible("source_not_eligible: 产检及孕产主题已排除，不进入对话生成")
    record = payload.get("source_fact_record")
    if isinstance(record, dict) and ((record.get("source") or {}).get("infant_centered") is True
            or (record.get("source") or {}).get("excluded_theme", "none") != "none"):
        from app.services.gold_story.collect.source_record import require_usable
        require_usable(record)
    audit = payload.get("audit") or {}
    admission = payload.get("collection_production_admission") or {}
    if admission and not isinstance(admission, dict):
        raise GoldChatSourceNotEligible("source_not_eligible: 采集制作准入状态无效")
    if (admission and admission.get("phase") != "passed"
            and _collection_admission_id.get() != int(row.get("id") or 0)):
        raise GoldChatSourceNotEligible("source_not_eligible: 采集尚未通过成稿制作准入，请等待采集完成或重试采集")
    # Legacy/in-memory callers may omit collection status/audit entirely.
    # An explicit rejection is authoritative; force only replaces an export.
    if row.get("status") not in ("rejected", "archived") and audit.get("pass") is not False:
        return
    reasons = audit.get("reject_reasons") or []
    detail = "；".join(str(item) for item in reasons) if isinstance(reasons, list) else str(reasons)
    raise GoldChatSourceNotEligible("source_not_eligible: 来源已归档或未通过审核，禁止生成或自动重试" + ("：" + detail if detail else ""))
