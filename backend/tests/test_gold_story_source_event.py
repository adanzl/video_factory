"""原文索引与独立事件锚点的行为回归。"""
import pytest

from app.services.gold_story.collect import llm, source_event
from app.services.gold_story.transcript import format_dialogue_transcript

SOURCE = "我有一张照片。\n给你看能给我糖吗？\n可以，找到照片了吗？\n找到了，是这个人。\n照片里的人就是妈妈。\n求关注。"


def plan_response(**changes):
    return {"has_complete_event": True, "recognition_uncertain": False, "start_line": 1, "end_line": 5,
            "opening_line": 1, "closing_line": 5, "required_lines": [1, 2, 3, 4, 5],
            "noise_lines": [{"line":6,"reason":"片尾引流"}], "confidence": .9, "source_type": "field", "reason": "围绕照片交换并揭晓人物", **changes}


def review_response(**changes):
    return {"faithful": True, "event_complete": True, "opening_line": 1, "closing_line": 5,
            "required_lines": [1, 2, 3, 4, 5], "discardable_source_lines": [6], "meaningful_source_lines": [], "noise_review_reason": "第6行为引流包装", "reason": "照片身份揭晓属于同一事件的实际收束", **changes}


def make_plan(monkeypatch, **changes):
    monkeypatch.setattr(llm, "_h0c_chat_json", lambda *_a: plan_response(**changes))
    return source_event.select_event(transcript=SOURCE)


def test_event_text_is_copied_from_source_including_reveal_without_speaker_guesses(monkeypatch):
    result = make_plan(monkeypatch)
    assert [row["text"] for row in result["lines"]] == SOURCE.splitlines()[:5]
    assert all(row["speaker"] == "未知" and row["source_quote"] == row["text"] for row in result["lines"])
    assert result["event_plan"]["closing_line"] == 5
    monkeypatch.setattr(llm, "_chat_json", lambda *_a: review_response())
    audit = source_event.review_event(transcript=SOURCE, repaired=format_dialogue_transcript(result["lines"]), plan=result["event_plan"])
    assert audit["event_complete"] and audit["required_source_lines"][-1] == 5


def test_affirmative_reviewer_cannot_approve_missing_original_closing_line(monkeypatch):
    result = make_plan(monkeypatch, end_line=4, closing_line=4, required_lines=[1, 2, 3, 4],
                       noise_lines=[{"line":5,"reason":"错误标记揭晓为噪声"},{"line":6,"reason":"片尾引流"}])
    monkeypatch.setattr(llm, "_chat_json", lambda *_a: review_response(meaningful_source_lines=[5]))
    with pytest.raises(llm.TranscriptRepairRejected, match="照片里的人就是妈妈"):
        source_event.review_event(transcript=SOURCE, repaired=format_dialogue_transcript(result["lines"]), plan=result["event_plan"])


@pytest.mark.parametrize("changes", [
    {"start_line": True}, {"closing_line": 7}, {"end_line": 3}, {"required_lines": []},
    {"required_lines": [1, 7]}, {"noise_lines": [{"line": 5, "reason": "删末句"}]},
    {"noise_lines": [{"line": 7, "reason": "原文范围外"}]}, {"source_type": "fiction"},
])
def test_invalid_source_plan_is_protocol_error_not_content_rejection(monkeypatch, changes):
    monkeypatch.setattr(llm, "_h0c_chat_json", lambda *_a: plan_response(**changes))
    with pytest.raises(llm.ModelOutputError):source_event.select_event(transcript=SOURCE)


def test_rewritten_transcript_or_changed_source_never_reuses_verification(monkeypatch):
    result = make_plan(monkeypatch)
    monkeypatch.setattr(llm, "_chat_json", lambda *_a: pytest.fail("修改原文不应进入模型审核"))
    text = format_dialogue_transcript(result["lines"])
    with pytest.raises(llm.ModelOutputError, match="rewritten"):
        source_event.review_event(transcript=SOURCE, repaired=text.replace("妈妈", "姐姐"), plan=result["event_plan"])
    with pytest.raises(llm.ModelOutputError, match="evidence mismatch"):
        source_event.review_event(transcript=SOURCE+"新事实", repaired=text, plan=result["event_plan"])


