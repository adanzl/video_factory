"""A source is not active until its one reusable native script is eligible."""
from contextlib import nullcontext
from copy import deepcopy

import pytest

from app.services.gold_story.collect import admission
from app.services.gold_story.gold_chat import convert, export, status
from app.services.gold_story.gold_chat.repair import GoldChatHumorBelowMin, GoldChatSourceMappingUnavailable
from app.services.gold_story.collect.llm import SourceRejected, ModelOutputError
from app.services.gold_story.gold_chat.source_guard import (
    require_convertible_source, collection_admission_execution, GoldChatSourceNotEligible,
)


@pytest.fixture
def native(monkeypatch):
    record = {"record_hash": "a" * 64, "event_window": None, "input_video_sha256": "b" * 64}
    row = {"id": 12, "source_id": "synthetic", "status": "processing", "payload": {
        "audit": {"pass": True}, "source_fact_record": record,
        "collection_production_admission": admission.admission_pending(record)}}
    state = {"row": row, "ready": False, "calls": 0, "states_seen": [], "failure_calls": 0}
    def get(gid):
        assert gid == 12
        return deepcopy(state["row"])
    def patch(gid, value): state["row"]["payload"].update(deepcopy(value))
    def set_status(gid, *, status, audit):
        state["states_seen"].append(status)
        state["row"]["status"] = status;state["row"]["payload"]["audit"] = deepcopy(audit)
    def load(row, **kw):
        if state["ready"]:
            return {"daily_story": {"dialogue": [{"speaker": "昭昭", "line": "原有话"}],
                "quality": {"semantic_pass": True, "reviewed_content_hash": "body-current"}}}
        return None
    def generate(row, **kw):
        state["calls"] += 1
        assert state["row"]["status"] == "processing"
        require_convertible_source(row)
        state["ready"] = True
    def failure(*args, **kw): state["failure_calls"] += 1
    monkeypatch.setattr(admission.repo_gold_story, "get_story", get)
    monkeypatch.setattr(admission.repo_gold_story, "patch_story_payload", patch)
    monkeypatch.setattr(admission.repo_gold_story, "update_story_status", set_status)
    monkeypatch.setattr(admission, "locked_atomic", nullcontext)
    monkeypatch.setattr(export, "load_gold_chat_for_row", load)
    monkeypatch.setattr(convert, "convert_gold_chat", generate)
    monkeypatch.setattr(status, "record_gold_chat_failure", failure)
    from app.services.gold_story.gold_chat import import_story
    from app.repositories import repo_daily_story
    monkeypatch.setattr(repo_daily_story, "list_all_stories", lambda **kw: [])
    monkeypatch.setattr(import_story, "gold_chat_production_eligibility", lambda *a, **kw: {"ok": True, "reasons": []})
    return state


def test_only_completed_eligible_native_script_activates_source(native):
    result = admission.admit_collected_story(12, config=object())
    assert result["status"] == "active" and result["action"] == "ok"
    assert native["calls"] == 1 and native["states_seen"] == ["active"]
    assert native["row"]["payload"]["collection_production_admission"]["phase"] == "passed"
    assert result["production_admission"]["reviewed_content_hash"] == "body-current"


def test_existing_eligible_script_is_reused_without_generation(native):
    native["ready"] = True
    result = admission.admit_collected_story(12, config=object())
    assert native["calls"] == 0 and result["production_admission"]["reused_eligible_script"]


@pytest.mark.parametrize("error", [TimeoutError("network"), ModelOutputError("malformed JSON"),
    GoldChatSourceMappingUnavailable(previous={"speaker": "昭昭"}, following={"speaker": "昭昭"})])
def test_execution_or_current_plan_failure_is_not_invented_source_rejection(native, monkeypatch, error):
    def fail(*a, **kw): raise error
    monkeypatch.setattr(convert, "convert_gold_chat", fail)
    result = admission.admit_collected_story(12, config=object())
    assert result["status"] == "failed" and result["action"] == "error"
    assert native["row"]["payload"]["audit"]["pass"] is True
    assert native["states_seen"] == ["failed"]


@pytest.mark.parametrize("kind", ["low_humor", "source_rejected"])
def test_authoritative_content_rejection_never_becomes_active(native, monkeypatch, kind):
    error = (GoldChatHumorBelowMin(candidate={}, funny_score=8, threshold=9, evidence={})
             if kind == "low_humor" else SourceRejected("source age core cannot migrate"))
    def fail(*a, **kw): raise error
    monkeypatch.setattr(convert, "convert_gold_chat", fail)
    result = admission.admit_collected_story(12, config=object())
    assert result["action"] == "reject" and native["states_seen"] == ["rejected"]
    assert native["row"]["payload"]["audit"]["pass"] is False
    assert native["row"]["payload"]["collection_source_audit_before_production_rejection"]["pass"] is True
    assert result["production_admission"]["retryable"] is False


