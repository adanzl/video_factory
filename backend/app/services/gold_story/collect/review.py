"""H4a 金故事机审：规则硬卡 + LLM 站内适配评分。

可过：姐弟互怼，或孩子与家长的趣味冲突（家长配角）。
须卡：婴语纯可爱、无可拍冲突链、家长唯一主角且孩子无戏。
"""

from __future__ import annotations

import re
from typing import Any

from app.config import Config
from app.services.gold_story.collect import llm as llm_steps
from app.services.gold_story.scene import (
    validate_dialogue_seed_speakers,
    validate_scene,
)

_SIBLING_HINT = re.compile(
    r"姐弟|兄妹|哥哥|妹妹|二姐|弟弟|俩孩子|两个孩子|昭昭|灿灿|抢.*(?:姐姐|弟弟|哥|妹)",
    re.I,
)
_PARENT_CHILD = re.compile(r"妈妈|爸爸|母亲|父亲|宝妈|宝爸", re.I)
_INFANT_SKEW = re.compile(r"婴语|话都说不清楚|小宝贝|人类幼崽|萌娃.*可爱", re.I)
_MOTHER_BABY_CONFLICT = re.compile(
    r"妈妈.*(?:宝宝|宝贝|睡|醒)|(?:宝宝|宝贝).*(?:妈妈|睡|醒)",
    re.I,
)


