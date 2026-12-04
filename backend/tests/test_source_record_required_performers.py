"""Required explicit performers must not disappear behind background metadata."""
from copy import deepcopy


from app.services.gold_story.collect import source_record as source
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


def test_actual_closing_performer_is_required_even_if_fact_optional():
    data=record();data["source"]["facts"][1]["required"]=False
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]


def test_existing_legacy_active_roles_keep_their_required_actor_behavior():
    data=record()
    for actor in data["source"]["actors"]:actor.pop("participation",None)
    for fact in data["source"]["facts"]:fact.pop("performer_ids",None)
    ledger=source.compile_ledger(data)
    assert ledger["required_source_actor_ids"]==["S1","S2","S3"]
    assert all("source_participation" not in actor for actor in ledger["roles"].values())
