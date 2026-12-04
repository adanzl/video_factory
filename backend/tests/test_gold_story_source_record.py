import copy
import json
from pathlib import Path

import pytest

from app.services.gold_story.collect import source_record as source
from app.services.gold_story.collect.llm import ModelOutputError, SourceRejected


def sample():
    return {"has_complete_event": True, "confidence": .9, "source_type": "field",
        "infant_centered": False, "infant_centered_reason": "学龄孩子与家长的事件",
        "excluded_theme": "none", "theme_reason": "固定家庭日常",
        "source_story": "这是模型概述，不能覆盖固定事实", "reason": "原片含完整事件", "critical_uncertainties": [],
        "actors": [{"id":"S1","kind":"parent","label":"母亲"},{"id":"S2","kind":"child","label":"孩子"}],
        "facts": [{"actor_ids":["S1","S2"],"text":"S2读出S1的16分。","kind":"spoken","required":True,"evidence_time_sec":2},
                  {"actor_ids":["S1"],"text":"S1确认16分后躲进房间。","kind":"observed","required":True,"evidence_time_sec":4}],
        "closing_fact_indices":[2]}


def record():
    return {"version":source.VERSION,"model":source.source_media.MODEL,"input_video_sha256":"a"*64,
            "event_window":None,"source":sample(),"evidence":{"receipt_path":"actual-http-receipt"},"record_hash":"fixed"}


@pytest.fixture
def transport(tmp_path, monkeypatch):
    media={"prepared_path":str(tmp_path/"source.mp4"),"prepared_duration_sec":10,"original_sha256":"a"*64}
    monkeypatch.setattr(source.source_media,"prepare",lambda _d:media)
    calls=[]
    def chat(*a,**k):
        calls.append((a,k));return {**sample(),"_source_video_evidence":{"receipt_path":"actual-http-receipt"}}
    monkeypatch.setattr(source.source_media,"chat_json",chat)
    return media,calls


def test_source_cache_reuses_one_real_consumption_and_force_is_explicit(transport):
    media,calls=transport;descriptor={"source_id":"original"}
    first=source.get_record(descriptor)
    assert first==source.get_record(descriptor) and len(calls)==1
    assert first["evidence"]["receipt_path"]=="actual-http-receipt"
    source.get_record(descriptor,force=True)
    assert len(calls)==2


def test_cache_identity_does_not_accept_mutated_fact_or_wrong_video(transport):
    media,_=transport;source.get_record({})
    path=Path(media["prepared_path"]).parent/(source.VERSION+".json")
    data=json.loads(path.read_text());data["source"]["facts"][0]["text"]="孩子16分";path.write_text(json.dumps(data))
    with pytest.raises(ModelOutputError,match="identity"):source.get_record({})


@pytest.mark.parametrize("error,action,kind",[
    (SourceRejected("critical source uncertainty"),"reject",None),
    (ModelOutputError("invalid source schema"),"error","model_output"),
    (TimeoutError("provider timed out"),"error","execution")])
def test_formal_video_entry_does_not_fall_back_to_old_transcript_repair(monkeypatch,tmp_path,error,action,kind):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    cfg=Config();cfg.gold_story_transcript_dir=tmp_path;cfg.gold_story_media_workspace=tmp_path/"media"
    candidate=VideoCandidate(source="bili",source_id="BV1SOURCE001",url="",title="家庭日常",description="",
                             view_count=1,reply_count=1,keyword="")
    calls=[]
    def extract(*a,**k):calls.append(1);raise error
    monkeypatch.setattr(source,"get_record",extract)
    monkeypatch.setattr(p.llm_steps,"structurize_story",lambda **k:pytest.fail("bad source reached structure"))
    monkeypatch.setattr(p.llm_steps,"repair_transcript",lambda **k:pytest.fail("old source repair must not run"))
    monkeypatch.setattr(p.llm_steps,"extract_story_raw",lambda **k:pytest.fail("old summary extraction must not run"))
    result=p.process_candidate(candidate,config=cfg,overwrite_existing=True,existing_row={"id":1,"payload":{}})
    assert result["action"]==action and len(calls)==1
    if kind:assert result["failure_kind"]==kind and result["stage"]=="source_facts"


