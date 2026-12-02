"""H3b must implement an allocated public question without approving its facts."""
import copy
import json

import pytest

from app.services.gold_story.collect import llm, source_record
from app.services.gold_story.gold_chat.convert import _audit_rebuilt_source_mapping

# Actual 246 H3a, canonical hash 63a1d770...; the mixed source facts remain unchanged.
SC_246 = {'story_type': 'I',
 'source_type': 'field',
 'location': '客厅',
 'characters': ['昭昭', '灿灿', '爸爸'],
 'object': '妈妈没亲亲就去上班',
 'conflict': '昭昭委屈控诉妈妈没亲亲就上班，爸爸追问确认，灿灿帮忙问清',
 'mechanism': '孩子向大人表达委屈，大人追问确认没亲亲就上班，双方感叹不解，孩子指婴儿补充后再次强调',
 'facts': [],
 'beat_chain': [{'beat': 1,
                 'speaker': '昭昭',
                 'intent': '向爸爸表达关于妈妈的委屈，提到妈妈和我',
                 'addressee': '爸爸',
                 'min_turns': 1},
                {'beat': 2, 'speaker': '灿灿', 'intent': '问昭昭是不是因为妈妈没给亲亲', 'addressee': '昭昭', 'min_turns': 1},
                {'beat': 3, 'speaker': '昭昭', 'intent': '确认妈妈没给亲亲', 'addressee': '灿灿', 'min_turns': 1},
                {'beat': 4, 'speaker': '爸爸', 'intent': '指出妈妈直接去上班了', 'addressee': '昭昭', 'min_turns': 1},
                {'beat': 5, 'speaker': '昭昭', 'intent': '肯定妈妈直接去上班了', 'addressee': '爸爸', 'min_turns': 1},
                {'beat': 6, 'speaker': '灿灿', 'intent': '对妈妈直接去上班表示不解', 'addressee': '昭昭', 'min_turns': 1},
                {'beat': 7, 'speaker': '昭昭', 'intent': '附和说自己也不明白妈妈为什么这样', 'addressee': '灿灿', 'min_turns': 1},
                {'beat': 8, 'speaker': '昭昭', 'intent': '指着旁边的婴儿补充家庭人员构成', 'addressee': '爸爸', 'min_turns': 1},
                {'beat': 9,
                 'speaker': '昭昭',
                 'intent': '再次强调自己想要亲亲但妈妈直接去上班了',
                 'addressee': '爸爸',
                 'min_turns': 1},
                {'beat': 10, 'speaker': '爸爸', 'intent': '听完复述后发出感叹', 'addressee': '昭昭', 'min_turns': 1},
                {'beat': 11, 'speaker': '昭昭', 'intent': '跟着重复感叹词结束对话', 'addressee': '爸爸', 'min_turns': 1}],
 'closing_intent': '昭昭跟着爸爸重复感叹词收尾',
 'mom_lines_max': 2,
 'remap_note': '实际演员绑定：S1（穿荧光黄T恤的小男孩；来源类型child）由昭昭（儿童演员）承接；S2（画外成年人；来源类型adult_other，普通成年功能角色，不能据演员名新增父母关系）由爸爸（成年演员）承接。演员标签不改变来源身份及亲属权限，不另加站外演员或原片未发生的发言。单一儿童功能角色的已有不同对白可在正式生成时按原序分给两孩，不增加新问答；素材阶段可保留单孩。双孩对白来源映射（仅共享一个原儿童功能角色）：昭昭→S1，灿灿→S1。同一具体事件的行动者、受问者、责任、伤情及物权仍须在成稿中前后一致，不能扩成两人各有一段私有经历。',
 'banned_literals': [],
 'contract_confidence': 0.9,
 'source_role_cast': {'S1': '昭昭', 'S2': '爸爸'},
 'source_child_dialogue_split': {'昭昭': 'S1', '灿灿': 'S1'},
 'material_plan': False,
 'source_grounded': True,
 'source_role_ledger': {'version': 'source_facts_v1',
                        'source_hash': '63a1d7703e77bec9ba2d99881b885374b5fdae5d472d65c74753d44393a1637a',
                        'evidence_hash': 'f52009c6f3ac8112e7c793aaeeef20353655261e224ca5f8aac98d88fb2599cf',
                        'source_cast_review': {'source_record_hash': '63a1d7703e77bec9ba2d99881b885374b5fdae5d472d65c74753d44393a1637a',
                                               'cast': {'S1': '昭昭', 'S2': '爸爸'},
                                               'notes': '实际原儿童抱怨、画外大人追问，妈妈只被提及且未发声，不强行出场；普通追问不属成人独占。',
                                               'basis': 'source_media_and_content_review',
                                               'source_age_compatible': True},
                        'roles': {'S1': {'id': 'S1',
                                         'kind': 'child',
                                         'description': '穿荧光黄T恤的小男孩',
                                         'appearance': '穿荧光黄T恤的小男孩',
                                         'entity_type': 'human',
                                         'participation': 'active'},
                                  'S2': {'id': 'S2',
                                         'kind': 'adult_other',
                                         'description': '画外成年人',
                                         'appearance': '画外成年人',
                                         'entity_type': 'human',
                                         'participation': 'active'},
                                  'S3': {'id': 'S3',
                                         'kind': 'parent',
                                         'description': 'S1的妈妈（未出镜）',
                                         'appearance': 'S1的妈妈（未出镜）',
                                         'entity_type': 'human',
                                         'participation': 'mentioned'}},
                        'turns': [{'id': 1,
                                   'source_line': 1,
                                   'quote': 'S1向S2表达关于妈妈的委屈情绪，提到“妈妈”和“我”。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1'],
                                   'evidence_time_sec': 4.0,
                                   'performer_ids': ['S1']},
                                  {'id': 2,
                                   'source_line': 2,
                                   'quote': '针对S1的委屈，S2询问是否因为S3没有给S1亲吻，S1确认了这一情况。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1', 'S2', 'S3'],
                                   'evidence_time_sec': 17.0,
                                   'performer_ids': ['S1', 'S2', 'S3']},
                                  {'id': 3,
                                   'source_line': 3,
                                   'quote': 'S2进一步指出S3直接去上班了，S1对此表示肯定回答。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1', 'S2', 'S3'],
                                   'evidence_time_sec': 24.0,
                                   'performer_ids': ['S1', 'S2', 'S3']},
                                  {'id': 4,
                                   'source_line': 4,
                                   'quote': 'S2对S3的行为表示不解，S1也附和表示自己不明白为什么妈妈会这样做。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1', 'S2', 'S3'],
                                   'evidence_time_sec': 28.0,
                                   'performer_ids': ['S1', 'S2', 'S3']},
                                  {'id': 5,
                                   'source_line': 5,
                                   'quote': 'S1指着旁边的婴儿补充说明家庭人员构成，随后再次强调自己想要亲吻但S3直接去上班了的事实。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1', 'S2', 'S3'],
                                   'evidence_time_sec': 62.0,
                                   'performer_ids': ['S1', 'S2', 'S3']},
                                  {'id': 6,
                                   'source_line': 6,
                                   'quote': 'S2听完复述后发出感叹，S1也跟着重复感叹词结束对话。',
                                   'role': 'unknown',
                                   'kind': 'narration',
                                   'literal_only': False,
                                   'source_fact_kind': 'spoken',
                                   'fact_actor_ids': ['S1', 'S2'],
                                   'evidence_time_sec': 71.0,
                                   'performer_ids': ['S1', 'S2']}],
                        'required_source_lines': [2, 3, 5, 6],
                        'closing_turn_ids': [5, 6],
                        'source_actor_registry': True,
                        'required_source_actor_ids': ['S1', 'S2'],
                        'source_story': 'S1向S2表达关于妈妈的委屈情绪，提到“妈妈”和“我”。\n'
                                        '针对S1的委屈，S2询问是否因为S3没有给S1亲吻，S1确认了这一情况。\n'
                                        'S2进一步指出S3直接去上班了，S1对此表示肯定回答。\n'
                                        'S2对S3的行为表示不解，S1也附和表示自己不明白为什么妈妈会这样做。\n'
                                        'S1指着旁边的婴儿补充说明家庭人员构成，随后再次强调自己想要亲吻但S3直接去上班了的事实。\n'
                                        'S2听完复述后发出感叹，S1也跟着重复感叹词结束对话。',
                        'reason': '视频完整记录了S1因S3未亲吻即离家上班而向S2倾诉的过程。S2通过提问理清了事实（没亲亲、去上班），S1进行了确认和复述，最后双方以感叹收尾，事件逻辑闭环且自足。'},
 'source_cast_note_normalized': True}


