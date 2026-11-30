"""长视频先定位短窗，禁止为粗索引整片高密度OCR。"""
import pytest
from app.config import Config
from app.services.gold_story.transcript import transcript as tx
from app.services.gold_story.transcript import detect


def setup_source(tmp_path,monkeypatch,candidates=None):
    cfg=Config();cfg.gold_story_media_workspace=tmp_path;cfg.gold_story_collection_max_duration_sec=1800
    cfg.gold_story_asr_provider="fun-asr";cfg.gold_story_ocr_fps=2.;cfg.gold_story_ocr_max_frames=80
    sid="BV1INDEX0001";video=tmp_path/"downloads"/(sid+".mp4");video.parent.mkdir();video.write_bytes(b"video")
    monkeypatch.setattr(detect,"probe_duration",lambda *a:1606.)
    monkeypatch.setattr(tx,"read_transcript_metadata",lambda *a:{"download":{"duration":1606},"transcript_candidates":candidates or []})
    monkeypatch.setattr(tx,"download_media",lambda *a:pytest.fail("不应重复下载"))
    monkeypatch.setattr(tx,"extract_audio_wav",lambda *a,**k:tmp_path/"audio.wav")
    return cfg,sid


def segments():return [{"start":10.,"end":12.,"text":"问题"},{"start":13.,"end":15.,"text":"回答"}]


def test_low_quality_timed_cache_is_valid_for_location_only(tmp_path,monkeypatch):
    cfg,sid=setup_source(tmp_path,monkeypatch,[{"source":"asr","quality_score":.1,"segments":segments()}])
    monkeypatch.setattr(tx.gs_aliyun,"transcribe_audio",lambda *a:pytest.fail("已有时序索引不应识别整片"))
    monkeypatch.setattr(tx.gs_subtitle_ocr,"transcribe_video_ocr_subprocess",lambda *a,**k:pytest.fail("不应OCR整片"))
    result=tx.collection_source(sid,cfg)
    assert result["segments"]==segments() and result["index_only"] is True


def test_missing_cache_uses_configured_cloud_asr_not_full_video_ocr(tmp_path,monkeypatch):
    cfg,sid=setup_source(tmp_path,monkeypatch)
    monkeypatch.setattr(tx.gs_aliyun,"transcribe_audio",lambda *a:{"segments":segments()})
    monkeypatch.setattr(tx.gs_subtitle_ocr,"transcribe_video_ocr_subprocess",lambda *a,**k:pytest.fail("有语音不应OCR粗索引"))
    result=tx.collection_source(sid,cfg)
    assert result["index_source"]=="asr" and result["segments"]==segments()
    assert cfg.gold_story_ocr_fps==2.


def test_no_speech_recovery_has_total_sample_budget_and_does_not_change_clip_config(tmp_path,monkeypatch):
    cfg,sid=setup_source(tmp_path,monkeypatch)
    def no_speech(*a):raise tx.gs_aliyun.NoSpeechError("no speech")
    monkeypatch.setattr(tx.gs_aliyun,"transcribe_audio",no_speech)
    def sparse(*a,**kwargs):
        assert kwargs["config"] is not cfg
        assert kwargs["config"].gold_story_ocr_fps*kwargs["duration_sec"]<80
        return {"segments":[{"timestamp_sec":10.,"end_sec":10.,"text":"问题"},
                            {"timestamp_sec":30.,"end_sec":30.,"text":"回答"}]}
    monkeypatch.setattr(tx.gs_subtitle_ocr,"transcribe_video_ocr_subprocess",sparse)
    assert tx.collection_source(sid,cfg)["index_source"]=="sparse_ocr"
    assert cfg.gold_story_ocr_fps==2.


def test_cloud_fault_does_not_become_silent_content_rejection_or_ocr_fallback(tmp_path,monkeypatch):
    cfg,sid=setup_source(tmp_path,monkeypatch)
    def unavailable(*a):raise TimeoutError("cloud unavailable")
    monkeypatch.setattr(tx.gs_aliyun,"transcribe_audio",unavailable)
    monkeypatch.setattr(tx.gs_subtitle_ocr,"transcribe_video_ocr_subprocess",lambda *a,**k:pytest.fail("服务故障不能伪装成无语音"))
    with pytest.raises(TimeoutError):tx.collection_source(sid,cfg)


def test_missing_timestamp_index_is_execution_error_not_story_rejection(tmp_path,monkeypatch):
    cfg,sid=setup_source(tmp_path,monkeypatch)
    monkeypatch.setattr(tx.gs_aliyun,"transcribe_audio",lambda *a:{"text":"没有时间轴","segments":[]})
    with pytest.raises(tx.CollectionIndexUnavailable):tx.collection_source(sid,cfg)
