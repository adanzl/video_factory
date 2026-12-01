"""Read-only action excerpts for mixed source facts; original facts and indices stay fixed."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from app.config import get_settings

VERSION = "mixed_source_actions_v1"
EXTRACT_SYSTEM = (
    "你只从只读来源事实提取本场已经发生的可见动作，不写对白。action_units和seed只是派生安排，不能证明动作真实。"
    "fact_catalog的source_fact是程序指定的1起始编号，禁止使用数组下标。每个单元最多提取一项，"
    "只能引用其source_refs中的事实。quote须为该项text中包含实际主语S编号的逐字连续子串，保留否定、条件和时态，不改词。"
    "spoken事实也可能含可见动作。只接受本场实际动作，要求、答应、假设、否认、指控、过去转述不等于本场已执行，不能删掉这些限定取其子串。"
    "执行者须与cast和单元speaker一致，不能借单孩对白共享映射转移私有动作。按全文和前后单元核对，无从确定就省略。"
    "只输出JSON：actions数组，每项seed_id整数、source_fact整数、quote原样文本、performer_ids执行者S编号列表、reason依据。没有则空数组。"
)
REVIEW_SYSTEM = (
    "你独立审核动作摘录，不改写、不预设通过，不参考提取者的理由。唯一事实来源是fact_catalog与source，action_units和seed不是事实证据。"
    "只按source_fact编号取事实，不使用数组下标。逐项核对摘录是否描述本场已发生的可见动作、是否保留完整否定、条件和时态、"
    "执行者是否完整正确并符合cast与单元speaker、是否与前后单元时点一致；不能把一个动作重复安排在不同单元。"
    "要求、承诺、假设、指控、被否认动作、过去复述不能当本场实际动作；逐字匹配本身不能证明成立。"
    "答应推一下不等于已推；他说以前打过不等于本场打；手指靠近不等于实际过线。无确定依据则pass=false。"
    "只输出JSON：reviews数组，与actions顺序一致，每项seed_id、source_fact、pass布尔、reason独立依据。"
)


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _context(row: dict[str, Any] | None) -> dict[str, Any] | None:
    from app.services.gold_story.collect import source_record, source_roles
    payload = (row or {}).get("payload") or {}
    record = payload.get("source_fact_record")
    sc = payload.get("scene_contract") or {}
    if (not isinstance(record, dict) or not isinstance(sc, dict) or sc.get("source_grounded") is not True
            or (payload.get("audit") or {}).get("pass") is not True
            or record.get("version") != source_record.VERSION or record.get("record_hash") != source_record._content_hash(record)):
        return None
    ledger = sc.get("source_role_ledger") or {}
    cast = sc.get("source_role_cast")
    if (not isinstance(ledger, dict) or ledger.get("source_actor_registry") is not True
            or ledger.get("source_hash") != record["record_hash"] or not isinstance(cast, dict)):
        return None
    cast = source_roles.validate_cast(cast, source_record.compile_ledger(record))
    seed = payload.get("dialogue_seed")
    facts = record["source"]["facts"]
    if not isinstance(seed, list):
        return None
    units = []
    for no, unit in enumerate(seed, 1):
        if not isinstance(unit, dict) or unit.get("material_kind") != "action":
            continue
        refs = unit.get("source_refs")
        if (not isinstance(refs, list) or not refs or any(type(ref) is not int or not 1 <= ref <= len(facts) for ref in refs)):
            continue
        if any(facts[ref - 1]["kind"] == "spoken" for ref in refs):
            units.append({**unit, "seed_id": no})
    if not units:
        return None
    model = get_settings().deepseek_model
    source = record["source"]
    return {"source_record_hash": record["record_hash"], "model": model,
            "source": {key: value for key, value in source.items() if key != "facts"},
            "fact_catalog": [{**fact, "source_fact": no} for no, fact in enumerate(facts, 1)],
            "cast": cast, "seed": seed, "action_units": units}


def _approved(context: dict[str, Any], proposal: Any, review: Any) -> list[dict[str, Any]]:
    from app.services.gold_story.collect.llm import ModelOutputError
    actions = proposal.get("actions") if isinstance(proposal, dict) else None
    reviews = review.get("reviews") if isinstance(review, dict) else None
    if not isinstance(actions, list) or not isinstance(reviews, list) or len(actions) != len(reviews):
        raise ModelOutputError("mixed source actions missing complete independent review")
    units = {unit["seed_id"]: unit for unit in context["action_units"]}
    facts = {fact["source_fact"]: fact for fact in context["fact_catalog"]}
    result = []
    seen: set[int] = set()
    excerpts: set[tuple[int, str]] = set()
    for action, verdict in zip(actions, reviews):
        if not isinstance(action, dict) or not isinstance(verdict, dict):
            raise ModelOutputError("mixed source action or review must be object")
        no, fact_id, quote = action.get("seed_id"), action.get("source_fact"), action.get("quote")
        if (type(no) is not int or no not in units or no in seen or type(fact_id) is not int
                or fact_id not in units[no]["source_refs"] or facts[fact_id]["kind"] != "spoken"
                or not isinstance(quote, str) or len(quote.strip()) < 4 or quote not in facts[fact_id]["text"]
                or (fact_id, quote) in excerpts):
            raise ModelOutputError("mixed source action must use one exact original fact excerpt per seed")
        owners = action.get("performer_ids")
        fact = facts[fact_id]
        if (not isinstance(owners, list) or not owners or any(not isinstance(owner, str) for owner in owners)
                or len(owners) != len(set(owners))
                or any(not isinstance(owner, str) or owner not in fact.get("performer_ids", fact["actor_ids"])
                       or owner not in context["cast"] or owner not in re.findall(r"S[1-9][0-9]*", quote) for owner in owners)
                or units[no].get("speaker") not in [context["cast"][owner] for owner in owners]):
            raise ModelOutputError("mixed source action performer does not match original actor and seed")
        if (type(verdict.get("seed_id")) is not int or verdict["seed_id"] != no
                or type(verdict.get("source_fact")) is not int or verdict["source_fact"] != fact_id
                or type(verdict.get("pass")) is not bool
                or not isinstance(verdict.get("reason"), str) or not verdict["reason"].strip()):
            raise ModelOutputError("mixed source action independent verdict identity invalid")
        seen.add(no)
        excerpts.add((fact_id, quote))
        if verdict["pass"]:
            result.append({"seed_id": no, "source_fact": fact_id, "text": quote,
                           "source_actor_ids": owners, "actors": [context["cast"][owner] for owner in owners]})
    return result


def _path(context: dict[str, Any]) -> Path:
    return Path(get_settings().gold_story_media_workspace) / "source_action_projection" / (_hash({"version": VERSION, "input": context}) + ".json")


def _read(path: Path, context: dict[str, Any]) -> list[dict[str, Any]]:
    from app.services.gold_story.collect.llm import ModelOutputError
    data = json.loads(path.read_text())
    if (data.get("version") != VERSION or data.get("input_hash") != _hash(context)
            or data.get("evidence_hash") != _hash({key: data.get(key) for key in ("proposal", "review")})):
        raise ModelOutputError("mixed source action cached identity mismatch")
    return _approved(context, data.get("proposal"), data.get("review"))


def cached_source_action_projection(row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """No model calls or writes; stale source/seed/cast cannot reuse old excerpts."""
    context = _context(row)
    if context is None:
        return []
    path = _path(context)
    return _read(path, context) if path.exists() else []


def ensure_source_action_projection(row: dict[str, Any] | None) -> None:
    """Two independent text passes once per fixed source/seed/cast; local cache only."""
    import fcntl
    from app.services.gold_story.collect import llm, source_record
    context = _context(row)
    if context is None:
        return
    path = _path(context)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            _read(path, context)
            return
        proposal = llm._chat_json(EXTRACT_SYSTEM, json.dumps(context, ensure_ascii=False),
                                  model=llm._fact_text_model(), thinking_enabled=False, max_tokens=1600)
        actions = proposal.get("actions") if isinstance(proposal, dict) else None
        if not isinstance(actions, list):
            raise llm.ModelOutputError("mixed source actions missing actions array")
        review = {"reviews": []}
        if actions:
            request = {**context, "actions": [{key: value for key, value in action.items() if key != "reason"}
                       if isinstance(action, dict) else action for action in actions]}
            review = llm._chat_json(REVIEW_SYSTEM, json.dumps(request, ensure_ascii=False),
                                    model=llm._fact_text_model(), thinking_enabled=False, max_tokens=1600)
        _approved(context, proposal, review)
        data = {"version": VERSION, "input_hash": _hash(context), "proposal": proposal, "review": review}
        data["evidence_hash"] = _hash({key: data[key] for key in ("proposal", "review")})
        source_record._atomic(path, data)
