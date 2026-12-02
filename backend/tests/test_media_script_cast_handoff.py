"""Regression for a four-person script cast lost in persisted segment rows."""
import copy

from app.services.media.media_mgr import _restore_script_segment_speakers
from app.services.segment.clip.video_agnes import _stabilize_motion_prompt


def test_clip_handoff_retains_four_person_script_despite_partial_db_layout():
    source = {"segment_index": 3, "speakers": ["昭昭", "灿灿", "妈妈", "爸爸"],
              "cast": ["爸爸"], "dialogue": [{"speaker": "妈妈", "text": "这次怎么样？"}]}
    job = {"info": {"daily_story_id": 1}, "script_json": {"content_style": "daily_story", "segments": [source]}}
    before = copy.deepcopy(job)
    db_row = {"segment_index": 3, "dialogue": source["dialogue"]}
    _restore_script_segment_speakers([db_row], job)
    motion = _stabilize_motion_prompt(
        "画面左边是昭昭，右边是灿灿，爸爸站在沙发旁。三人全程在画面内。两人一起看向妈妈。",
        speakers=db_row.get("speakers"),
    )
    assert "4人同框全程可见" in motion
    assert all(name in motion for name in source["speakers"])
    assert "2人同框" not in motion and "三人全程在画面内" not in motion
    assert "两人一起看向妈妈" in motion  # a two-person action is not a whole-frame count lock
    assert "各自保持首帧站位" in motion
    assert "从左到右是" not in motion  # partial layout does not invent the fourth position
    assert job == before and db_row["speakers"] is not source["speakers"]


def test_legacy_or_non_daily_rows_keep_their_existing_speaker_context():
    for job in [None, {"script_json": {"segments": []}},
                {"script_json": {"content_style": "daily_story", "segments": [{"segment_index": 1}]}}]:
        row = {"segment_index": 1, "speakers": ["昭昭", "灿灿"]}
        before = copy.deepcopy(row)
        _restore_script_segment_speakers([row], job)
        assert row == before


def test_script_metadata_is_joined_by_index_not_list_order():
    job = {"info": {"daily_story_id": 1}, "script_json": {"content_style": "daily_story", "segments": [
        {"segment_index": 5, "speakers": ["昭昭", "灿灿", "妈妈", "爸爸"]},
        {"segment_index": 1, "speakers": ["昭昭", "灿灿", "爸爸"]},
    ]}}
    rows = [{"segment_index": 1}, {"segment_index": 5}]
    _restore_script_segment_speakers(rows, job)
    assert rows[0]["speakers"] == ["昭昭", "灿灿", "爸爸"]
    assert rows[1]["speakers"] == ["昭昭", "灿灿", "妈妈", "爸爸"]



def test_silent_parent_not_forced_into_every_shot_by_sticky_roster():
    from app.services.script.image_prompt import _daily_speakers_of
    roster = ["昭昭", "灿灿", "妈妈", "爸爸"]
    speaking = {"segment_index": 3, "speakers": roster, "cast": ["爸爸"],
                "dialogue": [{"speaker": "妈妈", "text": "这次成绩如何？"}]}
    silent = {"segment_index": 6, "speakers": roster, "cast": ["爸爸"],
              "dialogue": [{"speaker": "爸爸", "text": "你考了几分？"}]}
    job = {"info": {"daily_story_id": 1}, "script_json": {"segments": [speaking, silent]}}
    rows = [{"segment_index": 3}, {"segment_index": 6}]
    _restore_script_segment_speakers(rows, job)
    assert set(rows[0]["speakers"]) == {"昭昭", "灿灿", "妈妈", "爸爸"}
    assert set(rows[1]["speakers"]) == {"昭昭", "灿灿", "爸爸"}
    assert rows[0]["speakers"] == _daily_speakers_of(speaking)
    assert rows[1]["speakers"] == _daily_speakers_of(silent)