def test_display_and_export_use_fixed_facts_instead_of_stale_repair(tmp_path):
    from app.config import Config
    from app.services.gold_story.export_story import load_transcript_for_row,export_story_files
    cfg=Config();cfg.gold_story_transcript_dir=tmp_path/"transcripts";cfg.gold_story_transcript_dir.mkdir()
    stale=cfg.gold_story_transcript_dir/"original.repaired.txt";stale.write_text("旧的错误整理稿")
    row={"id":1,"source_id":"original","title":"来源事实","payload":{
        "source_flow_version":source.VERSION,"source_fact_record":record(),"transcript_status":"source_video_facts",
        "transcript_repaired_path":str(stale)}}
    display=load_transcript_for_row(row,config=cfg)
    assert display["has_transcript"] is True and display["has_repaired"] is False
    assert "16分" in display["transcript"] and "旧的错误" not in display["transcript"]
    assert display["transcript_repaired_path"] is None
    exported=export_story_files(source_id="original",row=row,config=cfg)
    exported_json=json.loads(Path(exported["json"]).read_text())
    assert "16分" in exported_json["transcript"] and exported_json["source_fact_record"]==record()
    assert exported_json["transcript_repaired"]==""


def test_reimport_reuses_original_selected_clip_and_original_clock(tmp_path):
    from app.config import Config
    from app.services.gold_story.collect.pipeline import _saved_clip_input
    from app.services.gold_story.collect.search import VideoCandidate
    cfg=Config();cfg.gold_story_media_workspace=tmp_path;cfg.gold_story_transcript_dir=tmp_path/"transcripts"
    video=tmp_path/"collection_index/downloads/BV1CLIP0001.mp4";video.parent.mkdir(parents=True);video.write_bytes(b"original")
    candidate=VideoCandidate(source="bili",source_id="BV1CLIP0001",url="",title="合集",description="",view_count=1,reply_count=1,keyword="")
    row={"payload":{"source_clip":{"source_id":candidate.source_id,"start_sec":82.86,"end_sec":94.78}}}
    saved=_saved_clip_input(candidate,cfg,row)
    assert saved["video_path"]==str(video)
    assert saved["event_window"]=={"start_sec":82.86,"end_sec":94.78} and saved["source_time_origin_sec"]==0
    assert saved["source_clip"]==row["payload"]["source_clip"]
    row["payload"]["source_clip"]["end_sec"]=999
    with pytest.raises(ValueError):_saved_clip_input(candidate,cfg,row)


@pytest.mark.parametrize("family_verdict", [False, None], ids=["incompatible", "missing"])
def test_reviewed_cast_still_requires_family_context_approval(monkeypatch, family_verdict):
    from app.services.gold_story.collect import llm

    scores = dict.fromkeys(("sibling_fit", "age_fit", "conflict_usable", "mapping_fit"), 0.9)
    response = {"pass": True, "reject_reasons": [], **scores}
    if family_verdict is False:
        response.update(family_context_compatible=False, family_context_reason="成人初恋不是固定父母关系")
    calls = []

    def chat(*args, **kwargs):
        calls.append(args)
        return response.copy()

    monkeypatch.setattr(llm, "_chat_json", chat)
    options = {
        "thresholds": dict.fromkeys(scores, 0.55),
        "age_only": False,
        "approved_cast": {"source_record_hash": "a" * 64, "cast": {"S1": "妈妈", "S2": "爸爸"}},
    }
    if family_verdict is None:
        with pytest.raises(llm.ModelOutputError, match="family_context_compatible"):
            llm._fact_fit_chat_json("原片表白", **options)
        assert len(calls) == 2
    else:
        result = llm._fact_fit_chat_json("原片表白", **options)
        assert len(calls) == 1
        assert result["pass"] is False and result["source_age_compatible"] is False
        assert "成人初恋" in result["reject_reasons"][0]


@pytest.mark.parametrize("primary", ["昭昭", "灿灿"])
def test_single_child_dialogue_split_keeps_source_identity_and_original_facts(primary):
    ledger=source.compile_ledger(record());before=copy.deepcopy(ledger)
    contract={"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":primary}}
    result=source.audit_payload({"dialogue_seed":[{"speaker":"昭昭","intent":"妈妈你考了多少分？"},
        {"speaker":"灿灿","intent":"16分啊。"},{"speaker":"妈妈","intent":"我进房间了。"}]},contract)
    assert [row["actor"] for row in result["candidate"]["dialogue_seed"]]==["S2","S2","S1"]
    assert result["adaptation_actors"]==[]
    assert result["child_dialogue_split"]["actor_aliases"]=={"昭昭":"S2","灿灿":"S2"}
    assert result["actor_cast"]["S2"]==["昭昭","灿灿"]
    assert ledger==before
    assert result["candidate"]["dialogue_seed"][0]["intent_or_action"]=="妈妈你考了多少分？"