def _speaker_counts(dialogue_seed: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in dialogue_seed:
        if not isinstance(row, dict):
            continue
        name = str(row.get("speaker") or "").strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    return counts


def _has_sibling_signal(*parts: str) -> bool:
    blob = "\n".join(str(p or "") for p in parts)
    return bool(_SIBLING_HINT.search(blob))


def run_rule_audit(
    *,
    title: str,
    story_raw: str,
    conflict_core: str,
    transcript: str,
    speaker_map_note: str,
    dialogue_seed: list[Any],
    beat: list[Any],
    scene_contract: dict[str, Any] | None = None,
    min_story_raw_chars: int = 100,
) -> tuple[bool, list[str]]:
    """规则机审；False 时 reasons 非空。"""
    reasons: list[str] = []
    material_plan = (isinstance(scene_contract, dict) and scene_contract.get("material_plan") is True
                     and (scene_contract.get("source_role_ledger") or {}).get("source_actor_registry") is True)
    seed = dialogue_seed if isinstance(dialogue_seed, list) else []
    execution_plan = False
    if isinstance(scene_contract, dict) and scene_contract.get("source_execution_plan_version"):
        from .source_record import validate_execution_plan
        try:
            validate_execution_plan(scene_contract, seed)
            execution_plan = True
        except llm_steps.ModelOutputError as exc:
            reasons.append(str(exc))
    if isinstance(scene_contract, dict) and scene_contract:
        contract_errors = validate_scene(scene_contract)
        if contract_errors:
            reasons.extend(contract_errors[:3])
        seed_errors = validate_dialogue_seed_speakers(dialogue_seed, material_plan=material_plan or execution_plan)
        if seed_errors:
            reasons.extend(seed_errors[:3])
    raw = str(story_raw or "").strip()
    source_grounded = isinstance(scene_contract, dict) and scene_contract.get("source_grounded") is True
    if not raw or (not source_grounded and len(raw) < min_story_raw_chars):
        reasons.append(f"story_raw_too_short:{len(raw)}<{min_story_raw_chars}")

    # Source facts/units are not the creative four-beat outline. A validated
    # execution plan still receives the full semantic source audit below;
    # final dialogue count, length, quality and actor gates remain separate.
    if not (material_plan or execution_plan) and len(seed) < 4:
        reasons.append(f"dialogue_seed_too_short:{len(seed)}<4")

    beats = beat if isinstance(beat, list) else []
    if not (material_plan or execution_plan) and len(beats) < 4:
        reasons.append(f"beat_too_short:{len(beats)}<4")

    title_text = str(title or "")
    counts = _speaker_counts(seed)
    mom_lines = counts.get("妈妈", 0)
    dad_lines = counts.get("爸爸", 0)
    kid_lines = counts.get("昭昭", 0) + counts.get("灿灿", 0)
    sibling = _has_sibling_signal(
        title_text,
        raw,
        conflict_core,
        transcript,
        speaker_map_note,
        " ".join(
            str(r.get("speaker") or "")
            for r in seed
            if isinstance(r, dict)
        ),
    )
    if not sibling:
        # 孩子+家长对手戏也算可拍信号，勿只认姐弟词
        parent_cast = bool(
            _PARENT_CHILD.search(raw)
            or _PARENT_CHILD.search(conflict_core)
            or mom_lines
            or dad_lines
        )
        kid_cast = kid_lines >= 1 or bool(
            re.search(r"昭昭|灿灿|女儿|儿子|妹妹|弟弟", f"{title_text}\n{raw}")
        )
        if not (parent_cast and kid_cast):
            reasons.append("no_sibling_signal")

    mom_max = 1
    if isinstance(scene_contract, dict) and scene_contract.get("mom_lines_max") is not None:
        mom_max = max(0, int(scene_contract.get("mom_lines_max") or 0))
    if not material_plan and mom_lines > mom_max and kid_lines < 2:
        reasons.append("dialogue_seed_mother_heavy")
    elif not material_plan and mom_lines >= 2 and kid_lines < 2:
        reasons.append("dialogue_seed_mother_heavy")
    # 爸爸配角：句数宜更少；孩子戏份不足才算家长过重
    if not material_plan and dad_lines >= 3 and kid_lines < 2:
        reasons.append("dialogue_seed_father_heavy")
    elif not material_plan and dad_lines >= 2 and kid_lines < 2:
        reasons.append("dialogue_seed_father_heavy")

    blob = f"{title_text}\n{raw}\n{conflict_core}"
    if _MOTHER_BABY_CONFLICT.search(blob) and not _has_sibling_signal(
        title_text, raw, speaker_map_note
    ):
        reasons.append("mother_baby_conflict_only")

    if _INFANT_SKEW.search(title_text) and not _SIBLING_HINT.search(title_text):
        reasons.append("infant_skew_title")

    map_note = str(speaker_map_note or "")
    # 映射说明写「保留家长」时须已有姐弟信号（保留爸爸配角+姐弟可过）
    if _PARENT_CHILD.search(map_note) and "保留" in map_note:
        if not _has_sibling_signal(
            title_text, raw, speaker_map_note, conflict_core,
        ):
            reasons.append("mapping_keeps_parent_role")

    return (len(reasons) == 0, reasons)


def audit_story(
    *,
    title: str,
    story_raw: str,
    conflict_core: str,
    transcript: str = "",
    h3: dict[str, Any] | None = None,
    h3a: dict[str, Any] | None = None,
    h3b: dict[str, Any] | None = None,
    video_title: str = "",
    description: str = "",
    config: Config | None = None,
) -> dict[str, Any]:
    """H4a 机审。pass=True → 可 active；False → rejected。"""
    cfg = config or Config()
    h3 = h3 or {}
    h3a = h3a or {}
    h3b = h3b or {}
    dialogue_seed = h3b.get("dialogue_seed") or []
    beat = h3.get("beat") or []
    speaker_map_note = str(h3b.get("speaker_map_note") or h3a.get("remap_note") or "")

    rule_pass, rule_reasons = run_rule_audit(
        title=title,
        story_raw=story_raw,
        conflict_core=conflict_core,
        transcript=transcript,
        speaker_map_note=speaker_map_note,
        dialogue_seed=dialogue_seed,
        beat=beat,
        scene_contract=h3a or None,
        min_story_raw_chars=cfg.gold_story_audit_min_story_raw_chars,
    )
    base: dict[str, Any] = {
        "pass": False,
        "age_audit_version": "role_age_v1",
        "stage": "rules",
        "rule_pass": rule_pass,
        "rule_reasons": rule_reasons,
        "story_raw_trimmed": False,
        "llm": None,
    }
    if not rule_pass:
        base["reject_reasons"] = list(rule_reasons)
        return base

    llm = llm_steps.audit_story_fit(
        video_title=video_title or title,
        title=str(h3.get("title") or title),
        story_raw=story_raw,
        conflict_core=conflict_core,
        mechanism=str(h3.get("mechanism") or ""),
        structure_type=str(h3.get("structure_type") or ""),
        speaker_map_note=speaker_map_note,
        dialogue_seed=dialogue_seed,
        beat=beat,
        transcript=transcript,
        description=description,
        scene_contract=h3a,
        age_only=not cfg.gold_story_audit_enabled,
        min_sibling_fit=cfg.gold_story_audit_min_sibling_fit,
        min_age_fit=cfg.gold_story_audit_min_age_fit,
        min_conflict_usable=cfg.gold_story_audit_min_conflict_usable,
        min_mapping_fit=cfg.gold_story_audit_min_mapping_fit,
    )

    base["llm"] = llm
    base["stage"] = "llm" if cfg.gold_story_audit_enabled else "age"
    if llm.get("pass"):
        base["pass"] = True
        base["reject_reasons"] = []
    else:
        base["reject_reasons"] = list(llm.get("reject_reasons") or ["llm_audit_failed"])
    return base
