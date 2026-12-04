"""原文角色方向、来源杂质和真实收尾的回归。"""
import pytest
from app.services.gold_story.collect import llm, source_roles as roles


def ledger():
    evidence={1:"谁拿走了我的书？",2:"我拿了。",3:"你要用它干什么？",4:"我要查资料。",5:"6",6:"不是我弄坏的。"}
    data={"roles":[{"id":"S1","kind":"child","description":"提问者"},{"id":"S2","kind":"child","description":"借书并解释者"}],
          "line_groups":[{"role":"S1","kind":"speech","literal_only":False,"lines":[1,3]},
                         {"role":"S2","kind":"speech","literal_only":False,"lines":[2,4,6]},
                         {"role":"unknown","kind":"noise","literal_only":True,"lines":[5]}],"quote_turns":[],"reason":"问答方向明确"}
    return roles._validate_ledger(data,evidence,{"source_hash":"frozen","closing_line":6,"required_lines":[1,2,3,4,6]})


def seed():
    return [{"speaker":speaker,"intent":text,"source_refs":[ref]} for speaker,text,ref in [
        ("昭昭","谁拿走了我的书？",1),("灿灿","我拿了。",2),("昭昭","你要用它干什么？",3),
        ("灿灿","我要查资料。",4),("灿灿","不是我弄坏的。",6)]]


def test_same_source_role_and_actual_closing_are_preserved():
    assert not roles.binding_errors(seed(),ledger(),{})


def test_split_same_source_person_is_rejected_even_with_green_plan():
    rows=seed();rows[1]["speaker"]="昭昭"
    assert any("拆给" in e for e in roles.binding_errors(rows,ledger(),{}))


def test_verified_witness_can_react_without_taking_source_ownership():
    rows=seed();rows.insert(0,{"speaker":"妈妈","intent":"嗯？","source_origin":"synthetic"})
    assert roles.binding_errors(rows,ledger(),{})
    source=ledger();source["roles"]["S1"]["kind"]="parent"
    rows=seed()
    for row in rows:
        if row["speaker"]=="昭昭":row["speaker"]="妈妈"
    rows.insert(0,{"speaker":"昭昭","intent":"原来是这样","source_origin":"synthetic"})
    assert not roles.binding_errors(rows,source,{"beat_chain":[{"speaker":"昭昭","witness_only":True}]})


@pytest.mark.parametrize("bad", [[],{},None,42])
def test_invalid_role_assignment_is_protocol_error(bad):
    with pytest.raises(llm.ModelOutputError):
        roles._validate_ledger({"roles":[],"line_groups":[{"role":bad,"kind":"speech","literal_only":False,"lines":[1]}],"quote_turns":[]},{1:"原话"},{})


def test_quota_or_auth_errors_do_not_trigger_model_switch(monkeypatch):
    from types import SimpleNamespace
    import requests
    calls=[]
    def chat(*_a,**_k):
        calls.append(1);response=requests.Response();response.status_code=429
        response._content=b'{"error":{"type":"quota_exceeded","message":"quota exhausted"}}'
        raise requests.HTTPError(response=response)
    monkeypatch.setattr(llm,"get_settings",lambda:SimpleNamespace(gold_story_transcript_repair_model="existing-qwen"))
    monkeypatch.setattr(llm,"_chat_json",chat)
    with pytest.raises(requests.HTTPError):llm._h0c_chat_json("schema","input")
    assert len(calls)==1


def test_laughter_reaction_is_not_rejected_by_literal_string_equality():
    source=ledger();turn=source["turns"][4];turn.update(quote="哈哈哈",kind="speech",literal_only=True)
    rows=seed();rows.insert(3,{"speaker":"灿灿","intent":"听完笑出声","source_refs":[5]})
    assert not roles.binding_errors(rows,source,{})


def test_non_guardian_supporting_role_can_migrate_without_changing_ownership():
    source=ledger();source["roles"]["S1"]["kind"]="adult_other"
    assert roles.validate_cast({"S1":"昭昭","S2":"灿灿"},source)
    assert not roles.binding_errors(seed(),source,{})


def audio_parent_source():
    source=ledger();source["roles"]["S2"]["kind"]="parent"
    source["original_audio"]={"version":"original_audio_roles_v1","audio_sha256":"a"*64,
                              "usage":{"prompt_tokens_details":{"audio_tokens":12}}}
    rows=seed()
    for row in rows:
        if row["speaker"]=="灿灿":row["speaker"]="妈妈"
    return source,rows,{"S1":"昭昭","S2":"妈妈"}


def test_parent_budget_requires_distinct_actual_audio_material():
    source,rows,cast=audio_parent_source()
    assert roles.verified_parent_budget(rows,source,cast,"妈妈")["material_rows"]==3
    rows.append(dict(rows[1]))
    assert roles.verified_parent_budget(rows,source,cast,"妈妈") is None


def test_verified_parent_material_keeps_original_seed_without_budget_rewrite(monkeypatch):
    source,rows,cast=audio_parent_source()
    rows.append({"speaker":"灿灿","intent":"听明白了","source_origin":"synthetic"})
    contract={"source_grounded":True,"source_role_ledger":source,"source_role_cast":cast,"mom_lines_max":1,
              "characters":["昭昭","灿灿","妈妈"],"beat_chain":[{"speaker":"灿灿","witness_only":True}],"location":"客厅"}
    calls=[]
    def chat(*_a):
        calls.append(1)
        return {"dialogue_seed":rows,"dialogue_confidence":.9}
    monkeypatch.setattr(llm,"_chat_json",chat)
    result=llm.build_dialogue_seed(story_raw="书的借用与损坏问答",h3={},scene_contract=contract)
    assert len(calls)==1 and contract["mom_lines_max"]==3
    assert result["dialogue_seed"][1]["intent"]=="我拿了。"
    assert contract["source_parent_budget"]["source_refs"]==[2,4,6]


def test_execution_plan_hash_binds_returned_seed_after_legacy_fields_are_removed(monkeypatch):
    from app.services.gold_story.collect import source_record
    source = ledger()
    source["source_actor_registry"] = True
    rows = seed()
    rows[0]["speech_act"] = "legacy_question"
    rows[1]["claim_role"] = "legacy_claim"
    contract = {"source_grounded": True, "source_role_ledger": source,
                "source_role_cast": {"S1": "昭昭", "S2": "灿灿"},
                "characters": ["昭昭", "灿灿"], "mom_lines_max": 0,
                "beat_chain": [{"speaker": row["speaker"], "intent": row["intent"], "min_turns": 1} for row in rows]}
    monkeypatch.setattr(llm, "_chat_json", lambda *args, **kwargs: {"dialogue_seed": rows, "dialogue_confidence": .9})
    result = llm.build_dialogue_seed(story_raw="原始借书与查资料问答", h3={}, scene_contract=contract)
    assert all("speech_act" not in row and "claim_role" not in row for row in result["dialogue_seed"])
    source_record.validate_execution_plan(contract, result["dialogue_seed"])
    assert contract["source_execution_seed_hash"] == source_record._hash(result["dialogue_seed"])
