"""Mixed-fact action excerpts keep original provenance and require independent review."""
import copy
import json
from types import SimpleNamespace

import pytest

from app.services.gold_story.collect import llm, source_record
from app.services.gold_story.gold_chat import source_actions as actions


def fixture_data(monkeypatch, tmp_path):
    record={"version":source_record.VERSION,"model":"qwen3.8-omni-flash","input_video_sha256":"a"*64,"event_window":None,
        "source":{"has_complete_event":True,"confidence":.9,"source_type":"field","critical_uncertainties":[],"reason":"完整事件",
            "source_story":"孩子越靠界线，被另一个孩子阻止。",
            "actors":[{"id":"S1","kind":"child","label":"左边孩子"},{"id":"S2","kind":"child","label":"右边孩子"}],
            "facts":[{"actor_ids":["S1","S2"],"performer_ids":["S1","S2"],"kind":"spoken","required":True,"evidence_time_sec":1,
                      "text":"S1让S2离界线远一点；S2把手伸向界线，S1再次阻止。"}],"closing_fact_indices":[1]}}
    record["record_hash"]=source_record._content_hash(record)
    row={"payload":{"audit":{"pass":True},"source_fact_record":record,"scene_contract":{
        "source_grounded":True,"source_role_ledger":source_record.compile_ledger(record),"source_role_cast":{"S1":"昭昭","S2":"灿灿"}},
        "dialogue_seed":[{"speaker":"昭昭","intent":"离界线远一点","material_kind":"speech","source_refs":[1]},
                         {"speaker":"灿灿","intent":"把手伸向界线","material_kind":"action","source_refs":[1]},
                         {"speaker":"昭昭","intent":"再次阻止","material_kind":"speech","source_refs":[1]}]}}
    proposal={"actions":[{"seed_id":2,"source_fact":1,"quote":"S2把手伸向界线","performer_ids":["S2"],"reason":"提取者看法"}]}
    review={"reviews":[{"seed_id":2,"source_fact":1,"pass":True,"reason":"全文表明本场已伸手，执行者和单元顺序一致"}]}
    monkeypatch.setattr(actions,"get_settings",lambda:SimpleNamespace(gold_story_media_workspace=tmp_path,deepseek_model="deepseek-test"))
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    return row,proposal,review


def test_two_pass_cache_binds_source_seed_cast_and_never_mutates_original(monkeypatch,tmp_path):
    row,proposal,review=fixture_data(monkeypatch,tmp_path);before=copy.deepcopy(row);calls=[]
    def respond(system,user,**kwargs):
        request=json.loads(user);calls.append(request)
        assert kwargs["model"]=="deepseek-test"
        assert request["fact_catalog"][0]["source_fact"]==1
        if len(calls)==1:return copy.deepcopy(proposal)
        assert "reason" not in request["actions"][0]
        assert "提取者看法" not in user
        return copy.deepcopy(review)
    monkeypatch.setattr(llm,"_chat_json",respond)
    assert actions.cached_source_action_projection(row)==[] and calls==[]
    actions.ensure_source_action_projection(row)
    expected=[{"seed_id":2,"source_fact":1,"text":"S2把手伸向界线","source_actor_ids":["S2"],"actors":["灿灿"]}]
    assert actions.cached_source_action_projection(row)==expected
    actions.ensure_source_action_projection(row)
    assert len(calls)==2 and row==before
    changed=copy.deepcopy(row);changed["payload"]["dialogue_seed"][1]["intent"]="改为另一个时间的动作"
    assert actions.cached_source_action_projection(changed)==[] and len(calls)==2
    changed=copy.deepcopy(row);changed["payload"]["scene_contract"]["source_role_cast"]={"S1":"灿灿","S2":"昭昭"}
    assert actions.cached_source_action_projection(changed)==[] and len(calls)==2


