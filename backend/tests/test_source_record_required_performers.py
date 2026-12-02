"""Required explicit performers must not disappear behind background metadata."""
from copy import deepcopy

import pytest

from app.services.gold_story.collect import source_record as source
from app.services.gold_story.collect.llm import SourceRejected
from app.services.gold_story.collect.source_roles import validate_cast


def record():
    data={"has_complete_event":True,"confidence":.95,"source_type":"field",
          "source_story":"孩子展示作品，父亲抱着另一孩子进入画面。", "critical_uncertainties":[],"reason":"完整事件",
          "actors":[{"id":"S1","kind":"child","label":"主讲女孩","participation":"active"},
                    {"id":"S2","kind":"adult_other","label":"父亲","participation":"background"},
                    {"id":"S3","kind":"child","label":"被父亲抱持的孩子","participation":"background"}],
          "facts":[{"actor_ids":["S1"],"performer_ids":["S1"],"text":"S1展示作品。",
                    "kind":"spoken","required":True,"evidence_time_sec":1},
                   {"actor_ids":["S1","S2","S3"],"performer_ids":["S2","S3"],
                    "text":"S2抱着S3经过，让S1笑起来。","kind":"observed","required":True,"evidence_time_sec":2}],
          "closing_fact_indices":[2]}
    result={"version":source.VERSION,"model":"stored-source","source":data,
            "input_video_sha256":"a"*64,"event_window":None,"evidence":{}}
    result["record_hash"]=source._content_hash(result)
    return result


def test_required_background_performers_and_passive_body_are_castable_without_source_mutation():
    data=record();before=deepcopy(data)
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]
    assert ledger["roles"]["S2"]["participation"]=="active"
    assert ledger["roles"]["S3"]["participation"]=="active"
    assert ledger["roles"]["S3"]["source_participation"]=="background"
    assert validate_cast({"S1":"灿灿","S2":"爸爸","S3":"昭昭"},ledger)
    assert data==before and source._content_hash(data)==data["record_hash"]


def test_three_distinct_children_cannot_hide_capacity_in_background():
    data=record();data["source"]["actors"].append(
        {"id":"S4","kind":"child","label":"独立闯入的哥哥","participation":"background"})
    data["source"]["facts"].append({"actor_ids":["S1","S4"],"performer_ids":["S4"],
        "text":"S4另行闯入吓到S1。","kind":"observed","required":True,"evidence_time_sec":3})
    before=deepcopy(data)
    with pytest.raises(SourceRejected,match="source_cast_capacity_unavailable") as caught:
        source.compile_ledger(data)
    assert caught.value.diagnostics["required_source_actor_ids"]==["S1","S2","S3","S4"]
    assert caught.value.diagnostics["participation_repairs"]=={
        "S2":"background","S3":"background","S4":"background"}
    assert data==before


@pytest.mark.parametrize("participation",["background","mentioned"])
def test_involved_listener_or_mentioned_person_is_not_promoted_from_actor_ids(participation):
    data=record()
    data["source"]["actors"][1]["participation"]=participation
    data["source"]["facts"][1]["performer_ids"]=["S1"]
    data["source"]["facts"][1]["text"]="S1说起S2和S3。"
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1"]
    assert ledger["roles"]["S2"]["participation"]==participation
    assert ledger["roles"]["S3"]["participation"]=="background"


def test_missing_explicit_performer_ids_does_not_promote_background_actors():
    data=record();data["source"]["facts"][1].pop("performer_ids")
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1"]
    assert ledger["roles"]["S2"]["participation"]=="background"


def test_optional_nonclosing_performers_do_not_occupy_required_cast():
    data=record();data["source"]["facts"][1]["required"]=False
    data["source"]["closing_fact_indices"]=[1]
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1"]
    assert ledger["roles"]["S3"]["participation"]=="background"


def test_actual_closing_performer_is_required_even_if_fact_optional():
    data=record();data["source"]["facts"][1]["required"]=False
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]


def test_nonhuman_required_entities_never_get_a_human_actor():
    data=record();data["source"]["actors"][2]["entity_type"]="object"
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2"]
    assert ledger["roles"]["S3"]["participation"]=="background"


def test_existing_legacy_active_roles_keep_their_required_actor_behavior():
    data=record()
    for actor in data["source"]["actors"]:actor.pop("participation",None)
    for fact in data["source"]["facts"]:fact.pop("performer_ids",None)
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]
    assert all("source_participation" not in actor for actor in ledger["roles"].values())


def test_unrelated_background_actor_remains_background():
    data=record();data["source"]["actors"].append(
        {"id":"S4","kind":"child","label":"背景听众","participation":"background"})
    data["source"]["facts"][1]["actor_ids"].append("S4")
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]
    assert ledger["roles"]["S4"]["participation"]=="background"
