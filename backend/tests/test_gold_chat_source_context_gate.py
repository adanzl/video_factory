import pytest
from app.services.gold_story.gold_chat.source_guard import require_convertible_source, GoldChatSourceNotEligible


@pytest.mark.parametrize("title", ["独自产检后的零食大采购", "怀孕给宝宝起名字", "孕检日常"])
def test_birth_theme_is_stopped_even_when_old_audit_said_pass(title):
    with pytest.raises(GoldChatSourceNotEligible, match="孕产主题"):
        require_convertible_source({"id":218,"title":title,"status":"active","payload":{"audit":{"pass":True}}})


def test_explicit_family_background_exclusion_cannot_be_overridden_by_old_audit():
    row={"id":210,"title":"免提表白","status":"active","payload":{"audit":{"pass":True},
         "source_context_disposition":{"accepted":False,"reason":"固定已成家父母不能演初恋表白"}}}
    with pytest.raises(GoldChatSourceNotEligible, match="初恋表白"):
        require_convertible_source(row)


def test_reviewed_cast_cannot_overwrite_negative_family_context_verdict(monkeypatch):
    from app.services.gold_story.collect import llm
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:{"pass":False,"family_context_compatible":False,
        "family_context_reason":"成人初恋不是固定父母关系","sibling_fit":.9,"age_fit":.9,
        "conflict_usable":.9,"mapping_fit":.9,"reject_reasons":[]})
    result=llm._fact_fit_chat_json("原片表白",thresholds={"sibling_fit":.55,"age_fit":.55,"conflict_usable":.55,"mapping_fit":.55},
        age_only=False,approved_cast={"source_record_hash":"a"*64,"cast":{"S1":"妈妈","S2":"爸爸"}})
    assert result["pass"] is False and result["source_age_compatible"] is False
    assert "成人初恋" in result["reject_reasons"][0]


@pytest.mark.parametrize("field", ["source_audit","n_structure_audit","f_structure_audit","g_structure_audit","source_repeat_audit"])
@pytest.mark.parametrize("value", ["none",{"pass":True},["wrong"]])
def test_semantic_audit_wrong_shapes_are_protocol_errors_not_attribute_errors(field,value):
    from app.services.daily_story.review import _validate_source_audit
    assert field in _validate_source_audit({field:value},{})


def test_old_cast_and_good_scores_cannot_skip_family_context_answer(monkeypatch):
    from app.services.gold_story.collect import llm
    calls=[]
    def response(*args,**kwargs):
        calls.append(args)
        return {"pass":True,"sibling_fit":.9,"age_fit":.9,"conflict_usable":.9,"mapping_fit":.9,"reject_reasons":[]}
    monkeypatch.setattr(llm,"_chat_json",response)
    with pytest.raises(llm.ModelOutputError,match="family_context_compatible"):
        llm._fact_fit_chat_json("已有旧分工证明",thresholds={"sibling_fit":.55,"age_fit":.55,"conflict_usable":.55,"mapping_fit":.55},
            age_only=False,approved_cast={"source_record_hash":"a"*64,"cast":{"S1":"妈妈","S2":"爸爸"}})
    assert len(calls)==2