@pytest.mark.parametrize("complete,uncertain", [(False,False),(False,True),(True,True)])
def test_unclear_or_incomplete_events_are_never_returned_as_verified(monkeypatch, complete, uncertain):
    monkeypatch.setattr(llm, "_h0c_chat_json", lambda *_a: plan_response(has_complete_event=complete, recognition_uncertain=uncertain))
    with pytest.raises(llm.SourceRejected) as error:source_event.select_event(transcript=SOURCE)
    assert error.value.recognition_uncertain is uncertain


def test_independent_reviewer_protocol_errors_are_not_turned_into_content_rejection(monkeypatch):
    result = make_plan(monkeypatch)
    monkeypatch.setattr(llm, "_chat_json", lambda *_a: review_response(closing_line=True))
    with pytest.raises(llm.ModelOutputError):
        source_event.review_event(transcript=SOURCE, repaired=format_dialogue_transcript(result["lines"]), plan=result["event_plan"])


def test_noise_annotation_outside_selected_event_does_not_reject_valid_event(monkeypatch):
    result=make_plan(monkeypatch,noise_lines=[{"line":6,"reason":"片尾引流不在所选事件"}])
    assert result["event_plan"]["kept_lines"]==[1,2,3,4,5]


def test_unexplained_later_reveal_is_kept_even_when_selector_truncates_range(monkeypatch):
    result=make_plan(monkeypatch,end_line=4,closing_line=4,required_lines=[1,2,3,4])
    assert result["event_plan"]["proposed_range"]==[1,4]
    assert result["event_plan"]["end_line"]==5
    assert result["lines"][-1]["text"]=="照片里的人就是妈妈。"


def test_independent_event_must_be_explicit_before_its_lines_can_be_excluded(monkeypatch):
    result=make_plan(monkeypatch,start_line=3,opening_line=3,required_lines=[3,4,5],
        other_events=[{"start_line":1,"end_line":2,"reason":"独立事件已完整收束"}])
    assert result["event_plan"]["kept_lines"]==[3,4,5]


def test_positive_completion_flag_cannot_ignore_dependent_excluded_event(monkeypatch):
    result=make_plan(monkeypatch,start_line=3,opening_line=3,required_lines=[3,4,5],
        other_events=[{"start_line":1,"end_line":2,"reason":"声称另一事件"}])
    monkeypatch.setattr(llm,"_chat_json",lambda *_a:review_response(opening_line=3,required_lines=[3,4,5],
        other_event_checks=[{"start_line":1,"end_line":2,"independent":False,"reason":"照片交换的请求是后续回应的前因"}]))
    with pytest.raises(llm.TranscriptRepairRejected,match="被排除片段与当前事件相连"):
        source_event.review_event(transcript=SOURCE,repaired=format_dialogue_transcript(result["lines"]),plan=result["event_plan"])


def test_explicit_opening_and_closing_are_kept_without_repeating_them_in_required_list(monkeypatch):
    result=make_plan(monkeypatch,required_lines=[2,3,4])
    assert result["event_plan"]["required_lines"]==[1,2,3,4,5]
    monkeypatch.setattr(llm,"_chat_json",lambda *_a:review_response(required_lines=[2,3,4]))
    assert source_event.review_event(transcript=SOURCE,repaired=format_dialogue_transcript(result["lines"]),plan=result["event_plan"])["event_complete"]


def test_overlapping_other_event_annotation_cannot_remove_selected_evidence(monkeypatch):
    result=make_plan(monkeypatch,other_events=[{"start_line":1,"end_line":2,"reason":"自相矛盾的其它事件标注"}])
    assert result["event_plan"]["kept_lines"]==[1,2,3,4,5]
    assert result["event_plan"]["other_events"]==[]
    assert result["event_plan"]["ignored_overlapping_exclusions"]


