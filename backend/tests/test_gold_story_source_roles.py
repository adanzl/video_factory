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


def test_ocr_noise_cannot_be_expanded_into_invented_reply():
    rows=seed();rows.insert(1,{"speaker":"灿灿","intent":"我一直都需要你呀","source_refs":[5]})
    assert any("来源杂质" in e for e in roles.binding_errors(rows,ledger(),{}))


def test_real_closing_cannot_be_satisfied_by_plan_metadata():
    contract={"closing_intent":"不是我弄坏的", "beat_chain":[{"speaker":"灿灿","intent":"不是我弄坏的"}]}
    assert any("实际收束" in e for e in roles.binding_errors(seed()[:-1],ledger(),contract))


def test_parent_instruction_cannot_be_assigned_to_child():
    source=ledger();source["roles"]["S1"]["kind"]="parent"
    assert any("成人角色" in e for e in roles.binding_errors(seed(),source,{}))


def test_core_actor_cannot_bypass_evidence_with_synthetic_label():
    rows=seed();rows[-1]={"speaker":"灿灿","intent":"我认错了","source_origin":"synthetic"}
    errors=roles.binding_errors(rows,ledger(),{})
    assert any("source_refs" in e for e in errors) and any("实际收束" in e for e in errors)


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


def test_repeated_literal_quotes_use_distinct_occurrences():
    data={"roles":[{"id":"S1","kind":"unknown","description":"原话所有者"}],"line_groups":[],
          "quote_turns":[{"line":1,"quote":"好","role":"S1","kind":"speech","literal_only":False}]*2,"reason":"连续重复"}
    result=roles._validate_ledger(data,{1:"好，好"},{"source_hash":"frozen","closing_line":1})
    assert len(result["turns"])==2


def test_quote_cannot_omit_source_negation():
    data={"roles":[{"id":"S1","kind":"unknown","description":"原话所有者"}],"line_groups":[],
          "quote_turns":[{"line":1,"quote":"是我","role":"S1","kind":"speech","literal_only":False}],"reason":"错误删否定"}
    with pytest.raises(llm.ModelOutputError,match="omit source words"):
        roles._validate_ledger(data,{1:"不是我"},{"source_hash":"frozen","closing_line":1})


def test_build_seed_checks_binding_after_normalization_without_editorial_tail_trim(monkeypatch):
    rows=seed();source=ledger()
    contract={"source_grounded":True,"source_role_ledger":source,"mom_lines_max":0,"beat_chain":[]}
    def chat(_system,user):
        assert "source_refs" in user
        return {"dialogue_seed":rows,"dialogue_confidence":.9}
    monkeypatch.setattr(llm,"_chat_json",chat)
    monkeypatch.setattr(llm,"trim_terminal_no_reply_rows",lambda *_:pytest.fail("真实来源末句不可编辑裁掉"))
    result=llm.build_dialogue_seed(story_raw="书的借用与损坏问答",h3={},scene_contract=contract)
    assert result["dialogue_seed"][-1]["source_refs"]==[6]
    assert not roles.binding_errors(result["dialogue_seed"],source,contract)


def test_build_seed_cannot_accept_plan_only_closing(monkeypatch):
    rows=seed()[:-1]
    contract={"source_grounded":True,"source_role_ledger":ledger(),"mom_lines_max":0,
              "closing_intent":"不是我弄坏的", "beat_chain":[{"speaker":"灿灿","intent":"不是我弄坏的"}]}
    monkeypatch.setattr(llm,"_chat_json",lambda *_:{"dialogue_seed":rows,"dialogue_confidence":.9})
    with pytest.raises(roles.RoleBindingError,match="实际收束"):
        llm.build_dialogue_seed(story_raw="借用与损坏问答",h3={},scene_contract=contract)


def test_reveal_or_key_question_cannot_disappear_while_closing_remains():
    source=ledger();source["required_source_lines"]=[1,2,3,4,6]
    rows=seed();del rows[2]
    assert any("原文关键发言" in e for e in roles.binding_errors(rows,source,{}))








