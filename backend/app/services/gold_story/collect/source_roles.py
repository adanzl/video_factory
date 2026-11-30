"""先固定原文发言的功能角色，再校验改编台词的说话人和引用。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import llm

VERSION = "source_role_ledger_v1"


class RoleBindingError(llm.ModelOutputError):
    def __init__(self, errors: list[str], seed: list[Any]):
        super().__init__("source role binding failed: " + "; ".join(errors[:10]))
        self.errors = errors
        self.seed = seed


def build_ledger(lines: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
    indices = plan.get("kept_lines")
    if not isinstance(indices, list) or len(indices) != len(lines):
        raise llm.ModelOutputError("source roles evidence indices missing")
    evidence = {idx: str(row.get("text") or "").strip() for idx, row in zip(indices, lines)}
    payload = [{"line": idx, "text": text} for idx, text in evidence.items()]
    feedback = ""
    for attempt in range(2):
        data = llm._h0c_chat_json(
            "你是原文发言功能角色定位员，不是故事改编者。只读原话，先固定谁问谁答的关系，不能按相邻句机械轮换。"
            "用S1/S2等匿名编号表示同一功能角色；原文有唯一依据才定角色，含混则unknown，不猜姓名。"
            "同一人的连续或隔行发言必须归同一编号；我/你、需要谁、借给谁、谁问谁答不能互换。"
            "追问须回到提出疑问者，解释须归先前被追问者；不能仅为增加角色而拆开同一人的承接发言。"
            "这只是关系逻辑规则，不能据此补原文缺失的发言。明确的父母/监护角色标parent，孩子标child，其他明确成人标adult_other，其余unknown。"
            "孤立无语义字符或包装文本标noise，不能把它解释成完整回应；语义不能确定但确是原话时literal_only=true，禁止扩写其意思。"
            "line_groups按整行归属分组，覆盖全部输入行；一行含多人发言时用quote_turns逐段引用原文连续片段，不能改字。"
            "role是行为/发言所有者，narration表示叙述事实，speech表示可确认原话，noise不提供可改写台词依据。"
            '输出JSON：{"roles":[{"id":"S1","kind":"parent|child|adult_other|unknown","description":"原文依据和功能"}],'
            '"line_groups":[{"role":"S1","kind":"speech|narration|noise","literal_only":false,"lines":[1,3]}],'
            '"quote_turns":[{"line":2,"quote":"原文连续片段","role":"S2","kind":"speech","literal_only":false}],'
            '"reason":"发言方向依据"}。',
            json.dumps(payload, ensure_ascii=False) + ("\n协议反馈，原话不变：" + feedback if feedback else ""),
        )
        try:
            ledger = _validate_ledger(data, evidence, plan)
            return review_ledger(ledger)
        except llm.ModelOutputError as exc:
            if attempt:
                exc.retryable = False
                raise
            feedback = str(exc) + "。只改有原文依据的归属；无法确定的发言role=unknown，不要按影视记忆或轮换猜测。"
    raise AssertionError("unreachable source role ledger retry")


def _validate_ledger(data: dict[str, Any], evidence: dict[int, str], plan: dict[str, Any]) -> dict[str, Any]:
    roles = data.get("roles")
    if not isinstance(roles, list):
        raise llm.ModelOutputError("source roles invalid roles")
    known: dict[str, dict[str, Any]] = {}
    for role in roles:
        if (not isinstance(role, dict) or not isinstance(role.get("id"), str)
                or not re.fullmatch(r"S[1-9][0-9]*", role["id"]) or role["id"] in known
                or role.get("kind") not in {"parent", "child", "adult_other", "unknown"}):
            raise llm.ModelOutputError("source roles invalid role identity")
        llm._response_reason(role, "description", "source roles")
        known[role["id"]] = role
    groups, quoted = data.get("line_groups"), data.get("quote_turns")
    if not isinstance(groups, list) or not isinstance(quoted, list):
        raise llm.ModelOutputError("source roles missing assignments")
    def assignment(row: Any) -> tuple[str, str, bool]:
        if not isinstance(row, dict):
            raise llm.ModelOutputError("source roles invalid assignment")
        role, kind = row.get("role"), row.get("kind")
        if not isinstance(role, str) or (role != "unknown" and role not in known):
            raise llm.ModelOutputError("source roles unrecognized role")
        if not isinstance(kind, str) or kind not in {"speech", "narration", "noise"}:
            raise llm.ModelOutputError("source roles invalid utterance kind")
        literal_only = llm._response_bool(row, "literal_only", "source roles")
        return role, kind, literal_only
    whole: dict[int, tuple[str, str, bool]] = {}
    for group in groups:
        value = assignment(group)
        indices = group.get("lines")
        if not isinstance(indices, list):
            raise llm.ModelOutputError("source roles missing source lines")
        for idx in indices:
            if type(idx) is not int or idx not in evidence:
                raise llm.ModelOutputError("source roles index outside evidence")
            if idx in whole and whole[idx] != value:
                raise llm.ModelOutputError("source roles conflicting whole line assignments")
            whole[idx] = value
    pieces: dict[int, list[dict[str, Any]]] = {}
    for row in quoted:
        role, kind, literal_only = assignment(row)
        idx, quote = row.get("line"), row.get("quote")
        if type(idx) is not int or idx not in evidence or not isinstance(quote, str) or not quote or quote not in evidence[idx]:
            raise llm.ModelOutputError("source roles quote outside original line")
        pieces.setdefault(idx, []).append({"source_line": idx, "quote": quote, "role": role,
                                           "kind": kind, "literal_only": literal_only})
    turns = []
    for idx, text in evidence.items():
        if idx in pieces:
            entries = pieces[idx]
            covered = [False] * len(text)
            positioned = []
            for row in entries:
                start = text.find(row["quote"])
                while start >= 0 and any(covered[start:start + len(row["quote"])]):
                    start = text.find(row["quote"], start + 1)
                if start < 0:
                    raise llm.ModelOutputError("source roles overlapping quote assignments")
                for offset in range(start, start + len(row["quote"])):covered[offset] = True
                positioned.append((start, row))
            if any(not flag and (char.isalnum() or char == "_") for char, flag in zip(text, covered)):
                raise llm.ModelOutputError("source roles quote assignments omit source words")
            turns.extend(row for _, row in sorted(positioned, key=lambda item: item[0]))
        elif idx in whole:
            role, kind, literal_only = whole[idx]
            turns.append({"source_line": idx, "quote": text, "role": role, "kind": kind, "literal_only": literal_only})
        else:
            raise llm.ModelOutputError("source roles omitted source line " + str(idx))
    for idx, turn in enumerate(turns, 1):turn["id"] = idx
    reason = llm._response_reason(data, "reason", "source roles")
    original = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    closing = plan.get("closing_line")
    closing_ids = [row["id"] for row in turns if row["source_line"] == closing and row["kind"] != "noise"]
    if not closing_ids:
        usable = [row for row in turns if row["kind"] != "noise"]
        closing_ids = [usable[-1]["id"]] if usable else []
    if not closing_ids:
        raise llm.SourceRejected("H0c source role ledger has no meaningful source turn")
    return {"version": VERSION, "source_hash": plan["source_hash"],
            "evidence_hash": hashlib.sha256(original.encode()).hexdigest(),
            "roles": known, "turns": turns, "closing_turn_ids": closing_ids,
            "required_source_lines": plan.get("required_lines", []), "reason": reason}


def binding_errors(seed: list[Any], ledger: dict[str, Any], contract: dict[str, Any]) -> list[str]:
    turns = {row["id"]: row for row in ledger["turns"]}
    roles = ledger["roles"]
    witness = {name for name in ("昭昭", "灿灿")
               if (own := [row for row in contract.get("beat_chain", []) if isinstance(row, dict) and row.get("speaker") == name])
               and all(row.get("witness_only") is True for row in own)}
    actors: dict[str, set[str]] = {}
    errors = []
    source_rows = []
    for idx, row in enumerate(seed, 1):
        if not isinstance(row, dict):
            errors.append(f"seed[{idx}]不是对象");continue
        speaker = row.get("speaker")
        if row.get("source_origin") == "synthetic" and speaker in witness:
            continue
        refs = row.get("source_refs")
        if not isinstance(refs, list) or not refs or any(type(ref) is not int or ref not in turns for ref in refs):
            errors.append(f"seed[{idx}]缺少有效source_refs");continue
        source_rows.append(row)
        owners = set()
        for ref in refs:
            turn = turns[ref]
            if turn["kind"] == "noise":
                errors.append(f"seed[{idx}]把来源杂质{ref}:{turn['quote']}当成台词依据")
            if turn["literal_only"] and llm._normalized_evidence(str(row.get("intent") or "")) != llm._normalized_evidence(turn["quote"]):
                errors.append(f"seed[{idx}]扩写了含义未确认的原话{ref}:{turn['quote']}")
            owner = turn["role"]
            if owner != "unknown" and turn["kind"] == "speech":
                owners.add(owner);actors.setdefault(owner,set()).add(str(speaker))
                kind = roles[owner]["kind"]
                if kind in {"parent","adult_other"} and speaker not in {"妈妈","爸爸"}:
                    errors.append(f"seed[{idx}]把原文成人角色{owner}交给{speaker}")
                if kind == "child" and speaker not in {"昭昭","灿灿"}:
                    errors.append(f"seed[{idx}]把原文孩子角色{owner}交给{speaker}")
        if len(owners)>1:errors.append(f"seed[{idx}]合并了不同发言角色{sorted(owners)}")
    for owner, speakers in actors.items():
        if len(speakers)>1:errors.append(f"原文同一角色{owner}被拆给{sorted(speakers)}")
    used: dict[str,set[str]]={}
    for owner,speakers in actors.items():
        for speaker in speakers:used.setdefault(speaker,set()).add(owner)
    for speaker, owners in used.items():
        if len(owners)>1:errors.append(f"{speaker}合并了原文不同角色{sorted(owners)}")
    covered_lines = {turns[ref]["source_line"] for row in source_rows for ref in row["source_refs"]
                     if turns[ref]["kind"] != "noise"}
    missing = set(ledger.get("required_source_lines", [])) - covered_lines
    if missing:
        errors.append("缺少原文关键发言引用：" + str(sorted(missing)))
    if not source_rows or not set(source_rows[-1].get("source_refs") or []) & set(ledger["closing_turn_ids"]):
        errors.append("最后一条来源台词未保留原文实际收束")
    return errors


def review_ledger(ledger: dict[str, Any]) -> dict[str, Any]:
    """在看生成稿之前独立复核归属，含混身份不变成硬约束。"""
    data = llm._chat_json(
        "你是独立的原文说话人归属复核员。只审原文及待核实的匿名角色账本，不改编，不补剧情。"
        "每条turn的quote是原文；roles.description和reason只是上一模型的推断，不能当来源证据。"
        "检查同一功能角色是否被错拆、不同角色是否错并、提问和回答的我/你方向是否颠倒。"
        "不能仅凭轮换、台词像家长、提及某人或自己熟悉的影视情节就确认身份。"
        "有明确反证才列conflicting_turn_ids；原文无法确定所有者列uncertain_turn_ids，不能强猜。"
        "parent/child/adult_other的年龄身份若无明确称谓和上下文依据，列uncertain_role_kinds，对该角色只保留unknown年龄。"
        "只输出JSON：{\"conflicting_turn_ids\":[],\"uncertain_turn_ids\":[],\"uncertain_role_kinds\":[],"
        "\"reason\":\"逐项给出原文依据；不确定不等于素材不合格\"}。",
        json.dumps({"roles": ledger["roles"], "turns": [
            {key: row[key] for key in ("id", "quote", "role", "kind")} for row in ledger["turns"]]}, ensure_ascii=False),
        thinking_enabled=False,
    )
    ids = {row["id"] for row in ledger["turns"]}
    for key in ("conflicting_turn_ids", "uncertain_turn_ids"):
        values = data.get(key)
        if not isinstance(values, list) or any(type(idx) is not int or idx not in ids for idx in values):
            raise llm.ModelOutputError("source roles review invalid " + key)
    kinds = data.get("uncertain_role_kinds")
    if not isinstance(kinds, list) or any(not isinstance(role, str) or role not in ledger["roles"] for role in kinds):
        raise llm.ModelOutputError("source roles review invalid uncertain_role_kinds")
    llm._response_reason(data, "reason", "source roles review")
    if data["conflicting_turn_ids"]:
        raise llm.ModelOutputError("source roles conflicting ownership: " + json.dumps(data, ensure_ascii=False))
    for row in ledger["turns"]:
        if row["id"] in data["uncertain_turn_ids"]:
            row["role"] = "unknown"
    for role in kinds:
        ledger["roles"][role]["kind"] = "unknown"
    ledger["ownership_review"] = data
    return ledger


def validate_cast(cast: Any, ledger: dict[str, Any]) -> dict[str, str]:
    owners = {turn["role"] for turn in ledger["turns"] if turn["role"] != "unknown" and turn["kind"] == "speech"}
    if not isinstance(cast, dict) or set(cast) != owners:
        raise llm.ModelOutputError("source role cast must assign exactly all confirmed owners: " + str(sorted(owners)))
    if any(not isinstance(actor, str) or actor not in {"昭昭", "灿灿", "妈妈", "爸爸"} for actor in cast.values()):
        raise llm.ModelOutputError("source role cast invalid actor")
    if len(set(cast.values())) != len(cast):
        raise llm.ModelOutputError("source role cast merged distinct owners")
    for owner, actor in cast.items():
        kind = ledger["roles"][owner]["kind"]
        if kind in {"parent", "adult_other"} and actor not in {"妈妈", "爸爸"}:
            raise llm.ModelOutputError("source role cast adult transferred to child: " + owner)
        if kind == "child" and actor not in {"昭昭", "灿灿"}:
            raise llm.ModelOutputError("source role cast child transferred to parent: " + owner)
    return cast


def align_seed_cast(seed: list[Any], ledger: dict[str, Any], cast: dict[str, str]) -> tuple[list[Any], list[dict[str, Any]]]:
    """只落实已确认的角色改名；不改正文，不从台词反推来源身份。"""
    turns = {row["id"]: row for row in ledger["turns"]}
    result, changes = [], []
    for index, row in enumerate(seed, 1):
        if not isinstance(row, dict):
            result.append(row);continue
        refs = row.get("source_refs")
        valid = isinstance(refs, list) and refs and all(type(ref) is int and ref in turns for ref in refs)
        owners = {turns[ref]["role"] for ref in refs if turns[ref]["kind"] == "speech" and turns[ref]["role"] != "unknown"} if valid else set()
        if len(owners) == 1:
            actor = cast[next(iter(owners))]
            if row.get("speaker") != actor:
                changes.append({"row": index, "old": row.get("speaker"), "new": actor})
                row = {**row, "speaker": actor}
                # 不保留因错误改名造成的自问自答称谓；正文中的具体称谓仍由既有检查核实。
                if row.get("addressee") == actor:
                    row.pop("addressee", None)
        result.append(row)
    return result, changes
