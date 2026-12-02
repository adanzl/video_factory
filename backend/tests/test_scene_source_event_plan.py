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


@pytest.mark.parametrize("mutation", [
    "flag_only", "no_registry", "legacy_version", "bad_hash", "bad_evidence_hash", "no_roles",
    "no_turns", "wrong_turn_id", "empty_quote", "bad_fact_kind", "unknown_actor", "wrong_performer",
    "no_required", "no_closing", "closing_outside_required", "wrong_story",
])
def test_unbound_or_malformed_ledger_keeps_creative_minimums(source_contract, mutation):
    ledger = source_contract["source_role_ledger"]
    if mutation == "flag_only": source_contract.pop("source_role_ledger")
    elif mutation == "no_registry": ledger.pop("source_actor_registry")
    elif mutation == "legacy_version": ledger["version"] = "legacy"
    elif mutation == "bad_hash": ledger["source_hash"] = "not-a-hash"
    elif mutation == "bad_evidence_hash": ledger["evidence_hash"] = ""
    elif mutation == "no_roles": ledger["roles"] = {}
    elif mutation == "no_turns": ledger["turns"] = []
    elif mutation == "wrong_turn_id": ledger["turns"][0]["id"] = True
    elif mutation == "empty_quote": ledger["turns"][0]["quote"] = ""
    elif mutation == "bad_fact_kind": ledger["turns"][0]["source_fact_kind"] = "invented"
    elif mutation == "unknown_actor": ledger["turns"][0]["fact_actor_ids"] = ["S9"]
    elif mutation == "wrong_performer": ledger["turns"][0]["performer_ids"] = ["S2"]
    elif mutation == "no_required": ledger["required_source_lines"] = []
    elif mutation == "no_closing": ledger["closing_turn_ids"] = []
    elif mutation == "closing_outside_required": ledger["required_source_lines"] = [1]
    elif mutation == "wrong_story": ledger["source_story"] = "与原事实不同"
    assert any(e.startswith("beat_chain_too_short:") for e in validate_scene(source_contract))
    out, removed = normalize_scene_dialogue_beats(source_contract)
    assert removed and len(out["beat_chain"]) == 2
    out, raised = normalize_beat_min_turns(source_contract)
    assert raised and sum(x["min_turns"] for x in out["beat_chain"]) > 3


def test_creative_c_keeps_minimum_turns_and_terminal_rejection(source_contract):
    source_contract.pop("source_grounded")
    source_contract["beat_chain"].insert(1, {"speaker": "灿灿", "intent": "回答问题", "min_turns": 1})
    errors = validate_scene(source_contract)
    assert "beat_chain_terminal_no_reply_not_dialogue" in errors
    assert any(e.startswith("beat_chain_turns_insufficient:") for e in errors)
    out, notes = normalize_beat_min_turns(source_contract)
    assert notes and sum(x["min_turns"] for x in out["beat_chain"]) == 12


@pytest.mark.parametrize("mutation, expected", [
    ("empty", "beat_chain_too_short:"), ("illegal_speaker", "speaker_illegal"),
    ("illegal_character", "scene_contract_illegal_character"), ("bad_turns", "min_turns_invalid"),
    ("over_cap", "beat_chain_turns_exceed:"),
])
def test_natural_source_does_not_relax_other_scene_limits(source_contract, mutation, expected):
    if mutation == "empty": source_contract["beat_chain"] = []
    elif mutation == "illegal_speaker": source_contract["beat_chain"][0]["speaker"] = "旁白"
    elif mutation == "illegal_character": source_contract["characters"].append("陌生人")
    elif mutation == "bad_turns": source_contract["beat_chain"][0]["min_turns"] = 99
    elif mutation == "over_cap": source_contract["beat_chain"] = [dict(source_contract["beat_chain"][0], min_turns=3) for _ in range(9)]
    assert any(expected in e for e in validate_scene(source_contract))


@pytest.mark.parametrize("mode", ["material", "execution"])
def test_existing_material_and_execution_terminal_behavior_unchanged(source_contract, mode):
    if mode == "material": source_contract["material_plan"] = True
    else: source_contract["source_execution_plan_version"] = "seed_execution_v1"
    errors = validate_scene(source_contract)
    assert not any(e.startswith("beat_chain_too_short:") for e in errors)
    assert ("beat_chain_terminal_no_reply_not_dialogue" in errors) == (mode == "execution")
    out, removed = normalize_scene_dialogue_beats(source_contract)
    assert removed and len(out["beat_chain"]) == 2



def test_aligned_canonical_plan_does_not_reintroduce_twelve_turn_minimum(source_contract):
    source_contract["source_execution_plan_version"] = "seed_execution_v1"
    before = copy.deepcopy(source_contract)
    out, notes = normalize_beat_min_turns(source_contract)
    assert notes == []
    assert out == source_contract == before
    assert sum(x["min_turns"] for x in out["beat_chain"]) == 3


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