@pytest.mark.parametrize("mutation",["quote","seed_bool","fact_zero","fact_bool","wrong_performer","unhashable_performer","review_bool","review_identity","missing_review","duplicate_action"])
def test_unbound_excerpt_or_invalid_independent_review_never_becomes_visual_proof(monkeypatch,tmp_path,mutation):
    row,p,r=fixture_data(monkeypatch,tmp_path);context=actions._context(row)
    if mutation=="quote":p["actions"][0]["quote"]="S2已经越过界线"
    elif mutation=="seed_bool":p["actions"][0]["seed_id"]=True
    elif mutation=="fact_zero":p["actions"][0]["source_fact"]=0
    elif mutation=="fact_bool":p["actions"][0]["source_fact"]=True
    elif mutation=="wrong_performer":p["actions"][0]["performer_ids"]=["S1"]
    elif mutation=="unhashable_performer":p["actions"][0]["performer_ids"]=[{}]
    elif mutation=="review_bool":r["reviews"][0]["pass"]="true"
    elif mutation=="review_identity":r["reviews"][0]["seed_id"]=1
    elif mutation=="missing_review":r["reviews"]=[]
    elif mutation=="duplicate_action":p["actions"]*=2;r["reviews"]*=2
    with pytest.raises(llm.ModelOutputError):actions._approved(context,p,r)


def test_independent_negative_verdict_is_retained_without_action_credit(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);r["reviews"][0].update({"pass":False,"reason":"该动作只能确认被要求，不能确认本场已执行"})
    replies=iter([p,r]);monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(next(replies)))
    actions.ensure_source_action_projection(row)
    assert actions.cached_source_action_projection(row)==[]
    files=list(tmp_path.rglob("*.json"));assert len(files)==1
    assert json.loads(files[0].read_text())["review"]["reviews"][0]["pass"] is False


@pytest.mark.parametrize("mutation",["unreviewed","source_changed","ledger_stale","no_action","reported","invalid_refs"])
def test_unverified_or_ineligible_source_does_not_call_model_or_write_cache(monkeypatch,tmp_path,mutation):
    row,_,_=fixture_data(monkeypatch,tmp_path);p=row["payload"]
    if mutation=="unreviewed":p["audit"]["pass"]=False
    elif mutation=="source_changed":p["source_fact_record"]["source"]["facts"][0]["text"]="另一段原文"
    elif mutation=="ledger_stale":p["scene_contract"]["source_role_ledger"]["source_hash"]="stale"
    elif mutation=="no_action":p["dialogue_seed"][1]["material_kind"]="speech"
    elif mutation=="reported":
        record=p["source_fact_record"];record["source"]["facts"][0]["kind"]="reported_narration";record["record_hash"]=source_record._content_hash(record);p["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    elif mutation=="invalid_refs":p["dialogue_seed"][1]["source_refs"]=[False]
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:pytest.fail("ineligible input must not invoke model"))
    actions.ensure_source_action_projection(row);assert actions.cached_source_action_projection(row)==[]
    assert list(tmp_path.iterdir())==[]


def test_provider_failure_does_not_cache_fake_empty_success(monkeypatch,tmp_path):
    row,_,_=fixture_data(monkeypatch,tmp_path)
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:(_ for _ in ()).throw(RuntimeError("connection failed")))
    with pytest.raises(RuntimeError,match="connection failed"):actions.ensure_source_action_projection(row)
    assert list(tmp_path.rglob("*.json"))==[]



def test_mixed_fact_action_reaches_actual_seed_line_and_invalidates_with_changed_body(monkeypatch,tmp_path):
    from app.services.gold_story.gold_chat import source_structure as structure
    row,p,r=fixture_data(monkeypatch,tmp_path);replies=iter([p,r]);calls=[]
    def respond(*args,**kwargs):calls.append(1);return copy.deepcopy(next(replies))
    monkeypatch.setattr(llm,"_chat_json",respond)
    actions.ensure_source_action_projection(row)
    chat={"gold_source_grounded":True,"source_raw":row["payload"]["source_fact_record"]["source"]["source_story"],
        "source_role_mapping":"S1→昭昭，S2→灿灿。","dialogue":[{"speaker":"昭昭","line":"姐姐，别靠近我这边。"},{"speaker":"灿灿","line":"你管得也太宽了吧。"},{"speaker":"昭昭","line":"刚说好一人一边的呀。"}],
        "gold_source_line_plan":[{"line":i,"speaker":sp,"beat":i,"role":"content","source_seed_ids":[i]} for i,sp in enumerate(["昭昭","灿灿","昭昭"],1)]}
    before=copy.deepcopy((row,chat))
    bound=structure.prepare_source_visual_actions(chat,row);proof=structure.source_visual_action_evidence(bound)
    assert proof and proof["items"]==[{"source_fact":1,"text":"S2把手伸向界线","source_actor_ids":["S2"],"actors":["灿灿"],"line":2,"timing":"during"}]
    assert len(calls)==2 and (row,chat)==before
    bound["dialogue"][1]["line"]="改过的话。"
    assert structure.source_visual_action_evidence(bound) is None