def test_source_reviewed_cast_is_read_only_and_invalidated_by_source_hash():
    data=record();data["review"]={"casting":{"source_record_hash":data["record_hash"],"cast":{"S1":"妈妈","S2":"昭昭"},"notes":"原权限保留"}}
    assert source.compile_ledger(data)["source_cast_review"]["cast"]=={"S1":"妈妈","S2":"昭昭"}
    data["review"]["casting"]["source_record_hash"]="different source"
    assert source.compile_ledger(data)["source_cast_review"]=={}


def test_reviewed_cast_never_approves_new_factual_errors(monkeypatch):
    from app.services.gold_story.collect import llm
    data=record();cast={"S1":"妈妈","S2":"昭昭"}
    data["review"]={"casting":{"source_record_hash":data["record_hash"],"cast":cast,"notes":"核定来源年龄分工，候选未审批","source_age_compatible":True}}
    ledger=source.compile_ledger(data);contract={"source_grounded":True,"material_plan":True,"source_role_ledger":ledger,"source_role_cast":cast}
    calls=[]
    def chat(system,user,**kwargs):
        calls.append(system)
        if len(calls)==1:
            return {"family_context_compatible": True, "pass":True,"sibling_fit":.9,"age_fit":.9,"conflict_usable":.9,"mapping_fit":.9,"reject_reasons":[]}
        return {"core_event_supported":False,"core_event_reason":"把妈妈16分改成昭昭16分", "repair_scope":"seed", "missing_source_facts":[],
            "unsupported_output_facts":[{"output_path":"candidate.dialogue_seed[0]","difference":"成绩所有人改变"}]}
    monkeypatch.setattr(llm,"_chat_json",chat);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    result=llm.audit_story_fit(video_title="成绩",title="成绩",story_raw=source.story_text(data),conflict_core="成绩",
        mechanism="M1",structure_type="A",speaker_map_note="固定分工",dialogue_seed=[{"speaker":"昭昭","intent":"我考了16分"}],beat=[],scene_contract=contract)
    assert len(calls)==2 and result["pass"] is False and result["core_event_supported"] is False
    assert result["age_check_basis"]["kind"]=="source_reviewed_cast" and result["core_event_issues"]


def test_formal_source_seed_uses_fact_material_protocol_and_preserves_action_type(monkeypatch):
    from app.services.gold_story.collect import llm
    ledger=source.compile_ledger(record())
    rows=[{"speaker":"昭昭","intent":"妈妈，原来你考了16分。","material_kind":"speech","source_refs":[1]},
          {"speaker":"灿灿","intent":"我知道了，是16分。","material_kind":"speech","source_refs":[1]},
          {"speaker":"妈妈","intent":"对，确认是16分。","material_kind":"speech","source_refs":[2]},
          {"speaker":"妈妈","intent":"躲进房间","material_kind":"action","source_refs":[2]}]
    contract={"material_plan":False,"source_grounded":True,"source_role_ledger":ledger,
              "source_role_cast":{"S1":"妈妈","S2":"昭昭"},"characters":["妈妈","昭昭","灿灿"],
              "beat_chain":[{**row,"min_turns":1} for row in rows],"closing_intent":"妈妈躲进房间","mom_lines_max":2}
    calls=[]
    def chat(system,user,**kwargs):
        calls.append(system)
        assert system==llm._source_seed_system(contract)
        assert system.startswith(llm._assigned_source_seed_system())
        assert "【既定两孩分工】" in system
        return {"dialogue_seed":copy.deepcopy(rows),"dialogue_confidence":.9}
    monkeypatch.setattr(llm,"_chat_json",chat);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    result=llm.build_dialogue_seed(story_raw=source.story_text(record()),h3={},scene_contract=contract)
    assert len(calls)==1 and len(result["dialogue_seed"])==len(rows)
    assert [r["intent"] for r in result["dialogue_seed"]]==[r["intent"] for r in rows]
    assert result["dialogue_seed"][-1]["material_kind"]=="action"
    assert {r["speaker"] for r in result["dialogue_seed"]}>={"昭昭","灿灿"}


def test_invalid_closing_indices_identify_actual_fact_range():
    data=sample();data["closing_fact_indices"]=[999]
    with pytest.raises(ModelOutputError,match=r"closing_fact_indices=\[999\].*1-based indices within facts"):
        source.validate(data,10)


