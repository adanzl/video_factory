"""Read-only action excerpts for mixed source facts; original facts and indices stay fixed."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.services.gold_story.collect.llm import ModelOutputError

VERSION = "mixed_source_actions_v3"
EXTRACT_SYSTEM = (
    "你只从只读来源事实提取本场已经发生的可见动作，不写对白。action_units和seed只是派生安排，不能证明动作真实。"
    "fact_catalog的source_fact是程序指定的1起始编号，禁止使用数组下标。每个单元最多提取一项，"
    "只能引用其source_refs中的事实。excerpt_catalog已按原文顺序给出逐字片段；只选择对应事实的连续span_ids，程序从原文取回文本。"
    "不输出quote字段、不改写原文，选择须保留完整否定、条件和时态及实际主语S编号。"
    "spoken事实也可能含可见动作。只接受本场实际动作，要求、答应、假设、否认、指控、过去转述不等于本场已执行，不能删掉这些限定取其子串。"
    "执行者须与cast和单元speaker一致，不能借单孩对白共享映射转移私有动作。每个真实动作只选一个最合适时点，不跨单元重复安排。按全文和前后单元核对，无从确定就省略。"
    "单元可含speech。voice_required只判断本seed单元是否仍有必须配音的原发言，不能把同一事实内其他seed已保留的发言强加到纯动作单元。"
    "例如拿起物品可以是纯动作，另一单元的条件或拒绝仍由该单元配音保留。只有本单元纯可见动作且没有原发言才填false，不确定填true。"
    "span_ids只选该单元的原动作片段，不把整条复合事实和别人的发言打包进来。不能用画面替代宣布规则、提问、答应或任何原发言。"
    "只输出JSON：actions数组，每项seed_id整数、source_fact整数、span_ids连续片段整数编号列表、performer_ids执行者S编号列表、voice_required布尔、reason依据。没有则空数组。"
)
REVIEW_SYSTEM = (
    "你独立审核动作摘录，不改写、不预设通过，不参考提取者的理由。唯一事实来源是fact_catalog与source，action_units和seed不是事实证据。"
    "只按source_fact编号取事实，不使用数组下标。逐项核对摘录是否描述本场已发生的可见动作、是否保留完整否定、条件和时态、"
    "执行者是否完整正确并符合cast与单元speaker、是否与前后单元时点一致；不能把一个动作重复安排在不同单元。"
    "要求、承诺、假设、指控、被否认动作、过去复述不能当本场实际动作；逐字匹配本身不能证明成立。"
    "答应推一下不等于已推；他说以前打过不等于本场打；手指靠近不等于实际过线。无确定依据则pass=false。"
    "另独立判断voice_required，只核对本seed单元，不把同一事实中其他seed已保留的发言算成本单元缺话。"
    "其他单元的原发言仍须逐项保留；不能借动作单元隐藏本应由其说出的规则或问答。只有本单元纯动作且没有原发言才为false，不确定为true。不能因提取者的判断而附和。"
    "只输出JSON：reviews数组，与actions顺序一致，每项seed_id、source_fact、pass布尔、voice_required布尔、reason独立依据。"
)


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _context(row: dict[str, Any] | None) -> dict[str, Any] | None:
    from app.services.gold_story.collect import source_record, source_roles
    payload = (row or {}).get("payload") or {}
    record = source_record.execution_source_record(row)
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
    if not any(isinstance(unit, dict) and unit.get("material_kind") == "action" for unit in seed):
        return None
    units = []
    for no, unit in enumerate(seed, 1):
        if not isinstance(unit, dict):
            continue
        refs = unit.get("source_refs")
        if (not isinstance(refs, list) or not refs or any(type(ref) is not int or not 1 <= ref <= len(facts) for ref in refs)):
            continue
        if any(facts[ref - 1]["kind"] in {"spoken", "observed"} for ref in refs):
            units.append({**unit, "seed_id": no})
    if not units or not any(unit.get("material_kind") == "action" for unit in units):
        return None
    model = get_settings().deepseek_model
    source = record["source"]
    return {"source_record_hash": record["record_hash"], "model": model,
            "policy_hash": _hash({"extract": EXTRACT_SYSTEM, "review": REVIEW_SYSTEM}),
            "source": {key: value for key, value in source.items() if key != "facts"},
            "fact_catalog": [{**fact, "source_fact": no} for no, fact in enumerate(facts, 1)],
            "excerpt_catalog": [{"source_fact": no, "spans": [
                {"span_id": index, "text": match.group(), "start": match.start(), "end": match.end()}
                for index, match in enumerate(re.finditer(r"[^，。；！？\n]+[，。；！？\n]?", fact["text"]), 1)]}
                for no, fact in enumerate(facts, 1)],
            "cast": cast, "seed": seed, "action_units": units}


def _resolve_action_excerpts(context: dict[str, Any], proposal: Any) -> Any:
    """Only program-owned original spans can become model-selected action text."""
    from copy import deepcopy
    from app.services.gold_story.collect.llm import ModelOutputError
    result = deepcopy(proposal)
    if not isinstance(result, dict) or not isinstance(result.get("actions"), list):
        return result
    catalog = {item["source_fact"]: item["spans"] for item in context["excerpt_catalog"]}
    facts = {item["source_fact"]: item["text"] for item in context["fact_catalog"]}
    for item in result["actions"]:
        if not isinstance(item, dict) or "span_ids" not in item:
            continue  # Legacy explicit quotes still face the strict provenance check.
        fact_id, refs = item.get("source_fact"), item["span_ids"]
        if (type(fact_id) is not int or fact_id not in catalog or not isinstance(refs, list) or not refs
                or any(type(ref) is not int or not 1 <= ref <= len(catalog[fact_id]) for ref in refs)
                or refs != list(range(refs[0], refs[-1] + 1))):
            raise ModelOutputError("mixed source action span IDs must be contiguous original catalog indices")
        spans = catalog[fact_id]
        quote = facts[fact_id][spans[refs[0]-1]["start"]:spans[refs[-1]-1]["end"]]
        if "quote" in item and item["quote"] != quote:
            raise ModelOutputError("mixed source action explicit quote conflicts with original catalog spans")
        item["quote"] = quote
    return result


def _validate_action_identity(context: dict[str, Any], action: dict[str, Any], seen: set[int]) -> tuple[int, int, str, list[str]]:
    """Program checks only; this never grants independent action/voice approval."""
    from app.services.gold_story.collect.llm import ModelOutputError
    units = {unit["seed_id"]: unit for unit in context["action_units"]}
    facts = {fact["source_fact"]: fact for fact in context["fact_catalog"]}
    no, fact_id, quote = action.get("seed_id"), action.get("source_fact"), action.get("quote")
    if (type(no) is not int or no not in units or no in seen or type(fact_id) is not int
            or fact_id not in units[no]["source_refs"] or facts[fact_id]["kind"] not in {"spoken", "observed"}
            or not isinstance(quote, str) or len(quote.strip()) < 4 or quote not in facts[fact_id]["text"]
            ):
        raise ModelOutputError("mixed source action must use one exact original fact excerpt per seed: "
                               + json.dumps({"seed_id": no, "source_fact": fact_id, "quote": quote}, ensure_ascii=False))
    owners = action.get("performer_ids")
    fact = facts[fact_id]
    if (not isinstance(owners, list) or not owners or any(not isinstance(owner, str) for owner in owners)
            or len(owners) != len(set(owners))
            or any(not isinstance(owner, str) or owner not in fact.get("performer_ids", fact["actor_ids"])
                   or owner not in context["cast"] for owner in owners)
            or units[no].get("speaker") not in [context["cast"][owner] for owner in owners]):
        raise ModelOutputError("mixed source action performer does not match original actor and seed")
    return no, fact_id, quote, owners


def _reviewable_actions(context: dict[str, Any], proposal: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Keep invalid optional excerpts out of evidence without losing valid siblings.

    Rejected units retain their original voice requirements; only the existing
    full independent review can approve a selected action or remove its voice.
    """
    from app.services.gold_story.collect.llm import ModelOutputError
    raw = proposal.get("actions") if isinstance(proposal, dict) else None
    if not isinstance(raw, list):
        raise ModelOutputError("mixed source actions missing actions array")
    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        try:
            if not isinstance(item, dict):
                raise ModelOutputError("mixed source action must be object")
            resolved = _resolve_action_excerpts(context, {"actions": [item]})["actions"][0]
            _validate_action_identity(context, resolved, seen)
            selected.append(resolved)
            seen.add(resolved["seed_id"])
        except ModelOutputError as exc:
            rejected.append({"proposal_index": index, "action": item, "error": str(exc)})
    return {"actions": selected}, rejected


