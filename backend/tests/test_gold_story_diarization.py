from pathlib import Path

from app.services.gold_story.transcript import aliyun


def test_raw_diarized_speaker_zero_and_turn_changes_are_retained():
    result = aliyun._result({"transcripts": [{"text": "十六分。我得十六分。", "sentences": [
        {"begin_time": 190000, "end_time": 192000, "text": "十六分。", "speaker_id": 0},
        {"begin_time": 194000, "end_time": 196000, "text": "我得十六分。", "speaker_id": 1}]}]},
        {"speaker_diarization": True, "task_id": "actual-task"})
    assert [row["speaker_id"] for row in result["segments"]] == [0, 1]
    assert result["segments"][1]["start"] == 194
    assert result["diagnostics"]["speaker_ids_available"] is True
    assert result["diagnostics"]["speaker_diarization_requested"] is True


def test_missing_speaker_does_not_become_invented_speaker_zero():
    result = aliyun._result({"transcripts": [{"text": "你好。", "sentences": [
        {"begin_time": 0, "end_time": 1000, "text": "你好。"}]}]}, {"speaker_diarization": True})
    assert "speaker_id" not in result["segments"][0]
    assert result["diagnostics"]["speaker_ids_available"] is False


def test_diarized_and_legacy_cache_are_distinct_without_changing_legacy_default(tmp_path):
    from types import SimpleNamespace
    config = SimpleNamespace(dashscope_api_key="test", tts_api_key="", gold_story_media_workspace=tmp_path)
    audio = tmp_path / "audio.wav"; audio.write_bytes(b"synthetic-audio")
    legacy = aliyun.cache_path(audio, config)
    assert legacy == aliyun.cache_path(audio, config, speaker_diarization=False)
    assert legacy != aliyun.cache_path(audio, config, speaker_diarization=True)


def test_completed_cache_recovers_requested_mode_without_network(tmp_path, monkeypatch):
    import json
    from app.config import Config
    cfg = Config(); cfg.gold_story_media_workspace = tmp_path; cfg.dashscope_api_key = "test-key"
    audio = tmp_path / "original.wav"; audio.write_bytes(b"same original track")
    cache = aliyun.cache_path(audio, cfg, speaker_diarization=True); cache.parent.mkdir(parents=True)
    payload = {"transcripts": [{"text": "原话。", "sentences": [
        {"begin_time": 100, "end_time": 500, "text": "原话。", "speaker_id": 0}]}]}
    cache.write_text(json.dumps({"task_id": "saved", "result": payload}))
    monkeypatch.setattr(aliyun, "_request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call cloud")))
    result = aliyun.transcribe_audio(audio, cfg, speaker_diarization=True)
    assert result["diagnostics"]["speaker_diarization_requested"] is True
    hints = aliyun.cached_speaker_evidence(audio, cfg)
    assert hints["task_id"] == "saved"
    assert hints["diarization_requested"] is True
    assert hints["use"] == "auxiliary_only_not_verified_role_identity"
    assert hints["segments"][0]["speaker_id"] == 0
    audio.write_bytes(b"different original track")
    assert aliyun.cached_speaker_evidence(audio, cfg) is None


def test_no_cached_speaker_does_not_trigger_paid_diarization(tmp_path, monkeypatch):
    from app.config import Config
    cfg = Config(); cfg.gold_story_media_workspace = tmp_path; cfg.dashscope_api_key = "test-key"
    audio = tmp_path / "original.wav"; audio.write_bytes(b"source")
    monkeypatch.setattr(aliyun, "_request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not submit")))
    assert aliyun.cached_speaker_evidence(audio, cfg) is None
