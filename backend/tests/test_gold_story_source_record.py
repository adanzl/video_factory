import copy
import json
from pathlib import Path

import pytest

from app.services.gold_story.collect import source_record as source
from app.services.gold_story.collect import source_roles
from app.services.gold_story.collect.llm import ModelOutputError, ModelOutputTruncated, SourceRejected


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


@pytest.mark.parametrize("mutation",[
    lambda d:d.pop("critical_uncertainties"),lambda d:d.update(confidence=True),
    lambda d:d["actors"].append(copy.deepcopy(d["actors"][0])),
    lambda d:d["facts"][0].update(actor_ids=["S9"]),lambda d:d["facts"][0].update(evidence_time_sec=99),
    lambda d:d.update(closing_fact_indices=[]),lambda d:d["facts"][0].update(required="true"),
])
def test_source_protocol_requires_real_identity_and_explicit_fields(mutation):
    data=sample();mutation(data)
    with pytest.raises(ModelOutputError):source.validate(data,10)


def test_protocol_repair_is_local_once_without_changing_source(transport,monkeypatch):
    _,calls=transport
    def chat(*a,**kw):
        calls.append((a,kw));return {**(sample() if len(calls)>1 else {}),"_source_video_evidence":{}}
    monkeypatch.setattr(source.source_media,"chat_json",chat)
    source.get_record({"source_id":"unchanged"})
    assert len(calls)==2 and all(call[1]["descriptor"]["source_id"]=="unchanged" for call in calls)
    assert "协议校验失败" in calls[1][0][1]


@pytest.mark.parametrize("error",[ModelOutputTruncated("cut"),TimeoutError("network")])
def test_network_and_truncation_do_not_trigger_format_replay(transport,monkeypatch,error):
    _,calls=transport
    def chat(*a,**k):calls.append(1);raise error
    monkeypatch.setattr(source.source_media,"chat_json",chat)
    with pytest.raises(type(error)):source.get_record({})
    assert len(calls)==1


@pytest.mark.parametrize("field,value",[("has_complete_event",False),("confidence",.1),("critical_uncertainties",["归属不清"])])
def test_unusable_source_is_content_rejection_and_preserves_reason(field,value):
    data=record();data["source"][field]=value
    with pytest.raises(SourceRejected):source.require_usable(data)


def test_fact_compiler_preserves_owner_without_forcing_reporter_and_does_not_use_summary():
    data=record();ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2"]
    assert ledger["required_source_lines"]==[1,2] and ledger["closing_turn_ids"]==[2]
    assert ledger["turns"][0]["role"]=="unknown" and ledger["turns"][0]["fact_actor_ids"]==["S1","S2"]
    assert "16分" in source.story_text(data) and "模型概述" not in source.format_source(data)
    cast=source_roles.validate_cast({"S1":"妈妈","S2":"昭昭"},ledger)
    seed=[{"speaker":"昭昭","intent":"妈妈你16分","source_refs":[1]},
          {"speaker":"妈妈","intent":"我躲进房间","source_refs":[2]}]
    assert source_roles.binding_errors(seed,ledger,{"source_role_cast":cast})==[]
    with pytest.raises(ModelOutputError):source_roles.validate_cast({"S1":"昭昭","S2":"妈妈"},ledger)
    with pytest.raises(ModelOutputError):source_roles.validate_cast({"S1":"妈妈"},ledger)


def test_reviewed_correction_is_shared_and_retains_original_proposal(transport):
    media,calls=transport;media["original_file_duration_sec"]=5
    original=source.get_record({});corrected=copy.deepcopy(original["source"])
    corrected["facts"][0]["text"]="孩子读出母亲的16分，成绩不属于孩子。"
    reviewed=source.save_reviewed({},original,corrected,
        observations=[{"original_time_sec":2,"observation":"母亲持成绩单说我得十六分"}])
    assert source.get_record({})==reviewed and len(calls)==1
    assert reviewed["review"]["base_record_hash"]==original["record_hash"]
    proposal=json.loads((Path(media["prepared_path"]).parent/(source.VERSION+".json")).read_text())
    assert proposal==original
    with pytest.raises(ValueError):source.save_reviewed({},original,corrected,observations=[])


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