def test_confirmed_cast_repairs_split_speaker_without_rewriting_source_intent():
    rows=seed();rows[1]["speaker"]="昭昭";rows[1]["addressee"]="灿灿"
    fixed,changes=roles.align_seed_cast(rows,ledger(),{"S1":"昭昭","S2":"灿灿"})
    assert fixed[1]["speaker"]=="灿灿" and fixed[1]["intent"]=="我拿了。"
    assert "addressee" not in fixed[1] and changes
    assert not roles.binding_errors(fixed,ledger(),{})


@pytest.mark.parametrize("cast", [{"S1":"昭昭","S2":"昭昭"},{"S1":"昭昭"},{"S1":"昭昭","S2":"路人"}])
def test_cast_must_be_complete_and_one_to_one(cast):
    with pytest.raises(llm.ModelOutputError):roles.validate_cast(cast,ledger())


def test_cast_cannot_transfer_explicit_adult_to_child():
    source=ledger();source["roles"]["S1"]["kind"]="parent"
    with pytest.raises(llm.ModelOutputError,match="adult transferred"):
        roles.validate_cast({"S1":"昭昭","S2":"灿灿"},source)


def test_overload_fallback_is_bounded_and_uses_existing_primary(monkeypatch):
    from types import SimpleNamespace
    import requests
    calls=[]
    def chat(_system,_user,**kwargs):
        calls.append(kwargs)
        if len(calls)==1:
            response=requests.Response();response.status_code=429
            response._content=b'{"error":{"type":"server_error","message":"The inference service is overloaded"}}'
            raise requests.HTTPError(response=response)
        return {"ok":True}
    monkeypatch.setattr(llm,"get_settings",lambda:SimpleNamespace(gold_story_transcript_repair_model="existing-qwen"))
    monkeypatch.setattr(llm,"_chat_json",chat)
    assert llm._h0c_chat_json("schema","input")=={"ok":True}
    assert calls==[{"model":"existing-qwen"},{}]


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


def test_narration_is_fact_evidence_not_an_extra_dialogue_actor():
    source=ledger();source["turns"][0]["kind"]="narration";source["turns"][0]["role"]="S3"
    source["roles"]["S3"]={"id":"S3","kind":"unknown","description":"旁白叙述"}
    assert roles.validate_cast({"S1":"昭昭","S2":"灿灿"},source)
    assert not roles.binding_errors(seed(),source,{})


def test_laughter_reaction_is_not_rejected_by_literal_string_equality():
    source=ledger();turn=source["turns"][4];turn.update(quote="哈哈哈",kind="speech",literal_only=True)
    rows=seed();rows.insert(3,{"speaker":"灿灿","intent":"听完笑出声","source_refs":[5]})
    assert not roles.binding_errors(rows,source,{})


def test_unused_nonessential_source_speaker_does_not_require_extra_cast():
    source=ledger();source["roles"]["S3"]={"kind":"adult_other","description":"非关键旁支发言"}
    source["turns"].append({"id":7,"source_line":7,"quote":"路过问好","role":"S3","kind":"speech","literal_only":False})
    assert roles.validate_cast({"S1":"昭昭","S2":"灿灿"},source)


def test_non_guardian_supporting_role_can_migrate_without_changing_ownership():
    source=ledger();source["roles"]["S1"]["kind"]="adult_other"
    assert roles.validate_cast({"S1":"昭昭","S2":"灿灿"},source)
    assert not roles.binding_errors(seed(),source,{})


def test_missing_annotation_does_not_delete_or_rewrite_any_source_words():
    source={1:"原文问题",2:"原文最后否认"}
    result=roles._validate_ledger({"roles":[],"line_groups":[],"quote_turns":[],"reason":"未能确认归属"},
                                 source,{"source_hash":"source","required_lines":[1,2],"closing_line":2})
    assert [row["quote"] for row in result["turns"]]==list(source.values())
    assert all(row["role"]=="unknown" and row["literal_only"] for row in result["turns"])
    assert result["closing_turn_ids"]==[2]


