"""A completed, current low-humor result terminates; no model transport is used."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.daily_story import quality as q, review
from app.services.gold_story.gold_chat import convert, finalize, repair, status


def row_fixture():
    return {"id": 0, "source_id": "terminal-test", "title": "原始事件", "mechanism": "M6",
            "structure_type": "A", "payload": {"story_raw": "原始事件事实" * 20}}


def candidate(row, score=8):
    chat = {"story_type": "A", "scene_title": "已有事件", "setting": "客厅",
            "dialogue": [{"speaker": "昭昭", "line": "这是原事件里的已有发言。"}],
            "quality": {"structure_score": 80}}
    q.stamp_gold_chat_acceptance_quality(chat, review_issues=[],
        humor={"funny_score": score, "best_moment": "已有发言", "humor_type": "natural"},
        chatter_signals=[], semantic_pass=True, review_contract=q.gold_story_review_contract(row, chat))
    return chat


def forbidden(*args, **kwargs):
    pytest.fail("terminal low humor must not repair, redraft, rebuild, or call a model")


@pytest.fixture(autouse=True)
def no_external_models(monkeypatch):
    from app.services.gold_story.collect import llm
    monkeypatch.setattr(llm, "_chat_json", forbidden)
    monkeypatch.setattr(convert, "_fix_chat_with_llm", forbidden)
    monkeypatch.setattr(convert, "_try_revise_draft", forbidden)
    monkeypatch.setattr(convert, "_retry_structure_pair", forbidden)


@pytest.mark.parametrize("score", [8, 0])
def test_completed_current_body_is_terminal_and_deeply_preserved(score):
    row = row_fixture(); chat = candidate(row, score); before = deepcopy(chat)
    error = repair.completed_humor_failure(chat, review_contract=q.gold_story_review_contract(row, chat))
    assert error is not None
    assert error.reason_code == "humor_below_min" and error.retryable is False
    assert error.candidate_review_status == "failed"
    assert error.funny_score == score and error.threshold == q.HUMOR_PUBLISH_MIN
    assert error.candidate == before and error.candidate is not chat
    assert error.diagnostics["evidence"]["completed"] is True
    assert convert._is_retryable_draft_failure(error) is False
    assert finalize._is_export_repairable(error) is False
    assert chat == before


@pytest.mark.parametrize("mutation", [
    lambda c: c["quality"].pop("humor"),
    lambda c: c["quality"].update(humor_pending=True),
    lambda c: c["quality"].update(semantic_pending=True),
    lambda c: c["quality"].pop("semantic_reviewed_at"),
    lambda c: c["quality"].pop("reviewed_content_hash"),
    lambda c: c["quality"].update(source_stale=True),
    lambda c: c["dialogue"][0].update(line="这已经是另一版正文。"),
    lambda c: c["quality"]["humor"].update(funny_score=True),
    lambda c: c["quality"]["humor"].update(funny_score=-1),
])
def test_missing_incomplete_stale_or_invalid_score_is_not_eliminated(mutation):
    row = row_fixture(); chat = candidate(row); mutation(chat)
    assert repair.completed_humor_failure(chat, review_contract=q.gold_story_review_contract(row, chat)) is None


def test_changed_review_contract_is_not_a_current_low_score():
    row = row_fixture(); chat = candidate(row)
    row["payload"]["closing_intent"] = "新来源契约"
    assert repair.completed_humor_failure(chat, review_contract=q.gold_story_review_contract(row, chat)) is None


@pytest.mark.parametrize("score", [8, 0])
def test_cached_low_score_stops_finalize_before_any_normalization(monkeypatch, score):
    row = row_fixture(); chat = candidate(row, score)
    monkeypatch.setattr(finalize, "apply_final_acceptance_local_patches", forbidden)
    monkeypatch.setattr(review, "run_export_semantic_review", forbidden)
    with pytest.raises(repair.GoldChatHumorBelowMin):
        finalize.run_gold_chat_finalize(chat, row, sid="native", norm_notes=[], payload0=row["payload"],
                                       st0="A", mech0="M6")
    with pytest.raises(repair.GoldChatHumorBelowMin):
        finalize.run_gold_chat_final_acceptance(chat, row, sid="native")


def prepare_fresh_acceptance(monkeypatch, reviews):
    monkeypatch.setattr(review, "collect_export_blocking_local_issues", lambda c: [])
    from app.services.gold_story.gold_chat import validate, patch
    monkeypatch.setattr(validate, "collect_opening_causality_issues", lambda *a, **k: [])
    monkeypatch.setattr(patch, "remap_chat_kinship_metadata", lambda c, theme: (c, theme, []))
    calls = []
    def read(*args, **kwargs):
        calls.append(1); return reviews[min(len(calls)-1, len(reviews)-1)]
    monkeypatch.setattr(review, "run_export_semantic_review", read)
    return calls


def review_result(score, *, completed=True, issues=None):
    return SimpleNamespace(completed=completed,
        humor=None if score is None else {"funny_score": score, "best_moment": "原句", "humor_type": "natural"},
        issues=issues or [], downgraded=[], error="" if completed else "network timeout")


@pytest.mark.parametrize("score", [8, 0])
def test_fresh_completed_low_review_stops_before_semantic_repair(monkeypatch, score):
    row = row_fixture(); chat = candidate(row, 9); chat.pop("quality")
    result = review_result(score, issues=[{"source_audit_failed": True, "lines": [1], "desc": "已有事实问题"}])
    calls = prepare_fresh_acceptance(monkeypatch, [result])
    with pytest.raises(repair.GoldChatHumorBelowMin) as caught:
        finalize.run_gold_chat_final_acceptance(chat, row, sid="fresh", preserve_dialogue=True)
    assert len(calls) == 1
    error = caught.value
    assert error.candidate["quality"]["humor"]["funny_score"] == score
    assert error.candidate["quality"]["semantic_pass"] is False
    assert error.candidate["quality"]["review_issues"] == result.issues
    assert repair.completed_humor_failure(error.candidate,
        review_contract=q.gold_story_review_contract(row, error.candidate)) is not None


def test_nine_does_not_bypass_source_fact_gate(monkeypatch):
    row = row_fixture(); chat = candidate(row, 9); chat.pop("quality")
    result = review_result(9, issues=[{"source_audit_failed": True, "lines": [1], "desc": "事实错归属"}])
    prepare_fresh_acceptance(monkeypatch, [result])
    with pytest.raises(finalize.GoldChatSemanticBlocked):
        finalize.run_gold_chat_final_acceptance(chat, row, sid="nine", preserve_dialogue=True)


def test_incomplete_timeout_retains_existing_same_body_retry(monkeypatch):
    row = row_fixture(); chat = candidate(row); chat.pop("quality")
    calls = prepare_fresh_acceptance(monkeypatch, [review_result(8, completed=False)])
    monkeypatch.setattr(finalize, "_demote_nonattributed_citation_issues", lambda result, c: result)
    monkeypatch.setattr(finalize, "_demote_verbatim_source_quirks", lambda result, *a, **k: result)
    with pytest.raises(finalize.GoldChatAcceptanceIncomplete):
        finalize.run_gold_chat_final_acceptance(chat, row, sid="timeout", preserve_dialogue=True)
    assert len(calls) == 2


@pytest.mark.parametrize("base", [ValueError, RuntimeError])
def test_retryable_false_precedes_generic_exception_type(base):
    error = base("do not retry"); error.retryable = False
    assert convert._is_retryable_draft_failure(error) is False
    assert convert._is_retryable_draft_failure(base("ordinary failure")) is True


def minimal_convert(monkeypatch):
    monkeypatch.setattr(convert, "_persist_m5_h_contract_if_needed", lambda r: r)
    monkeypatch.setattr(convert, "_resolve_structure_row", lambda r: (r, []))
    monkeypatch.setattr(convert, "_persist_structure_correction", lambda r, notes: r)
    rebuild = []
    monkeypatch.setattr(convert, "_rebuild_h3a_h3b_on_convert", lambda r: rebuild.append(1) or r)
    monkeypatch.setattr(convert, "_recover_source_shape_candidate", lambda r: None)
    monkeypatch.setattr(convert, "apply_gold_chat_normalizations", lambda c, **kw: (c, []))
    monkeypatch.setattr(convert, "_realign_j_role_speakers", lambda c, **kw: c)
    monkeypatch.setattr(convert, "_refine_after_normalize", lambda c, *a, **kw: c)
    monkeypatch.setattr(convert, "_ensure_gold_chat_min_chars", lambda c, **kw: (c, []))
    return rebuild


@pytest.mark.parametrize("score", [8, 0])
def test_low_final_result_never_repairs_redrafts_or_rebuilds(monkeypatch, score):
    row = row_fixture(); rebuild = minimal_convert(monkeypatch); drafts = []
    def draft(r, **kwargs):
        drafts.append(1); return {"story_type": "A", "dialogue": [{"speaker": "昭昭", "line": "已有事实。"}]}
    monkeypatch.setattr(convert, "gold_story_to_gold_chat", draft)
    def final(c, r, **kwargs):
        checked = candidate(r, score)
        raise repair.completed_humor_failure(checked, review_contract=q.gold_story_review_contract(r, checked))
    monkeypatch.setattr(finalize, "run_gold_chat_finalize", final)
    with pytest.raises(repair.GoldChatHumorBelowMin): convert.convert_gold_chat(row)
    assert drafts == [1] and rebuild == [1]


def marker_row(score=8):
    row = row_fixture(); chat = candidate(row, score)
    row["payload"].update(source_fact_record={"record_hash": "a"*64},
        gold_chat_quality_rejection={"reason_code": "humor_below_min", "funny_score": score, "threshold": 9,
            "reviewed_content_hash": chat["quality"]["reviewed_content_hash"], "source_record_hash": "a"*64,
            "automatic_retry": False, "evidence_path": "native-result.json"},
        gold_chat_review_status="candidate_failed", gold_chat_failed_candidate={"candidate": chat, "candidate_source": "current"})
    return row


def test_marker_blocks_before_contract_or_model_work(monkeypatch):
    row = marker_row()
    monkeypatch.setattr(convert, "_persist_m5_h_contract_if_needed", forbidden)
    monkeypatch.setattr(convert, "gold_story_to_gold_chat", forbidden)
    monkeypatch.setattr(status, "gold_chat_candidate_contract", lambda r: {})
    with pytest.raises(repair.GoldChatHumorBelowMin) as caught: convert.convert_gold_chat(row)
    assert caught.value.diagnostics["evidence"]["evidence_path"] == "native-result.json"


@pytest.mark.parametrize("change", ["source", "threshold", "nine", "incomplete_marker"])
def test_marker_does_not_block_new_source_or_now_eligible_score(monkeypatch, change):
    row = marker_row()
    if change == "source": row["payload"]["source_fact_record"]["record_hash"] = "b"*64
    elif change == "threshold": monkeypatch.setattr(q, "HUMOR_PUBLISH_MIN", 8)
    elif change == "nine": row["payload"]["gold_chat_quality_rejection"]["funny_score"] = 9
    else: row["payload"]["gold_chat_quality_rejection"].pop("reviewed_content_hash")
    assert status.gold_chat_terminal_humor_failure(row) is None


def test_marker_never_mislabels_a_different_body():
    row = marker_row(); row["payload"]["gold_chat_failed_candidate"]["candidate"]["dialogue"][0]["line"] = "不同的当前候选。"
    error = status.gold_chat_terminal_humor_failure(row)
    assert error is not None and error.candidate is None


def test_terminal_score_is_failed_with_evidence_not_pending(app_ctx):
    from app.repositories import repo_gold_story
    result = repo_gold_story.insert_or_skip(source="bilibili", source_id="terminal-db",
        url="https://example.invalid/terminal", mechanism="M6", structure_type="A",
        story_raw="完整事实来源"*15, payload={"setting": "客厅", "source_fact_record": {"record_hash": "a"*64}},
        title="原事件", conflict_core="原冲突", auto_score=.8, status="active")
    row = repo_gold_story.get_story(result["id"])
    # The explicit source contract is supplied by the converter; status must retain it.
    chat = candidate(row, 8); error = repair.completed_humor_failure(chat, review_contract=q.gold_story_review_contract(row, chat))
    error.gold_chat_candidate_contract = {"contract": q.gold_story_review_contract(row), "source_raw": "已绑定来源"}
    repo_gold_story.patch_story_payload(row["id"], {"gold_chat_review_status": "review_pending",
                                                   "gold_chat_review_pending_candidate": {"dialogue": []}})
    status.record_gold_chat_failure(row["id"], error, stage="finalize")
    payload = repo_gold_story.get_story(row["id"])["payload"]
    assert payload["gold_chat_review_status"] == "candidate_failed"
    assert payload["gold_chat_review_pending_candidate"] is None
    failed = status.gold_chat_failed_candidate_from_payload(payload)
    assert failed["retryable"] is False and failed["needs_manual_review"] is False
    assert failed["reason_code"] == "humor_below_min" and failed["funny_score"] == 8 and failed["threshold"] == 9
    assert failed["candidate"]["quality"]["humor"]["funny_score"] == 8
    assert failed["evidence"]["reviewed_content_hash"] == chat["quality"]["reviewed_content_hash"]
    assert payload["gold_chat_quality_rejection"]["automatic_retry"] is False
    assert status.gold_chat_terminal_humor_failure(repo_gold_story.get_story(row["id"])) is not None
    recovery = status.gold_chat_recovery(repo_gold_story.get_story(row["id"]))
    assert recovery["revision"] is None
    assert recovery["reason_code"] == "humor_below_min" and recovery["retryable"] is False