def test_source_record_retry_carries_bad_field_and_rechecks_same_source_without_coercion(monkeypatch,tmp_path):
    calls=[];bad=sample();bad["facts"][0]["kind"]="spoken|observed"
    monkeypatch.setattr(source.source_media,"prepare",lambda d:{"prepared_path":str(tmp_path/"prepared.mp4"),
        "original_sha256":"a"*64,"prepared_duration_sec":10})
    def respond(system,user,**kwargs):
        calls.append((system,user,kwargs))
        result=copy.deepcopy(bad if len(calls)==1 else sample());result["_source_video_evidence"]={"receipt_path":"receipt.json"}
        return result
    monkeypatch.setattr(source.source_media,"chat_json",respond)
    descriptor={"source_id":"same_original","event_window":None}
    record=source.get_record(descriptor)
    assert len(calls)==2 and "facts[1]" in calls[1][1] and "choose exactly one" in calls[1][1]
    assert calls[0][2]["descriptor"]==calls[1][2]["descriptor"]==descriptor
    assert record["source"]["facts"]==sample()["facts"]
    assert bad["facts"][0]["kind"]=="spoken|observed"
    assert record["record_hash"]==source._content_hash(record)


def execution_fixture():
    data = record()
    contract = {"source_grounded": True, "material_plan": False,
        "source_role_ledger": source.compile_ledger(data), "source_role_cast": {"S1": "妈妈", "S2": "昭昭"},
        "mom_lines_max": 4, "closing_intent": "妈妈离开", "conflict": "原有冲突",
        "beat_chain": [{"beat": 1, "speaker": "昭昭", "intent": "旧的合并发言计划", "min_turns": 2}]}
    seed = [{"speaker": "昭昭", "intent": "我做错了", "source_refs": [1], "addressee": "妈妈"},
            {"speaker": "灿灿", "intent": "妈妈得了16分", "source_refs": [1], "addressee": "妈妈"},
            {"speaker": "妈妈", "intent": "走进房间", "material_kind": "action", "source_refs": [2]}]
    return contract, seed


def test_execution_plan_cannot_reorder_or_hide_closing_action():
    contract, seed = execution_fixture()
    aligned, _ = source.align_execution_plan(contract, seed)
    aligned['beat_chain'].pop()
    with pytest.raises(ModelOutputError): source.validate_execution_plan(aligned, seed)
    aligned, _ = source.align_execution_plan(contract, seed)
    aligned['beat_chain'].reverse()
    with pytest.raises(ModelOutputError): source.validate_execution_plan(aligned, seed)


def test_stale_execution_plan_is_rejected_before_any_model_audit(monkeypatch):
    from app.services.gold_story.collect import llm
    contract, seed = execution_fixture()
    aligned, _ = source.align_execution_plan(contract, seed)
    changed = copy.deepcopy(seed)
    changed[0]['speaker'] = '灿灿'
    monkeypatch.setattr(llm, '_chat_json', lambda *a, **k: pytest.fail('stale execution must not call model'))
    with pytest.raises(ModelOutputError, match='differs from actual seed'):
        llm.audit_story_fit(video_title='source', title='source', story_raw='原片完整内容', conflict_core='',
            mechanism='M1', structure_type='G', speaker_map_note='', dialogue_seed=changed, beat=[], scene_contract=aligned)


@pytest.mark.parametrize('data', [None, {}, {'version': source.VERSION, 'record_hash': 'wrong'}])
def test_chat_source_text_never_falls_back_for_claimed_but_invalid_canonical_source(data):
    from app.services.gold_story.gold_chat.status import gold_chat_source_text
    with pytest.raises(ModelOutputError, match='不能回退旧摘要'):
        gold_chat_source_text({'story_raw': '旧摘要不能救场', 'payload': {'source_flow_version': source.VERSION, 'source_fact_record': data}})


def test_preparing_review_rebinds_stale_source_and_invalidates_old_pass(monkeypatch):
    from app.services.gold_story.gold_chat import source_structure as structure
    data = record()
    data['record_hash'] = source._content_hash(data)
    row = {'story_raw': '旧摘要', 'payload': {'source_fact_record': data, 'audit': {'pass': True}}}
    chat = {'gold_source_grounded': True, 'source_raw': '旧摘要',
        'dialogue': [{'speaker': '昭昭', 'line': '妈妈的成绩是十六分。'}],
        'gold_source_line_plan': [{'line': 1, 'role': 'content', 'speaker': '昭昭', 'source_seed_ids': [1]}],
        'quality': {'semantic_pass': True, 'reviewed_content_hash': 'old', 'semantic_reviewed_at': 'old'}}
    before = copy.deepcopy(chat)
    monkeypatch.setattr(structure, 'verified_source_role_mapping', lambda r: None)
    monkeypatch.setattr(structure, 'prepare_source_visual_actions', lambda c, r: c)
    seen = []
    def review(candidate, record):
        seen.append(candidate['source_raw'])
        return candidate
    monkeypatch.setattr(structure, 'ensure_source_structure_review', review)
    actual = structure.prepare_source_structure_review(chat, row)
    assert actual['source_raw'] == source.story_text(data)
    assert actual['quality']['semantic_pass'] is None and actual['quality']['semantic_pending'] is True
    assert actual['quality']['humor_pending'] is True and 'reviewed_content_hash' not in actual['quality']
    assert seen == [source.story_text(data)]
    assert chat == before