def allocated_units():
    refs = [1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6]
    return [{"speaker": beat["speaker"], "intent": beat["intent"],
             "addressee": beat["addressee"], "source_refs": [ref],
             "material_kind": "action" if beat["beat"] == 8 else "speech"}
            for beat, ref in zip(SC_246["beat_chain"], refs)]


def test_real_246_assigned_public_questions_reach_seed_without_old_override(monkeypatch):
    contract = copy.deepcopy(SC_246)
    expected = allocated_units()
    calls = []
    def chat(system, user, **options):
        calls.append((system, user))
        assert "原片一句问题只保留原发起者" not in system
        assert "家长原有发言仍归家长" not in system
        assert "原家长发言仍归家长。" not in system
        assert "不能借共享绑定转移家长发言或新增剧情" not in system
        assert "仅在scene_contract已明确分配且完整来源支持时" in system
        assert "实际seed仍须fresh H4独立事实审核" in system
        return {"dialogue_seed": copy.deepcopy(expected), "dialogue_confidence": .9}
    monkeypatch.setattr(llm, "_chat_json", chat)
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    result = llm.build_dialogue_seed(story_raw=SC_246["source_role_ledger"]["source_story"],
                                   h3={}, scene_contract=contract)
    assert len(calls) == 1
    assert result["dialogue_seed"] == expected
    assert result["dialogue_seed"][1]["speaker"] == "灿灿"
    assert result["dialogue_seed"][5]["speaker"] == "灿灿"
    assert result["dialogue_seed"][7]["material_kind"] == "action"
    assert all(result["dialogue_seed"][i-1]["speaker"] == "昭昭" for i in [1, 3, 5, 7, 9, 11])
    assert contract["source_role_ledger"] == SC_246["source_role_ledger"]
    source_record.validate_execution_plan(contract, expected)