def test_comparator_uses_same_source_ids_without_reassigning_fact_owner():
    ledger=source.compile_ledger(record())
    contract={"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"昭昭"}}
    payload={"transcript":"not a second source", "story_raw":"not a second source",
             "dialogue_seed":[{"speaker":"昭昭","intent":"妈妈得16分","source_refs":[1]}],"scene_contract":contract}
    canonical=source.audit_payload(payload,contract)
    assert canonical["candidate"]["dialogue_seed"][0]=={"actor":"S2","target_actor":"昭昭","intent_or_action":"妈妈得16分","source_refs":[1]}
    assert canonical["source_facts"][0]["text"]=="S2读出S1的16分。"
    assert "story_raw" not in canonical["candidate"] and "transcript" not in canonical["candidate"]
    assert "source_role_ledger" not in canonical["candidate"]["scene_contract"]
    assert payload["dialogue_seed"][0]["speaker"]=="昭昭"


def test_fact_paraphrase_has_no_second_citation_coverage_gate():
    ledger=source.compile_ledger(record())
    seed=[{"speaker":"昭昭","intent":"妈妈你16分"},{"speaker":"妈妈","intent":"没通过考试，哭着进屋"}]
    assert source_roles.binding_errors(seed,ledger,{})==[]
    # This only removes the duplicate citation gate. Source cast and final semantic audit remain mandatory.
    with pytest.raises(ModelOutputError):source_roles.validate_cast({},ledger)


def test_fixed_kinship_address_is_canonicalized_to_existing_source_actor():
    ledger=source.compile_ledger(record())
    contract={"source_role_ledger":ledger,"source_role_cast":{"S1":"灿灿","S2":"昭昭"}}
    value=source.audit_payload({"dialogue_seed":[{"speaker":"昭昭","intent":"姐姐给我"}]},contract)
    assert value["candidate"]["dialogue_seed"][0]=={"actor":"S2","target_actor":"昭昭","intent_or_action":"姐姐给我"}
    assert value["actor_aliases"]["姐姐"]=="S1"


@pytest.mark.parametrize("paths,expected",[
    (["candidate.dialogue_seed[2]"],"seed"),
    (["candidate.scene_contract.conflict"],"contract"),
    (["candidate.scene_contract.conflict","candidate.beat[1]"],"structure"),
    (["title"],"structure"),([""],"structure"),
])
def test_repair_scope_uses_earliest_actual_output_not_model_prose(paths,expected):
    assert source.repair_scope({"unsupported_output_facts":[{"output_path":p,"difference":"wrong owner"} for p in paths]})==expected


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


@pytest.mark.parametrize("kinds",[["parent"]*3,["child"]*3,["unknown"]*5])
def test_impossible_fixed_cast_is_content_unavailable_before_generation(kinds):
    data=record();data["source"]["actors"]=[{"id":f"S{i}","kind":kind,"label":"关键角色"} for i,kind in enumerate(kinds,1)]
    for fact in data["source"]["facts"]:fact["actor_ids"]=[f"S{i}" for i in range(1,len(kinds)+1)]
    with pytest.raises(SourceRejected,match="source_cast_capacity_unavailable"):source.compile_ledger(data)


def test_ordinary_agreement_is_not_rebound_to_a_secret_holder():
    value={"facts":[],"source_role_ledger":{"turns":[{"id":1,"quote":"母亲答应给孩子买零食"}]},
           "dialogue_seed":[{"speaker":"妈妈","intent":"行，给你买","speech_act":"admit",
                             "claim_role":"secret_holder","fact_ref":"F1","source_refs":[1]}]}
    cleaned=source.without_legacy_attribution(value)
    assert cleaned["dialogue_seed"]==[{"speaker":"妈妈","intent":"行，给你买","source_refs":[1]}]
    assert cleaned["source_role_ledger"]==value["source_role_ledger"]
    assert value["dialogue_seed"][0]["speech_act"]=="admit"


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


def test_core_format_retry_is_local_and_preserves_semantic_rejection(monkeypatch):
    from app.services.gold_story.collect import llm
    calls=[]
    valid={"core_event_supported":False,"core_event_reason":"主体错误","missing_source_facts":[],
           "unsupported_output_facts":[{"output_path":"candidate.dialogue_seed[0]","difference":"合并主体"}]}
    def chat(system,user,**kw):calls.append(user);return {} if len(calls)==1 else valid
    monkeypatch.setattr(llm,"_chat_json",chat)
    result=llm._core_chat_json("rules","same source and draft")
    assert result==valid and len(calls)==2 and calls[1].startswith(calls[0])


def test_core_transport_failure_does_not_become_format_retry(monkeypatch):
    from app.services.gold_story.collect import llm
    calls=[]
    def chat(*a,**k):calls.append(1);raise TimeoutError("provider timeout")
    monkeypatch.setattr(llm,"_chat_json",chat)
    with pytest.raises(TimeoutError):llm._core_chat_json("rules","source")
    assert len(calls)==1


@pytest.mark.parametrize("model",[None,"","qwen3.8-max"])
def test_fact_text_route_does_not_silently_fall_back_to_another_model(monkeypatch,model):
    from types import SimpleNamespace
    from app.services.gold_story.collect import llm
    monkeypatch.setattr(llm,"get_settings",lambda:SimpleNamespace(deepseek_model=model, gold_story_transcript_repair_model="qwen3.8-max"))
    with pytest.raises(ModelOutputError) as caught:llm._fact_text_model()
    assert caught.value.retryable is False


def test_additional_witness_has_explicit_adaptation_identity_without_source_evidence():
    data=record();data["source"]["actors"][1]["kind"]="adult_other"
    ledger=source.compile_ledger(data);contract={"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"爸爸"}}
    result=source.audit_payload({"dialogue_seed":[{"speaker":"爸爸","intent":"确认原有事实"},
                   {"speaker":"昭昭","intent":"哈哈哈","source_origin":"synthetic"}]},contract)
    assert result["candidate"]["dialogue_seed"][1]["actor"]=="W1"
    assert result["adaptation_actors"][0]["source_origin"]=="synthetic"
    assert set(result["source_actors"])=={"S1","S2"}
    assert all("W1" not in row["actor_ids"] for row in result["source_facts"])


def test_collection_coarse_text_uses_the_same_configured_qwen_route(monkeypatch):
    from app.services.gold_story.collect import llm
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"qwen-test")
    calls=[]
    def chat(*a,**kw):calls.append(kw);return {"clips":[{"start_index":1,"end_index":2,"reason":"完整事件"}]}
    monkeypatch.setattr(llm,"_chat_json",chat)
    clips=llm.select_collection_clips([{"start":0,"end":1,"text":"问话"},{"start":1,"end":2,"text":"回应"}],duration_sec=3)
    assert calls==[{"model":"qwen-test"}] and clips[0]["start_sec"]==0


def test_adjacent_index_context_never_becomes_generation_source():
    data=record();data["evidence"]["source_clip"]={"localization":{"index_context":[{"text":"邻接另一个独立故事"}]}}
    ledger=source.compile_ledger(data)
    assert "邻接另一个独立故事" not in json.dumps(ledger,ensure_ascii=False)
    assert "邻接另一个独立故事" not in source.format_source(data)
    assert data["evidence"]["source_clip"]["localization"]["index_context"]


@pytest.mark.parametrize("bad_record", [None, {}, {"source": {"has_complete_event": False, "reason": "无完整事件"}},
                                      {"source": {**sample(), "confidence": .1}}])
def test_failed_source_display_and_export_never_fall_back_to_old_asr(tmp_path, bad_record):
    from app.config import Config
    from app.services.gold_story.export_story import load_transcript_for_row, export_story_files
    cfg = Config(); cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    cfg.gold_story_transcript_dir.mkdir()
    (cfg.gold_story_transcript_dir / "original.txt").write_text("旧ASR不能成为新事实")
    (cfg.gold_story_transcript_dir / "original.repaired.txt").write_text("旧错误修复稿")
    row = {"id": 1, "source_id": "original", "payload": {
        "source_flow_version": source.VERSION, "source_fact_record": bad_record}}
    display = load_transcript_for_row(row, config=cfg)
    assert display["transcript"] == "" and display["transcript_raw"]
    exported = export_story_files(source_id="original", row=row, config=cfg)
    data = json.loads(Path(exported["json"]).read_text())
    assert data["transcript"] == "" and data["transcript_raw"]
    assert data["source_fact_record"] == bad_record


@pytest.mark.parametrize("timestamp", [None, 900, -1, "01:30"])
def test_unreliable_optional_time_does_not_reextract_or_change_source_facts(transport, monkeypatch, timestamp):
    media, calls = transport
    data = sample(); data["facts"][0]["evidence_time_sec"] = timestamp
    expected_fact = data["facts"][0]["text"]
    def chat(*a, **k):
        calls.append(1)
        return {**copy.deepcopy(data), "_source_video_evidence": {"receipt_path": "actual-receipt"}}
    monkeypatch.setattr(source.source_media, "chat_json", chat)
    result = source.get_record({})
    fact = result["source"]["facts"][0]
    assert len(calls) == 1
    assert fact["text"] == expected_fact and fact["actor_ids"] == data["facts"][0]["actor_ids"]
    assert fact["evidence_time_sec"] is None and fact["evidence_time_status"] == "unverified"
    assert fact["evidence_time_reported"] == timestamp
    assert source.get_record({}) == result and len(calls) == 1


def test_fact_age_review_uses_actual_parent_cast_and_bounded_visible_json(monkeypatch):
    from app.services.gold_story.collect import llm
    ledger = source.compile_ledger(record())
    contract = {"source_grounded": True, "source_role_ledger": ledger,
                "source_role_cast": {"S1": "妈妈", "S2": "昭昭"}}
    calls = []
    def chat(system, user, **kwargs):
        calls.append((system, user, kwargs))
        if "core_event_supported" in system and "独立的改编事实审核员" in system:
            return {"missing_source_facts": [], "unsupported_output_facts": [],
                    "core_event_supported": True, "core_event_reason": "主体一致", "repair_scope": "seed"}
        return {"family_context_compatible": True, "pass": True, "source_age_compatible": True, "mapped_roles_age_compatible": True,
                "source_age_evidence_index": 1, "mapped_age_evidence_index": 1,
                "age_reason": "考试仍由成年妈妈承担，昭昭只报告分数", "sibling_fit": .9,
                "age_fit": .9, "conflict_usable": .9, "mapping_fit": .9, "reject_reasons": []}
    monkeypatch.setattr(llm, "_chat_json", chat)
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "qwen-test")
    result = llm.audit_story_fit(video_title="家庭成绩", title="榜样", story_raw=source.story_text(record()),
        conflict_core="妈妈考试", mechanism="M1", structure_type="A", speaker_map_note="妈妈仍为家长",
        dialogue_seed=[{"speaker": "妈妈", "intent": "我考了16分。"}], beat=[],
        scene_contract=contract, age_only=True)
    assert result["source_age_compatible"] and result["mapped_roles_age_compatible"]
    assert calls[0][2]["thinking_enabled"] is False and calls[0][2]["max_tokens"] == 4096
    assert '父母为成年人' in calls[0][1] and '"S1"' in calls[0][1] and '"妈妈"' in calls[0][1]