@pytest.mark.parametrize("extract_voice,review_voice",[(False,False),(False,True),(True,False),(None,False),(False,None)])
def test_only_both_independent_pure_action_decisions_can_remove_voice(monkeypatch,tmp_path,extract_voice,review_voice):
    row,p,r=fixture_data(monkeypatch,tmp_path)
    if extract_voice is not None:p["actions"][0]["voice_required"]=extract_voice
    if review_voice is not None:r["reviews"][0]["voice_required"]=review_voice
    approved=actions._approved(actions._context(row),p,r)
    assert bool(approved[0].get("pure_action"))==(extract_voice is False and review_voice is False)
    row["payload"]["dialogue_seed"][1]["material_kind"]="speech"
    # A speaker's actual speech cannot be removed merely because both models
    # also found a visible gesture in the same unit.
    row["payload"]["dialogue_seed"][0]["material_kind"]="action"
    approved=actions._approved(actions._context(row),p,r)
    assert not approved[0].get("pure_action")


def test_independent_voice_review_does_not_receive_extractor_voice_verdict(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);p["actions"][0]["voice_required"]=False;r["reviews"][0]["voice_required"]=False;calls=[]
    def respond(system,user,**kwargs):
        data=json.loads(user);calls.append(data)
        if len(calls)==1:return copy.deepcopy(p)
        assert "voice_required" not in data["actions"][0] and "reason" not in data["actions"][0]
        return copy.deepcopy(r)
    monkeypatch.setattr(llm,"_chat_json",respond);actions.ensure_source_action_projection(row)
    assert actions.cached_source_action_projection(row)[0]["pure_action"] is True


@pytest.mark.parametrize("at_end",[False,True])
def test_pure_actions_bind_before_gap_reactions_or_after_last_without_new_voice(monkeypatch,tmp_path,at_end):
    from app.services.gold_story.gold_chat import source_structure as structure
    row,p,r=fixture_data(monkeypatch,tmp_path)
    if at_end:
        payload=row["payload"];payload["dialogue_seed"]=[payload["dialogue_seed"][0],payload["dialogue_seed"][2],payload["dialogue_seed"][1]]
        record=payload["source_fact_record"];record["source"]["facts"][0]["text"]="S1让S2离界线远一点，S1再次阻止；S2把手伸向界线。"
        record["record_hash"]=source_record._content_hash(record);payload["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
        p["actions"][0]["seed_id"]=3;r["reviews"][0]["seed_id"]=3
    p["actions"][0]["voice_required"]=False;r["reviews"][0]["voice_required"]=False
    replies=iter([p,r]);monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(next(replies)));actions.ensure_source_action_projection(row)
    chat={"gold_source_grounded":True,"source_raw":row["payload"]["source_fact_record"]["source"]["source_story"],"source_role_mapping":"原始演员映射",
        "dialogue":[{"speaker":"昭昭","line":"姐姐，别靠近我这边。"},{"speaker":"灿灿","line":"你管得也太宽了吧。"},{"speaker":"昭昭","line":"刚说好一人一边的呀。"}],
        "gold_source_line_plan":[{"line":1,"speaker":"昭昭","beat":1,"role":"content","source_seed_ids":[1]},
                                {"line":2,"speaker":"灿灿","beat":1,"role":"reaction","source_seed_ids":[]},
                                {"line":3,"speaker":"昭昭","beat":3,"role":"content","source_seed_ids":[2 if at_end else 3]}]}
    before=copy.deepcopy(chat);bound=structure.prepare_source_visual_actions(chat,row);proof=structure.source_visual_action_evidence(bound)
    assert proof and len(proof["items"])==1
    assert proof["items"][0]["line"]==(3 if at_end else 2) and proof["items"][0]["timing"]==("after" if at_end else "before")
    assert proof["items"][0]["text"]=="S2把手伸向界线"
    assert chat==before and len(bound["dialogue"])==3



def test_action_catalog_resolves_original_text_without_model_transcription(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);context=actions._context(row);p["actions"][0].pop("quote");p["actions"][0]["span_ids"]=[2]
    resolved=actions._resolve_action_excerpts(context,p)
    assert resolved["actions"][0]["quote"]=="S2把手伸向界线，"
    assert "quote" not in p["actions"][0]
    assert actions._approved(context,resolved,r)[0]["text"]=="S2把手伸向界线，"


