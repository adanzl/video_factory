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


def test_action_catalog_resolves_original_text_without_model_transcription(monkeypatch,tmp_path):
    row,p,r=fixture_data(monkeypatch,tmp_path);context=actions._context(row);p["actions"][0].pop("quote");p["actions"][0]["span_ids"]=[2]
    resolved=actions._resolve_action_excerpts(context,p)
    assert resolved["actions"][0]["quote"]=="S2把手伸向界线，"
    assert "quote" not in p["actions"][0]
    assert actions._approved(context,resolved,r)[0]["text"]=="S2把手伸向界线，"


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


def write_cached_receipt(row, proposal, review):
    context = actions._context(row)
    path = actions._path(context)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": actions.VERSION, "input_hash": actions._hash(context),
            "proposal": proposal, "review": review}
    data["evidence_hash"] = actions._hash({key: data[key] for key in ("proposal", "review")})
    path.write_text(json.dumps(data, ensure_ascii=False))
    return path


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
