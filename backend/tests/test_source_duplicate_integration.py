"""Source summary is recall only; AV evidence survives collection rejection."""
from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

from app.repositories import repo_gold_story as repo
from app.services.gold_story.collect import source_duplicate as av

SUMMARY = "小男孩向画外成年人抱怨妈妈出门上班没有亲他并确认连弟弟也没有亲"
RAW_NEW = "甲" * 25
RAW_OLD = "乙" * 25
PROOF = {"kind": "source_av_fingerprint_v1", "same_underlying_event": True,
         "audio_correlation": .99, "overlap_sec": 75.64,
         "visual_hamming_distances": [4, 4, 3, 9, 0],
         "sources": [{"prepared_sha256": "a" * 64, "cache_path": "/test/cache.json"}]}


def record(summary=SUMMARY, token="a"):
    return {"record_hash": token, "input_video_sha256": token * 64, "event_window": None,
            "source": {"source_story": summary, "source_type": "field", "confidence": .9,
                       "facts": [{"text": RAW_NEW}]},
            "evidence": {"prepared_sha256": token * 64, "prepared_duration_sec": 76}}


def row(no=1, source_record=None):
    return {"id": no, "source_id": f"BVTEST{no}", "title": "已有片段", "story_raw": RAW_OLD,
            "source_fact_record": json.dumps(source_record or record(token="b"))}


def rows_mock(monkeypatch, rows):
    fetch = Mock(return_value=rows)
    monkeypatch.setattr(repo.sql, "fetchall", fetch)
    monkeypatch.setattr(repo.sql, "commit", lambda: None)
    return fetch


@pytest.mark.parametrize("confirmed", [True, False])
def test_raw_miss_summary_recalls_but_only_av_can_reject(monkeypatch, confirmed):
    source = record()
    rows_mock(monkeypatch, [row()])
    assert repo.story_raw_similarity(RAW_NEW, RAW_OLD)[1] < repo.NEAR_DUP_LCS_MIN
    check = Mock(return_value=PROOF if confirmed else None)
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    result = repo.find_near_duplicate(RAW_NEW, source_fact_record=source)
    check.assert_called_once()
    assert check.call_args.args[0] is source
    if confirmed:
        assert result["id"] == 1
        assert result["duplicate_evidence"] == PROOF
    else:
        assert result is None


def test_short_raw_can_still_recall_valid_source_summary(monkeypatch):
    rows_mock(monkeypatch, [row()])
    monkeypatch.setattr(av, "confirm_same_source_event", lambda *_, **_kw: PROOF)
    assert repo.find_near_duplicate("简短原话", source_fact_record=record())["id"] == 1


def test_missing_media_is_a_miss_not_collection_failure(monkeypatch):
    rows_mock(monkeypatch, [row()])
    # Real helper, no mock: evidence has no receipt/media, so it must fail open.
    assert repo.find_near_duplicate(RAW_NEW, source_fact_record=record()) is None


def test_recall_checks_at_most_three_candidates(monkeypatch):
    rows_mock(monkeypatch, [row(n, record(SUMMARY + str(n), chr(98 + n))) for n in range(1, 8)])
    check = Mock(return_value=None)
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    assert repo.find_near_duplicate(RAW_NEW, source_fact_record=record()) is None
    assert check.call_count == 3


def test_highest_summary_candidates_are_checked_first(monkeypatch):
    rows_mock(monkeypatch, [row(1, record(SUMMARY + "额外文字" * 8, "b")),
                            row(2, record(SUMMARY, "c"))])
    check = Mock(side_effect=[None, PROOF])
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    result = repo.find_near_duplicate(RAW_NEW, source_fact_record=record())
    assert check.call_args_list[0].args[1]["record_hash"] == "c"
    assert result["id"] == 1


@pytest.mark.parametrize("field", ["source", "evidence"])
@pytest.mark.parametrize("bad", [None, [], ["bad"], "bad", 1])
def test_bad_current_source_or_evidence_cannot_crash(monkeypatch, field, bad):
    rows_mock(monkeypatch, [row()])
    source = record()
    source[field] = bad
    check = Mock(side_effect=AssertionError("bad source must not reach AV"))
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    assert repo.find_near_duplicate(RAW_NEW, source_fact_record=source) is None
    check.assert_not_called()


@pytest.mark.parametrize("field", ["source", "evidence"])
@pytest.mark.parametrize("bad", [None, [], ["bad"], "bad", 1])
def test_bad_prior_source_or_evidence_skipped_without_hiding_valid_candidate(
    monkeypatch, field, bad,
):
    broken = record(token="c")
    broken[field] = bad
    rows_mock(monkeypatch, [row(1, broken), row(2)])
    check = Mock(return_value=PROOF)
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    result = repo.find_near_duplicate(RAW_NEW, source_fact_record=record())
    assert result["id"] == 2
    check.assert_called_once()


def test_invalid_cached_record_json_skips_to_next(monkeypatch):
    broken = row()
    broken["source_fact_record"] = "{invalid-json"
    rows_mock(monkeypatch, [broken, row(2)])
    monkeypatch.setattr(av, "confirm_same_source_event", lambda *_, **_kw: PROOF)
    assert repo.find_near_duplicate(RAW_NEW, source_fact_record=record())["id"] == 2