@pytest.mark.parametrize("spans",[[0],[True],[1,3],[2,2],[99]])
def test_action_catalog_cannot_invent_or_skip_original_spans(monkeypatch,tmp_path,spans):
    row,p,_=fixture_data(monkeypatch,tmp_path);p["actions"][0].pop("quote");p["actions"][0]["span_ids"]=spans
    with pytest.raises(llm.ModelOutputError):actions._resolve_action_excerpts(actions._context(row),p)


def test_independently_rejected_wrong_excerpt_does_not_destroy_valid_other_actions(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);p["actions"][0]["quote"]="不存在的动作";r["reviews"][0]["pass"]=False
    assert actions._approved(actions._context(row),p,r)==[]



def test_implicit_subject_uses_full_fact_review_and_still_requires_actual_unit_actor(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);record=row["payload"]["source_fact_record"]
    record["source"]["facts"][0]["performer_ids"]=["S2"];record["record_hash"]=source_record._content_hash(record)
    row["payload"]["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    p["actions"][0]["quote"]="把手伸向界线"
    assert actions._approved(actions._context(row),p,r)[0]["actors"]==["灿灿"]
    record["source"]["facts"][0]["performer_ids"]=["S1","S2"];record["record_hash"]=source_record._content_hash(record)
    row["payload"]["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    assert actions._approved(actions._context(row),p,r)[0]["actors"]==["灿灿"]
    row["payload"]["dialogue_seed"][1]["speaker"]="昭昭"
    with pytest.raises(llm.ModelOutputError):actions._approved(actions._context(row),p,r)



def test_same_joint_action_referenced_by_distinct_speech_units_is_rendered_once(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);context=actions._context(row);quote=context["fact_catalog"][0]["text"]
    p={"actions":[{"seed_id":i,"source_fact":1,"quote":quote,"performer_ids":["S1","S2"],"voice_required":True} for i in [2,1]]}
    r={"reviews":[{"seed_id":i,"source_fact":1,"pass":True,"voice_required":True,"reason":"同一共同动作，原发言仍保留"} for i in [2,1]]}
    result=actions._approved(context,p,r)
    assert len(result)==1 and result[0]["seed_id"]==1
    assert result[0]["source_actor_ids"]==["S1","S2"] and not result[0].get("pure_action")


@pytest.mark.parametrize("invalid", ["actor", "spans", "quote", "empty_performer"])
def test_invalid_optional_excerpt_does_not_abort_valid_sibling_or_gain_voice_credit(monkeypatch, tmp_path, invalid):
    row,p,r=fixture_data(monkeypatch,tmp_path);before=copy.deepcopy(row)
    good=copy.deepcopy(p["actions"][0]);good["voice_required"]=False
    bad=copy.deepcopy(good);bad["seed_id"]=1
    if invalid=="actor":bad["performer_ids"]=["S2"]
    elif invalid=="spans":bad.pop("quote");bad["span_ids"]=[1,3]
    elif invalid=="quote":bad["quote"]="源中没有的动作"
    else:bad["performer_ids"]=[]
    verdict=copy.deepcopy(r);verdict["reviews"][0]["voice_required"]=False
    calls=[]
    def respond(system,user,**kwargs):
        request=json.loads(user);calls.append(request)
        if len(calls)==1:return {"actions":[bad,good]}
        assert request["actions"]==[{k:v for k,v in good.items() if k not in {"reason","voice_required"}}]
        return verdict
    monkeypatch.setattr(llm,"_chat_json",respond)
    actions.ensure_source_action_projection(row)
    approved=actions.cached_source_action_projection(row)
    assert len(approved)==1 and approved[0]["seed_id"]==2 and approved[0]["pure_action"] is True
    assert row==before and len(calls)==2
    context=actions._context(row);data=json.loads(actions._path(context).read_text())
    assert len(data["rejected_actions"])==1 and data["rejected_actions"][0]["action"]==bad
    assert list(tmp_path.rglob("*.rejected-*.json"))


def test_all_invalid_optional_actions_keep_voice_and_skip_unnecessary_review(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);p["actions"][0]["performer_ids"]=["S1"]
    calls=[]
    def respond(*a,**k):calls.append(1);assert len(calls)==1;return p
    monkeypatch.setattr(llm,"_chat_json",respond)
    actions.ensure_source_action_projection(row)
    assert actions.cached_source_action_projection(row)==[]
    data=json.loads(actions._path(actions._context(row)).read_text())
    assert data["proposal"]=={"actions":[]} and data["review"]=={"reviews":[]}
    assert data["rejected_actions"] and row["payload"]["dialogue_seed"][1]["material_kind"]=="action"



def joint_action_fixture(monkeypatch,tmp_path):
    row,_,_=fixture_data(monkeypatch,tmp_path)
    record=row["payload"]["source_fact_record"]
    record["source"]["source_story"]="两个孩子互相拥抱。"
    record["source"]["facts"][0].update(text="S1和S2互相拥抱。",kind="observed")
    record["record_hash"]=source_record._content_hash(record)
    row["payload"]["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    row["payload"]["dialogue_seed"]=[{"speaker":speaker,"intent":"和对方互相拥抱","material_kind":"action","source_refs":[1]}
                                      for speaker in ["昭昭","灿灿"]]
    proposal={"actions":[{"seed_id":i,"source_fact":1,"quote":"S1和S2互相拥抱。","performer_ids":[owner],
                           "voice_required":False,"reason":"extractor-private-reason"} for i,owner in [(1,"S1"),(2,"S2")]]}
    review={"reviews":[{"seed_id":i,"source_fact":1,"pass":True,"voice_required":False,"reason":"old-independent-verdict"} for i in [1,2]]}
    return row,proposal,review


@pytest.mark.parametrize("order",[[1,2],[2,1]])
def test_joint_pure_action_renders_once_but_each_approved_unit_keeps_voice_credit(monkeypatch,tmp_path,order):
    row,p,r=joint_action_fixture(monkeypatch,tmp_path)
    for action in p["actions"]:action["performer_ids"]=["S1","S2"]
    p["actions"]=[p["actions"][i-1] for i in order];r["reviews"]=[r["reviews"][i-1] for i in order]
    result=actions._approved(actions._context(row),p,r)
    assert len(result)==1 and result[0]["seed_id"]==1
    assert result[0]["pure_action"] is True and actions.pure_action_seed_ids(result)=={1,2}


@pytest.mark.parametrize("blocked",["extractor_voice","reviewer_voice","negative"])
def test_duplicate_unit_needs_its_own_two_pure_action_votes(monkeypatch,tmp_path,blocked):
    row,p,r=joint_action_fixture(monkeypatch,tmp_path)
    for action in p["actions"]:action["performer_ids"]=["S1","S2"]
    if blocked=="extractor_voice":p["actions"][1]["voice_required"]=True
    elif blocked=="reviewer_voice":r["reviews"][1]["voice_required"]=True
    else:r["reviews"][1]["pass"]=False
    result=actions._approved(actions._context(row),p,r)
    assert len(result)==1 and actions.pure_action_seed_ids(result)=={1}


@pytest.mark.parametrize("outcome",["approved","negative","incomplete","wrong_identity"])
def test_conflicting_joint_performers_get_one_independent_review_without_old_verdicts(monkeypatch,tmp_path,outcome):
    row,p,r=joint_action_fixture(monkeypatch,tmp_path);before=copy.deepcopy(row);calls=[]
    def respond(system,user,**kwargs):
        request=json.loads(user);calls.append(request)
        if len(calls)==1:return copy.deepcopy(p)
        if len(calls)==2:return copy.deepcopy(r)
        assert len(calls)==3
        assert "old-independent-verdict" not in user and "extractor-private-reason" not in user
        assert all(item["performer_ids"]==["S1","S2"] for item in request["actions"])
        assert all("voice_required" not in item and "reason" not in item for item in request["actions"])
        verdict=copy.deepcopy(r)
        if outcome=="negative":
            for item in verdict["reviews"]:item["pass"]=False
        elif outcome=="incomplete":verdict["reviews"].pop()
        elif outcome=="wrong_identity":verdict["reviews"][1]["seed_id"]=1
        return verdict
    monkeypatch.setattr(llm,"_chat_json",respond)
    if outcome in ["incomplete","wrong_identity"]:
        with pytest.raises(llm.ModelOutputError):actions.ensure_source_action_projection(row)
        assert not actions._path(actions._context(row)).exists()
    else:
        actions.ensure_source_action_projection(row);approved=actions.cached_source_action_projection(row)
        assert actions.pure_action_seed_ids(approved)==({1,2} if outcome=="approved" else set())
        assert len(approved)==(1 if outcome=="approved" else 0)
        actions.ensure_source_action_projection(row)
    assert len(calls)==3 and row==before
    assert list(tmp_path.rglob("*.rejected-*.json"))


def test_distinct_excerpts_with_different_actors_do_not_trigger_joint_review(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path)
    p={"actions":[{"seed_id":1,"source_fact":1,"quote":"S1让S2离界线远一点","performer_ids":["S1"],"voice_required":True},p["actions"][0]]}
    r={"reviews":[{"seed_id":1,"source_fact":1,"pass":False,"voice_required":True,"reason":"这是要求并非已做动作"},r["reviews"][0]]}
    replies=iter([p,r]);calls=[]
    def respond(*args,**kwargs):calls.append(1);return copy.deepcopy(next(replies))
    monkeypatch.setattr(llm,"_chat_json",respond)
    actions.ensure_source_action_projection(row)
    assert len(actions.cached_source_action_projection(row))==1 and len(calls)==2



@pytest.mark.parametrize("order",[[1,2],[2,1]])
def test_joint_event_cannot_remove_speech_even_when_other_reference_is_pure_action(monkeypatch,tmp_path,order):
    row,p,r=joint_action_fixture(monkeypatch,tmp_path)
    row["payload"]["dialogue_seed"][0]["material_kind"]="speech"
    for action in p["actions"]:action["performer_ids"]=["S1","S2"]
    p["actions"]=[p["actions"][i-1] for i in order];r["reviews"]=[r["reviews"][i-1] for i in order]
    result=actions._approved(actions._context(row),p,r)
    assert len(result)==1 and result[0]["seed_id"]==1 and not result[0].get("pure_action")
    assert actions.pure_action_seed_ids(result)=={2}


def write_cached_receipt(row, proposal, review):
    context = actions._context(row)
    path = actions._path(context)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": actions.VERSION, "input_hash": actions._hash(context),
            "proposal": proposal, "review": review}
    data["evidence_hash"] = actions._hash({key: data[key] for key in ("proposal", "review")})
    path.write_text(json.dumps(data, ensure_ascii=False))
    return path


@pytest.mark.parametrize("reason", [
    "追加复核：同一摘录无法分别支撑扯衣假揍和装害怕两个动作",
    "只有提议，没有本场执行证据",
    "承诺稍后执行，不代表已执行",
    "这是过去转述，不是本场动作",
])
def test_cached_denied_action_blocks_before_planning_without_model(monkeypatch, tmp_path, reason):
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.repair import GoldChatContractError
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    proposal["actions"][0]["voice_required"] = False
    review["reviews"][0].update({"pass": False, "voice_required": False, "reason": reason})
    path = write_cached_receipt(row, proposal, review)
    before = path.read_bytes(), copy.deepcopy(row)
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: pytest.fail("cached rejection must not call model"))
    monkeypatch.setattr(expand, "_build_line_plan", lambda **k: pytest.fail("must stop before line planning"))
    with pytest.raises(GoldChatContractError) as caught:
        expand._generate_perbeat_candidate(scene_contract=row["payload"]["scene_contract"],
            beat_chain=[], seed=row["payload"]["dialogue_seed"], row=row)
    assert reason in str(caught.value) and str(path) in str(caught.value)
    assert '"seed_id": 2' in str(caught.value) and '"source_fact": 1' in str(caught.value)
    assert before == (path.read_bytes(), row)


