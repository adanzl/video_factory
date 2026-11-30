"""先固定原文发言的功能角色，再校验改编台词的说话人和引用。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import llm

VERSION = "source_role_ledger_v2"


class RoleBindingError(llm.ModelOutputError):
    def __init__(self, errors: list[str], seed: list[Any]):
        super().__init__("source role binding failed: " + "; ".join(errors[:10]))
        self.errors = errors
        self.seed = seed


def build_ledger(lines: list[dict[str, Any]], plan: dict[str, Any], *,
                 speaker_evidence: dict[str, Any] | None = None,
                 source_context: dict[str, Any] | None = None) -> dict[str, Any]:
    indices = plan.get("kept_lines")
    if not isinstance(indices, list) or len(indices) != len(lines):
        raise llm.ModelOutputError("source roles evidence indices missing")
    evidence = {idx: str(row.get("text") or "").strip() for idx, row in zip(indices, lines)}
    payload: Any = [{"line": idx, "text": text} for idx, text in evidence.items()]
    if speaker_evidence or source_context:
        payload = {"source_lines": payload, "independent_acoustic_hints": speaker_evidence,
                   "original_source_context": source_context}
    feedback = ""
    for attempt in range(2):
        data = llm._h0c_chat_json(
            "你是原文发言功能角色定位员，不是故事改编者。只读原话，先固定谁问谁答的关系，不能按相邻句机械轮换。"
            "用S1/S2等匿名编号表示同一功能角色；原文有唯一依据才定角色，含混则unknown，不猜姓名。"
            "同一人的连续或隔行发言必须归同一编号；我/你、需要谁、借给谁、谁问谁答不能互换。"
            "追问须回到提出疑问者，解释须归先前被追问者；不能仅为增加角色而拆开同一人的承接发言。"
            "这只是关系逻辑规则，不能据此补原文缺失的发言。明确的父母/监护角色标parent，孩子标child，其他明确成人标adult_other，其余unknown。"
            "original_source_context来自同一素材原始元数据，只作已有对话中的关系线索，不是新对白。仅当原题所述人物关系与原话问答唯一吻合时辅助识别；夸张标题、指控和猜测不当作已证实事件，不往正文添加标题独有动作或结局。"
            "如果提供independent_acoustic_hints，其speaker_id仅是有噪声的声线簇，不是S角色编号：同人因情绪可被拆簇、多人也可误合为一簇，不能照搬为身份。"
            "结合其中原话与真实时间辅助确认连续发言，仍以明确人物关系核实；反问、转述他人话和实际事实所有者须分开，不把句中我/你自动当成新角色。"
            "孤立无语义字符或包装文本标noise，不能把它解释成完整回应；语义不能确定但确是原话时literal_only=true，禁止扩写其意思。"
            "line_groups按整行归属分组，覆盖全部输入行；一行含多人发言时用quote_turns逐段引用原文连续片段，不能改字。"
            "多人共用一行时，不能给同一整行重复贴不同角色；必须用quote_turns完整拆出各人片段，包含原有语气词与否定，不能按行号轮换。"
            "role是行为/发言所有者，narration表示叙述事实，speech表示可确认原话，noise不提供可改写台词依据。"
            '输出JSON：{"roles":[{"id":"S1","kind":"parent|child|adult_other|unknown","description":"原文依据和功能"}],'
            '"line_groups":[{"role":"S1","kind":"speech|narration|noise","literal_only":false,"lines":[1,3]}],'
            '"quote_turns":[{"line":2,"quote":"原文连续片段","role":"S2","kind":"speech","literal_only":false}],'
            '"reason":"发言方向依据"}。',
            json.dumps(payload, ensure_ascii=False) + ("\n协议反馈，原话不变：" + feedback if feedback else ""),
        )
        try:
            ledger = _validate_ledger(data, evidence, plan)
            if speaker_evidence or source_context:
                if speaker_evidence:
                    ledger["acoustic_hints"] = {
                        **{key: value for key, value in speaker_evidence.items() if key != "segments"},
                        "evidence_hash": hashlib.sha256(json.dumps(speaker_evidence, ensure_ascii=False,
                                                                   sort_keys=True).encode()).hexdigest(),
                    }
                if source_context:
                    ledger["original_source_context"] = source_context
                return review_ledger(ledger, speaker_evidence=speaker_evidence, source_context=source_context)
            return review_ledger(ledger)
        except llm.ModelOutputError as exc:
            if attempt or not exc.retryable:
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
        literal_only = row.get("literal_only", False)
        if type(literal_only) is not bool:
            raise llm.ModelOutputError("source roles literal_only must be a JSON boolean")
        return role, kind, literal_only
    whole: dict[int, tuple[str, str, bool]] = {}
    whole_conflicts: set[int] = set()
    for group in groups:
        value = assignment(group)
        indices = group.get("lines")
        if not isinstance(indices, list):
            raise llm.ModelOutputError("source roles missing source lines")
        for idx in indices:
            if type(idx) is not int or idx not in evidence:
                raise llm.ModelOutputError("source roles index outside evidence")
            if idx in whole and whole[idx] != value:
                whole_conflicts.add(idx)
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
            if idx in whole_conflicts:
                raise llm.ModelOutputError(
                    "source roles conflicting whole line assignments: " + str(idx) + ":" + text
                    + "; multiple speakers in one source line require quote_turns that partition the original words"
                )
            role, kind, literal_only = whole[idx]
            turns.append({"source_line": idx, "quote": text, "role": role, "kind": kind, "literal_only": literal_only})
        else:
            turns.append({"source_line": idx, "quote": text, "role": "unknown", "kind": "speech",
                          "literal_only": True, "assignment_missing": True})
    for idx, turn in enumerate(turns, 1):turn["id"] = idx
    reason = llm._response_reason(data, "reason", "source roles")
    original = json.dumps(evidence, ensure_ascii=False, sort_keys=True)
    closing = plan.get("closing_line")
    closing_ids = [row["id"] for row in turns if row["source_line"] == closing and row["kind"] != "noise"][-1:]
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
            owner = turn["role"]
            if owner != "unknown" and turn["kind"] == "speech":
                owners.add(owner);actors.setdefault(owner,set()).add(str(speaker))
                cast = contract.get("source_role_cast")
                if isinstance(cast, dict) and cast.get(owner) != speaker:
                    errors.append(f"seed[{idx}]与已确认演员映射不一致或缺少{owner}映射")
                kind = roles[owner]["kind"]
                if kind == "parent" and speaker not in {"妈妈","爸爸"}:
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


def _independent_role_chat(system: str, user: str, **options: Any) -> dict[str, Any]:
    import requests

    try:
        return llm._chat_json(system, user, **options)
    except (requests.Timeout, TimeoutError) as exc:
        error = llm.ModelOutputError("source role review timed out; whole-source automatic replay disabled")
        error.retryable = False
        raise error from exc


def review_ledger(ledger: dict[str, Any], *, speaker_evidence: dict[str, Any] | None = None,
                  source_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """只向独立重建者提供原话，避免前一模型的解释成为答案暗示。"""
    evidence = {turn["id"]: turn["quote"] for turn in ledger["turns"]}
    payload: Any = [{"line": idx, "text": text} for idx, text in evidence.items()]
    if speaker_evidence or source_context:
        payload = {"source_lines": payload, "independent_acoustic_hints": speaker_evidence,
                   "original_source_context": source_context}
    review_model = llm.get_settings().gold_story_transcript_repair_model
    review_options: dict[str, Any] = {"thinking_enabled": True}
    if review_model:
        review_options["model"] = review_model
    data = _independent_role_chat(
        "你是原话发言功能角色的独立重建者。输入原话及可选的独立声线观测，不含前一模型的身份推断。"
        "声线观测只作辅助：speaker_id不是S角色编号，情绪变化会拆簇，多人可能误合，不可把簇号直接当人物或监护身份。"
        "original_source_context仅是同素材原始关系线索，只在与原话唯一吻合时使用；不把原题指控当已证实事实，不新增标题独有动作或结局。"
        "先逐句确定我/你指向及问答关系，再把同一功能角色编号S1/S2；绝不能按相邻句轮换人物。"
        "直接回答问题的是被问者，追问者不能忽然变成被追问者；承接说明应与先前表达同一诉求者一致。"
        "反问、引用他人原话与叙述事实要明确区分，不能凭影视记忆、台词像家长或提及某人猜身份。"
        "角色归属含混用role=unknown；年龄无明确依据kind=unknown；孤立杂质kind=noise，不补成回应。"
        "roles列表只列S1/S2等已确认角色，不为unknown另造角色声明；unknown只用于归属字段。"
        "只按实际文字重建，短笑声身份不确定保持unknown。输出roles、line_groups、quote_turns、reason。"
        'JSON协议：{"roles":[{"id":"S1","kind":"parent|child|adult_other|unknown","description":"原话依据"}],'
        '"line_groups":[{"role":"S1","kind":"speech|narration|noise","literal_only":false,"lines":[1,3]}],'
        '"quote_turns":[],"reason":"逐步说明问答指向"}。整行分组须覆盖全部原话索引；'
        "一行多角色时quote_turns逐字拆分连续原话，不能改字。",
        json.dumps(payload, ensure_ascii=False),
        **review_options,
    )
    independent = _validate_ledger(data, evidence, {"source_hash": ledger["source_hash"],
                                                  "closing_line": ledger["closing_turn_ids"][-1]})
    independent_owners: dict[int, set[str]] = {}
    for turn in independent["turns"]:
        independent_owners.setdefault(turn["source_line"], set()).add(turn["role"] if turn["kind"] == "speech" else "unknown")
    agreed: dict[str, list[dict[str, Any]]] = {}
    conflicts = []
    compared = []
    for turn in ledger["turns"]:
        owners = independent_owners[turn["id"]]
        if len(owners) != 1 or "unknown" in owners or turn["kind"] != "speech":
            turn["role"] = "unknown"
            continue
        other = next(iter(owners))
        if turn["role"] == "unknown":
            continue
        for previous, previous_other in compared:
            if (turn["role"] == previous["role"]) != (other == previous_other):
                conflicts.append([previous["id"], turn["id"]])
        compared.append((turn, other))
        agreed.setdefault(turn["role"], []).append(independent["roles"][other])
    if conflicts:
        raise llm.ModelOutputError("source roles conflicting ownership: " + json.dumps(
            {"conflicts": conflicts[:10], "independent_groups": data["line_groups"], "reason": data["reason"]}, ensure_ascii=False))
    for role, matches in agreed.items():
        kinds = {match["kind"] for match in matches}
        if kinds != {ledger["roles"][role]["kind"]}:
            ledger["roles"][role]["kind"] = "unknown"
    ledger["ownership_review"] = {"version": "blind_source_roles_v1", "model": review_model,
                                  "groups": [{"role": role, "turn_ids": [idx for idx, owners in independent_owners.items() if owners == {role}],
                                              "kind": info["kind"]} for role, info in independent["roles"].items()],
                                  "conflicting_turn_ids": [], "reason": independent["reason"]}
    return ledger


def validate_cast(cast: Any, ledger: dict[str, Any]) -> dict[str, str]:
    owners = {turn["role"] for turn in ledger["turns"] if turn["role"] != "unknown" and turn["kind"] == "speech"}
    required_lines = set(ledger.get("required_source_lines", []))
    required_ids = set(ledger["closing_turn_ids"])
    required_owners = {turn["role"] for turn in ledger["turns"]
                       if turn["role"] in owners and (turn["source_line"] in required_lines or turn["id"] in required_ids)}
    if not isinstance(cast, dict) or not required_owners.issubset(cast) or not set(cast).issubset(owners):
        raise llm.ModelOutputError("source role cast must cover required source owners, without invented owners: " + str(sorted(required_owners)))
    if any(not isinstance(actor, str) or actor not in {"昭昭", "灿灿", "妈妈", "爸爸"} for actor in cast.values()):
        raise llm.ModelOutputError("source role cast invalid actor")
    if len(set(cast.values())) != len(cast):
        raise llm.ModelOutputError("source role cast merged distinct owners")
    for owner, actor in cast.items():
        kind = ledger["roles"][owner]["kind"]
        if kind == "parent" and actor not in {"妈妈", "爸爸"}:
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
            owner = next(iter(owners))
            if owner not in cast:
                result.append(row)
                continue
            actor = cast[owner]
            if row.get("speaker") != actor:
                changes.append({"row": index, "old": row.get("speaker"), "new": actor})
                row = {**row, "speaker": actor}
                # 不保留因错误改名造成的自问自答称谓；正文中的具体称谓仍由既有检查核实。
                if row.get("addressee") == actor:
                    row.pop("addressee", None)
        result.append(row)
    return result, changes


def verified_parent_budget(seed: list[Any], ledger: Any, cast: Any, speaker: str) -> dict[str, Any] | None:
    """仅按原声确认、互不重复且归属正确的素材单元补齐预算。"""
    if not isinstance(ledger, dict) or not isinstance(cast, dict):
        return None
    audio = ledger.get("original_audio") or {}
    usage = audio.get("usage") or {}
    if (audio.get("version") != "original_audio_roles_v1"
            or not re.fullmatch(r"[0-9a-f]{64}", str(audio.get("audio_sha256") or ""))
            or (usage.get("prompt_tokens_details") or {}).get("audio_tokens", 0) <= 0):
        return None
    turns = {row["id"]: row for row in ledger.get("turns", [])}
    roles = ledger.get("roles") or {}
    owned = [row for row in seed if isinstance(row, dict) and row.get("speaker") == speaker]
    seen: set[int] = set()
    for row in owned:
        refs = row.get("source_refs")
        if (row.get("source_origin") == "synthetic" or not isinstance(refs, list) or not refs
                or any(type(ref) is not int or ref not in turns for ref in refs) or set(refs) & seen):
            return None
        for ref in refs:
            turn = turns[ref]
            owner = turn.get("role")
            if (turn.get("kind") != "speech" or cast.get(owner) != speaker
                    or (roles.get(owner) or {}).get("kind") != "parent"):
                return None
        seen.update(refs)
    if not owned:
        return None
    return {"source": "verified_original_audio_units", "speaker": speaker,
            "material_rows": len(owned), "source_refs": sorted(seen), "audio_sha256": audio["audio_sha256"]}