def test_original_raw_duplicate_still_uses_existing_gate_without_av(monkeypatch):
    existing = row()
    existing["story_raw"] = RAW_NEW
    rows_mock(monkeypatch, [existing])
    check = Mock(side_effect=AssertionError("legacy raw gate requires no media"))
    monkeypatch.setattr(av, "confirm_same_source_event", check)
    assert repo.find_near_duplicate(RAW_NEW)["id"] == 1
    check.assert_not_called()


def test_insert_passes_actual_record_and_keeps_duplicate_proof(monkeypatch):
    source = record()
    monkeypatch.setattr(repo.sql, "fetchone", lambda *a: None)
    near = Mock(return_value={"id": 7, "source_id": "BVOLD", "ratio": .55,
                              "lcs": 17, "duplicate_evidence": PROOF})
    monkeypatch.setattr(repo, "find_near_duplicate", near)
    result = repo.insert_or_skip(source="bili", source_id="BVNEW", url="", mechanism="M11",
                                structure_type="I", story_raw=RAW_NEW, auto_score=.8,
                                payload={"source_fact_record": source})
    assert near.call_args.kwargs["source_fact_record"] is source
    assert result["reason"] == "duplicate_similar_story"
    assert result["duplicate_evidence"] == PROOF


def test_duplicate_proof_and_similarity_survive_rejection_audit_storage(app_ctx):
    outcome = {"action": "skip", "reason": "duplicate_similar_story", "duplicate_id": 42,
               "similar_source_id": "BVOLD", "similar_ratio": .55, "similar_lcs": 17,
               "duplicate_evidence": PROOF}
    inserted = repo.insert_pending(source="bili", source_id="BVAVREJECT1", url="",
                                   title="同事件", payload={}, outcome=outcome)
    stored = repo.get_story(inserted["id"])
    assert stored["status"] == "rejected"
    audit = stored["payload"]["audit"]
    assert audit["pass"] is False
    for key in ("duplicate_id", "similar_source_id", "similar_ratio", "similar_lcs", "duplicate_evidence"):
        assert audit[key] == outcome[key]


def test_pipeline_early_duplicate_keeps_current_record_and_does_not_reach_h3(
    tmp_path, monkeypatch,
):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p, source_record
    from app.services.gold_story.collect.search import VideoCandidate
    from app.services.gold_story.transcript import transcript as tr
    cfg = Config()
    cfg.gold_story_transcript_dir = tmp_path
    source = record()
    monkeypatch.setattr(tr, "read_transcript_metadata", lambda *a: {})
    monkeypatch.setattr(source_record, "get_record", lambda *a, **k: source)
    monkeypatch.setattr(source_record, "require_usable", lambda r: r["source"])
    monkeypatch.setattr(source_record, "compile_ledger", lambda r: {})
    monkeypatch.setattr(source_record, "story_text", lambda r: RAW_NEW)
    monkeypatch.setattr(source_record, "format_source", lambda r: "source-bound-format")
    near = Mock(return_value={"id": 7, "source_id": "BVOLD", "ratio": .55, "lcs": 17,
                              "duplicate_evidence": PROOF})
    monkeypatch.setattr(repo, "find_near_duplicate", near)
    monkeypatch.setattr(p.llm_steps, "structurize_story",
                        Mock(side_effect=AssertionError("duplicate must stop before H3")))
    candidate = VideoCandidate(source="bili", source_id="BVAVNEW0001", url="", title="姐弟日常",
                               description="", view_count=200000, reply_count=100, keyword="")
    result = p.process_candidate(candidate, config=cfg,
                                 existing_row={"id": 99, "payload": {}},
                                 overwrite_existing=True, clip_transcript={"video_path": "/unused",
                                                                          "transcript_path": str(tmp_path / "source.txt")})
    assert result["action"] == "skip"
    assert result["reason"] == "duplicate_similar_story"
    assert result["duplicate_id"] == 7
    assert result["id"] == 99
    assert result["duplicate_evidence"] == PROOF
    assert result["source_fact_record"] is source
    assert result["source_flow_version"] == source_record.VERSION
    assert near.call_args.kwargs["exclude_id"] == 99
    assert near.call_args.kwargs["source_fact_record"] is source
    assert repo.collection_rejection_audit(result)["duplicate_evidence"] == PROOF

def test_multiple_candidates_share_one_eight_second_total_budget(monkeypatch):
    rows_mock(monkeypatch, [row(n) for n in range(1, 7)])
    clock = [100.0]
    monkeypatch.setattr(repo.time, "monotonic", lambda: clock[0])
    deadlines = []
    def confirm(*args, deadline):
        deadlines.append(deadline)
        clock[0] += 4.1
        return None
    monkeypatch.setattr(av, "confirm_same_source_event", confirm)
    assert repo.find_near_duplicate(RAW_NEW, source_fact_record=record()) is None
    assert deadlines == [108.0, 108.0]  # no third candidate after budget expiry