def test_cached_approved_mixed_voice_remains_content(monkeypatch, tmp_path):
    from app.services.gold_story.gold_chat import expand
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    proposal["actions"][0]["voice_required"] = True
    review["reviews"][0]["voice_required"] = True
    write_cached_receipt(row, proposal, review)
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: pytest.fail("cache read must not call model"))
    actions.check_cached_source_action_rejections(row)
    actions.ensure_source_action_projection(row)
    visual_ids = actions.pure_action_seed_ids(actions.cached_source_action_projection(row))
    assert visual_ids == set()
    contract = {**row["payload"]["scene_contract"], "characters": ["昭昭", "灿灿"]}
    beats = [{"speaker": unit["speaker"], "intent": unit["intent"]}
             for unit in row["payload"]["dialogue_seed"]]
    plan, _ = expand._source_material_skeleton(contract, beats,
        row["payload"]["dialogue_seed"], source_beats=[1, 2, 3], visual_seed_ids=visual_ids)
    assert any(slot["role"] == "content" and slot["source_seed_ids"] == [2] for slot in plan)


def test_rejection_guard_ignores_stale_cache_and_rejected_speech(monkeypatch, tmp_path):
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    review["reviews"][0].update({"pass": False, "reason": "不支持该发言"})
    row["payload"]["dialogue_seed"][1]["material_kind"] = "speech"
    row["payload"]["dialogue_seed"][0]["material_kind"] = "action"
    write_cached_receipt(row, proposal, review)
    actions.check_cached_source_action_rejections(row)
    row["payload"]["dialogue_seed"][1]["material_kind"] = "action"
    actions.check_cached_source_action_rejections(row)  # Changed seed has a different cache key.


