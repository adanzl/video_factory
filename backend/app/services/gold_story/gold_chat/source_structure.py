"""Source-grounded structure evidence, bound to the actual final dialogue."""
from __future__ import annotations
import hashlib
import json
from typing import Any

VERSION = "source_structure_evidence_v1"

def is_source_grounded_dialogue(chat: dict[str, Any]) -> bool:
    plan = chat.get("gold_source_line_plan")
    return (chat.get("gold_source_grounded") is True
            and bool(str(chat.get("source_raw") or "").strip())
            and isinstance(plan, list) and bool(plan))

def _fingerprint(chat: dict[str, Any], source_hash: str) -> str:
    body = {k: chat.get(k) for k in ("story_type", "dialogue", "source_raw", "source_role_mapping")}
    body["source_record_hash"] = source_hash
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def source_structure_evidence(chat: dict[str, Any]) -> dict[str, Any] | None:
    evidence = chat.get("gold_source_structure_review")
    if not isinstance(evidence, dict) or chat.get("gold_source_grounded") is not True:
        return None
    source_hash = evidence.get("source_record_hash")
    if not isinstance(source_hash, str) or len(source_hash) != 64:
        return None
    if evidence.get("version") != VERSION or evidence.get("content_hash") != _fingerprint(chat, source_hash):
        return None
    lines = chat.get("dialogue") or []
    for flag, key in (("progression_complete", "progression_evidence"), ("closing_complete", "closing_evidence")):
        if type(evidence.get(flag)) is not bool:
            return None
        quotes = evidence.get(key)
        if not isinstance(quotes, list):
            return None
        for item in quotes:
            if not isinstance(item, dict):
                return None
            index, quote = item.get("line"), item.get("quote")
            if (type(index) is not int or not 1 <= index <= len(lines)
                    or not isinstance(quote, str) or not quote.strip()
                    or quote not in str(lines[index - 1].get("line") or "")):
                return None
        if evidence[flag]:
            if flag == "progression_complete" and len({x["line"] for x in quotes}) < 2:
                return None
            if flag == "closing_complete" and not any(x["line"] > max(0, len(lines) - 3) for x in quotes):
                return None
    return evidence

def ensure_source_structure_review(chat: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    from app.services.gold_story.collect import llm, source_record
    if (chat.get("gold_source_grounded") is not True or record.get("version") != source_record.VERSION
            or record.get("record_hash") != source_record._content_hash(record)):
        return chat
    cached = source_structure_evidence(chat)
    if cached and cached["source_record_hash"] == record["record_hash"]:
        return chat
    system = (
        "你只核对这份实际对白的事件推进与收束，不改稿、不评价事实保真和好笑分。"
        "输入source是只读来源，candidate才是实际待评正文。来源、人物年龄、事实保真与好笑另有独立终验，本次不能代替其通过。"
        "progression_complete：实际正文已有目标或缘由、冲突/不同回应及其发展，顺序可理解，不是只宣布设定或一直同义重复。"
        "不要求固定四层、不要求某个类型公式或特定词。不同说法、原片不同节奏的真实推进均可。"
        "closing_complete：正文末三句确已落实所选原片的实际收束；不要求额外编赢家、对方语塞、回旋镖或愣住。"
        "不能用契约中有、正文没说的剧情替正文通过；情绪或行动仅在正文已有可理解表达时认可。"
        "每个true必须引用实际candidate对白的1起始行号和其中原样连续文字。推进引用至少两条不同句，收束引用末三句。"
        "不确定或缺失就false，不得预设通过。返回JSON：progression_complete布尔、closing_complete布尔、"
        "progression_evidence/closing_evidence数组（line整数、quote原样引文）、reason字符串。"
    )
    feedback = ""
    for attempt in range(2):
        result = llm._chat_json(system, json.dumps({"source": record["source"],
            "candidate": {"story_type": chat.get("story_type"), "dialogue": chat.get("dialogue"),
                          "source_role_mapping": chat.get("source_role_mapping")}}, ensure_ascii=False) + feedback,
            model=llm._fact_text_model(), max_tokens=1600)
        candidate = {**chat, "gold_source_structure_review": {**result, "version": VERSION,
            "source_record_hash": record["record_hash"], "content_hash": _fingerprint(chat, record["record_hash"])}}
        if source_structure_evidence(candidate) is not None and isinstance(result.get("reason"), str) and result["reason"].strip():
            return candidate
        if attempt:
            raise llm.ModelOutputError("source structure review protocol or actual dialogue evidence invalid")
        feedback = "\n仅纠正JSON字段与实际引文协议，不修改原稿、不预设通过；没有足够证据应为false。"
    raise AssertionError("unreachable")


def prepare_source_structure_review(chat: dict[str, Any], row: dict[str, Any] | None) -> dict[str, Any]:
    """Run the same bound review before lexical checks; later scoring reuses it."""
    payload = (row or {}).get("payload") or {}
    if not isinstance(payload, dict) or not is_source_grounded_dialogue(chat):
        return chat
    record = payload.get("source_fact_record")
    audit = payload.get("audit")
    if not isinstance(record, dict) or not isinstance(audit, dict) or audit.get("pass") is not True:
        return chat
    return ensure_source_structure_review(chat, record)
