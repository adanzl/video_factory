"""Reject stopped collection sources before conversion or any model side effect."""
from __future__ import annotations

from typing import Any


class GoldChatSourceNotEligible(ValueError):
    retryable = False
    reason_code = "source_not_eligible"


def require_convertible_source(row: dict[str, Any]) -> None:
    payload = row.get("payload") or {}
    audit = payload.get("audit") or {}
    # Legacy/in-memory callers may omit collection status/audit entirely.
    # An explicit rejection is authoritative; force only replaces an export.
    if row.get("status") not in ("rejected", "archived") and audit.get("pass") is not False:
        return
    reasons = audit.get("reject_reasons") or []
    detail = "；".join(str(item) for item in reasons) if isinstance(reasons, list) else str(reasons)
    raise GoldChatSourceNotEligible("source_not_eligible: 来源已归档或未通过审核，禁止生成或自动重试" + ("：" + detail if detail else ""))