def test_rejection_guard_rejects_tampered_receipt(monkeypatch, tmp_path):
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    path = write_cached_receipt(row, proposal, review)
    data = json.loads(path.read_text())
    data["review"]["reviews"][0]["pass"] = False
    path.write_text(json.dumps(data))
    with pytest.raises(llm.ModelOutputError, match="cached identity mismatch"):
        actions.check_cached_source_action_rejections(row)


def test_joint_first_review_passes_then_denial_blocks_fill_without_fourth_call(monkeypatch, tmp_path):
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.repair import GoldChatContractError
    row, proposal, review = joint_action_fixture(monkeypatch, tmp_path)
    calls = []
    reason = "追加复核：同一句概括不能分别证明两个具体动作"
    def respond(system, user, **kwargs):
        calls.append(json.loads(user))
        if len(calls) == 1:
            return copy.deepcopy(proposal)
        if len(calls) == 2:
            return copy.deepcopy(review)
        assert len(calls) == 3
        denied = copy.deepcopy(review)
        for verdict in denied["reviews"]:
            verdict.update({"pass": False, "voice_required": False, "reason": reason})
        return denied
    monkeypatch.setattr(llm, "_chat_json", respond)
    actions.ensure_source_action_projection(row)
    assert len(calls) == 3
    monkeypatch.setattr(expand, "_build_line_plan", lambda **k: pytest.fail("must not plan denied actions"))
    with pytest.raises(GoldChatContractError, match=reason):
        expand._generate_perbeat_candidate(scene_contract=row["payload"]["scene_contract"],
            beat_chain=[], seed=row["payload"]["dialogue_seed"], row=row)
    assert len(calls) == 3
    receipt = json.loads(actions._path(actions._context(row)).read_text())
    assert all(v["pass"] is False and v["voice_required"] is False for v in receipt["review"]["reviews"])