def test_native_one_repair_keeps_same_assigned_public_boundary(monkeypatch):
    calls = []
    expected = allocated_units()
    def chat(system, user, **options):
        calls.append((system, user))
        rows = copy.deepcopy(expected)
        if len(calls) == 1:
            for row in rows:
                if row["speaker"] == "灿灿": row["speaker"] = "爸爸"
        else:
            assert "【双孩素材分配返修，只此一次】" in user
            assert "不转移家长台词。" not in user
            assert "仅在scene_contract已明确分配且完整来源支持时" in user
            assert "不能冒认他人的私有经历" in user
        return {"dialogue_seed": rows, "dialogue_confidence": .9}
    monkeypatch.setattr(llm, "_chat_json", chat)
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    result = llm.build_dialogue_seed(story_raw=SC_246["source_role_ledger"]["source_story"],
                                   h3={}, scene_contract=copy.deepcopy(SC_246))
    assert len(calls) == 2 and result["dialogue_seed"] == expected


@pytest.mark.parametrize("mutation", [
    {"material_plan": True}, {"source_grounded": False},
    {"source_role_ledger": {}}, {"beat_chain": [{"speaker": "昭昭"}, {"speaker": "爸爸"}]},
])
def test_public_plan_exception_is_not_available_without_assigned_source_plan(mutation):
    contract = {**copy.deepcopy(SC_246), **mutation}
    assert "【既定公开发言边界】" not in llm._source_seed_system(contract)


@pytest.mark.parametrize("intent,kind", [
    ("妈妈也没亲我就走了", "private_claim"),
    ("我命令你现在回家，这是妈妈的命令", "public_speech"),
    ("我答应明天一定替妈妈亲你", "private_claim"),
    ("把原本昭昭手里的东西交给妈妈", "physical_action"),
])
def test_sc_allocation_never_approves_private_or_parental_power(monkeypatch, intent, kind):
    # The H3b allocation is a proposal; the independent source verdict remains decisive.
    contract = copy.deepcopy(SC_246)
    seed = allocated_units()
    seed[1]["intent"] = intent
    canonical = {"version": source_record.VERSION, "model": "qwen3.8-omni-flash",
                 "input_video_sha256": "a" * 64, "event_window": None,
                 "source": {"has_complete_event": True, "confidence": .95, "critical_uncertainties": [],
                            "source_type": "field", "reason": "完整原事件", "source_story": "原始事件",
                            "closing_fact_indices": [5, 6],
                            "actors": [{"id": rid, "kind": role["kind"], "label": role["description"]}
                                       for rid, role in SC_246["source_role_ledger"]["roles"].items()],
                            "facts": [{"text": turn["quote"], "actor_ids": turn["fact_actor_ids"],
                                       "kind": "spoken", "required": turn["id"] in [2, 3, 5, 6],
                                       "evidence_time_sec": turn["evidence_time_sec"]}
                                      for turn in SC_246["source_role_ledger"]["turns"]]}, "evidence": {}}
    canonical["record_hash"] = source_record._content_hash(canonical)
    contract["source_role_ledger"]["source_hash"] = canonical["record_hash"]
    row = {"title": "来源事件", "payload": {"source_fact_record": canonical}}
    calls = []
    from app.services.gold_story.collect import review
    def reject(**kwargs):
        calls.append(kwargs)
        assert kwargs["h3b"]["dialogue_seed"] == seed
        assert kwargs["h3a"] == contract
        return {"pass": False, "reject_reasons": ["私有经历或家长专属权限发生错移"],
                "kind": kind}
    monkeypatch.setattr(review, "audit_story", reject)
    with pytest.raises(llm.SourceRejected, match="未通过H4") as caught:
        _audit_rebuilt_source_mapping(row, h3={}, contract=contract, seed=seed,
            seed_metadata={}, source_title="来源事件", conflict_core="没亲就上班")
    assert len(calls) == 1
    assert caught.value.diagnostics["rebuilt_source_audit"]["pass"] is False


def test_h3b_qualification_does_not_modify_independent_review_rules():
    original = llm._SOURCE_ADAPTATION_RULES
    system = llm._source_seed_system(copy.deepcopy(SC_246))
    assert "父母专属身份、监护权、训导、指令与私有体验仍归原角色" in system
    assert "SC分配只是待审计划，不是来源批准" in system
    assert llm._SOURCE_ADAPTATION_RULES == original
    assert "原家长发言仍归家长。" in original