def test_omitted_optional_literal_flag_is_not_a_source_content_failure():
    data={"roles":[{"id":"S1","kind":"child","description":"儿童原声"}],
          "line_groups":[{"role":"S1","kind":"speech","lines":[1]}],"quote_turns":[],"reason":"原声可确认"}
    result=roles._validate_ledger(data,{1:"不是我"},{"source_hash":"source","closing_line":1})
    assert result["turns"][0]["quote"]=="不是我" and result["turns"][0]["literal_only"] is False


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


def test_guessed_or_wrongly_assigned_parent_material_cannot_raise_budget():
    source,rows,cast=audio_parent_source();source.pop("original_audio")
    assert roles.verified_parent_budget(rows,source,cast,"妈妈") is None
    source,rows,cast=audio_parent_source();rows[1]["source_refs"]=[1]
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


def _mixed_source_line(split=True):
    data={"roles":[{"id":"S1","kind":"parent","description":"询问照片者"},
                   {"id":"S2","kind":"child","description":"回答照片者"}],
          "line_groups":[{"role":"S1","kind":"speech","lines":[1]},
                         {"role":"S2","kind":"speech","lines":[1]}],
          "quote_turns":([{"line":1,"quote":"照片找到了吗？","role":"S1","kind":"speech"},
                          {"line":1,"quote":"找到了，是妈妈。","role":"S2","kind":"speech"}] if split else []),
          "reason":"同一ASR行含两个人的问答"}
    return data,{1:"照片找到了吗？找到了，是妈妈。"}


def test_valid_exact_quote_partition_overrides_conflicting_whole_line_groups():
    data,evidence=_mixed_source_line()
    result=roles._validate_ledger(data,evidence,{"source_hash":"frozen","closing_line":1,"required_lines":[1]})
    assert [row["role"] for row in result["turns"]] == ["S1","S2"]
    assert "".join(row["quote"] for row in result["turns"]) == evidence[1]
    assert result["closing_turn_ids"] == [2]
    assert roles.binding_errors([{"speaker":"妈妈","intent":"照片找到了吗？","source_refs":[1]}],result,{})


def test_mixed_whole_line_without_quote_partition_still_fails_with_exact_source():
    data,evidence=_mixed_source_line(split=False)
    with pytest.raises(llm.ModelOutputError,match="multiple speakers in one source line") as error:
        roles._validate_ledger(data,evidence,{"source_hash":"frozen","closing_line":1})
    assert evidence[1] in str(error.value)


def test_conflicting_whole_groups_do_not_allow_incomplete_quote_partition():
    data,evidence=_mixed_source_line();data["quote_turns"].pop()
    with pytest.raises(llm.ModelOutputError,match="omit source words"):
        roles._validate_ledger(data,evidence,{"source_hash":"frozen","closing_line":1})












def test_literal_compiler_never_rewrites_mixed_speakers_or_calls_a_model(monkeypatch):
    def forbidden(*a, **k): raise AssertionError("literal evidence cannot require model inference")
    monkeypatch.setattr(llm, "_chat_json", forbidden)
    monkeypatch.setattr(llm, "_h0c_chat_json", forbidden)
    lines = [{"text": "十六分。我得十六分。"}, {"text": "不，应该告诉。"}]
    hints = {"segments": [{"speaker_id": 0, "text": "十六分"}], "audio_sha256": "a"*64}
    result = roles.build_ledger(lines, {"kept_lines": [13,70], "source_hash": "b"*64,
        "required_lines": [13,70], "closing_line": 70}, speaker_evidence=hints,
        source_context={"author_title": "妈妈和孩子"})
    assert [r["quote"] for r in result["turns"]] == [r["text"] for r in lines]
    assert [r["source_line"] for r in result["turns"]] == [13,70]
    assert result["roles"] == {} and all(r["role"] == "unknown" for r in result["turns"])
    assert result["ownership_review"]["status"] == "not_inferred"
    assert "segments" not in result["acoustic_hints"]
    assert roles.validate_cast(None, result) == {}
    with pytest.raises(llm.ModelOutputError): roles.validate_cast({"S1":"昭昭"}, result)
    good = [{"speaker":"妈妈", "source_refs":[1]}, {"speaker":"昭昭", "source_refs":[2]}]
    assert not roles.binding_errors(good, result, {})
    assert roles.binding_errors(good[:1], result, {})
    assert roles.binding_errors([{**good[0], "source_refs":[999]}, good[1]], result, {})


