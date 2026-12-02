from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from app.quality.source_duration import source_audio_min_duration, source_cues_complete
from app.quality.tts_audio import check_tts_audio
from app.quality.final_video import check_merged_video


def fixture_data():
    lines = [{"speaker": "昭昭", "line": "你是我亲爹吗？"}, {"speaker": "爸爸", "line": "你想知道就先给我200块钱。"}]
    story = {"dialogue": lines, "source_raw": "原片事实", "quality": {"pass": True}}
    segments = [{"segment_index": 1, "dialogue": [{"speaker": d["speaker"], "text": d["line"]} for d in lines]}]
    job = {"pipeline": "chat", "script_json": {"daily_story_id": 1, "source_raw": "原片事实", "narration": "".join(d["line"] for d in lines)}}
    return job, segments, story


def test_bound_source_uses_natural_duration_only():
    job, segments, story = fixture_data()
    with patch("app.quality.source_duration.repo_daily_story.get_story", return_value={"story": story}), patch("app.quality.source_duration.has_complete_source_structure", return_value=True):
        minimum = source_audio_min_duration(job, segments)
        assert minimum is not None and 0 < minimum < 5
        segments[0]["dialogue"].pop()
        assert source_audio_min_duration(job, segments) is None


@pytest.mark.parametrize("change", ["unreviewed", "invalid_binding", "different_source", "empty", "standard", "altered_narration"])
def test_ineligible_source_keeps_default_minimum(change):
    job, segments, story = fixture_data()
    if change == "unreviewed": story["quality"]["pass"] = False
    if change == "different_source": job["script_json"]["source_raw"] = "别的原片"
    if change == "empty": segments.clear()
    if change == "standard": job["pipeline"] = "standard"
    if change == "altered_narration": job["script_json"]["narration"] = "删掉了一句"
    with patch("app.quality.source_duration.repo_daily_story.get_story", return_value={"story": story}), patch("app.quality.source_duration.has_complete_source_structure", return_value=change != "invalid_binding"):
        assert source_audio_min_duration(job, segments) is None


def test_cues_require_every_line_in_order_and_positive_duration():
    _, segments, _ = fixture_data()
    cues = [SimpleNamespace(segment_index=1, text=d["text"], duration_sec=2) for d in segments[0]["dialogue"]]
    assert source_cues_complete(segments, cues)
    assert not source_cues_complete(segments, cues[:-1])
    assert not source_cues_complete(segments, cues[::-1])
    cues[0].duration_sec = 0
    assert not source_cues_complete(segments, cues)


def test_short_source_quality_still_rejects_truncation_and_silence(tmp_path: Path):
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"x")
    loudness = SimpleNamespace(integrated_lufs=None, true_peak_dbtp=-1)
    silence = SimpleNamespace(max_gap_sec=0, leading_silence_sec=0, trailing_silence_sec=0)
    assert check_tts_audio(audio, 10, loudness=loudness, silence=silence, min_duration_sec=7).level == "pass"
    assert check_tts_audio(audio, 3, loudness=loudness, silence=silence, min_duration_sec=7).level == "major"
    assert check_tts_audio(audio, 10, loudness=loudness, silence=silence).level == "major"
    silence.max_gap_sec = 100
    assert check_tts_audio(audio, 10, loudness=loudness, silence=silence, min_duration_sec=7).level == "major"
    with patch("app.quality.final_video.probe_duration", return_value=10):
        assert check_merged_video(audio, loudness=loudness, min_duration_sec=9.75).level == "pass"
        assert check_merged_video(audio, loudness=loudness).level == "major"
    with patch("app.quality.final_video.probe_duration", return_value=5):
        assert check_merged_video(audio, loudness=loudness, min_duration_sec=9.75).level == "major"
