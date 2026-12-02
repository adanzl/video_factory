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
    actions = source_visual_action_evidence(chat)
    if actions is not None:
        body["source_visual_actions"] = actions["items"]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def _selected_visual_action(actions: list[dict[str, Any]], item: dict[str, Any]) -> dict[str, Any] | None:
    """Legacy line/fact selectors work only when unambiguous; fragments use IDs."""
    if type(item.get("line")) is not int or type(item.get("source_fact")) is not int:
        return None
    selected = [action for action in actions if action["line"] == item["line"]
                and action["source_fact"] == item["source_fact"]]
    if "action_id" in item:
        if type(item["action_id"]) is not int:
            return None
        selected = [action for action in selected if action.get("action_id") == item["action_id"]]
    return selected[0] if len(selected) == 1 else None


def _review_context(chat: dict[str, Any]) -> dict[str, str]:
    return {key: str(chat.get(key) or "") for key in ("scene_title", "setting")}


def _review_context_hash(chat: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(_review_context(chat), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _has_distinct_progression_moments(chat: dict[str, Any], quotes: list[dict[str, Any]]) -> bool:
    """Count bound event moments, never repeated selectors or a call in two channels."""
    actions = (source_visual_action_evidence(chat) or {}).get("items", [])
    phases = {"before": 0, "during": 1, "after": 2}
    events: dict[tuple[Any, ...], tuple[int, int]] = {}
    for item in quotes:
        line = item["line"]
        if item.get("channel", "dialogue") == "dialogue":
            identity = ("dialogue", line)
            moment = (line, phases["during"])
        else:
            action = _selected_visual_action(actions, item)
            if action is None:
                return False
            # Joint performers and multiple selectors do not create another event.
            identity = ("visual", action["source_fact"], action["text"])
            moment = (line, phases[action.get("timing", "during")])
        events[identity] = min(events.get(identity, moment), moment)
    return len(set(events.values())) >= 2


def source_structure_evidence(chat: dict[str, Any]) -> dict[str, Any] | None:
    evidence = chat.get("gold_source_structure_review")
    if not isinstance(evidence, dict) or chat.get("gold_source_grounded") is not True:
        return None
    source_hash = evidence.get("source_record_hash")
    if not isinstance(source_hash, str) or len(source_hash) != 64:
        return None
    if evidence.get("version") != VERSION or evidence.get("content_hash") != _fingerprint(chat, source_hash):
        return None
    # Optional on new reviews only: legacy proofs keep their original binding.
    if "context_hash" in evidence and evidence["context_hash"] != _review_context_hash(chat):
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
                    or not isinstance(quote, str) or not quote.strip()):
                return None
            channel = item.get("channel", "dialogue")
            if channel == "visual":
                actions = source_visual_action_evidence(chat)
                fact = item.get("source_fact")
                matched = _selected_visual_action((actions or {}).get("items", []), item)
                if type(fact) is not int or matched is None or quote not in matched["text"]:
                    return None
            elif channel != "dialogue" or quote not in str(lines[index - 1].get("line") or ""):
                return None
        if evidence[flag]:
            if flag == "progression_complete" and not _has_distinct_progression_moments(chat, quotes):
                return None
            if flag == "closing_complete" and not any(x["line"] > max(0, len(lines) - 3) for x in quotes):
                return None
    return evidence

def has_complete_source_structure(chat: dict[str, Any]) -> bool:
    """Only current source-bound speech plans may use the original story structure."""
    if not is_source_grounded_dialogue(chat):
        return False
    rows, plan = chat.get("dialogue") or [], chat["gold_source_line_plan"]
    if len(rows) != len(plan) or any(
        not isinstance(slot, dict) or not isinstance(row, dict)
        or slot.get("line") != no or slot.get("speaker") != row.get("speaker")
        for no, (slot, row) in enumerate(zip(plan, rows), 1)
    ):
        return False
    evidence = source_structure_evidence(chat)
    return bool(evidence and evidence["progression_complete"] is True
                and evidence["closing_complete"] is True)


def _resolve_structure_evidence(result: dict[str, Any], chat: dict[str, Any]) -> dict[str, Any]:
    """Resolve model-selected exact script positions, without changing its verdict."""
    from copy import deepcopy

    result = deepcopy(result)
    rows = chat.get("dialogue") or []
    actions = (source_visual_action_evidence(chat) or {}).get("items", [])
    for key in ("progression_evidence", "closing_evidence"):
        items = result.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict) or "quote" in item:
                continue
            no = item.get("line")
            if type(no) is not int or not 1 <= no <= len(rows):
                continue
            if item.get("channel", "dialogue") == "dialogue":
                item["quote"] = str(rows[no - 1].get("line") or "")
            elif item.get("channel") == "visual" and type(item.get("source_fact")) is int:
                matched = _selected_visual_action(actions, item)
                if matched is not None:
                    item["quote"] = matched["text"]
    return result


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
        "candidate.context中的标题和setting仅帮助理解source已经支持的背景；不是动作证据，也不表示实际生成了说明字幕。不得据此补出未绑定动作、心理、因果或字幕。"
        "progression_complete：实际正文已有目标或缘由、冲突/不同回应及其发展，顺序可理解，不是只宣布设定或一直同义重复。"
        "不要求固定四层、不要求某个类型公式或特定词。不同说法、原片不同节奏的真实推进均可。"
        "closing_complete：正文末三句确已落实所选原片的实际收束；不要求额外编赢家、对方语塞、回旋镖或愣住。"
        "不能用契约中有、成稿没落实的剧情替正文通过。candidate.source_visual_actions是程序从已审核原片观察事实提取、绑定具体对白行的画面动作，属于实际成稿画面指令，不是配音。"
        "全部已绑定visual均属于实际稿，包括对白之前、期间、之后的动作；不能因没有口播或只有一句对白便忽略这些动作。仍须核对具体动作确已绑定、人物、顺序、因果及结果，缺失照常失败。复合事实中的原有发言不能用动作替代。"
        "before/during/after分别表示该句之前、同时或之后；末句之后的after动作也是成稿实际结尾，"
        "不要求另加一句对白宣布自己笑、吃东西或离开；不能只因末句仍是原有问题就否定其后实际发生的收束动作。"
        "仍须完整核对原片实际收束的全部关键动作、人物及顺序，缺失不能通过。"
        "每个true必须选择evidence_catalog中的实际成稿证据：对白写line与channel=dialogue；画面动作写line、channel=visual、source_fact。"
        "不要抄写quote，程序按明确编号取回实际文本，不能把画面动作冒充口播。"
        "推进须引用至少两个真实不同时点：可为不同line，也可为同line的before/during/after不同时点且对应独立事件。对白本身是during；同一call的对白与同时开口画面只算一个时点，重复引用同一动作、不同执行者引用同一次共同动作也不能充数。同一line同一timing的多个引用不能当不同时点。收束仍引用末三句时点，含已绑定末句after动作。"
        "不确定或缺失就false，不得预设通过。返回JSON：progression_complete布尔、closing_complete布尔、"
        "progression_evidence/closing_evidence数组、reason字符串。证据项只返回line整数与channel，"
        "对白channel=dialogue；画面channel=visual并给source_fact整数。"
        "同一行同一事实的多个不同动作有action_id，引用时必须同时给该action_id整数，不能靠fact编号猜片段。"
        "不输出quote字段，程序只按目录编号读取原始证据。"
    )
    feedback = ""
    for attempt in range(2):
        catalog = [{"line": i, "channel": "dialogue", "text": row.get("line")}
                   for i, row in enumerate(chat.get("dialogue") or [], 1)]
        catalog.extend({"line": action["line"], "channel": "visual", "source_fact": action["source_fact"], "text": action["text"],
                        **({"action_id": action["action_id"]} if "action_id" in action else {})}
                       for action in (source_visual_action_evidence(chat) or {}).get("items", []))
        result = llm._chat_json(system, json.dumps({"source": record["source"], "evidence_catalog": catalog,
            "candidate": {"story_type": chat.get("story_type"), "dialogue": chat.get("dialogue"),
                          "context": _review_context(chat),
                          "source_role_mapping": chat.get("source_role_mapping"),
                          "source_visual_actions": (source_visual_action_evidence(chat) or {}).get("items", [])}}, ensure_ascii=False) + feedback,
            model=llm._fact_text_model(), max_tokens=1600)
        result = _resolve_structure_evidence(result, chat)
        candidate = {**chat, "gold_source_structure_review": {**result, "version": VERSION,
            "source_record_hash": record["record_hash"], "content_hash": _fingerprint(chat, record["record_hash"]),
            "context_hash": _review_context_hash(chat)}}
        if source_structure_evidence(candidate) is not None and isinstance(result.get("reason"), str) and result["reason"].strip():
            return candidate
        if attempt:
            raise llm.ModelOutputError("source structure review protocol or actual dialogue evidence invalid")
        feedback = "\n仅纠正JSON字段与实际引文协议，不修改原稿、不预设通过；没有足够证据应为false。"
    raise AssertionError("unreachable")


