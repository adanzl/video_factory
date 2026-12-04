"""Missing legacy plans must not drop an existing canonical source identity."""
import pytest
from app.services.gold_story.collect import llm, source_record
from app.services.gold_story.gold_chat.convert import _rebuild_h3a_h3b_on_convert


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("old_contract", [None, {"source_grounded": False}])
def test_canonical_facts_own_rebuild_even_when_old_contract_is_absent(monkeypatch, force, old_contract):
    source={"has_complete_event":True,"confidence":.95,"source_type":"field","source_story":"完整来源故事",
        "actors":[{"id":"S1","kind":"child","label":"哥哥"},{"id":"S2","kind":"child","label":"弟弟"}],
        "facts":[{"actor_ids":["S1"],"text":"哥哥说自己的考试分数是三十六分。","kind":"spoken","required":True,"evidence_time_sec":1},
                 {"actor_ids":["S2"],"text":"弟弟说自己的考试分数是三十七分，两人一起笑。","kind":"spoken","required":True,"evidence_time_sec":2}],
        "closing_fact_indices":[2],"critical_uncertainties":[],"reason":"完整事件"}
    record={"version":source_record.VERSION,"model":"test","input_video_sha256":"a"*64,"event_window":None,"source":source,"evidence":{}}
    record["record_hash"]=source_record._content_hash(record)
    row={"id":0,"title":"分数","mechanism":"M5","structure_type":"A","conflict_core":"原有分数反差",
         "payload":{"source_fact_record":record,"story_raw":source_record.story_text(record),"scene_contract":old_contract,"dialogue_seed":[]}}
    if force:row["_gold_chat_rebuild_contract"]="旧版扩写计划应按原片重新规划"
    captured={}
    def stop(**kw):
        captured.update(kw);raise llm.ModelOutputError("stop after canonical binding")
    monkeypatch.setattr(llm,"build_scene_contract",stop)
    with pytest.raises(llm.ModelOutputError,match="stop after canonical"):_rebuild_h3a_h3b_on_convert(row)
    assert captured["source_grounded"] is True
    assert captured["source_role_ledger"]["source_hash"]==record["record_hash"]
    assert captured["source_role_ledger"]["source_actor_registry"] is True
    if force:
        constraints = captured["h3"]["generation_constraints"]
        assert constraints["previous_plan_error"] == row["_gold_chat_rebuild_contract"]