def test_meaningful_request_or_quantity_cannot_hide_in_noise_annotation(monkeypatch):
    result=make_plan(monkeypatch,required_lines=[1,3,4,5],
        noise_lines=[{"line":2,"reason":"错误地认为交易无关"},{"line":6,"reason":"片尾引流"}])
    monkeypatch.setattr(llm,"_chat_json",lambda *_a:review_response(required_lines=[1,3,4,5],meaningful_source_lines=[2]))
    with pytest.raises(llm.TranscriptRepairRejected,match="给你看能给我糖吗"):
        source_event.review_event(transcript=SOURCE,repaired=format_dialogue_transcript(result["lines"]),plan=result["event_plan"])


def test_review_protocol_repair_does_not_regenerate_or_change_candidate(monkeypatch):
    result=make_plan(monkeypatch)
    calls=[]
    def review(system,user):
        calls.append(user)
        return review_response(discardable_source_lines=[]) if len(calls)==1 else review_response()
    monkeypatch.setattr(llm,"_chat_json",review)
    assert source_event.review_event(transcript=SOURCE,repaired=format_dialogue_transcript(result["lines"]),plan=result["event_plan"])["event_complete"]
    assert len(calls)==2 and "审核协议反馈" in calls[1]
    assert "照片里的人就是妈妈" in calls[0] and "照片里的人就是妈妈" in calls[1]


def test_contradictory_discardable_and_required_fields_are_repaired_locally(monkeypatch):
    result=make_plan(monkeypatch);calls=[]
    def review(_system,user):
        calls.append(user)
        return review_response(required_lines=[1,2,3,4,5,6]) if len(calls)==1 else review_response()
    monkeypatch.setattr(llm,"_chat_json",review)
    assert source_event.review_event(transcript=SOURCE,repaired=format_dialogue_transcript(result["lines"]),plan=result["event_plan"])["event_complete"]
    assert len(calls)==2 and "contradictory required vs discardable" in calls[1]


def test_independent_global_noise_pruning_keeps_exact_meaningful_original(monkeypatch):
    from app.services.gold_story.collect import pipeline
    monkeypatch.setattr(llm,"_h0c_chat_json",lambda *_a:plan_response(end_line=6,noise_lines=[]))
    monkeypatch.setattr(llm,"_chat_json",lambda *_a:review_response())
    repaired,audit=pipeline._repair_transcript_with_audit(title="照片",transcript=SOURCE,description="",feedback="")
    assert [row["text"] for row in repaired["lines"]]==SOURCE.splitlines()[:5]
    assert repaired["event_plan"]["kept_lines"]==[1,2,3,4,5]
    assert repaired["scene_line_indices"]==[1,2,3,4,5]
    assert repaired["event_plan"]["noise_lines"][-1]["line"]==6
    assert audit["independently_removed_noise_lines"]==[6]


def test_missing_outside_classification_feedback_quotes_original_gap(monkeypatch):
    source = "孤立字串\n另一个问题\n另一件事结束\n这件事的问题\n这件事的回答"
    monkeypatch.setattr(llm, "_h0c_chat_json", lambda *_a: plan_response(
        start_line=4, end_line=5, opening_line=4, closing_line=5,
        required_lines=[4, 5], noise_lines=[],
        other_events=[{"start_line": 2, "end_line": 3, "reason": "另一完整问答"}]))
    with pytest.raises(llm.ModelOutputError) as error:
        source_event.select_event(transcript=source)
    assert '"line": 1' in str(error.value)
    assert "孤立字串" in str(error.value)
    assert "classify these original lines explicitly" in str(error.value)


def test_original_title_guides_selection_but_source_quotes_remain_authoritative(monkeypatch):
    import json
    def select(system,user):
        request=json.loads(user)
        assert request["selection_hint"]=="片名声称妈妈已经道歉"
        assert [row["text"] for row in request["source_lines"]]==SOURCE.splitlines()
        return plan_response()
    monkeypatch.setattr(llm,"_h0c_chat_json",select)
    result=llm.repair_transcript(title="片名声称妈妈已经道歉",transcript=SOURCE,source_guarded=True)
    assert [row["text"] for row in result["lines"]]==SOURCE.splitlines()[:5]
    assert all("道歉" not in row["text"] for row in result["lines"])