def test_converter_returning_no_eligible_export_cannot_publish_pass(native, monkeypatch):
    monkeypatch.setattr(convert, "convert_gold_chat", lambda *a, **kw: None)
    result = admission.admit_collected_story(12, config=object())
    assert result["status"] == "failed" and "eligible" in result["reason"]


def test_manual_archive_while_generating_is_preserved(native, monkeypatch):
    def archive(*a, **kw): native["row"]["status"] = "archived";native["ready"] = True
    monkeypatch.setattr(convert, "convert_gold_chat", archive)
    with pytest.raises(RuntimeError, match="Stale"):
        admission.admit_collected_story(12, config=object())
    assert native["row"]["status"] == "archived" and native["failure_calls"] == 0
    assert native["states_seen"] == []


def test_public_conversion_cannot_enter_unfinished_collection(native):
    row = native["row"]
    with pytest.raises(GoldChatSourceNotEligible): require_convertible_source(row)
    with collection_admission_execution(12):
        require_convertible_source(row)
        with collection_admission_execution(13):
            with pytest.raises(GoldChatSourceNotEligible): require_convertible_source(row)
        require_convertible_source(row)
    with pytest.raises(GoldChatSourceNotEligible): require_convertible_source(row)


def test_internal_scope_does_not_bypass_source_rejection(native):
    native["row"]["status"] = "rejected"
    with collection_admission_execution(12):
        with pytest.raises(GoldChatSourceNotEligible): require_convertible_source(native["row"])


def test_existing_json_without_current_eligibility_does_not_skip_generation(native, monkeypatch):
    from app.services.gold_story.gold_chat import import_story
    native["ready"] = True
    results = iter([{"ok": False, "reasons": ["stale review"]}, {"ok": True}, {"ok": True}])
    monkeypatch.setattr(import_story, "gold_chat_production_eligibility", lambda *a, **kw: next(results))
    got = admission.admit_collected_story(12, config=object())
    assert got["status"] == "active" and native["calls"] == 1
    assert not got["production_admission"]["reused_eligible_script"]


def test_export_file_existence_does_not_bypass_final_gate(native, monkeypatch):
    from app.services.gold_story.gold_chat import import_story
    native["ready"] = True
    monkeypatch.setattr(import_story, "gold_chat_production_eligibility", lambda *a, **kw: {"ok": False, "reasons": ["dedupe or review mismatch"]})
    got = admission.admit_collected_story(12, config=object())
    assert got["status"] == "failed" and native["states_seen"] == ["failed"]


def test_admission_does_not_guess_unknown_scope_as_whole_video():
    with pytest.raises(ValueError, match="explicit"):
        admission.admission_pending({"record_hash": "a" * 64, "input_video_sha256": "b" * 64})


def test_stage_history_is_bound_to_current_admission_owner(native):
    row = native["row"];outcome = {"production_admission": deepcopy(row["payload"]["collection_production_admission"])}
    admission.persist_admission_stages(12, outcome, [{"stage": "production_admission", "elapsed_sec": 2}])
    assert row["payload"]["collection_stage_records"][0]["elapsed_sec"] == 2
    row["payload"]["collection_production_admission"]["run_id"] = "new-owner"
    admission.persist_admission_stages(12, outcome, [{"stage": "stale"}])
    assert row["payload"]["collection_stage_records"][0]["stage"] == "production_admission"


@pytest.mark.parametrize("score", [.1, .4894, .8])
def test_crash_after_published_script_resumes_without_new_generation(native, score):
    native["ready"] = True;native["row"]["auto_score"] = score
    got = admission.resume_completed_admission(deepcopy(native["row"]), config=object())
    assert got["status"] == "active" and native["calls"] == 0


def test_unfinished_crash_recovery_does_not_start_another_generation(native):
    native["row"]["auto_score"] = .8
    assert admission.resume_completed_admission(deepcopy(native["row"]), config=object()) is None
    assert native["calls"] == 0 and native["row"]["status"] == "processing"


def test_composite_score_deferral_cannot_be_forged_by_bare_processing_status(native):
    row=native["row"];p=row["payload"]
    assert admission.defers_composite_score(p,"processing")
    assert not admission.defers_composite_score(p,"active")
    p["collection_production_admission"]["source_record_hash"]="wrong-source"
    assert not admission.defers_composite_score(p,"processing")
    assert not admission.defers_composite_score({"audit":{"pass":True}},"processing")
