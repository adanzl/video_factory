"""程序固定原句引用；已确认身份保留硬约束，未知身份交由成稿语义审核。"""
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
    """程序复制完整来源原句，不把声线簇或文本推断冒充已确认身份。"""
    indices = plan.get("kept_lines")
    if (not isinstance(indices, list) or not indices or len(indices) != len(lines)
            or any(type(idx) is not int or idx < 1 for idx in indices)
            or len(set(indices)) != len(indices)):
        raise llm.ModelOutputError("source roles evidence indices missing or invalid")
    evidence = {idx: str(row.get("text") or "").strip() for idx, row in zip(indices, lines)}
    if any(not text for text in evidence.values()):
        raise llm.ModelOutputError("source roles empty original evidence")
    required = plan.get("required_lines", [])
    if (not isinstance(required, list) or any(type(idx) is not int or idx not in evidence for idx in required)
            or type(plan.get("closing_line")) is not int or plan["closing_line"] not in evidence):
        raise llm.ModelOutputError("source roles required or closing evidence missing")
    ledger = _validate_ledger({"roles": [], "line_groups": [
        {"role": "unknown", "kind": "speech", "literal_only": False, "lines": indices}],
        "quote_turns": [], "reason": "程序保管完整原句引用；身份与问答方向在实际成稿中独立审核"}, evidence, plan)
    ledger["ownership_review"] = {"version": "literal_reference_compiler_v1", "status": "not_inferred",
                                  "scope": "references_only; semantic_identity_checked_in_H4"}
    if speaker_evidence:
        ledger["acoustic_hints"] = {
            **{key: value for key, value in speaker_evidence.items() if key != "segments"},
            "evidence_hash": hashlib.sha256(json.dumps(speaker_evidence, ensure_ascii=False,
                                                       sort_keys=True).encode()).hexdigest()}
    if source_context:
        ledger["original_source_context"] = source_context
    return ledger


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
    if ledger.get("source_actor_registry") is True:
        # Fact IDs are provenance hints, not semantic proof. Requiring a citation for every
        # paraphrase/action recreates the removed verbatim gate. H4 compares actual meaning
        # to every required fact and closing; it does not trust reference presence.
        return []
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
            agreed_kind = turn.get("speaker_kind")
            if turn["kind"] == "speech" and agreed_kind == "parent" and speaker not in {"妈妈", "爸爸"}:
                errors.append(f"seed[{idx}]把独立一致确认的家长发言{ref}交给{speaker}")
            if turn["kind"] == "speech" and agreed_kind == "child" and speaker not in {"昭昭", "灿灿"}:
                errors.append(f"seed[{idx}]把独立一致确认的儿童发言{ref}交给{speaker}")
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






class SourceCastMappingError(llm.ModelOutputError):
    """Valid actor fields that merge owners or transfer an adult/child identity."""
    retryable = False


def validate_cast(cast: Any, ledger: dict[str, Any]) -> dict[str, str]:
    owners = {turn["role"] for turn in ledger["turns"] if turn["role"] != "unknown" and turn["kind"] == "speech"}
    required_lines = set(ledger.get("required_source_lines", []))
    required_ids = set(ledger["closing_turn_ids"])
    required_owners = {turn["role"] for turn in ledger["turns"]
                       if turn["role"] in owners and (turn["source_line"] in required_lines or turn["id"] in required_ids)}
    if ledger.get("source_actor_registry") is True:
        from .source_record import castable_role
        owners = {owner for owner, role in ledger["roles"].items() if castable_role(role)}
        required_owners = set(ledger.get("required_source_actor_ids", []))
    if ledger.get("source_actor_registry") is True and isinstance(cast, dict):
        if any(owner in ledger["roles"] and not castable_role(ledger["roles"][owner]) for owner in cast):
            raise SourceCastMappingError("source role cast assigned a nonperforming entity to a human actor")
    if cast is None and not owners:
        cast = {}
    if not isinstance(cast, dict) or not required_owners.issubset(cast) or not set(cast).issubset(owners):
        raise llm.ModelOutputError("source role cast must cover required source owners, without invented owners: " + str(sorted(required_owners)) + "; received=" + str(cast)[:400])
    if any(not isinstance(actor, str) or actor not in {"昭昭", "灿灿", "妈妈", "爸爸"} for actor in cast.values()):
        raise llm.ModelOutputError("source role cast invalid actor")
    if len(set(cast.values())) != len(cast):
        raise SourceCastMappingError("source role cast merged distinct owners")
    for owner, actor in cast.items():
        kind = ledger["roles"][owner]["kind"]
        if kind == "parent" and actor not in {"妈妈", "爸爸"}:
            raise SourceCastMappingError("source role cast adult transferred to child: " + owner)
        if kind == "child" and actor not in {"昭昭", "灿灿"}:
            raise SourceCastMappingError("source role cast child transferred to parent: " + owner)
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