@pytest.mark.parametrize('kind', ['spoken', 'allegation', 'denial'])
def test_new_required_voice_cannot_be_saved_without_declared_source_actor(transport, monkeypatch, kind):
    media, calls = transport
    def chat(*args, **kwargs):
        calls.append((args, kwargs))
        data = sample()
        data['facts'][0].update(actor_ids=[], performer_ids=[], kind=kind,
            text='画外声音要求S1和S2一起摆姿势。')
        if len(calls) == 2:
            data['actors'].append({'id': 'S3', 'kind': 'unknown', 'label': '提出要求的声音'})
            data['facts'][0].update(actor_ids=['S3', 'S1', 'S2'], performer_ids=['S3'],
                text='S3要求S1和S2一起摆姿势。')
        return {**data, '_source_video_evidence': {'receipt_path': 'same-original'}}
    monkeypatch.setattr(source.source_media, 'chat_json', chat)
    result = source.get_record({'source_id': 'fixed-original'})
    assert len(calls) == 2 and result['source']['facts'][0]['performer_ids'] == ['S3']
    assert all(call[1]['descriptor']['source_id'] == 'fixed-original' for call in calls)
    assert 'has no declared speaker' in calls[1][0][1]
    cached = json.loads((Path(media['prepared_path']).parent / (source.VERSION + '.json')).read_text())
    assert cached['source']['actors'][-1]['id'] == 'S3'


def test_infant_original_cannot_bypass_selection_with_authorized_adaptation():
    data = record()
    data["source"].update(infant_centered=True, infant_centered_reason="婴儿的表情构成整件事")
    with pytest.raises(SourceRejected, match="source_infant_centered"):
        source.execution_source_record({"payload": {"source_fact_record": data,
            "gold_chat_adaptation": {"pipeline_preparation": {"execution_source_record": record()}}}})


def test_collection_skips_infant_subject_before_mapping_or_extra_models(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.collect import pipeline
    from app.services.gold_story.collect.search import VideoCandidate
    cfg = Config()
    cfg.gold_story_transcript_dir = tmp_path
    data = record()
    data["source"].update(infant_centered=True, infant_centered_reason="婴儿向妈妈笑又转头")
    monkeypatch.setattr(pipeline, "_existing_source", lambda *args: False)
    monkeypatch.setattr(pipeline, "automatic_candidate_reject_reason", lambda *args: None)
    monkeypatch.setattr(source, "get_record", lambda *args, **kwargs: data)
    def unexpected(*args, **kwargs):
        pytest.fail("infant subject reached downstream mapping/model/database work")
    monkeypatch.setattr(pipeline.llm_steps, "structurize_story", unexpected)
    monkeypatch.setattr(pipeline.repo_gold_story, "find_near_duplicate", unexpected)
    candidate = VideoCandidate(source="bili", source_id="BV1INFANT001", url="", title="妈妈和孩子互动",
        description="", view_count=200000, reply_count=100, keyword="亲子", duration_sec=30)
    result = pipeline.process_candidate(candidate, config=cfg)
    assert result["action"] == "reject"
    assert "source_infant_centered" in result["reason"]
    assert result["source_fact_record"] is data
    assert [entry["stage"] for entry in result["collection_stage_records"]] == ["source_facts"]
    assert result.get("retryable") is not True


@pytest.mark.parametrize("theme", ["pregnancy", "adult_romance", "adult_accident_rescue", "bullying_extortion", "family_background_mismatch", "non_home_scene"])
def test_excluded_source_themes_cannot_be_cast_into_fixed_family(theme):
    data = record();data["source"].update(excluded_theme=theme, theme_reason="原事件依赖不适配主题")
    source.validate(data["source"],10)
    with pytest.raises(SourceRejected, match="source_theme_inapplicable"):
        source.compile_ledger(data)
    with pytest.raises(SourceRejected, match="source_theme_inapplicable"):
        source.execution_source_record({"payload":{"source_fact_record":data}})