def test_fresh_denial_is_checked_before_planning(monkeypatch, tmp_path):
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.repair import GoldChatContractError
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    review["reviews"][0].update({"pass": False, "reason": "本次审核否决"})
    replies = iter([proposal, review])
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: copy.deepcopy(next(replies)))
    monkeypatch.setattr(expand, "_build_line_plan", lambda **k: pytest.fail("must not plan denied actions"))
    with pytest.raises(GoldChatContractError, match="本次审核否决"):
        expand._generate_perbeat_candidate(scene_contract=row["payload"]["scene_contract"],
            beat_chain=[], seed=row["payload"]["dialogue_seed"], row=row)


def test_independent_reviewer_receives_only_requested_actions_with_full_scene_context(monkeypatch, tmp_path):
    row, proposal, review = fixture_data(monkeypatch, tmp_path)
    original = copy.deepcopy(row)
    calls = []
    def respond(system, user, **kwargs):
        request = json.loads(user); calls.append(request)
        if system == actions.EXTRACT_SYSTEM:
            return copy.deepcopy(proposal)
        # This reproduces the real model behavior: review every unit presented
        # as an action, rather than silently dropping a returned negative item.
        assert len(request["seed"]) == 3
        assert request["review_scope"]["seed_ids"] == [2]
        return {"reviews": [copy.deepcopy(review["reviews"][0])
                            for unit in request["action_units"]]}
    monkeypatch.setattr(llm, "_chat_json", respond)
    actions.ensure_source_action_projection(row)
    assert len(calls) == 2
    assert [u["seed_id"] for u in calls[0]["action_units"]] == [1, 2, 3]
    assert [u["seed_id"] for u in calls[1]["action_units"]] == [2]
    assert len(actions.cached_source_action_projection(row)) == 1
    assert row == original