@pytest.mark.parametrize("index", [0, 999, "1", None, [1]])
def test_age_citation_is_optional_but_negative_semantic_decision_still_rejects(monkeypatch, index):
    from app.services.gold_story.collect import llm
    contract = {"source_grounded": True, "source_role_ledger": source.compile_ledger(record()),
                "source_role_cast": {"S1": "妈妈", "S2": "昭昭"}}
    decision = {"family_context_compatible": True, "pass": False, "source_age_compatible": False, "mapped_roles_age_compatible": False,
                "source_age_evidence_index": index, "mapped_age_evidence_index": index,
                "age_reason": "儿童承担成人资格行为", "sibling_fit": .2, "age_fit": .2,
                "conflict_usable": .9, "mapping_fit": .2, "reject_reasons": ["不适龄"],
                "core_event_supported": False, "core_event_reason": "原成人行为被交给儿童"}
    calls = []
    def chat(*a, **k): calls.append(1); return decision
    monkeypatch.setattr(llm, "_chat_json", chat)
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "qwen-test")
    result = llm.audit_story_fit(video_title="家庭", title="错误身份", story_raw=source.story_text(record()),
        conflict_core="权限", mechanism="M1", structure_type="A", speaker_map_note="",
        dialogue_seed=[{"speaker": "昭昭", "intent": "我独自考驾照。"}], beat=[], scene_contract=contract)
    assert len(calls) == 1 and result["pass"] is False
    assert result["source_age_compatible"] is False and result["mapped_roles_age_compatible"] is False
    assert result["source_age_evidence"] == result["mapped_age_evidence"] == ""
    assert result["age_evidence_diagnostics"]["source_age_evidence"] == {
        "status": "unverified", "reported_index": index, "reported_quote": None}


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


