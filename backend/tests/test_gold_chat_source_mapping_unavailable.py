"""来源交替不能靠程序制造无依据答话；全部测试禁止模型调用。"""
from copy import deepcopy

import pytest

from app.services.gold_story.gold_chat import convert, expand
from app.services.gold_story.gold_chat.repair import GoldChatSourceMappingUnavailable


def plan_fixture(speakers, *, source=True):
    seed = [{"speaker": speaker, "intent": f"原有素材{i}。", "addressee": "妈妈",
             "material_kind": "speech", "source_refs": [i]}
            for i, speaker in enumerate(speakers, 1)]
    contract = {"story_type": "J", "source_grounded": source,
                "characters": ["昭昭", "灿灿", "妈妈"], "mom_lines_max": 3,
                "beat_chain": [{"beat": i, **unit} for i, unit in enumerate(seed, 1)]}
    return contract, seed


def deny_model(*args, **kwargs):
    pytest.fail("确定性排槽不得调用模型")


def test_already_declared_alternating_reaction_is_not_banned():
    sc, seed = plan_fixture(["昭昭", "灿灿", "妈妈", "昭昭"])
    seed[1]["source_origin"] = "synthetic"
    plan, _ = expand._source_material_skeleton(sc, sc["beat_chain"], seed)
    assert plan[1]["role"] == "reaction"
    assert plan[1]["source_seed_ids"] == []


def test_non_source_retains_existing_reaction_planning():
    sc, seed = plan_fixture(["昭昭", "昭昭", "妈妈", "灿灿"], source=False)
    plan, _ = expand._source_material_skeleton(sc, sc["beat_chain"], seed)
    assert any(row["role"] == "reaction" for row in plan)
    assert [ref for row in plan for ref in row["source_seed_ids"]] == [1, 2, 3, 4]


def test_convert_does_not_rebuild_or_redraft_unavailable_source(monkeypatch):
    sc, seed = plan_fixture(["昭昭", "昭昭", "妈妈", "灿灿"])
    row = {"id": 0, "source_id": "zero-model", "title": "原素材", "status": "active",
           "structure_type": "J", "mechanism": "M5", "payload": {"scene_contract": sc, "dialogue_seed": seed}}
    before = deepcopy(row)
    rebuilt = []
    drafted = []
    monkeypatch.setattr(convert, "_persist_structure_correction", lambda r, _n: r)
    monkeypatch.setattr(convert, "_resolve_structure_row", lambda r: (r, []))
    monkeypatch.setattr(convert, "_persist_m5_h_contract_if_needed", lambda r: r)
    monkeypatch.setattr(convert, "_rebuild_h3a_h3b_on_convert", lambda r: rebuilt.append(r) or r)
    monkeypatch.setattr(convert, "_recover_source_shape_candidate", lambda r: None)
    monkeypatch.setattr(convert, "_retry_structure_pair", deny_model)
    monkeypatch.setattr(convert, "_try_revise_draft", deny_model)
    monkeypatch.setattr(expand, "_chat_json", deny_model)
    def draft(candidate_row, **kwargs):
        drafted.append(candidate_row)
        return expand._build_source_line_plan(scene_contract=sc, beat_chain=sc["beat_chain"],
            seed=seed, story_raw="原素材", temperature=0.0)
    monkeypatch.setattr(convert, "gold_story_to_gold_chat", draft)
    with pytest.raises(GoldChatSourceMappingUnavailable) as caught:
        convert.convert_gold_chat(row)
    assert len(rebuilt) == 1  # 入口只校验/复用一次，无失败后的契约重建。
    assert len(drafted) == 1
    assert len(caught.value.gold_chat_timing["attempts"]) == 1
    assert row == before