class _DuplicateActionPerformersError(ModelOutputError):
    """Two positive reviews disagree on the full cast of one source excerpt."""


def pure_action_seed_ids(projection: list[dict[str, Any]]) -> set[int]:
    """Every removed voice unit needs its own independent pure-action verdict."""
    result: set[int] = set()
    for item in projection:
        if item.get("pure_action") is True:
            result.add(item["seed_id"])
        result.update(item.get("pure_action_seed_ids") or [])
    return result


def _reconcile_joint_performers(context: dict[str, Any], proposal: dict[str, Any],
                                review: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Propose a joint cast, then independently verify it; never infer approval."""
    from copy import deepcopy
    from app.services.gold_story.collect import llm
    groups: dict[tuple[int, str], list[int]] = {}
    for index, (action, verdict) in enumerate(zip(proposal["actions"], review["reviews"])):
        if verdict.get("pass") is True:
            groups.setdefault((action["source_fact"], action["quote"]), []).append(index)
    candidate = deepcopy(proposal)
    targets: list[int] = []
    for indices in groups.values():
        if len({frozenset(proposal["actions"][i]["performer_ids"]) for i in indices}) < 2:
            continue
        owners = {owner for i in indices for owner in proposal["actions"][i]["performer_ids"]}
        for i in indices:
            candidate["actions"][i]["performer_ids"] = [owner for owner in context["cast"] if owner in owners]
            targets.append(i)
    if not targets:
        raise ModelOutputError("mixed source conflicting performers have no reviewable joint proposal")
    targets.sort()
    request = {**context, "actions": [{key: value for key, value in candidate["actions"][i].items()
                                      if key not in {"reason", "voice_required"}} for i in targets]}
    checked = llm._chat_json(
        REVIEW_SYSTEM + "本次是执行者冲突的专项复核：同一source_fact同一逐字片段的多个seed引用只会渲染一次物理动作。"
        "合并后的performer_ids只是待核实提案，不是已确认事实；必须从原文核对全部执行者，"
        "不能仅因他们出现在同一事实或提案就认可共同执行。无明确依据则pass=false。"
        "各seed仍须分别核对原意、时点和voice_required，不得替未通过的单元免配音。",
        json.dumps(request, ensure_ascii=False), model=llm._fact_text_model(),
        thinking_enabled=False, max_tokens=4096,
    )
    verdicts = checked.get("reviews") if isinstance(checked, dict) else None
    if not isinstance(verdicts, list) or len(verdicts) != len(targets):
        raise ModelOutputError("mixed source joint performer review incomplete")
    result = deepcopy(review)
    for i, verdict in zip(targets, verdicts):
        result["reviews"][i] = verdict
    return candidate, result


def _approved(context: dict[str, Any], proposal: Any, review: Any) -> list[dict[str, Any]]:
    from app.services.gold_story.collect.llm import ModelOutputError
    actions = proposal.get("actions") if isinstance(proposal, dict) else None
    reviews = review.get("reviews") if isinstance(review, dict) else None
    if not isinstance(actions, list) or not isinstance(reviews, list) or len(actions) != len(reviews):
        raise ModelOutputError("mixed source actions missing complete independent review")
    units = {unit["seed_id"]: unit for unit in context["action_units"]}
    result = []
    seen: set[int] = set()
    excerpts: set[tuple[int, str]] = set()
    for action, verdict in zip(actions, reviews):
        if not isinstance(action, dict) or not isinstance(verdict, dict):
            raise ModelOutputError("mixed source action or review must be object")
        no, fact_id, quote = action.get("seed_id"), action.get("source_fact"), action.get("quote")
        if (type(verdict.get("seed_id")) is not int or verdict["seed_id"] != no
                or type(verdict.get("source_fact")) is not int or verdict["source_fact"] != fact_id
                or type(verdict.get("pass")) is not bool
                or not isinstance(verdict.get("reason"), str) or not verdict["reason"].strip()):
            raise ModelOutputError("mixed source action independent verdict identity invalid")
        if verdict["pass"] is False:
            continue  # Rejected excerpts remain in the receipt, never in visual evidence.
        no, fact_id, quote, owners = _validate_action_identity(context, action, seen)
        seen.add(no)
        if (fact_id, quote) in excerpts:
            # The same joint action can be referenced by two distinct speech
            # units. Render the physical event once; do not give the duplicate
            # unit additional pure-action credit or remove its speech.
            existing = next(item for item in result if item["source_fact"] == fact_id and item["text"] == quote)
            if set(existing["source_actor_ids"]) != set(owners):
                raise _DuplicateActionPerformersError("mixed source duplicate action has conflicting performers")
            credited = pure_action_seed_ids([existing])
            if (units[no].get("material_kind") == "action" and action.get("voice_required") is False
                    and verdict.get("voice_required") is False):
                credited.add(no)
            existing["seed_id"] = min(existing["seed_id"], no)
            existing.pop("pure_action", None)
            existing.pop("pure_action_seed_ids", None)
            if existing["seed_id"] in credited:
                existing["pure_action"] = True
            if credited - {existing["seed_id"]}:
                existing["pure_action_seed_ids"] = sorted(credited)
            continue
        excerpts.add((fact_id, quote))
        if verdict["pass"]:
            item = {"seed_id": no, "source_fact": fact_id, "text": quote,
                    "source_actor_ids": owners, "actors": [context["cast"][owner] for owner in owners]}
            if (units[no].get("material_kind") == "action" and action.get("voice_required") is False
                    and verdict.get("voice_required") is False):
                item["pure_action"] = True
            result.append(item)
    return result


def _path(context: dict[str, Any]) -> Path:
    return Path(get_settings().gold_story_media_workspace) / "source_action_projection" / (_hash({"version": VERSION, "input": context}) + ".json")


def _read_receipt(path: Path, context: dict[str, Any]) -> dict[str, Any]:
    from app.services.gold_story.collect.llm import ModelOutputError
    data = json.loads(path.read_text())
    if (data.get("version") != VERSION or data.get("input_hash") != _hash(context)
            or data.get("evidence_hash") != _hash({key: data.get(key) for key in ("proposal", "review")})):
        raise ModelOutputError("mixed source action cached identity mismatch")
    return data


def _read(path: Path, context: dict[str, Any]) -> list[dict[str, Any]]:
    data = _read_receipt(path, context)
    return _approved(context, data.get("proposal"), data.get("review"))


def cached_source_action_projection(row: dict[str, Any] | None) -> list[dict[str, Any]]:
    """No model calls or writes; stale source/seed/cast cannot reuse old excerpts."""
    context = _context(row)
    if context is None:
        return []
    path = _path(context)
    return _read(path, context) if path.exists() else []


def check_cached_source_action_rejections(row: dict[str, Any] | None) -> None:
    """Reject explicitly denied action units before dialogue planning; never call a model."""
    from app.services.gold_story.gold_chat.repair import GoldChatContractError

    context = _context(row)
    if context is None:
        return
    path = _path(context)
    if not path.exists():
        return
    # Reuse the same identity, evidence hash and verdict validation as visual reads.
    data = _read_receipt(path, context)
    _approved(context, data.get("proposal"), data.get("review"))
    units = {unit["seed_id"]: unit for unit in context["action_units"]}
    rejected = [
        {"seed_id": verdict["seed_id"], "source_fact": verdict["source_fact"],
         "reason": verdict["reason"], "voice_required": verdict.get("voice_required")}
        for verdict in data["review"]["reviews"]
        if verdict["pass"] is False
        and units[verdict["seed_id"]].get("material_kind") == "action"
    ]
    if rejected:
        raise GoldChatContractError(
            "perbeat: 动作投影已被独立审核否决，不能回退为对白；"
            + json.dumps({"source_record_hash": context["source_record_hash"],
                          "input_hash": data["input_hash"], "cache_path": str(path),
                          "rejected_actions": rejected}, ensure_ascii=False)
        )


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
                                  model=llm._fact_text_model(), thinking_enabled=False, max_tokens=4096)
        raw_proposal = proposal
        proposal, rejected = _reviewable_actions(context, proposal)
        if rejected:
            import uuid
            source_record._atomic(path.with_name(path.stem + ".rejected-" + uuid.uuid4().hex + ".json"),
                {"version": VERSION, "input_hash": _hash(context), "proposal": raw_proposal,
                 "rejected_actions": rejected, "error": "invalid optional excerpts excluded; original voice preserved"})
        actions = proposal["actions"]
        review = {"reviews": []}
        if actions:
            requested_ids = {action["seed_id"] for action in actions}
            request = {**context,
                       "action_units": [unit for unit in context["action_units"]
                                        if unit["seed_id"] in requested_ids],
                       "review_scope": {"seed_ids": sorted(requested_ids),
                                        "instruction": "仅审核actions列出的摘录，逐项同序返回。seed全集仅供前后文，不为未列入actions的对白或动作补写review；完整对白另有独立来源语义审核。"},
                       "actions": [{key: value for key, value in action.items() if key not in {"reason", "voice_required"}}
                                   for action in actions]}
            review = llm._chat_json(REVIEW_SYSTEM, json.dumps(request, ensure_ascii=False),
                                    model=llm._fact_text_model(), thinking_enabled=False, max_tokens=4096)
        try:
            _approved(context, proposal, review)
        except llm.ModelOutputError as exc:
            import uuid
            source_record._atomic(path.with_name(path.stem + ".rejected-" + uuid.uuid4().hex + ".json"),
                {"version": VERSION, "input_hash": _hash(context), "proposal": proposal, "review": review, "error": str(exc)})
            if not isinstance(exc, _DuplicateActionPerformersError):
                raise
            proposal, review = _reconcile_joint_performers(context, proposal, review)
            try:
                _approved(context, proposal, review)
            except llm.ModelOutputError as final_exc:
                source_record._atomic(path.with_name(path.stem + ".rejected-" + uuid.uuid4().hex + ".json"),
                    {"version": VERSION, "input_hash": _hash(context), "proposal": proposal,
                     "review": review, "error": str(final_exc)})
                raise
        data = {"version": VERSION, "input_hash": _hash(context), "proposal": proposal, "review": review,
                "rejected_actions": rejected}
        data["evidence_hash"] = _hash({key: data[key] for key in ("proposal", "review")})
        source_record._atomic(path, data)