@pytest.mark.parametrize("plan", [
    {"kept_lines":[1,1],"required_lines":[1],"closing_line":1},
    {"kept_lines":[1,2],"required_lines":[3],"closing_line":2},
    {"kept_lines":[1,2],"required_lines":[1],"closing_line":3},
])
def test_literal_compiler_rejects_untraceable_source_plan(plan):
    with pytest.raises(llm.ModelOutputError):
        roles.build_ledger([{"text":"问"},{"text":"答"}], {**plan,"source_hash":"a"*64})



def test_public_request_boundary_still_checks_real_private_reply_in_same_call(monkeypatch):
    seen = []
    unit = {'seed_id': 3, 'target_actor': '灿灿', 'intent_or_action': '关门', 'source_refs': [4]}
    def chat(system, user, **kwargs):
        seen.append(system)
        return {'core_event_supported': False, 'core_event_reason': 'actual responsibility transferred',
            'missing_source_facts': [], 'unsupported_output_facts': [],
            'split_actor_checks': [{'seed_id': 3, 'target_actor': '灿灿', 'intent_or_action': '关门',
                'kind': 'private_claim', 'supported': False, 'reason': 'actual responsibility transferred'}]}
    monkeypatch.setattr(llm, '_chat_json', chat)
    result = llm._core_chat_json('独立来源审核', '{}', split_actor_units=[unit])
    assert len(seen) == 1 and result['core_event_supported'] is False
    assert '向他人发出的原有请求' in llm._SINGLE_CHILD_DIALOGUE_RULES
    assert '原有公共请求、数量/价格读数' in seen[0]
    assert '自己的日常行为' in seen[0]


@pytest.mark.parametrize('canonical', [True, False])
def test_source_actor_budget_matches_final_plan_without_claiming_audio_approval(monkeypatch, canonical):
    source, rows, cast = audio_parent_source()
    source.pop('original_audio')
    source['roles']['S2']['kind'] = 'adult_other'
    source['source_actor_registry'] = canonical
    # Use two actual child speakers so this fixture isolates the adult budget.
    source['roles']['S3'] = {**source['roles']['S1'], 'id': 'S3', 'description': '另一位提问孩子'}
    cast['S3'] = '灿灿'
    for turn in source['turns']:
        if turn['id'] == 3:
            turn['role'] = 'S3'
    rows[2]['speaker'] = '灿灿'
    contract = {'source_grounded': True, 'source_role_ledger': source, 'source_role_cast': cast,
                'mom_lines_max': 1, 'characters': ['昭昭','灿灿','妈妈'], 'location': '客厅',
                'beat_chain': [{'speaker': row['speaker'], 'min_turns': 1, 'intent': row['intent']} for row in rows]}
    calls = []
    def respond(*args, **kwargs):
        calls.append(1)
        return {'dialogue_seed': rows, 'dialogue_confidence': .9}
    monkeypatch.setattr(llm, '_chat_json', respond)
    if canonical:
        result = llm.build_dialogue_seed(story_raw='陌生成年人的三条已有发言，身份不是孩子家长。', h3={}, scene_contract=contract)
        assert result['dialogue_seed'] == rows and len(calls) == 1
        assert 'source_parent_budget' not in contract
    else:
        with pytest.raises(llm.ContractBudgetReplanRequired):
            llm.build_dialogue_seed(story_raw='没有规范来源身份的普通计划。', h3={}, scene_contract=contract)
        assert len(calls) == 2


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