def verified_source_role_mapping(row: dict[str, Any] | None) -> str | None:
    """Share the current canonical actor note with generation and review, without writes."""
    payload = (row or {}).get("payload") or {}
    if not isinstance(payload, dict):
        return None
    record = payload.get("source_fact_record")
    audit = payload.get("audit")
    if not isinstance(record, dict) or not isinstance(audit, dict) or audit.get("pass") is not True:
        return None
    from app.services.gold_story.collect import source_record, source_roles
    contract = payload.get("scene_contract") or {}
    ledger = contract.get("source_role_ledger") if isinstance(contract, dict) else None
    cast = contract.get("source_role_cast") if isinstance(contract, dict) else None
    if (record.get("version") == source_record.VERSION
            and record.get("record_hash") == source_record._content_hash(record)
            and isinstance(ledger, dict) and ledger.get("source_actor_registry") is True
            and ledger.get("source_hash") == record["record_hash"] and isinstance(cast, dict)):
        verified = source_record.compile_ledger(record)
        validated = source_roles.validate_cast(cast, verified)
        return source_record.cast_note(verified, validated)
    return None


def prepare_source_structure_review(chat: dict[str, Any], row: dict[str, Any] | None) -> dict[str, Any]:
    """Run the same bound review before lexical checks; later scoring reuses it."""
    payload = (row or {}).get("payload") or {}
    approval = payload.get("audit") if isinstance(payload, dict) else None
    if isinstance(payload, dict) and chat.get("gold_source_grounded") is True and isinstance(approval, dict) and approval.get("pass") is True:
        from app.services.gold_story.collect import source_record
        if payload.get("source_fact_record") is not None or payload.get("source_flow_version") == source_record.VERSION:
            from app.services.gold_story.gold_chat.status import gold_chat_source_text
            actual_source = gold_chat_source_text(row or {})
            if chat.get("source_raw") != actual_source:
                quality = {**(chat.get("quality") or {}), "semantic_pass": None, "semantic_pending": True,
                           "humor_pending": True, "review_status": "review_pending"}
                quality.pop("reviewed_content_hash", None)
                quality.pop("semantic_reviewed_at", None)
                chat = {**chat, "source_raw": actual_source, "quality": quality}
    if not isinstance(payload, dict) or not is_source_grounded_dialogue(chat):
        return prepare_source_visual_actions(chat, row)
    record = payload.get("source_fact_record")
    audit = payload.get("audit")
    if not isinstance(record, dict) or not isinstance(audit, dict) or audit.get("pass") is not True:
        return prepare_source_visual_actions(chat, row)
    mapping = verified_source_role_mapping(row)
    if mapping is not None:
        chat = {**chat, "source_role_mapping": mapping}
        from app.services.gold_story.gold_chat.source_actions import ensure_source_action_projection
        ensure_source_action_projection(row)
    chat = prepare_source_visual_actions(chat, row)
    return ensure_source_structure_review(chat, record)