def test_two_source_children_keep_distinct_owners_in_audit():
    data=record();data["source"]["actors"].append({"id":"S3","kind":"child","label":"另一个孩子"})
    ledger=source.compile_ledger(data);contract={"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"昭昭","S3":"灿灿"}}
    result=source.audit_payload({"dialogue_seed":[{"speaker":"昭昭","intent":"我先来"},{"speaker":"灿灿","intent":"我拒绝"}]},contract)
    assert result["child_dialogue_split"]=={}
    assert [row["actor"] for row in result["candidate"]["dialogue_seed"]]==["S2","S3"]


@pytest.mark.parametrize("case", ["no_parent","second_actor_already_cast","legacy"])
def test_child_dialogue_split_never_merges_another_owner_or_changes_legacy(case):
    ledger=source.compile_ledger(record());cast={"S1":"妈妈","S2":"昭昭"}
    if case=="no_parent":ledger["roles"]["S1"]["kind"]="adult_other";cast["S1"]="灿灿"
    elif case=="second_actor_already_cast":ledger["roles"]["S3"]={"kind":"adult_other"};cast["S3"]="灿灿"
    else:ledger["source_actor_registry"]=False
    assert source.child_dialogue_aliases(ledger,cast)=={}


def test_single_child_material_has_no_ghost_shared_cast():
    ledger=source.compile_ledger(record())
    result=source.audit_payload({"dialogue_seed":[{"speaker":"昭昭","intent":"妈妈多少分"}]},
        {"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"昭昭"}})
    assert result["child_dialogue_split"]=={}
    assert result["actor_cast"]["S2"]=="昭昭" and "灿灿" not in result["actor_aliases"]


def test_three_material_seed_units_are_preserved_without_beat_fallback(monkeypatch):
    from app.services.gold_story.collect import llm
    ledger=source.compile_ledger(record())
    rows=[{"speaker":"昭昭","intent":"妈妈，原来你考了16分。","source_refs":[1]},
          {"speaker":"妈妈","intent":"对，是16分。","source_refs":[2]},
          {"speaker":"妈妈","intent":"躲进房间","material_kind":"action","source_refs":[2]}]
    contract={"material_plan":True,"source_grounded":True,"source_role_ledger":ledger,
        "source_role_cast":{"S1":"妈妈","S2":"昭昭"},"characters":["妈妈","昭昭"],
        "beat_chain":[{**row,"min_turns":1} for row in rows],"closing_intent":"妈妈躲进房间","mom_lines_max":0}
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:{"dialogue_seed":copy.deepcopy(rows),"dialogue_confidence":.9})
    monkeypatch.setattr(llm,"seed_from_beat_chain",lambda *a,**k:pytest.fail("不能用拍意图替换真实短素材"))
    result=llm.build_dialogue_seed(story_raw=source.story_text(record()),h3={},scene_contract=contract)
    assert [(r["speaker"],r["intent"]) for r in result["dialogue_seed"]]==[(r["speaker"],r["intent"]) for r in rows]


def test_only_active_human_performers_require_cast_and_legacy_remains_conservative():
    data=record();data["source"]["actors"] += [
        {"id":"S3","kind":"unknown","label":"鳖","entity_type":"animal"},
        {"id":"S4","kind":"parent","label":"仅提及的奶奶","participation":"mentioned"}]
    for fact in data["source"]["facts"]:
        fact["actor_ids"] += ["S3","S4"]
        fact["performer_ids"]=["S1"]
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1"]
    assert ledger["turns"][0]["fact_actor_ids"]==["S1","S2","S3","S4"]
    assert source_roles.validate_cast({"S1":"妈妈"},ledger)=={"S1":"妈妈"}
    with pytest.raises(source_roles.SourceCastMappingError):
        source_roles.validate_cast({"S1":"妈妈","S3":"昭昭"},ledger)
    assert source.compile_ledger(record())["required_source_actor_ids"]==["S1","S2"]


def test_shared_source_child_retains_distinct_target_speaker_and_listener():
    ledger=source.compile_ledger(record())
    value=source.audit_payload({"dialogue_seed":[{"speaker":"昭昭","addressee":"灿灿","intent":"包被妈妈拿走了"},
        {"speaker":"灿灿","addressee":"妈妈","intent":"给你拜年"}]},
        {"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"灿灿"}})
    row=value["candidate"]["dialogue_seed"][0]
    assert row["actor"]==row["addressee"]=="S2"
    assert row["target_actor"]=="昭昭" and row["target_addressee"]=="灿灿"


@pytest.mark.parametrize("performers",[["S999"],"S1",[True]])
def test_source_performer_ids_must_reference_fact_entities(performers):
    data=sample();data["facts"][0]["performer_ids"]=performers
    with pytest.raises(ModelOutputError,match="performer_ids"):
        source.validate(data,10)


def test_single_functional_child_can_share_dialogue_without_merging_other_source_roles():
    ledger=source.compile_ledger(record());ledger["roles"]["S2"]["kind"]="unknown"
    assert source.child_dialogue_aliases(ledger,{"S1":"妈妈","S2":"昭昭"})=={"昭昭":"S2","灿灿":"S2"}
    ledger["roles"]["S3"]={"kind":"unknown"}
    assert source.child_dialogue_aliases(ledger,{"S1":"妈妈","S2":"昭昭","S3":"灿灿"})=={}


def test_content_review_labels_require_matching_source_audit_and_actual_candidate():
    from app.services.gold_story.review_outcome import audit_signature, candidate_signature, review_outcome, current_content_review
    payload={"audit":{"pass":False,"reject_reasons":["source_cast_capacity_unavailable"]},
        "source_fact_record":{"record_hash":"original"},"dialogue_seed":[{"speaker":"昭昭","intent":"原话"}]}
    payload["content_review"]={"final_group":"insufficient_to_decide_source","source_record_hash":"original",
        "audit_signature":audit_signature(payload),"candidate_signature":candidate_signature(payload)}
    assert review_outcome(payload)=={"kind":"source_review_pending","label":"来源待复核"}
    for change in [lambda p:p["audit"].update(reject_reasons=["new audit"]),
        lambda p:p["source_fact_record"].update(record_hash="new"),
        lambda p:p["dialogue_seed"][0].update(intent="新稿")]:
        value=copy.deepcopy(payload);change(value);assert current_content_review(value) is None
    payload["audit"]["pass"]=True
    assert review_outcome(payload) is None


def test_binding_note_is_a_projection_of_cast_not_a_second_role_catalog():
    ledger=source.compile_ledger(record())
    note=source.cast_note(ledger,{"S1":"妈妈","S2":"昭昭"})
    assert "S1" in note and "妈妈（成年演员）" in note and "昭昭（儿童演员）" in note
    assert "不增加新问答" in note


def test_source_reviewed_cast_is_read_only_and_invalidated_by_source_hash():
    data=record();data["review"]={"casting":{"source_record_hash":data["record_hash"],"cast":{"S1":"妈妈","S2":"昭昭"},"notes":"原权限保留"}}
    assert source.compile_ledger(data)["source_cast_review"]["cast"]=={"S1":"妈妈","S2":"昭昭"}
    data["review"]["casting"]["source_record_hash"]="different source"
    assert source.compile_ledger(data)["source_cast_review"]=={}


def test_core_payload_marks_optional_reactions_and_actual_closing_separately():
    data=record();data["source"]["facts"].append({"actor_ids":["S2"],"text":"旁观微笑","kind":"observed","required":False,"evidence_time_sec":5})
    ledger=source.compile_ledger(data);value=source.audit_payload({"dialogue_seed":[]},
        {"source_role_ledger":ledger,"source_role_cast":{"S1":"妈妈","S2":"昭昭"}})
    assert value["source_facts"][-1]["required"] is False and value["source_facts"][-1]["closing"] is False
    assert value["source_facts"][1]["required"] is True and value["source_facts"][1]["closing"] is True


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


@pytest.mark.parametrize("confidence", [.2, .9])
def test_material_contract_uses_reviewed_cast_without_editing_model_beats(monkeypatch, confidence):
    from app.services.gold_story.collect import llm
    data=record();cast={"S1":"妈妈","S2":"昭昭"}
    data["review"]={"casting":{"source_record_hash":data["record_hash"],"cast":cast,"source_age_compatible":False}}
    ledger=source.compile_ledger(data)
    proposal={"source_role_cast":{"S1":"妈妈","S2":"昭昭","S999":"灿灿"},
        "characters":["妈妈","昭昭","只提及的餐碗主人"],"location":"客厅","object":["成绩"],"conflict":"读成绩", "mechanism":"误会",
        "facts":[],"contract_confidence":confidence,"closing_intent":"妈妈回房间",
        "beat_chain":[{"speaker":"昭昭","intent":"妈妈16分","material_kind":"dialogue","source_refs":[1]},
                      {"speaker":"妈妈","intent":"回房间","material_kind":"action","source_refs":[2]}]}
    calls=[]
    def chat(*a,**k):calls.append(a);return copy.deepcopy(proposal)
    monkeypatch.setattr(llm,"_chat_json",chat)
    result=llm.build_scene_contract(story_raw=source.story_text(data),h3={"structure_type":"G"},
        source_grounded=True,source_role_ledger=ledger,material_plan=True)
    assert len(calls)==1 and result["source_role_cast"]==cast
    assert result["characters"]==["妈妈","昭昭"] and result["model_proposed_characters"]==proposal["characters"]
    assert result["model_proposed_source_role_cast"]==proposal["source_role_cast"]
    assert result["source_role_ledger"]["source_cast_review"]["source_age_compatible"] is False
    assert [(x["speaker"],x["intent"]) for x in result["beat_chain"]]==[(x["speaker"],x["intent"]) for x in proposal["beat_chain"]]
    assert result.get("contract_review_required",False) is (confidence<.35)


@pytest.mark.parametrize("age,reasons,score", [(True,[],.8),(False,[],.8),(True,["年龄不合适"],.4)])
def test_fit_boolean_can_only_follow_unanimous_positive_gate_dimensions(monkeypatch,age,reasons,score):
    from app.services.gold_story.collect import llm
    response={"family_context_compatible": True, "pass":False,"source_age_compatible":age,"mapped_roles_age_compatible":age,
        "sibling_fit":score,"age_fit":score,"conflict_usable":score,"mapping_fit":score,"reject_reasons":reasons}
    calls=[]
    def chat(*a,**k):calls.append(1);return copy.deepcopy(response)
    monkeypatch.setattr(llm,"_chat_json",chat)
    result=llm._fact_fit_chat_json("unchanged source and actual candidate",thresholds={k:.55 for k in ["sibling_fit","age_fit","conflict_usable","mapping_fit"]},age_only=False)
    assert len(calls)==1
    assert result["pass"] is (age and not reasons and score>=.55)
    if result["pass"]:assert result["model_reported_pass"] is False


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


@pytest.mark.parametrize("second_unit_kind", ["speech", "action"])
def test_formal_contract_allows_two_child_dialogue_without_reassigning_event_owners(monkeypatch, second_unit_kind):
    from app.services.gold_story.collect import llm
    ledger=source.compile_ledger(record())
    proposal={"source_role_cast":{"S1":"妈妈","S2":"昭昭"},"characters":["妈妈","昭昭"],
              "location":"客厅","object":"成绩单","conflict":"妈妈成绩被孩子读出","mechanism":"童真误会",
              "facts":[],"contract_confidence":.9,"closing_intent":"妈妈回房间","mom_lines_max":2,
              "beat_chain":[{"speaker":"昭昭","intent":"读出妈妈的16分","addressee":"妈妈","material_kind":"speech","source_refs":[1]},
                            {"speaker":"昭昭","intent":"再次确认妈妈的16分","addressee":"妈妈","material_kind":"speech","source_refs":[1]},
                            {"speaker":"妈妈","intent":"确认是自己考16分","addressee":"昭昭","material_kind":"speech","source_refs":[2]},
                            {"speaker":"妈妈","intent":"回房间","material_kind":"action","source_refs":[2]}]}
    proposal["beat_chain"][1]["material_kind"] = second_unit_kind
    assert "source_child_dialogue_split" not in proposal
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(proposal))
    result=llm.build_scene_contract(story_raw=source.story_text(record()),h3={"structure_type":"G"},source_grounded=True,source_role_ledger=ledger,material_plan=False)
    assert {"昭昭","灿灿"}.issubset(result["characters"])
    assert len(result["beat_chain"])==len(proposal["beat_chain"])
    assert [row["intent"] for row in result["beat_chain"]]==[row["intent"] for row in proposal["beat_chain"]]
    assert [row["speaker"] for row in result["beat_chain"]]==[row["speaker"] for row in proposal["beat_chain"]]


def test_source_seed_protocol_selection_is_shared_by_primary_and_fact_retry():
    from app.services.gold_story.collect import llm
    assert llm._source_seed_system({"source_grounded":True,"source_role_ledger":{"source_actor_registry":True},"material_plan":False})==llm._FACT_MATERIAL_SEED_SYSTEM
    assert llm._source_seed_system({"source_grounded":False,"source_role_ledger":{"source_actor_registry":True}})==llm._H3B_SYSTEM
    assert llm._source_seed_system({"source_grounded":True,"source_role_ledger":{}})==llm._H3B_SYSTEM



def test_formal_single_child_unit_can_split_existing_clauses_on_targeted_retry(monkeypatch):
    from app.services.gold_story.collect import llm
    ledger=source.compile_ledger(record())
    contract={"source_grounded":True,"material_plan":False,"source_role_ledger":ledger,
              "source_role_cast":{"S1":"妈妈","S2":"昭昭"},"characters":["妈妈","昭昭","灿灿"],
              "mom_lines_max":2,"closing_intent":"妈妈回房间","beat_chain":[]}
    one=[{"speaker":"昭昭","intent":"妈妈是你考了16分，成绩单上写着呢。","material_kind":"speech","source_refs":[1]},
         {"speaker":"妈妈","intent":"回房间","material_kind":"action","source_refs":[2]}]
    split=[{"speaker":"昭昭","intent":"妈妈是你考了16分。","material_kind":"speech","source_refs":[1]},
           {"speaker":"灿灿","intent":"成绩单上写着呢。","material_kind":"speech","source_refs":[1]},one[1]]
    calls=[]
    def chat(system,user,**kwargs):
        calls.append((system,user))
        assert "素材模式material_plan=true" in system and "已有的独立分句" in system
        return {"dialogue_seed":copy.deepcopy(one if len(calls)==1 else split),"dialogue_confidence":.9}
    monkeypatch.setattr(llm,"_chat_json",chat);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    result=llm.build_dialogue_seed(story_raw=source.story_text(record()),h3={},scene_contract=contract)
    assert len(calls)==2 and "双孩素材分配返修" in calls[1][1]
    assert [row["intent"] for row in result["dialogue_seed"]]==[row["intent"] for row in split]
    assert result["dialogue_seed"][0]["source_refs"]==result["dialogue_seed"][1]["source_refs"]==[1]
    assert {row["speaker"] for row in result["dialogue_seed"]}>={"昭昭","灿灿"}


def test_formal_single_child_seed_requires_semantic_redistribution_not_odd_even_owner_swap(monkeypatch):
    from app.services.gold_story.collect import llm
    ledger=source.compile_ledger(record())
    contract={"source_grounded":True,"material_plan":False,"source_role_ledger":ledger,
              "source_role_cast":{"S1":"妈妈","S2":"昭昭"},"characters":["妈妈","昭昭","灿灿"],
              "mom_lines_max":2,"closing_intent":"承认责任","beat_chain":[]}
    rows=[{"speaker":"昭昭","intent":"妈妈你先听我说。","material_kind":"speech","source_refs":[1]},
          {"speaker":"昭昭","intent":"是我先惹妈妈生气的。","material_kind":"speech","source_refs":[1]},
          {"speaker":"妈妈","intent":"知道错就好。","material_kind":"speech","source_refs":[2]}]
    before=copy.deepcopy(rows);calls=[]
    def chat(system,user,**kwargs):
        calls.append(user)
        return {"dialogue_seed":copy.deepcopy(rows),"dialogue_confidence":.9}
    monkeypatch.setattr(llm,"_chat_json",chat);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    with pytest.raises(llm.SourceRejected,match="未能自然分给两孩") as caught:
        llm.build_dialogue_seed(story_raw="孩子承认是自己先惹妈妈生气。",h3={},scene_contract=contract)
    assert len(calls)==2 and "不能冒认他人的私有经历" in calls[1]
    assert caught.value.diagnostics["candidate_seed"][1]["speaker"]=="昭昭"
    assert rows==before


@pytest.mark.parametrize("kind", ["spoken|observed", "observed|spoken", ["spoken", "observed"], None])
def test_invalid_fact_kind_identifies_exact_field_instead_of_untyped_error(kind):
    data=sample();data["facts"][0]["kind"]=kind
    with pytest.raises(ModelOutputError,match=r"facts\[1\].*kind=.*choose exactly one"):
        source.validate(data,10)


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


@pytest.mark.parametrize("value", [None,True,float("inf"),float("nan")])
def test_source_numeric_confidence_is_finite_and_bool_is_not_number(value):
    data=sample();data["confidence"]=value
    with pytest.raises(ModelOutputError,match="confidence invalid"):
        source.validate(data,10)


def test_shared_child_cast_note_explicitly_names_both_allowed_dialogue_owners():
    ledger=source.compile_ledger(record());note=source.cast_note(ledger,{"S1":"妈妈","S2":"昭昭"})
    assert "双孩对白来源映射" in note and "昭昭→S2" in note and "灿灿→S2" in note
    assert "不能扩成两人各有一段私有经历" in note
    data=record();data["source"]["actors"].append({"id":"S3","kind":"child","label":"另一个独立孩子"})
    data["source"]["facts"][0]["actor_ids"].append("S3")
    ledger=source.compile_ledger(data);note=source.cast_note(ledger,{"S1":"妈妈","S2":"昭昭","S3":"灿灿"})
    assert "双孩对白来源映射" not in note



def test_shared_child_audit_keeps_primary_body_identity_and_distinct_target_speakers():
    data=record();ledger=source.compile_ledger(data)
    cast={"S1":"妈妈","S2":"昭昭"}
    contract={"source_role_ledger":ledger,"source_role_cast":cast}
    seed=[{"speaker":"妈妈","addressee":"昭昭","intent":"是不是你先惹我生气？"},
          {"speaker":"灿灿","addressee":"妈妈","intent":"是我先惹你生气。"},
          {"speaker":"昭昭","addressee":"妈妈","intent":"妈妈我来回答。"}]
    payload={"dialogue_seed":seed,"scene_contract":contract};before=copy.deepcopy(payload)
    aligned=source.audit_payload(payload,contract)
    assert aligned["source_primary_cast"]==cast
    assert set(aligned["actor_cast"]["S2"])=={"昭昭","灿灿"}
    rows=aligned["candidate"]["dialogue_seed"]
    assert rows[0]["addressee"]==rows[1]["actor"]==rows[2]["actor"]=="S2"
    assert rows[0]["target_addressee"]=="昭昭" and rows[1]["target_actor"]=="灿灿"
    assert rows[1]["intent_or_action"]==seed[1]["intent"]
    assert payload==before and aligned["source_primary_cast"] is not cast
    transitions=aligned["shared_child_reply_transitions"]
    assert len(transitions)==1
    assert transitions[0]=={"previous_seed_id":1,"reply_seed_id":2,"source_actor_id":"S2",
        "previous_target_actor":"妈妈","previous_target_addressee":"昭昭",
        "previous_intent":"是不是你先惹我生气？","reply_target_actor":"灿灿",
        "reply_intent":"是我先惹你生气。","source_refs":[]}
    assert "conflict" not in transitions[0]  # A boundary is evidence to review, not a verdict.


@pytest.mark.parametrize("material_plan,grounded,actual_two_kids,locked",[
    (False,True,True,True),(True,True,True,False),
    (False,False,True,False),(False,True,False,False)])
def test_seed_allocation_lock_only_uses_actual_formal_two_child_beats(material_plan,grounded,actual_two_kids,locked):
    from app.services.gold_story.collect import llm
    contract={"source_grounded":grounded,"material_plan":material_plan,
        "source_role_ledger":{"source_actor_registry":True},
        "characters":["妈妈","昭昭","灿灿"],
        "beat_chain":[{"speaker":"昭昭"},{"speaker":"灿灿" if actual_two_kids else "妈妈"}]}
    before=copy.deepcopy(contract);system=llm._source_seed_system(contract)
    assert ("【既定两孩分工】" in system)==locked
    assert contract==before


def test_audit_input_preserves_source_fact_kind_without_treating_speaker_as_owner():
    data=record();ledger=source.compile_ledger(data)
    cast={"S1":"妈妈","S2":"昭昭"};contract={"source_role_ledger":ledger,"source_role_cast":cast}
    payload={"dialogue_seed":[{"speaker":"昭昭","intent":"妈妈得16分","source_refs":[1]},
                              {"speaker":"灿灿","intent":"妈妈得16分","source_refs":[1]}],"scene_contract":contract}
    before=copy.deepcopy(payload)
    aligned=source.audit_payload(payload,contract)
    assert aligned["source_facts"][0]["source_fact_kind"]==data["source"]["facts"][0]["kind"]
    assert aligned["source_facts"][0]["text"]==data["source"]["facts"][0]["text"]
    assert aligned["source_facts"][0]["performer_ids"]==ledger["turns"][0]["performer_ids"]
    assert aligned["source_primary_cast"]==cast
    assert set(aligned["actor_cast"]["S2"])=={"昭昭","灿灿"}
    assert "不直接规定候选每句只能由主演员发话" in aligned["source_actor_usage"]
    assert aligned["candidate"]["dialogue_seed"][1]["target_actor"]=="灿灿"
    assert payload==before


def test_age_fit_prompt_does_not_append_factual_rejection_rules():
    from app.services.gold_story.collect import llm
    assert "谁认错、谁持物、谁实际执行等事实归属差异" in llm._FACT_FIT_SYSTEM
    assert "后续事实审核仍必须独立裁决" in llm._FACT_FIT_SYSTEM
    assert "unsupported_output_facts" not in llm._FACT_FIT_SYSTEM
    assert "target_profiles" in llm._FACT_FIT_SYSTEM
    assert "成人婚姻孕产" in llm._FACT_FIT_SYSTEM


def test_split_actor_units_keep_physical_target_distinct_from_source_alias():
    data = record()
    ledger = source.compile_ledger(data)
    contract = {"source_role_ledger": ledger, "source_role_cast": {"S1": "妈妈", "S2": "昭昭"}}
    seed = [
        {"speaker": "昭昭", "intent": "手持手机", "material_kind": "action", "source_refs": [1]},
        {"speaker": "灿灿", "intent": "先承认自己的错误", "source_refs": [2]},
        {"speaker": "灿灿", "intent": "移交现金", "material_kind": "action", "source_refs": [3]},
        {"speaker": "灿灿", "intent": "要求爸爸保住工作", "source_refs": [4]},
    ]
    before = copy.deepcopy(seed)
    result = source.audit_payload({"dialogue_seed": seed}, contract)
    assert [{k: v for k, v in unit.items() if k not in {"preceding_unit", "referenced_source_facts"}}
            for unit in result["split_actor_units"]] == [
        {"seed_id": 2, "source_actor_id": "S2", "source_primary_target": "昭昭",
         "target_actor": "灿灿", "intent_or_action": "先承认自己的错误", "material_kind": "speech", "source_refs": [2]},
        {"seed_id": 3, "source_actor_id": "S2", "source_primary_target": "昭昭",
         "target_actor": "灿灿", "intent_or_action": "移交现金", "material_kind": "action", "source_refs": [3]},
        {"seed_id": 4, "source_actor_id": "S2", "source_primary_target": "昭昭",
         "target_actor": "灿灿", "intent_or_action": "要求爸爸保住工作", "material_kind": "speech", "source_refs": [4]},
    ]
    assert result["split_actor_units"][0]["preceding_unit"] == seed[0]
    assert result["split_actor_units"][0]["referenced_source_facts"][0]["text"] == ledger["turns"][1]["quote"]
    assert seed == before
    assert result["candidate"]["dialogue_seed"][1]["actor"] == "S2"
    assert result["candidate"]["dialogue_seed"][1]["target_actor"] == "灿灿"


def test_single_child_keeps_no_extra_split_actor_units():
    data = record()
    contract = {"source_role_ledger": source.compile_ledger(data), "source_role_cast": {"S1": "妈妈", "S2": "昭昭"}}
    result = source.audit_payload({"dialogue_seed": [{"speaker": "昭昭", "intent": "我知道了", "source_refs": [1]}]}, contract)
    assert result["split_actor_units"] == []


@pytest.mark.parametrize("kind,intent", [("private_claim", "先承认自己的错误"), ("physical_action", "移交全部现金")])
def test_split_actor_rejection_is_retained_when_overall_boolean_wrong(monkeypatch, kind, intent):
    from app.services.gold_story.collect import llm
    unit = {"seed_id": 4, "target_actor": "灿灿", "intent_or_action": intent}
    answer = {"core_event_supported": True, "core_event_reason": "结论漏看了分项",
              "missing_source_facts": [], "unsupported_output_facts": [],
              "split_actor_checks": [{**unit, "kind": kind, "supported": False, "reason": "另一身体冒认原当事人的私有事实"}]}
    calls = []
    def chat(system, user, **options):
        calls.append((system, user, options))
        return copy.deepcopy(answer)
    monkeypatch.setattr(llm, "_chat_json", chat)
    result = llm._core_chat_json("rules", "same source", split_actor_units=[unit], model="deepseek-test")
    assert result["core_event_supported"] is False
    assert result["unsupported_output_facts"] == [{"output_path": "candidate.dialogue_seed[3]", "difference": "另一身体冒认原当事人的私有事实"}]
    assert len(calls) == 1
    assert calls[0][2] == {"model": "deepseek-test"}
    assert answer["unsupported_output_facts"] == []


def test_public_speech_split_stays_supported_without_extra_call(monkeypatch):
    from app.services.gold_story.collect import llm
    unit = {"seed_id": 5, "target_actor": "灿灿", "intent_or_action": "要求爸爸保住工作"}
    answer = {"core_event_supported": True, "core_event_reason": "原有公开关切可分给另一孩",
              "missing_source_facts": [], "unsupported_output_facts": [],
              "split_actor_checks": [{**unit, "kind": "public_speech", "supported": True, "reason": "没有冒认原当事人的责任"}]}
    calls = []
    def chat(*args, **options):
        calls.append(options)
        return copy.deepcopy(answer)
    monkeypatch.setattr(llm, "_chat_json", chat)
    assert llm._core_chat_json("rules", "same source", split_actor_units=[unit]) == answer
    assert len(calls) == 1


@pytest.mark.parametrize("changes", [
    {"seed_id": 3}, {"seed_id": True}, {"target_actor": "昭昭"},
    {"intent_or_action": "抄来的契约台词"}, {"supported": "false"}, {"kind": "unknown"}, {"reason": ""},
])
def test_split_actor_protocol_cannot_substitute_plan_for_current_seed(changes):
    from app.services.gold_story.collect import llm
    unit = {"seed_id": 4, "target_actor": "灿灿", "intent_or_action": "承认自己的错误"}
    check = {**unit, "kind": "private_claim", "supported": False, "reason": "责任主体变化", **changes}
    with pytest.raises(ModelOutputError):
        llm._validate_split_actor_checks({"split_actor_checks": [check]}, [unit])


@pytest.mark.parametrize("checks", [None, [], [{"seed_id": 4}, {"seed_id": 4}]])
def test_split_actor_protocol_requires_complete_unique_coverage(checks):
    from app.services.gold_story.collect import llm
    with pytest.raises(ModelOutputError):
        llm._validate_split_actor_checks({"split_actor_checks": checks},
            [{"seed_id": 4, "target_actor": "灿灿", "intent_or_action": "我错了"}])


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


def test_execution_plan_uses_actual_units_without_rewriting_source_or_private_owner():
    contract, seed = execution_fixture()
    before_contract, before_seed = copy.deepcopy(contract), copy.deepcopy(seed)
    aligned, diagnostic = source.align_execution_plan(contract, seed)
    assert contract == before_contract and seed == before_seed
    assert diagnostic['diagnostic_only'] is True
    assert diagnostic['previous_beat_chain'] == before_contract['beat_chain']
    assert 'previous_beat_chain' not in json.dumps(aligned)
    assert [{k: b[k] for k in ('speaker', 'intent')} for b in aligned['beat_chain']] == [
        {k: u[k] for k in ('speaker', 'intent')} for u in seed]
    assert [b['material_kind'] for b in aligned['beat_chain']] == ['speech', 'speech', 'action']
    assert [b['beat'] for b in aligned['beat_chain']] == [1, 2, 3]
    assert all(b['min_turns'] == 1 for b in aligned['beat_chain'])
    for key in ['source_role_cast', 'source_role_ledger', 'mom_lines_max', 'closing_intent', 'conflict']:
        assert aligned[key] == contract[key]
    source.validate_execution_plan(aligned, seed)
    again, diagnostic2 = source.align_execution_plan(aligned, seed)
    assert again == aligned and diagnostic2 is None


@pytest.mark.parametrize('field,value', [('speaker', '灿灿'), ('intent', '我已经收到钱了'),
    ('addressee', '爸爸'), ('material_kind', 'action'), ('source_refs', [2])])
def test_execution_derivation_check_rejects_tampered_unit_even_with_matching_seed_hash(field, value):
    contract, seed = execution_fixture()
    aligned, _ = source.align_execution_plan(contract, seed)
    aligned['beat_chain'][0][field] = value
    assert aligned['source_execution_seed_hash'] == source._hash(seed)
    with pytest.raises(ModelOutputError, match='differs from actual seed'):
        source.validate_execution_plan(aligned, seed)


def test_execution_plan_cannot_reorder_or_hide_closing_action():
    contract, seed = execution_fixture()
    aligned, _ = source.align_execution_plan(contract, seed)
    aligned['beat_chain'].pop()
    with pytest.raises(ModelOutputError): source.validate_execution_plan(aligned, seed)
    aligned, _ = source.align_execution_plan(contract, seed)
    aligned['beat_chain'].reverse()
    with pytest.raises(ModelOutputError): source.validate_execution_plan(aligned, seed)


@pytest.mark.parametrize('changes', [{'material_plan': True}, {'source_grounded': False}, {'source_role_ledger': {}}])
def test_execution_projection_never_changes_collection_material_or_legacy_plans(changes):
    contract, seed = execution_fixture()
    contract.update(changes)
    before = copy.deepcopy(contract)
    aligned, diagnostic = source.align_execution_plan(contract, seed)
    assert aligned == before and diagnostic is None


def test_execution_plan_tag_cannot_bypass_canonical_source_record():
    from app.services.gold_story.gold_chat.convert import _audit_rebuilt_source_mapping
    contract, seed = execution_fixture()
    aligned, _ = source.align_execution_plan(contract, seed)
    with pytest.raises(ModelOutputError, match='requires canonical source record'):
        _audit_rebuilt_source_mapping({'payload': {}}, h3={}, contract=aligned, seed=seed,
            seed_metadata={}, source_title='source', conflict_core='')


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


def test_projected_units_are_not_final_dialogue_line_count():
    from app.services.gold_story.scene import validate_scene
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    contract, seed = execution_fixture()
    contract.update(characters=['昭昭', '灿灿', '妈妈'], story_type='G', source_type='field')
    aligned, _ = source.align_execution_plan(contract, seed)
    source.validate_execution_plan(aligned, seed)
    assert not any('beat_chain_too_short' in error or 'turns_insufficient' in error for error in validate_scene(aligned))
    # The same three source units do not grant a three-line final dialogue a pass.
    story = {'story_type': 'G', 'dialogue': [
        {'speaker': '昭昭', 'line': '妈妈，我刚才做错了呀。'},
        {'speaker': '灿灿', 'line': '妈妈的成绩是十六分。'},
        {'speaker': '妈妈', 'line': '这件事我都知道了呀。'}]}
    assert validate_chat_hard(story)
    legacy = copy.deepcopy(aligned)
    legacy.pop('source_execution_plan_version')
    legacy.pop('source_execution_seed_hash')
    assert any('beat_chain_too_short' in error or 'turns_insufficient' in error for error in validate_scene(legacy))


def test_new_canonical_seed_updates_execution_contract_before_h4(monkeypatch):
    from app.services.gold_story.collect import llm
    contract, seed = execution_fixture()
    contract.update(characters=['昭昭', '灿灿', '妈妈'], location='客厅', mom_lines_max=4)
    old_outline = copy.deepcopy(contract['beat_chain'])
    monkeypatch.setattr(llm, '_fact_text_model', lambda: 'deepseek-test')
    monkeypatch.setattr(llm, '_chat_json', lambda *a, **k: {'dialogue_seed': copy.deepcopy(seed),
        'dialogue_confidence': .9, 'closing_intent': '妈妈离开', 'speaker_map_note': '原角色绑定', 'setting': '客厅'})
    result = llm.build_dialogue_seed(story_raw='孩子报出妈妈的十六分，妈妈知道成绩以后进了房间。',
        h3={}, scene_contract=contract)
    source.validate_execution_plan(contract, result['dialogue_seed'])
    assert result['source_execution_plan_alignment']['previous_beat_chain'] == old_outline
    assert 'previous_beat_chain' not in json.dumps(contract)


def test_chat_source_text_uses_verified_facts_instead_of_stale_row_summary():
    from app.services.gold_story.gold_chat.status import gold_chat_source_text
    data = record()
    data['record_hash'] = source._content_hash(data)
    row = {'story_raw': '旧摘要错误地声称袋里没有糖', 'payload': {'story_raw': '另一个旧摘要', 'source_fact_record': data}}
    assert gold_chat_source_text(row) == source.story_text(data)
    assert row['story_raw'] == '旧摘要错误地声称袋里没有糖'


@pytest.mark.parametrize('data', [None, {}, {'version': source.VERSION, 'record_hash': 'wrong'}])
def test_chat_source_text_never_falls_back_for_claimed_but_invalid_canonical_source(data):
    from app.services.gold_story.gold_chat.status import gold_chat_source_text
    with pytest.raises(ModelOutputError, match='不能回退旧摘要'):
        gold_chat_source_text({'story_raw': '旧摘要不能救场', 'payload': {'source_flow_version': source.VERSION, 'source_fact_record': data}})


def test_chat_source_text_keeps_explicit_reconstruction_bound_to_original_summary():
    import hashlib
    from app.services.gold_story.gold_chat.status import gold_chat_source_text
    data = record()
    data['record_hash'] = source._content_hash(data)
    original = '这是保留在数据库里的原始素材正文。' * 3
    adapted = '这是用户明确授权后重新创作的素材正文。' * 3
    row = {'source_id': 'original', 'story_raw': original, 'payload': {'source_fact_record': data,
        'gold_chat_adaptation': {'mode': 'authorized_reconstruction', 'approved': True, 'source_id': 'original',
            'approved_at': '2026-12-02', 'approval_note': '明确授权', 'original_sha256': hashlib.sha256(original.encode()).hexdigest(), 'story_raw': adapted}}}
    assert gold_chat_source_text(row) == adapted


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


def test_invalid_canonical_candidate_is_unrecoverable_without_breaking_status_api():
    from app.services.gold_story.gold_chat.status import gold_chat_recovery
    row = {'story_raw': '旧摘要不能作为回退', 'payload': {'source_flow_version': source.VERSION,
        'source_fact_record': {}, 'gold_chat_review_status': 'review_pending',
        'gold_chat_review_pending_candidate': {'dialogue': [{'speaker': '昭昭', 'line': '旧候选'}]},
        'gold_chat_candidate_contract': {'source_raw': '旧摘要', 'contract': {}}}}
    recovery = gold_chat_recovery(row)
    assert recovery and recovery['revision'] is None
    assert '规范来源' in recovery['reason'] and '不能回退旧摘要' in recovery['reason']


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


def test_uncertain_voice_remains_content_rejection_without_forcing_new_actor(transport, monkeypatch):
    _, calls = transport
    def chat(*args, **kwargs):
        calls.append(1)
        data = sample();data['critical_uncertainties'] = ['关键发话者身份无法区分']
        data['facts'][0].update(actor_ids=[], performer_ids=[])
        return {**data, '_source_video_evidence': {}}
    monkeypatch.setattr(source.source_media, 'chat_json', chat)
    result = source.get_record({'source_id': 'uncertain-original'})
    with pytest.raises(SourceRejected, match='critical_uncertainty'):
        source.require_usable(result)
    assert len(calls) == 1 and len(result['source']['actors']) == 2


def test_new_speaker_coverage_does_not_reconsume_legacy_cache(transport):
    media, calls = transport
    data = record();data['source']['facts'][0].update(actor_ids=[], performer_ids=[])
    data['record_hash'] = source._content_hash(data)
    path = Path(media['prepared_path']).parent / (source.VERSION + '.json')
    path.write_text(json.dumps(data))
    assert source.get_record({}) == data and calls == []


def test_reviewed_correction_still_rejects_omitted_key_voice(transport):
    media, _ = transport;media['original_file_duration_sec'] = 5
    original = source.get_record({});corrected = copy.deepcopy(original['source'])
    corrected['facts'][0].update(actor_ids=[], performer_ids=[])
    with pytest.raises(ModelOutputError, match='has no declared speaker'):
        source.save_reviewed({}, original, corrected,
            observations=[{'original_time_sec': 2, 'observation': '只听到明确要求但目录漏登记发话者'}])
    assert not (Path(media['prepared_path']).parent / (source.VERSION + '.reviewed.json')).exists()


@pytest.mark.parametrize("actor", ["妈妈", "爸爸"])
def test_cast_note_preserves_nonparent_source_identity_despite_parent_actor_label(actor):
    ledger = {"roles": {"S1": {"kind": "adult_other", "description": "在座位上的成年人", "entity_type": "human"}}}
    note = source.cast_note(ledger, {"S1": actor})
    assert "来源类型adult_other" in note
    assert "不能据演员名新增父母关系" in note
    assert f"由{actor}（成年演员）承接" in note


def test_cast_note_keeps_unknown_source_identity_uncertain():
    ledger = {"roles": {"S1": {"kind": "unknown", "description": "画外发话者", "entity_type": "human"}}}
    note = source.cast_note(ledger, {"S1": "妈妈"})
    assert "来源类型unknown" in note
    assert "来源类型parent" not in note


@pytest.mark.parametrize("infant_centered", [True, False])
def test_infant_subject_selection_is_separate_from_action_adaptability(infant_centered):
    data = record()
    data["source"].update(infant_centered=infant_centered,
        infant_centered_reason="原片围绕婴儿哭笑与妈妈互动" if infant_centered else "孩子与爸爸对话，婴儿仅在背景")
    source.validate(data["source"], 10)
    if infant_centered:
        with pytest.raises(SourceRejected, match="source_infant_centered"):
            source.compile_ledger(data)
    else:
        assert source.require_usable(data) is data["source"]
        assert source.compile_ledger(data)["required_source_actor_ids"]


@pytest.mark.parametrize("value,reason", [("false", "有事件"), (None, "有事件"), (True, ""), (False, None)])
def test_infant_selection_requires_boolean_and_source_reason(value, reason):
    data = sample()
    data.update(infant_centered=value, infant_centered_reason=reason)
    with pytest.raises(ModelOutputError, match="infant_centered"):
        source.validate(data, 10)


def test_legacy_source_record_is_not_guessed_as_infant_by_baby_nickname():
    data = record()
    data["source"].pop("infant_centered")
    data["source"].pop("infant_centered_reason")
    data["source"]["actors"][1]["label"] = "幼儿园孩子，家长称宝贝"
    assert source.require_usable(data) is data["source"]


def test_infant_original_cannot_bypass_selection_with_authorized_adaptation():
    data = record()
    data["source"].update(infant_centered=True, infant_centered_reason="婴儿的表情构成整件事")
    with pytest.raises(SourceRejected, match="source_infant_centered"):
        source.execution_source_record({"payload": {"source_fact_record": data,
            "gold_chat_adaptation": {"pipeline_preparation": {"execution_source_record": record()}}}})


def test_new_source_record_repairs_missing_infant_selection_locally(transport, monkeypatch):
    _, calls = transport
    def chat(*args, **kwargs):
        calls.append((args, kwargs))
        data = sample()
        if len(calls) == 1:
            data.pop("infant_centered")
        return {**data, "_source_video_evidence": {}}
    monkeypatch.setattr(source.source_media, "chat_json", chat)
    result = source.get_record({"source_id": "same-source"})
    assert result["source"]["infant_centered"] is False
    assert len(calls) == 2
    assert "infant_centered" in calls[1][0][1]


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
