"""Canonical source H3a plans retain natural length and silent source endings."""
import copy

import pytest

from app.services.gold_story.collect import source_record
from app.services.gold_story.scene import (
    normalize_beat_min_turns, normalize_scene_dialogue_beats, validate_scene,
)


@pytest.fixture
def source_contract():
    facts = [
        {"actor_ids": ["S1"], "performer_ids": ["S1"], "text": "S1叫S2过来。", "kind": "spoken", "required": True, "evidence_time_sec": 1},
        {"actor_ids": ["S2"], "performer_ids": ["S2"], "text": "S2放下书走向桌边。", "kind": "observed", "required": True, "evidence_time_sec": 2},
        {"actor_ids": ["S1", "S2"], "performer_ids": ["S1", "S2"], "text": "两人拿起点心后不再说话。", "kind": "observed", "required": True, "evidence_time_sec": 3},
    ]
    record = {"version": source_record.VERSION, "model": "fixture", "input_video_sha256": "a" * 64, "event_window": None,
        "source": {"has_complete_event": True, "confidence": .9, "source_type": "field", "critical_uncertainties": [],
                   "reason": "完整起因、响应与收束", "source_story": "孩子呼唤、走来并拿点心。", "closing_fact_indices": [3],
                   "actors": [{"id": "S1", "kind": "child", "label": "男孩"}, {"id": "S2", "kind": "child", "label": "女孩"}], "facts": facts}}
    record["record_hash"] = source_record._content_hash(record)
    return {"story_type": "H", "source_type": "field", "characters": ["昭昭", "灿灿"],
        "source_grounded": True, "material_plan": False,
        "source_role_ledger": source_record.compile_ledger(record), "source_role_cast": {"S1": "昭昭", "S2": "灿灿"},
        "beat_chain": [{"beat": i, "speaker": sp, "intent": fact["text"], "source_refs": [i], "min_turns": 1}
                       for i, (sp, fact) in enumerate(zip(["昭昭", "灿灿", "昭昭"], facts), 1)]}


def test_canonical_h3a_retains_three_natural_beats_and_silent_ending(source_contract):
    before = copy.deepcopy(source_contract)
    out, trimmed = normalize_scene_dialogue_beats(source_contract)
    out, raised = normalize_beat_min_turns(out)
    assert trimmed == raised == []
    assert out == before and source_contract == before
    assert validate_scene(out) == []


def test_canonical_h3a_can_have_one_real_event_beat(source_contract):
    source_contract["beat_chain"] = [source_contract["beat_chain"][-1]]
    assert validate_scene(source_contract) == []


def test_creative_c_keeps_minimum_turns_and_terminal_rejection(source_contract):
    source_contract.pop("source_grounded")
    source_contract["beat_chain"].insert(1, {"speaker": "灿灿", "intent": "回答问题", "min_turns": 1})
    errors = validate_scene(source_contract)
    assert "beat_chain_terminal_no_reply_not_dialogue" in errors
    assert any(e.startswith("beat_chain_turns_insufficient:") for e in errors)
    out, notes = normalize_beat_min_turns(source_contract)
    assert notes and sum(x["min_turns"] for x in out["beat_chain"]) == 12


@pytest.mark.parametrize("mode", ["material", "execution"])
def test_existing_material_and_execution_terminal_behavior_unchanged(source_contract, mode):
    if mode == "material": source_contract["material_plan"] = True
    else: source_contract["source_execution_plan_version"] = "seed_execution_v1"
    errors = validate_scene(source_contract)
    assert not any(e.startswith("beat_chain_too_short:") for e in errors)
    assert ("beat_chain_terminal_no_reply_not_dialogue" in errors) == (mode == "execution")
    out, removed = normalize_scene_dialogue_beats(source_contract)
    assert removed and len(out["beat_chain"]) == 2



@pytest.mark.parametrize("mutation", ["flag_only", "bad_hash", "no_registry", "material"])
def test_aligned_flag_alone_cannot_waive_turn_minimum(source_contract, mutation):
    source_contract["source_execution_plan_version"] = "seed_execution_v1"
    if mutation == "flag_only": source_contract.pop("source_role_ledger")
    elif mutation == "bad_hash": source_contract["source_role_ledger"]["source_hash"] = "bad"
    elif mutation == "no_registry": source_contract["source_role_ledger"].pop("source_actor_registry")
    else: source_contract["material_plan"] = True
    out, notes = normalize_beat_min_turns(source_contract)
    assert notes
    # Three beats can rise only to the existing per-beat maximum of three.
    assert sum(x["min_turns"] for x in out["beat_chain"]) == 9