VISUAL_VERSION = "source_visual_actions_v1"


def source_visual_actions_for_plan(plan: list[dict[str, Any]], row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract exact observed facts and event anchors, never invent or infer an action."""
    from app.services.gold_story.collect import source_record, source_roles

    payload = (row or {}).get("payload") or {}
    record = payload.get("source_fact_record")
    contract = payload.get("scene_contract") or {}
    if (not isinstance(record, dict) or not isinstance(contract, dict)
            or (payload.get("audit") or {}).get("pass") is not True
            or record.get("version") != source_record.VERSION):
        return None
    if record.get("record_hash") != source_record._content_hash(record):
        return None
    existing_ledger = contract.get("source_role_ledger")
    if (not isinstance(existing_ledger, dict) or existing_ledger.get("source_actor_registry") is not True
            or existing_ledger.get("source_hash") != record["record_hash"]):
        return None
    facts = record.get("source", {}).get("facts")
    cast = contract.get("source_role_cast")
    if not isinstance(facts, list) or not isinstance(cast, dict) or not cast or not plan:
        return None
    ledger = source_record.compile_ledger(record)
    cast = source_roles.validate_cast(cast, ledger)
    from app.services.gold_story.gold_chat.source_actions import cached_source_action_projection
    projected = cached_source_action_projection(row)
    projected_facts = {item["source_fact"] for item in projected}
    items = []
    chain = contract.get("beat_chain") or []
    for fact_id, fact in enumerate(facts, 1):
        # Atomic reviewed excerpts carry their own exact unit time. Do not also
        # render an entire compound fact early at its first spoken reference.
        if fact.get("kind") != "observed" or fact_id in projected_facts:
            continue
        beats = {index for index, beat in enumerate(chain, 1)
                 if isinstance(beat, dict) and fact_id in (beat.get("source_refs") or [])}
        anchors = [slot["line"] for slot in plan
                   if slot.get("beat") in beats and type(slot.get("line")) is int and slot["line"] > 0]
        # Older event contracts omit source_refs, while their locked content
        # slots still reference the actual seed units. Resolve that exact chain,
        # without guessing word overlap or rewriting the event/seed contracts.
        seed = payload.get("dialogue_seed")
        if isinstance(seed, list):
            for slot in plan:
                ids = slot.get("source_seed_ids")
                if (slot.get("role") != "content" or not isinstance(ids, list)
                        or type(slot.get("line")) is not int or slot["line"] <= 0
                        or any(type(ref) is not int or not 1 <= ref <= len(seed) for ref in ids)):
                    continue
                if any(isinstance(seed[ref - 1], dict) and any(type(value) is int and value == fact_id
                       for value in (seed[ref - 1].get("source_refs") or [])) for ref in ids):
                    anchors.append(slot["line"])
        owners = fact.get("performer_ids", fact.get("actor_ids"))
        if not anchors or not isinstance(owners, list) or not owners or any(owner not in cast for owner in owners):
            continue
        timing = "before" if any(fact_id in (beat.get("source_visual_before_refs") or []) for beat in chain) else (
            "after" if any(fact_id in (beat.get("source_visual_after_refs") or []) for beat in chain) else "during")
        items.append({"line": min(anchors), "source_fact": fact_id, "text": fact["text"], "timing": timing,
                      "source_actor_ids": list(owners), "actors": [cast[owner] for owner in owners]})
    for action in sorted(projected, key=lambda item: item["seed_id"]):
        content = [slot for slot in plan if slot.get("role") == "content"
                   and type(slot.get("line")) is int and slot["line"] > 0
                   and isinstance(slot.get("source_seed_ids"), list) and slot["source_seed_ids"]
                   and all(type(ref) is int for ref in slot["source_seed_ids"])]
        anchors = [slot["line"] for slot in content if action["seed_id"] in slot["source_seed_ids"]]
        timing = "during"
        if not anchors:
            if action.get("pure_action") is not True or not content:
                continue
            if any(min(slot["source_seed_ids"]) < action["seed_id"] < max(slot["source_seed_ids"]) for slot in content):
                continue  # Speech merged across the original action is ambiguous.
            following = [slot["line"] for slot in content if min(slot["source_seed_ids"]) > action["seed_id"]]
            if following:
                # An observed action belongs to the gap between its original
                # speech units. Inserted reactions in that gap may already see
                # it; waiting until the next source utterance makes them appear
                # to react before the action exists. Never cross source speech.
                previous = [slot["line"] for slot in content
                            if max(slot["source_seed_ids"]) < action["seed_id"]]
                lower = max(previous, default=0)
                upper = min(following)
                gap = [slot["line"] for slot in plan
                       if type(slot.get("line")) is int and lower < slot["line"] <= upper]
                if not gap or lower >= upper:
                    continue  # Inconsistent source order has no safe anchor.
                anchors = [min(gap)]
            else:
                anchors = [max(slot["line"] for slot in plan)]
            timing = "before" if following else "after"
        no = min(anchors)
        # Only exact duplicate events may be dropped. Distinct fragments of
        # one source fact can share the same line and even the same timing.
        if any(item["line"] == no and item["source_fact"] == action["source_fact"]
               and item.get("timing", "during") == timing and item["text"] == action["text"]
               and item["source_actor_ids"] == action["source_actor_ids"] for item in items):
            continue
        items.append({key: action[key] for key in ("source_fact", "text", "source_actor_ids", "actors")}
                     | {"line": no, "timing": timing})
    if not items:
        return None
    from collections import Counter
    items = sorted(items, key=lambda item: (item["line"], item["source_fact"]))
    identities = Counter((item["line"], item["source_fact"]) for item in items)
    for action_id, item in enumerate(items, 1):
        if identities[(item["line"], item["source_fact"])] > 1:
            item["action_id"] = action_id
    return {"version": VISUAL_VERSION, "source_record_hash": record["record_hash"], "items": items}


def _visual_action_binding(chat: dict[str, Any], evidence: dict[str, Any]) -> str:
    data = {key: chat.get(key) for key in ("dialogue", "source_raw", "source_role_mapping", "gold_source_line_plan")}
    data["visual"] = {key: evidence.get(key) for key in ("version", "source_record_hash", "items")}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def source_visual_action_evidence(chat: dict[str, Any]) -> dict[str, Any] | None:
    evidence = chat.get("gold_source_visual_actions")
    if not isinstance(evidence, dict) or not is_source_grounded_dialogue(chat):
        return None
    items = evidence.get("items")
    if (evidence.get("version") != VISUAL_VERSION or not isinstance(items, list) or not items
            or not isinstance(evidence.get("source_record_hash"), str) or len(evidence["source_record_hash"]) != 64
            or evidence.get("binding") != _visual_action_binding(chat, evidence)):
        return None
    rows = chat.get("dialogue") or []
    seen_action_ids: set[int] = set()
    for item in items:
        if (not isinstance(item, dict) or type(item.get("line")) is not int or not 1 <= item["line"] <= len(rows)
                or type(item.get("source_fact")) is not int or item["source_fact"] <= 0
                or not isinstance(item.get("text"), str) or not item["text"].strip()
                or not isinstance(item.get("actors"), list) or not item["actors"]
                or item.get("timing", "during") not in {"before", "during", "after"}
                or any(actor not in {"昭昭", "灿灿", "妈妈", "爸爸"} for actor in item["actors"])):
            return None
        if "action_id" in item:
            action_id = item["action_id"]
            if type(action_id) is not int or action_id <= 0 or action_id in seen_action_ids:
                return None
            seen_action_ids.add(action_id)
    return evidence


def prepare_source_visual_actions(chat: dict[str, Any], row: dict[str, Any] | None) -> dict[str, Any]:
    out = {key: value for key, value in chat.items() if key != "gold_source_visual_actions"}
    if not is_source_grounded_dialogue(out):
        return out
    evidence = source_visual_actions_for_plan(out["gold_source_line_plan"], row)
    if evidence is not None:
        evidence["binding"] = _visual_action_binding(out, evidence)
        out["gold_source_visual_actions"] = evidence
    return out


def source_visual_actions_for_segments(chat: dict[str, Any], segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map original line positions to storyboard segments, including repeated utterances."""
    import re

    evidence = source_visual_action_evidence(chat)
    if evidence is None:
        if chat.get("gold_source_visual_actions"):
            raise ValueError("来源动作证据已失效，请重新审核对话稿")
        return []
    def normalized(text: str) -> str:
        return re.sub(r"\W+", "", text)
    lines = [normalized(str(row.get("line") or "")) for row in chat["dialogue"]]
    parts = [normalized(str(segment.get("text") or "")) for segment in segments]
    if "".join(lines) != "".join(parts):
        raise ValueError("来源动作无法绑定分镜：分镜对白与已审核正文不一致")
    starts = []; offset = 0
    for part in parts:
        starts.append((offset, offset + len(part))); offset += len(part)
    line_starts = []; offset = 0
    for line in lines:
        line_starts.append(offset); offset += len(line)
    result = []
    for item in evidence["items"]:
        anchor = line_starts[item["line"] - 1]
        index = next((i for i, (start, end) in enumerate(starts) if start <= anchor < end), None)
        if index is None:
            raise ValueError("来源动作对应对白为空，无法绑定分镜")
        result.append({**item, "segment_index": segments[index]["segment_index"]})
    return result


def project_source_dialogue_material(row: dict[str, Any]) -> dict[str, Any]:
    """Pure, currently unhooked projection; no repository or production writes."""
    from copy import deepcopy
    from app.services.gold_story.collect import source_record
    payload=row['payload'];record=payload.get('source_fact_record') or {};contract=payload.get('scene_contract') or {}
    ledger=contract.get('source_role_ledger') or {}
    if (contract.get('source_grounded') is not True or (payload.get('audit') or {}).get('pass') is not True
            or record.get('version')!=source_record.VERSION
            or record.get('record_hash')!=source_record._content_hash(record)
            or ledger.get('source_actor_registry') is not True or ledger.get('source_hash')!=record['record_hash']):
        return deepcopy(row)
    facts=record.get('source',{}).get('facts',[]);seed=payload.get('dialogue_seed') or []
    moved=[];spoken=[]
    for unit in seed:
        refs=unit.get('source_refs') or []
        action=unit.get('material_kind')=='action' and refs and all(type(ref) is int and 1<=ref<=len(facts) and facts[ref-1].get('kind')=='observed' for ref in refs)
        (moved if action else spoken).append(deepcopy(unit))
    if not moved or not spoken:return deepcopy(row)
    from app.services.gold_story.collect import source_roles
    source_roles.validate_cast(contract.get("source_role_cast") or {},source_record.compile_ledger(record))
    chain=contract.get('beat_chain') or [];kept=[];removed=[]
    for index,beat in enumerate(chain):
        refs=set(beat.get('source_refs') or []);owner=beat.get('speaker')
        has_spoken=any(unit.get('speaker')==owner and refs.intersection(unit.get('source_refs') or []) for unit in spoken)
        has_action=any(unit.get('speaker')==owner and refs.intersection(unit.get('source_refs') or []) for unit in moved)
        (removed if refs and has_action and not has_spoken else kept).append(index)
    if not kept:return deepcopy(row)
    result=deepcopy(row);sc=result['payload']['scene_contract'];new=[deepcopy(chain[index]) for index in kept]
    for index in removed:
        following=next((i for i,original in enumerate(kept) if original>index),None)
        target=following if following is not None else len(new)-1
        refs=chain[index].get('source_refs') or []
        new[target]['source_refs']=sorted(set((new[target].get('source_refs') or [])+refs))
        key='source_visual_before_refs' if following is not None else 'source_visual_after_refs'
        new[target][key]=sorted(set((new[target].get(key) or [])+refs))
    for index,beat in enumerate(new,1):beat['beat']=index
    sc['beat_chain']=new
    sc['source_visual_original_chain']=deepcopy(chain)
    sc['source_visual_material_units']=moved
    result['payload']['dialogue_seed']=spoken
    return result
