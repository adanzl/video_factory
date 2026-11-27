"""金故事 H0b 逐字稿工具测试。"""

from __future__ import annotations

import pytest

from app.services.gold_story.transcript.download import parse_media_ref
from app.services.gold_story.transcript import (
    format_dialogue_transcript,
    format_transcript_display,
    normalize_bv,
    read_source_list,
)


def test_normalize_bv_from_id():
    assert normalize_bv("BV1kfDTBXEfu") == "BV1kfDTBXEfu"


def test_normalize_bv_from_url():
    assert (
        normalize_bv("https://www.bilibili.com/video/BV1kfDTBXEfu")
        == "BV1kfDTBXEfu"
    )


def test_normalize_bv_invalid():
    with pytest.raises(ValueError, match="not a BV"):
        normalize_bv("not-a-bv")


def test_parse_douyin_ref():
    ref = parse_media_ref(
        "https://www.douyin.com/video/7123456789012345678",
        platform="douyin",
    )
    assert ref.source == "douyin"
    assert ref.source_id == "7123456789012345678"


def test_read_source_list(tmp_path):
    path = tmp_path / "bv.txt"
    path.write_text(
        "# comment\nBV1aaa111111\n\nhttps://www.bilibili.com/video/BV2bbb222222\n",
        encoding="utf-8",
    )
    assert read_source_list(path) == [
        "BV1aaa111111",
        "https://www.bilibili.com/video/BV2bbb222222",
    ]


def test_format_transcript_display_keeps_newlines():
    raw = "第一句\n第二句"
    assert format_transcript_display(raw) == raw


def test_format_transcript_display_splits_on_punctuation():
    raw = "已经睡了。你还醒着！别吵了？"
    assert format_transcript_display(raw) == "已经睡了。\n你还醒着！\n别吵了？"


def test_format_transcript_display_splits_on_comma():
    raw = "第一句,第二句,第三句"
    assert format_transcript_display(raw) == "第一句,\n第二句,\n第三句"


def test_transcribe_preserves_cross_check_in_result_metadata_and_cache(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx

    cfg = Config()
    cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    cfg.gold_story_media_workspace = tmp_path / "media"
    cross = {"available": True, "passed": False, "agreement": 0.043}
    candidates = [{"source": "ocr", "text": "评论文字拼接", "segments": [{"start": 0, "end": 1, "text": "评论文字拼接"}]},
                  {"source": "asr", "text": "音频对白", "segments": [{"start": 0, "end": 1, "text": "音频对白"}]}]
    monkeypatch.setattr(tx, "download_media", lambda *_a: SimpleNamespace(
        video_path=tmp_path / "video.mp4", metadata={"duration": 60, "title": "字幕测试"}))
    monkeypatch.setattr(tx, "extract_audio_wav", lambda *_a, **_kw: tmp_path / "audio.wav")
    monkeypatch.setattr(tx, "_resolve_transcription", lambda **_kw: {
        "text": "评论文字拼接", "engine": "rapidocr", "model": "test", "source": "ocr", "cross_check": cross,
        "candidates": candidates,
    })
    result = tx.transcribe_media("BV1pA4m1378V", config=cfg, skip_existing=False)
    assert result["cross_check"] == cross
    assert json.loads(Path(result["metadata_path"]).read_text())["cross_check"] == cross
    assert json.loads(Path(result["metadata_path"]).read_text())["transcript_candidates"] == candidates
    monkeypatch.setattr(tx, "download_media", lambda *_a: pytest.fail("缓存命中不得重下视频"))
    cached = tx.transcribe_media("BV1pA4m1378V", config=cfg)
    assert cached["action"] == "skip"
    assert cached["cross_check"] == cross
    assert cached["transcript_candidates"] == result["transcript_candidates"] == candidates


def test_resolve_transcription_retains_both_sources_and_segments(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx

    cfg = Config()
    cfg.gold_story_transcript_cross_check = True
    text = "姐姐让我洗碗，弟弟说他要写作业。"
    segments = [{"start": 0, "end": 3, "text": text}]
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *_a, **_kw: True)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", lambda *_a, **_kw: {
        "source": "ocr", "text": text, "segments": segments, "avg_confidence": 0.9})
    monkeypatch.setattr(tx.gs_whisper, "transcribe_audio", lambda *_a, **_kw: {
        "text": text, "segments": segments, "engine": "faster-whisper", "model": "test"})
    result = tx._resolve_transcription(video_path=tmp_path / "video.mp4", audio_path=tmp_path / "audio.wav",
        ref=parse_media_ref("BV1pA4m1378V"), cfg=cfg, workspace=tmp_path, prompt=None)
    assert result["cross_check"]["b_source"] == "asr"
    assert result["cross_check"]["passed"] is True
    assert {row["source"] for row in result["candidates"]} == {"ocr", "asr"}
    assert all(row["text"] == text and row["segments"] == segments for row in result["candidates"])


def test_transcript_metadata_does_not_apply_to_different_output(tmp_path):
    import json
    from app.config import Config
    from app.services.gold_story.transcript.transcript import read_transcript_metadata

    cfg = Config()
    cfg.gold_story_media_workspace = tmp_path
    (tmp_path / "metadata").mkdir()
    (tmp_path / "metadata" / "BV1pA4m1378V.json").write_text(json.dumps({
        "transcript_path": str(tmp_path / "old.txt"),
        "cross_check": {"available": True, "passed": True},
    }))
    assert read_transcript_metadata(cfg, "BV1pA4m1378V", tmp_path / "new.txt") == {}


@pytest.mark.parametrize("state", ["legacy", "cleared", "unusable"])
def test_export_respects_current_transcript_state_without_deleting_evidence(tmp_path, state):
    import json
    from pathlib import Path
    from app.config import Config
    from app.services.gold_story.export_story import export_story_files, load_transcript_for_row

    cfg = Config()
    cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    cfg.gold_story_transcript_dir.mkdir()
    sid = "BV1pA4m1378V"
    raw = cfg.gold_story_transcript_dir / f"{sid}.txt"
    repaired = cfg.gold_story_transcript_dir / f"{sid}.repaired.txt"
    raw.write_text("本轮原始转写")
    repaired.write_text("上一轮修复稿")
    payload = {}
    if state == "cleared":
        payload = {"transcript_repaired_path": None, "transcript_status": "usable"}
    elif state == "unusable":
        payload = {"transcript_repaired_path": str(repaired), "transcript_status": "unusable",
                   "transcript_failure_reason": "交叉验证未通过", "source_inputs": ["replies"]}
    row = {"id": 160, "source_id": sid, "payload": payload}
    display = load_transcript_for_row(row, config=cfg)
    paths = export_story_files(source_id=sid, row=row, config=cfg)
    exported = json.loads(Path(paths["json"]).read_text())
    expected_main = {"legacy": "上一轮修复稿", "cleared": "本轮原始转写", "unusable": ""}[state]
    for result in [display, exported]:
        assert result["transcript"] == expected_main
        assert result["transcript_raw"] == "本轮原始转写"
        assert result["transcript_repaired"] == ("上一轮修复稿" if state == "legacy" else "")
        if state != "legacy":
            assert result["transcript_repaired_path"] is None
        if state == "unusable":
            assert result["source_inputs"] == ["replies"]
            assert result["transcript_failure_reason"] == "交叉验证未通过"
    assert repaired.read_text() == "上一轮修复稿"


def test_collection_clip_transcribes_new_media_without_overwriting_original(monkeypatch, tmp_path):
    from pathlib import Path
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tr
    from app.utils import async_util
    cfg = Config(); cfg.gold_story_media_workspace = tmp_path
    original = tmp_path / 'original.txt'; original.write_text('完整原文')
    commands = []
    monkeypatch.setattr(tr.shutil, 'which', lambda _: 'ffmpeg')
    monkeypatch.setattr(async_util, 'run_subprocess_cmd', lambda cmd, **kw: commands.append(cmd))
    monkeypatch.setattr(tr, 'extract_audio_wav', lambda *a, **kw: tmp_path / 'new-audio.wav')
    seen = []
    def transcribe(**kw):
        seen.append(kw)
        return {'text': '新识别的片段', 'source': 'ocr', 'candidates': [], 'cross_check': {'passed': True}}
    monkeypatch.setattr(tr, '_resolve_transcription', transcribe)
    result = tr.transcribe_collection_clip('BV1TEST00001',
        {'video_path': str(tmp_path / 'full.mp4'), 'duration_sec': 800, 'index_source': 'asr'},
        {'start_sec': 100, 'end_sec': 140}, cfg)
    assert commands[0][commands[0].index('-ss') + 1] == '100.0'
    assert commands[0][commands[0].index('-t') + 1] == '40.0'
    assert seen[0]['duration_sec'] == 40
    assert result['source_clip']['segment_time_origin_sec'] == 100
    assert original.read_text() == '完整原文'
    assert 'collection_clips' in result['transcript_path']
    assert tr.read_transcript_metadata(cfg, 'BV1TEST00001', Path(result['transcript_path']))['source_clip'] == result['source_clip']


@pytest.mark.parametrize('quality,enabled,ready,detected,ocr_fails,expected', [
    (.2, True, True, False, False, 1), (.9, True, True, False, False, 0),
    (.2, False, True, False, False, 0), (.2, True, False, False, False, 0),
    (.2, True, True, True, True, 1), (.2, True, True, False, True, 1),
])
def test_low_quality_asr_recovers_missed_subtitles_once(tmp_path, monkeypatch, quality, enabled, ready, detected, ocr_fails, expected):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config(); cfg.gold_story_ocr_enabled = enabled; cfg.gold_story_ocr_quality_min = .55
    calls = []
    monkeypatch.setattr(tx.gs_subtitle_ocr, 'should_try_ocr', lambda *a, **kw: detected)
    monkeypatch.setattr(tx.gs_subtitle_ocr, 'ocr_models_ready', lambda *a: ready)
    def ocr(*a, **kw):
        calls.append(1)
        if ocr_fails: raise RuntimeError('OCR engine error')
        return {'source': 'ocr', 'text': '今天轮到你洗碗', 'quality_score': .9, 'segments': []}
    monkeypatch.setattr(tx.gs_subtitle_ocr, 'transcribe_video_ocr_subprocess', ocr)
    monkeypatch.setattr(tx.gs_whisper, 'transcribe_audio', lambda *a, **kw: {'text': '今天轮到洗碗'})
    monkeypatch.setattr(tx.gs_transcript_merge, 'score_transcript_text', lambda *a, **kw: quality)
    result = tx._resolve_transcription(video_path=tmp_path/'v.mp4', audio_path=tmp_path/'a.wav',
        ref=parse_media_ref('BV1pA4m1378V'), cfg=cfg, workspace=tmp_path, prompt=None)
    assert len(calls) == expected
    assert ('ocr' in {r['source'] for r in result['candidates']}) == (expected == 1 and not ocr_fails)
    if expected and not ocr_fails:
        assert result['cross_check']['available'] is True


@pytest.mark.parametrize("env_value,expected", [(None, True), ("false", False)])
def test_whisper_vad_config_default_and_explicit_false(monkeypatch, env_value, expected):
    import app.config as config_module

    # Config.reload 会用 .env 覆盖环境变量；隔离磁盘配置，只验证默认值与显式值。
    monkeypatch.setattr(config_module, "load_dotenv", lambda *_a, **_kw: None)
    monkeypatch.delenv("GOLD_STORY_WHISPER_VAD_FILTER", raising=False)
    if env_value is not None:
        monkeypatch.setenv("GOLD_STORY_WHISPER_VAD_FILTER", env_value)
    assert config_module.Config().gold_story_whisper_vad_filter is expected


@pytest.fixture
def whisper_stub(tmp_path, monkeypatch):
    """只替换解码器，不加载/下载 Whisper 模型；参数对照本地真实 API。"""
    import inspect
    from types import SimpleNamespace

    import faster_whisper
    from app.config import Config

    signature = inspect.signature(faster_whisper.WhisperModel.transcribe)
    cfg = Config()
    cfg.whisper_model_dir = tmp_path / "models"
    cfg.gold_story_whisper_model = "small-zh"
    cfg.gold_story_whisper_device = "cpu"
    cfg.gold_story_whisper_compute_type = "int8"
    cfg.gold_story_whisper_vad_filter = True
    (cfg.whisper_model_dir / cfg.gold_story_whisper_model).mkdir(parents=True)
    state = SimpleNamespace(
        cfg=cfg, audio=tmp_path / "audio.wav", calls=[], model_calls=[], segments=[],
        info=SimpleNamespace(language="zh", duration=90.0, duration_after_vad=12.0),
    )

    class LocalModel:
        def __init__(self, model_path, **kwargs):
            state.model_calls.append((model_path, kwargs))

        def transcribe(self, audio, **kwargs):
            signature.bind(self, audio, **kwargs)
            state.calls.append((audio, kwargs))
            assert len(state.calls) == 1, "不得回退无 VAD 或重跑整段音频"
            return iter(state.segments), state.info

    monkeypatch.setattr(faster_whisper, "WhisperModel", LocalModel)
    return state


def _whisper_segment(text, *, start=2.0, end=5.0, logprob=-0.2, compression=1.1, no_speech=0.02):
    from faster_whisper.transcribe import Segment, Word

    return Segment(
        id=1, seek=0, start=start, end=end, text=text, tokens=[1, 2],
        avg_logprob=logprob, compression_ratio=compression,
        no_speech_prob=no_speech, temperature=0.0,
        words=[Word(start=start, end=end, word=text, probability=0.95)],
    )


@pytest.mark.parametrize("vad_enabled", [False, True])
def test_whisper_safe_decode_uses_local_model_and_respects_vad(whisper_stub, vad_enabled, caplog):
    from app.services.gold_story.transcript.whisper import transcribe_audio

    state = whisper_stub
    state.cfg.gold_story_whisper_vad_filter = vad_enabled
    state.segments = [_whisper_segment(" 不是三十，是三百。 ")]
    result = transcribe_audio(state.audio, state.cfg, prompt="人物称呼")
    assert state.model_calls == [(str(state.cfg.whisper_model_dir / "small-zh"),
                                  {"device": "cpu", "compute_type": "int8"})]
    audio, options = state.calls[0]
    assert audio == str(state.audio)
    assert options["language"] == "zh"
    assert options["initial_prompt"] == "人物称呼"
    assert options["vad_filter"] is vad_enabled
    assert options["condition_on_previous_text"] is False
    assert options["temperature"] == 0.0
    assert options["word_timestamps"] is True  # 静音阈值的必要条件
    assert options["hallucination_silence_threshold"] == 2.0
    # 重复惩罚/禁重复 ngram 会扭曲真实反复问答，使用库的中性默认值。
    assert options.get("repetition_penalty", 1.0) == 1.0
    assert options.get("no_repeat_ngram_size", 0) == 0
    assert result["text"] == "不是三十，是三百。"
    assert result["segments"][0]["text"] == " 不是三十，是三百。 "
    assert result["segments"][0]["words"] == [
        {"start": 2.0, "end": 5.0, "word": " 不是三十，是三百。 ", "probability": 0.95}]
    assert result["diagnostics"]["duration"] == 90.0
    assert result["diagnostics"]["duration_after_vad"] == 12.0
    assert result["diagnostics"]["decode_options"] == options
    assert result["diagnostics"]["warnings"] == ([] if vad_enabled else ["vad_disabled"])
    assert ("VAD disabled" in caplog.text) is (not vad_enabled)


@pytest.mark.parametrize("logprob,compression,no_speech", [
    (-0.2, 5.0, 0.02),  # 高重复但有解码置信度，不按重复文本删除
    (-0.2, 1.1, 0.95),  # 单独的 no_speech 不是充分拒绝证据
    (-1.3, 1.1, 0.02),  # 单独的低置信度不冒充已证实乱码
    (-1.0, 2.2, 0.6),  # 与解码器相同的阈值边界
])
def test_whisper_keeps_repeated_dialogue_rare_characters_and_corrections(
    whisper_stub, logprob, compression, no_speech,
):
    from app.services.gold_story.transcript.whisper import transcribe_audio

    state = whisper_stub
    text = "嗯，嗯，别急，别急。不是三十，是三百。龘读什么？龘读什么？"
    state.segments = [_whisper_segment(text, logprob=logprob, compression=compression, no_speech=no_speech),
                      _whisper_segment(text, start=6.0, end=9.0)]
    result = transcribe_audio(state.audio, state.cfg)
    assert result["text"] == f"{text}\n{text}"
    assert [row["text"] for row in result["segments"]] == [text, text]
    assert result["segments"][0]["avg_logprob"] == logprob
    assert result["segments"][0]["compression_ratio"] == compression
    assert result["segments"][0]["no_speech_prob"] == no_speech


@pytest.mark.parametrize("vad_enabled", [False, True])
@pytest.mark.parametrize("compression,no_speech", [(5.0, 0.02), (1.1, 0.95)])
def test_whisper_rejects_unreliable_whole_decode_and_keeps_all_evidence(
    whisper_stub, vad_enabled, compression, no_speech,
):
    from app.services.gold_story.transcript.whisper import WhisperTranscriptionError, transcribe_audio

    state = whisper_stub
    state.cfg.gold_story_whisper_vad_filter = vad_enabled
    # 普通字词也可不可靠，拒绝不依赖“嗯呜/罕字”词表；前后对白均保留为证据。
    tail = "嗯呜" * 80 if compression > 2.2 else "今天轮到你洗碗。"
    state.segments = [_whisper_segment("开头对白"),
                      _whisper_segment(tail, start=35, end=65, logprob=-1.5,
                                       compression=compression, no_speech=no_speech),
                      _whisper_segment("末句更正：不是我。", start=70, end=75)]
    with pytest.raises(WhisperTranscriptionError, match="unreliable transcript") as caught:
        transcribe_audio(state.audio, state.cfg)
    evidence = caught.value.result
    assert evidence["text"] == f"开头对白\n{tail}\n末句更正：不是我。"
    assert [row["text"] for row in evidence["segments"]] == [s.text for s in state.segments]
    assert evidence["segments"][1]["words"] == [
        {"start": 35, "end": 65, "word": tail, "probability": 0.95}]
    assert evidence["diagnostics"]["unreliable_segments"] == [1]
    # 全量证据保留在 result，避免异常串把原文和词级数据复制进日志/错误字段。
    assert str(caught.value) == "faster-whisper returned unreliable transcript"
    assert tail not in repr(caught.value)


@pytest.mark.parametrize("vad_enabled,kept_duration,blank_segment", [
    (True, 0.0, False),   # VAD 无语音
    (True, 12.0, False),  # VAD 有语音，但解码为空，也不能全段回退
    (False, 90.0, False),
    (True, 12.0, True),
])
def test_whisper_empty_is_missing_evidence_without_unfiltered_retry(
    whisper_stub, vad_enabled, kept_duration, blank_segment,
):
    from app.services.gold_story.transcript.whisper import WhisperTranscriptionError, transcribe_audio

    state = whisper_stub
    state.cfg.gold_story_whisper_vad_filter = vad_enabled
    state.info.duration_after_vad = kept_duration
    state.segments = [_whisper_segment(" \n ")] if blank_segment else []
    with pytest.raises(WhisperTranscriptionError, match="no speech after VAD|empty transcript") as caught:
        transcribe_audio(state.audio, state.cfg)
    assert len(state.calls) == 1
    evidence = caught.value.result
    assert evidence["text"] == ""
    assert evidence["diagnostics"]["duration_after_vad"] == kept_duration
    assert len(evidence["segments"]) == (1 if blank_segment else 0)
    if blank_segment:
        assert evidence["segments"][0]["text"] == " \n "


def test_whisper_no_speech_after_vad_never_starts_lazy_decoder(whisper_stub):
    from app.services.gold_story.transcript.whisper import WhisperTranscriptionError, transcribe_audio

    state = whisper_stub
    state.info.duration_after_vad = 0.0

    def decoder():
        pytest.fail("VAD 未检测到语音时，不应启动解码")
        yield _whisper_segment("错误对白")

    state.segments = decoder()
    with pytest.raises(WhisperTranscriptionError, match="no speech after VAD") as caught:
        transcribe_audio(state.audio, state.cfg)
    assert caught.value.result["segments"] == []
    assert caught.value.result["diagnostics"]["decode_skipped_no_speech"] is True
    assert caught.value.result["diagnostics"]["duration"] == 90.0


@pytest.mark.parametrize("ocr_available", [False, True])
@pytest.mark.parametrize("asr_failure", ["unreliable", "no_speech"])
def test_missing_or_unreliable_asr_cannot_become_cross_check_pass(
    whisper_stub, monkeypatch, caplog, tmp_path, ocr_available, asr_failure,
):
    from app.services.gold_story.transcript import transcript as tx
    from app.services.gold_story.transcript.whisper import WhisperTranscriptionError

    state = whisper_stub
    state.segments = [_whisper_segment("乱码尾段" * 40, logprob=-1.5, compression=5.0)]
    expected_error = "unreliable transcript"
    if asr_failure == "no_speech":
        state.info.duration_after_vad = 0.0
        state.segments = []
        expected_error = "no speech after VAD"
    state.cfg.gold_story_transcript_cross_check = True
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *_a, **_kw: ocr_available)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", lambda *_a, **_kw: {
        "source": "ocr", "text": "今天轮到你洗碗。", "segments": []})
    kwargs = dict(video_path=tmp_path / "video.mp4", audio_path=state.audio,
                  ref=parse_media_ref("BV1pA4m1378V"), cfg=state.cfg, workspace=tmp_path, prompt=None)
    if not ocr_available:
        with pytest.raises(WhisperTranscriptionError, match=expected_error):
            tx._resolve_transcription(**kwargs)
    else:
        result = tx._resolve_transcription(**kwargs)
        assert result["source"] == "ocr"
        assert result["text"] == "今天轮到你洗碗。"
        assert {row["source"] for row in result["candidates"]} == {"ocr"}
        assert result["cross_check"]["available"] is False
        assert result["cross_check"]["passed"] is None
        assert expected_error in caplog.text
        assert "乱码尾段" not in caplog.text
        assert "ASR evidence=" not in caplog.text
        assert '"words"' not in caplog.text


def test_whisper_segment_evidence_survives_metadata_and_cache(whisper_stub, monkeypatch, tmp_path):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from app.services.gold_story.transcript import transcript as tx

    state = whisper_stub
    state.cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    state.cfg.gold_story_media_workspace = tmp_path / "media"
    state.cfg.gold_story_ocr_enabled = False
    state.segments = [_whisper_segment("不是三十，是三百。")]
    monkeypatch.setattr(tx, "download_media", lambda *_a: SimpleNamespace(
        video_path=tmp_path / "video.mp4", metadata={"duration": 90, "title": "对白测试"}))
    monkeypatch.setattr(tx, "extract_audio_wav", lambda *_a, **_kw: state.audio)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *_a, **_kw: False)
    result = tx.transcribe_media("BV1pA4m1378V", config=state.cfg, skip_existing=False)
    metadata = json.loads(Path(result["metadata_path"]).read_text())
    segment = metadata["transcript_candidates"][0]["segments"][0]
    assert segment["text"] == state.segments[0].text
    assert segment["avg_logprob"] == -0.2
    assert segment["compression_ratio"] == 1.1
    assert segment["no_speech_prob"] == 0.02
    assert segment["temperature"] == 0.0
    assert segment["words"][0]["word"] == state.segments[0].text
    cached = tx.transcribe_media("BV1pA4m1378V", config=state.cfg)
    assert cached["action"] == "skip"
    assert cached["transcript_candidates"] == metadata["transcript_candidates"]
    assert cached["cross_check"]["passed"] is None


def test_rejected_asr_with_ocr_persists_failure_diagnostics_in_metadata_and_cache(
    whisper_stub, monkeypatch, tmp_path,
):
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from app.services.gold_story.transcript import transcript as tx

    state = whisper_stub
    sid = "BV1pA4m1378V"
    video = tmp_path / "video.mp4"
    state.cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    state.cfg.gold_story_media_workspace = tmp_path / "media"
    state.cfg.gold_story_transcript_cross_check = True
    raw_text = "不是三十，是三百。" + "嗯呜" * 40
    state.segments = [_whisper_segment(raw_text, logprob=-1.5, compression=5.0)]
    ocr_text = "不是三十，是三百。今天轮到你洗碗。"
    ocr_rows = [{"start": 2.0, "end": 5.0, "text": ocr_text, "confidence": 0.98}]
    monkeypatch.setattr(tx, "download_media", lambda *_a: SimpleNamespace(
        video_path=video, metadata={"duration": 90, "title": "对白测试"}))
    monkeypatch.setattr(tx, "extract_audio_wav", lambda *_a, **_kw: state.audio)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *_a, **_kw: True)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", lambda *_a, **_kw: {
        "source": "ocr", "text": ocr_text, "segments": ocr_rows,
        "ocr_rows": ocr_rows, "frame_count": 2, "subtitle_region": [0, 540, 1920, 1080],
    })

    result = tx.transcribe_media(sid, config=state.cfg, skip_existing=False)
    metadata = json.loads(Path(result["metadata_path"]).read_text(encoding="utf-8"))
    diagnostics = metadata["transcript_diagnostics"]
    failure = diagnostics["asr_failure"]
    assert failure["error"] == "faster-whisper returned unreliable transcript"
    assert failure["result"]["text"] == raw_text
    assert failure["result"]["segments"][0]["words"] == [
        {"start": 2.0, "end": 5.0, "word": raw_text, "probability": 0.95}]
    assert failure["result"]["segments"][0]["avg_logprob"] == -1.5
    assert failure["result"]["segments"][0]["compression_ratio"] == 5.0
    assert failure["result"]["diagnostics"]["unreliable_segments"] == [0]
    assert diagnostics["ocr"]["ocr_rows"] == ocr_rows
    failure_path = state.cfg.gold_story_media_workspace / "metadata" / f"{sid}.asr-failure.json"
    assert json.loads(failure_path.read_text(encoding="utf-8"))["asr_failure"] == failure

    monkeypatch.setattr(tx, "download_media", lambda *_a: pytest.fail("缓存命中不得重新下载"))
    cached = tx.transcribe_media(sid, config=state.cfg)
    assert cached["action"] == "skip"
    assert Path(result["transcript_path"]).read_text(encoding="utf-8") == ocr_text + "\n"
    for row in (result, metadata, cached):
        assert row["transcript_backend"] == "ocr"
        assert row["transcript_diagnostics"] == diagnostics
        assert {candidate["source"] for candidate in row["transcript_candidates"]} == {"ocr"}
        assert row["transcript_candidates"][0]["text"] == ocr_text
        assert row["cross_check"]["available"] is False
        assert row["cross_check"]["passed"] is None


def test_rejected_asr_without_ocr_raises_and_persists_failure_sidecar(
    whisper_stub, monkeypatch, tmp_path,
):
    import json
    from types import SimpleNamespace
    from app.services.gold_story.transcript import transcript as tx
    from app.services.gold_story.transcript.whisper import WhisperTranscriptionError

    state = whisper_stub
    sid = "BV1pA4m1378V"
    video = tmp_path / "video.mp4"
    state.cfg.gold_story_transcript_dir = tmp_path / "transcripts"
    state.cfg.gold_story_media_workspace = tmp_path / "media"
    state.cfg.gold_story_ocr_enabled = False
    raw_text = "不是我，不是三十。" + "嗯呜" * 40
    state.segments = [_whisper_segment(raw_text, logprob=-1.5, compression=5.0)]
    monkeypatch.setattr(tx, "download_media", lambda *_a: SimpleNamespace(
        video_path=video, metadata={"duration": 90, "title": "对白测试"}))
    monkeypatch.setattr(tx, "extract_audio_wav", lambda *_a, **_kw: state.audio)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *_a, **_kw: False)

    with pytest.raises(WhisperTranscriptionError, match="unreliable transcript") as caught:
        tx.transcribe_media(sid, config=state.cfg, skip_existing=False)

    metadata_dir = state.cfg.gold_story_media_workspace / "metadata"
    saved = json.loads((metadata_dir / f"{sid}.asr-failure.json").read_text(encoding="utf-8"))
    assert saved["source_id"] == sid
    assert saved["video_path"] == str(video)
    assert saved["audio_path"] == str(state.audio)
    assert saved["asr_failure"] == {"error": str(caught.value), "result": caught.value.result}
    assert saved["asr_failure"]["result"]["text"] == raw_text
    assert saved["asr_failure"]["result"]["segments"][0]["words"][0]["word"] == raw_text
    assert saved["asr_failure"]["result"]["diagnostics"]["unreliable_segments"] == [0]
    assert str(caught.value) == "faster-whisper returned unreliable transcript"
    assert not (metadata_dir / f"{sid}.json").exists()
    assert not (state.cfg.gold_story_transcript_dir / f"{sid}.txt").exists()


def test_local_vad_rejects_synthetic_16k_mono_silence():
    """真实运行随库附带的本地 Silero；不加载 Whisper、不代表音乐/实片验收。"""
    import numpy as np
    from faster_whisper.vad import get_speech_timestamps

    assert get_speech_timestamps(np.zeros(16000 * 8, dtype=np.float32), sampling_rate=16000) == []


def _cloud_setup(tmp_path):
    from app.config import Config
    from app.services.gold_story.transcript import aliyun
    cfg = Config(); cfg.gold_story_media_workspace = tmp_path
    cfg.dashscope_api_key = 'test-key'; cfg.gold_story_asr_timeout_sec = 5
    audio = tmp_path / 'audio.wav'; audio.write_bytes(b'fixed audio identity')
    cache = aliyun.cache_path(audio, cfg); cache.parent.mkdir(parents=True)
    result = {'transcripts': [{'text': '不是三十，是三百。', 'sentences': [
        {'begin_time': 100, 'end_time': 1200, 'text': '不是三十，是三百。'}]}]}
    return cfg, audio, cache, result


def test_cloud_reuses_completed_result_without_network(tmp_path, monkeypatch):
    import json
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    cache.write_text(json.dumps({'task_id': 'old-task', 'result': payload}))
    monkeypatch.setattr(aliyun, '_request', lambda *a, **k: pytest.fail('cached result must not resubmit'))
    result = aliyun.transcribe_audio(audio, cfg)
    assert result['text'] == '不是三十，是三百。'
    assert result['segments'][0]['start'] == .1
    assert result['diagnostics']['task_id'] == 'old-task'
    audio.write_bytes(b'changed audio')
    assert aliyun.cache_path(audio, cfg) != cache


def test_cloud_recovers_pending_task_without_uploading(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    cache.write_text(json.dumps({'task_id': 'saved-task', 'status': 'RUNNING'}))
    seen = []
    def request(method, url, **kwargs):
        seen.append((method, url))
        assert method == 'GET'
        data = {'output': {'task_status': 'SUCCEEDED', 'results': [
            {'subtask_status': 'SUCCEEDED', 'transcription_url': 'https://results.aliyuncs.com/result'}]}, 'usage': {'duration': 2}}
        return SimpleNamespace(json=lambda: data if '/tasks/' in url else payload)
    monkeypatch.setattr(aliyun, '_request', request)
    assert aliyun.transcribe_audio(audio, cfg)['text'] == '不是三十，是三百。'
    assert len(seen) == 2
    assert json.loads(cache.read_text())['result'] == payload


def test_cloud_timeout_keeps_original_task(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    cache.write_text(json.dumps({'task_id': 'saved-task', 'status': 'RUNNING'}))
    cfg.gold_story_asr_timeout_sec = 0
    monkeypatch.setattr(aliyun, '_request', lambda *a, **k: pytest.fail('must not resubmit'))
    with pytest.raises(TimeoutError): aliyun.transcribe_audio(audio, cfg)
    assert json.loads(cache.read_text())['task_id'] == 'saved-task'


@pytest.mark.parametrize('status', ['SUBMITTING', 'FAILED'])
def test_cloud_never_resubmits_unknown_or_failed_task(tmp_path, monkeypatch, status):
    import json
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    cache.write_text(json.dumps({'status': status}))
    monkeypatch.setattr(aliyun, '_request', lambda *a, **k: pytest.fail('must not resubmit'))
    with pytest.raises(RuntimeError): aliyun.transcribe_audio(audio, cfg)


def test_cloud_empty_result_is_source_rejection(tmp_path):
    import json
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    cache.write_text(json.dumps({'result': {'transcripts': []}}))
    with pytest.raises(aliyun.NoSpeechError): aliyun.transcribe_audio(audio, cfg)


@pytest.mark.parametrize('fails', [False, True])
def test_fun_asr_route_never_calls_whisper(tmp_path, monkeypatch, fails):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config(); cfg.gold_story_asr_provider = 'fun-asr'; cfg.gold_story_ocr_enabled = False
    monkeypatch.setattr(tx.gs_subtitle_ocr, 'should_try_ocr', lambda *a, **k: False)
    monkeypatch.setattr(tx.gs_whisper, 'transcribe_audio', lambda *a, **k: pytest.fail('must not use Whisper'))
    def cloud(*a, **kw):
        if fails: raise TimeoutError('cloud unavailable')
        return {'text': '不是三十，是三百。', 'segments': [], 'engine': 'aliyun-fun-asr', 'model': 'fun-asr'}
    monkeypatch.setattr(tx.gs_aliyun, 'transcribe_audio', cloud)
    kwargs = dict(video_path=tmp_path/'v.mp4', audio_path=tmp_path/'a.wav',
                  ref=parse_media_ref('BV1pA4m1378V'), cfg=cfg, workspace=tmp_path, prompt=None)
    if fails:
        with pytest.raises(TimeoutError): tx._resolve_transcription(**kwargs)
    else:
        result = tx._resolve_transcription(**kwargs)
        assert result['engine'] == 'aliyun-fun-asr'
        assert result['text'] == '不是三十，是三百。'


def test_cloud_first_submit_is_checkpointed_and_paid_once(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, payload = _cloud_setup(tmp_path)
    seen = []
    def request(method, url, **kwargs):
        seen.append((method, url))
        if url.endswith('/uploads'):
            data = {'data': dict(upload_dir='private', upload_host='https://upload.aliyuncs.com',
                oss_access_key_id='temporary', signature='temporary', policy='temporary',
                x_oss_object_acl='private', x_oss_forbid_overwrite='true')}
        elif url.endswith('/transcription'):
            assert json.loads(cache.read_text())['status'] == 'SUBMITTING'
            assert kwargs['json']['model'] == 'fun-asr'
            data = {'output': {'task_id': 'new-task', 'task_status': 'PENDING'}}
        elif '/tasks/' in url:
            assert json.loads(cache.read_text())['task_id'] == 'new-task'
            data = {'output': {'task_status': 'SUCCEEDED', 'results': [
                {'subtask_status': 'SUCCEEDED', 'transcription_url': 'https://results.aliyuncs.com/result'}]}}
        else: data = payload
        return SimpleNamespace(json=lambda: data)
    monkeypatch.setattr(aliyun, '_request', request)
    assert aliyun.transcribe_audio(audio, cfg)['text'] == '不是三十，是三百。'
    before = len(seen)
    assert aliyun.transcribe_audio(audio, cfg)['text'] == '不是三十，是三百。'
    assert len(seen) == before
    assert sum('/transcription' in url for _, url in seen) == 1


def test_fun_asr_invalidates_old_whisper_cache(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config(); cfg.gold_story_asr_provider = 'fun-asr'
    cfg.gold_story_transcript_dir = tmp_path/'transcripts'; cfg.gold_story_transcript_dir.mkdir()
    cfg.gold_story_media_workspace = tmp_path/'media'
    sid = 'BV1pA4m1378V'; output = cfg.gold_story_transcript_dir/(sid+'.txt'); output.write_text('old output')
    metadata = cfg.gold_story_media_workspace/'metadata'/(sid+'.json');metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({'transcript_path':str(output),'asr_provider':'whisper'}))
    monkeypatch.setattr(tx,'download_media',lambda *a:SimpleNamespace(video_path=tmp_path/'video.mp4',metadata={'duration':30}))
    monkeypatch.setattr(tx,'extract_audio_wav',lambda *a,**k:tmp_path/'audio.wav')
    seen=[]
    def resolve(**kw):
        seen.append(kw['cfg'].gold_story_asr_provider)
        return {'text':'new output','engine':'aliyun-fun-asr','model':'fun-asr','source':'asr'}
    monkeypatch.setattr(tx,'_resolve_transcription',resolve)
    assert tx.transcribe_media(sid,config=cfg)['action']=='ok'
    assert output.read_text().strip()=='new output'
    assert tx.transcribe_media(sid,config=cfg)['action']=='skip'
    assert seen==['fun-asr']


@pytest.mark.parametrize("interrupted", [False, True])
def test_completed_ocr_survives_parent_restart(tmp_path, monkeypatch, interrupted):
    import json
    from pathlib import Path
    from app.config import Config
    from app.services.gold_story.transcript import ocr
    cfg = Config(); cfg.ocr_model_dir = tmp_path/"models";cfg.ocr_model_dir.mkdir()
    for name in ("ch_PP-OCRv4_det_mobile.onnx", "ch_PP-OCRv4_rec_mobile.onnx"):
        (cfg.ocr_model_dir/name).write_bytes(b"model")
    video = tmp_path/"video.mp4";video.write_bytes(b"first video")
    expected = {"text": "不是三十，是三百。", "segments": [], "engine": "rapidocr"}
    monkeypatch.setattr(ocr, "transcribe_video_ocr", lambda *a, **k: expected)
    calls = []
    def child(cmd, **kwargs):
        calls.append(cmd)
        ocr._run_ocr_worker(Path(cmd[-2]), Path(cmd[-1]))
        if interrupted:raise TimeoutError("parent interrupted after completed OCR")
    monkeypatch.setattr(ocr, "run_subprocess_cmd", child)
    kwargs = dict(config=cfg, workspace=tmp_path, source_id="BVcache")
    if interrupted:
        with pytest.raises(TimeoutError):ocr.transcribe_video_ocr_subprocess(video, **kwargs)
    else:assert ocr.transcribe_video_ocr_subprocess(video, **kwargs) == expected
    monkeypatch.setattr(ocr, "run_subprocess_cmd", lambda *a, **k: pytest.fail("must reuse finished OCR"))
    assert ocr.transcribe_video_ocr_subprocess(video, **kwargs) == expected
    assert len(calls) == 1
    old = ocr._ocr_cache_path(video, cfg, tmp_path, source_id="BVcache", title="", duration_sec=None)
    video.write_bytes(b"changed video")
    assert ocr._ocr_cache_path(video, cfg, tmp_path, source_id="BVcache", title="", duration_sec=None) != old
    video.write_bytes(b"first video");cfg.gold_story_ocr_fps += 1
    assert ocr._ocr_cache_path(video, cfg, tmp_path, source_id="BVcache", title="", duration_sec=None) != old


_FUN_SPEECH = "想不想吃？想吃。给姐拿个玩具。摸摸头。蹲下。拍手。这样一小口就行。全世界最爱谁？冰激凌。最爱姐姐。只能选一个。爱妈妈。"


def test_fun_format_preserves_original_and_avoids_long_line_penalty():
    from app.services.gold_story.transcript.aliyun import format_asr_text
    from app.services.gold_story.transcript.merge import score_transcript_text
    formatted = format_asr_text(_FUN_SPEECH)
    assert formatted.replace("\n", "") == _FUN_SPEECH
    assert score_transcript_text(formatted, duration_sec=44) > score_transcript_text(_FUN_SPEECH, duration_sec=44)


def test_fun_primary_skips_ocr_and_detection_for_readable_speech(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config();cfg.gold_story_asr_provider='fun-asr';cfg.gold_story_transcript_cross_check=False
    monkeypatch.setattr(tx.gs_aliyun,'transcribe_audio',lambda *a,**k:{'text':_FUN_SPEECH,'segments':[],'engine':'aliyun-fun-asr','model':'fun-asr'})
    monkeypatch.setattr(tx.gs_subtitle_ocr,'should_try_ocr',lambda *a,**k:pytest.fail('readable ASR must not detect/recognize captions'))
    result=tx._resolve_transcription(video_path=tmp_path/'v.mp4',audio_path=tmp_path/'a.wav',ref=parse_media_ref('BV1pA4m1378V'),cfg=cfg,workspace=tmp_path,prompt=None,duration_sec=44)
    assert result['quality_score']>=cfg.gold_story_ocr_quality_min
    assert result['ocr_attempted'] is False
    assert result['cross_check']['available'] is False
    assert result['text'].replace('\n','')==_FUN_SPEECH


def test_fun_weak_speech_still_gets_one_ocr_fallback(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg=Config();cfg.gold_story_asr_provider='fun-asr';cfg.gold_story_transcript_cross_check=False
    seen=[]
    def cloud(*a,**k):seen.append('asr');return {'text':'啊。','segments':[],'engine':'aliyun-fun-asr','model':'fun-asr'}
    def captions(*a,**k):seen.append('ocr');return {'text':_FUN_SPEECH,'segments':[],'engine':'rapidocr','source':'ocr','quality_score':.9}
    monkeypatch.setattr(tx.gs_aliyun,'transcribe_audio',cloud)
    monkeypatch.setattr(tx.gs_subtitle_ocr,'should_try_ocr',lambda *a,**k:False)
    monkeypatch.setattr(tx.gs_subtitle_ocr,'ocr_models_ready',lambda *a:True)
    monkeypatch.setattr(tx.gs_subtitle_ocr,'transcribe_video_ocr_subprocess',captions)
    tx._resolve_transcription(video_path=tmp_path/'v.mp4',audio_path=tmp_path/'a.wav',ref=parse_media_ref('BV1pA4m1378V'),cfg=cfg,workspace=tmp_path,prompt=None,duration_sec=44)
    assert seen==['asr','ocr']


@pytest.mark.parametrize("current_format", [False, True])
def test_cached_fun_layout_migrates_without_inference_or_download(tmp_path, monkeypatch, current_format):
    import json
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg=Config();cfg.gold_story_asr_provider='fun-asr';cfg.gold_story_transcript_cross_check=False
    cfg.gold_story_media_workspace=tmp_path/'media';cfg.gold_story_transcript_dir=tmp_path/'transcripts';cfg.gold_story_transcript_dir.mkdir()
    sid='BV1pA4m1378V';out=cfg.gold_story_transcript_dir/(sid+'.txt');out.write_text(_FUN_SPEECH)
    meta=cfg.gold_story_media_workspace/'metadata'/(sid+'.json');meta.parent.mkdir(parents=True)
    old=[{'source':'ocr','text':'原字幕','quality_score':.6},{'source':'asr','engine':'aliyun-fun-asr','model':'fun-asr','text':_FUN_SPEECH,'quality_score':.1,'segments':[]}]
    meta.write_text(json.dumps({'source_id':sid,'source':'bili','transcript_path':str(out),'asr_provider':'fun-asr','asr_text_format':tx.gs_aliyun.TEXT_FORMAT_VERSION if current_format else None,'transcript_candidates':old,'download':{'duration':44},'transcript_diagnostics':{'asr':{'task_id':'existing-task'},'ocr':{'frame_count':10}}}))
    monkeypatch.setattr(tx,'download_media',lambda *a,**k:pytest.fail('layout refresh must reuse stored result'))
    monkeypatch.setattr(tx.gs_aliyun,'transcribe_audio',lambda *a,**k:pytest.fail('layout refresh must not pay again'))
    result=tx.transcribe_media(sid,config=cfg)
    assert result['action']=='skip'
    refreshed=json.loads(meta.read_text())
    assert refreshed['previous_transcript_candidates']==old
    assert refreshed['previous_transcript_diagnostics']['ocr']['frame_count']==10
    assert refreshed['transcript_diagnostics']['asr']['task_id']=='existing-task'
    assert refreshed['transcript_quality_score']>=cfg.gold_story_ocr_quality_min
    assert refreshed['cross_check']['available'] is False
    assert out.read_text().strip().replace('\n','')==_FUN_SPEECH


@pytest.mark.parametrize("cached", [False, True])
def test_cloud_no_words_failure_is_no_speech_without_resubmission(tmp_path, monkeypatch, cached):
    import json
    from types import SimpleNamespace
    from app.services.gold_story.transcript import aliyun
    cfg, audio, cache, _ = _cloud_setup(tmp_path)
    state = {"task_id": "no-words", "status": "FAILED" if cached else "RUNNING"}
    if cached:
        state["code"] = "ASR_RESPONSE_HAVE_NO_WORDS"
    cache.write_text(json.dumps(state))
    calls = []
    def request(method, url, **kwargs):
        calls.append((method, url))
        assert method == "GET" and url.endswith("/tasks/no-words")
        return SimpleNamespace(json=lambda: {"output": {"task_status": "FAILED", "code": "ASR_RESPONSE_HAVE_NO_WORDS"}})
    monkeypatch.setattr(aliyun, "_request", request)
    with pytest.raises(aliyun.NoSpeechError):
        aliyun.transcribe_audio(audio, cfg)
    assert len(calls) == (0 if cached else 1)
    assert json.loads(cache.read_text())["task_id"] == "no-words"


@pytest.mark.parametrize("recover", [True, False])
def test_download_refreshes_transient_bili_url_and_preserves_tracks(tmp_path, monkeypatch, recover):
    from types import SimpleNamespace
    from app.services.gold_story.transcript import download as d
    ref=d.parse_media_ref("BV1rnsS6uEq2")
    folder=tmp_path/"downloads";folder.mkdir()
    track=folder/(ref.source_id+".f100029.mp4");track.write_bytes(b"video-track")
    partial=folder/(ref.source_id+".f30280.m4a.part");partial.write_bytes(b"audio-part")
    calls=[]
    def run(cmd,**kwargs):
        calls.append(cmd)
        assert track.read_bytes()==b"video-track" and partial.read_bytes()==b"audio-part"
        if len(calls)==1 or not recover:
            return 1,"","Connection refused"
        (folder/(ref.source_id+".mp4")).write_bytes(b"merged")
        (folder/(ref.source_id+".info.json")).write_text('{"duration":30}')
        return 0,"",""
    monkeypatch.setattr(d,"run_subprocess_cmd",run)
    cfg=SimpleNamespace(gold_story_media_workspace=tmp_path,gold_story_use_proxy=False)
    if recover:
        result=d._download_with_ytdlp(ref,cfg,cookie_path=None)
        assert result.video_path.name==ref.source_id+".mp4"
    else:
        with pytest.raises(ConnectionError):d._download_with_ytdlp(ref,cfg,cookie_path=None)
    assert len(calls)==2
    assert "url!*=mcdn.bilivideo" in calls[1][calls[1].index("-f")+1]


def test_download_permanent_error_does_not_retry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.services.gold_story.transcript import download as d
    calls=[]
    def run(cmd,**kwargs):calls.append(cmd);return 1,"","HTTP Error 403: Forbidden"
    monkeypatch.setattr(d,"run_subprocess_cmd",run)
    cfg=SimpleNamespace(gold_story_media_workspace=tmp_path,gold_story_use_proxy=False)
    with pytest.raises(RuntimeError):
        d._download_with_ytdlp(d.parse_media_ref("BV1rnsS6uEq2"),cfg,cookie_path=None)
    assert len(calls)==1


def test_backup_cdn_uses_only_supplied_vendor_urls_without_mutating_input():
    from app.services.gold_story.transcript.ytdlp_fallback import prefer_backup_cdn
    url="https://xy.mcdn.bilivideo.cn/audio.m4s?token=original"
    backup="https://upos.bilivideo.com/audio.m4s?token=backup"
    source={"dash":{"audio":[{"baseUrl":url,"backupUrl":["https://evil.example/a",backup]}]}}
    out=prefer_backup_cdn(source)
    assert out["dash"]["audio"][0]["baseUrl"]==backup
    assert source["dash"]["audio"][0]["baseUrl"]==url
    assert prefer_backup_cdn({"url":url,"backup_url":[]})["url"]==url


def test_asr_uses_verified_sentence_boundaries_without_changing_words():
    from app.services.gold_story.transcript import aliyun
    raw="Dr. Smith is 3.5 years old. Yes. I don't know."
    sentences=[{"text":"Dr. Smith is 3.5 years old."},{"text":" Yes."},{"text":" I don't know."}]
    out=aliyun.format_asr_text(raw,segments=sentences)
    assert out.splitlines()==[s["text"]for s in sentences]
    assert aliyun.format_asr_text(raw,segments=[{"text":"invented words"}])==raw


def test_english_asr_stutter_and_sentence_boundaries_are_not_ocr_noise():
    from app.services.gold_story.transcript import transcript as tx
    lines=["And and and she went to work.","Yeah.","What kind of mama does that?","You don't know.","Me neither.","Hi mama.","Hi baby.","Nana daddy me.","You wanted to give her a kiss."]
    row=tx._asr_primary_result({"text":" ".join(lines),"segments":[{"text":s}for s in lines]},"",40)
    assert row["quality_score"]>=0.55
    assert len(row["text"].splitlines())>=9


@pytest.mark.parametrize("cross_check", [False, True])
def test_semantic_recovery_forces_ocr_after_geometry_miss_without_second_asr(tmp_path, monkeypatch, cross_check):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config();cfg.gold_story_asr_provider = "fun-asr";cfg.gold_story_transcript_cross_check = cross_check
    seen = []
    def cloud(*a, **k):
        seen.append("asr")
        return {"text": _FUN_SPEECH, "segments": [], "engine": "aliyun-fun-asr", "model": "fun-asr"}
    def captions(*a, **k):
        seen.append("ocr")
        return {"text": _FUN_SPEECH, "segments": [], "engine": "rapidocr", "source": "ocr", "quality_score": .9}
    monkeypatch.setattr(tx.gs_aliyun, "transcribe_audio", cloud)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *a, **k: pytest.fail("explicit recovery must not depend on geometry"))
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", captions)
    result = tx._resolve_transcription(video_path=tmp_path/'v.mp4', audio_path=tmp_path/'a.wav', ref=parse_media_ref('BV1pA4m1378V'), cfg=cfg, workspace=tmp_path, prompt=None, duration_sec=44, require_subtitles=True)
    assert sorted(seen) == ["asr", "ocr"]
    assert {row["source"] for row in result["candidates"]} == {"asr", "ocr"}
    assert result["cross_check"]["available"] is True


def test_bilibili_forwards_explicit_subtitle_recovery(monkeypatch):
    from app.services.gold_story.transcript import transcript as tx
    seen = []
    monkeypatch.setattr(tx, "transcribe_media", lambda *a, **k: seen.append(k) or {"action": "ok"})
    tx.transcribe_bilibili('BV1pA4m1378V', require_subtitles=True)
    assert seen[0]["require_subtitles"] is True



def test_explicit_subtitle_recovery_reuses_media_and_replaces_asr_only_cache(tmp_path, monkeypatch):
    import json
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    from app.services.gold_story.transcript import detect
    cfg = Config();cfg.gold_story_asr_provider = "fun-asr";cfg.gold_story_transcript_cross_check = False
    cfg.gold_story_media_workspace = tmp_path/'media';cfg.gold_story_transcript_dir = tmp_path/'transcripts'
    cfg.gold_story_transcript_dir.mkdir()
    sid = 'BV1pA4m1378V';out = cfg.gold_story_transcript_dir/(sid+'.txt');out.write_text('旧ASR')
    meta = cfg.gold_story_media_workspace/'metadata'/(sid+'.json');meta.parent.mkdir(parents=True)
    old = {'source': 'asr', 'text': '旧ASR'}
    meta.write_text(json.dumps({'transcript_path': str(out), 'asr_provider': 'fun-asr', 'download': {'title': '来源标题', 'duration': 44}, 'transcript_candidates': [old]}))
    video = cfg.gold_story_media_workspace/'downloads'/(sid+'.mp4');video.parent.mkdir();video.write_bytes(b'existing media')
    audio = tmp_path/'audio.wav';audio.write_bytes(b'existing audio')
    monkeypatch.setattr(tx, 'download_media', lambda *a, **k: pytest.fail('must reuse existing media'))
    monkeypatch.setattr(tx, 'extract_audio_wav', lambda *a, **k: audio)
    monkeypatch.setattr(detect, 'probe_duration', lambda *a: 44)
    seen = []
    def resolve(**kwargs):
        seen.append(kwargs)
        return {'text': '完整字幕', 'segments': [], 'engine': 'rapidocr', 'model': 'local', 'source': 'ocr',
                'cross_check': {'available': True, 'passed': False}, 'candidates': [old, {'source': 'ocr', 'text': '完整字幕'}]}
    monkeypatch.setattr(tx, '_resolve_transcription', resolve)
    result = tx.transcribe_bilibili(sid, config=cfg, skip_existing=True, require_subtitles=True)
    assert result['action'] == 'ok' and len(seen) == 1 and seen[0]['require_subtitles'] is True
    assert out.read_text().strip() == '完整字幕'
    assert {row['source'] for row in json.loads(meta.read_text())['transcript_candidates']} == {'asr', 'ocr'}


@pytest.mark.parametrize("error", [TimeoutError("OCR timed out"), RuntimeError("worker crashed")])
def test_explicit_subtitle_recovery_preserves_ocr_execution_failure(tmp_path, monkeypatch, error):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config();cfg.gold_story_asr_provider = "fun-asr";cfg.gold_story_transcript_cross_check = False
    monkeypatch.setattr(tx.gs_aliyun, "transcribe_audio", lambda *a, **k: {"text": _FUN_SPEECH, "segments": [], "engine": "aliyun-fun-asr", "model": "fun-asr"})
    def fail(*a, **k):
        raise error
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", fail)
    with pytest.raises(type(error), match=str(error)):
        tx._resolve_transcription(video_path=tmp_path/'v.mp4', audio_path=tmp_path/'a.wav', ref=parse_media_ref('BV1pA4m1378V'), cfg=cfg, workspace=tmp_path, prompt=None, duration_sec=44, require_subtitles=True)



def test_semantic_recovery_does_not_pick_the_rejected_asr_again(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config();cfg.gold_story_asr_provider = "fun-asr";cfg.gold_story_transcript_cross_check = False
    monkeypatch.setattr(tx.gs_aliyun, "transcribe_audio", lambda *a, **k: {"text": _FUN_SPEECH, "segments": [], "engine": "aliyun-fun-asr", "model": "fun-asr"})
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", lambda *a, **k: {
        "text": "字幕提供另一份待审核来源", "segments": [], "engine": "rapidocr", "source": "ocr", "quality_score": .2})
    result = tx._resolve_transcription(video_path=tmp_path/'v.mp4', audio_path=tmp_path/'a.wav', ref=parse_media_ref('BV1pA4m1378V'), cfg=cfg, workspace=tmp_path, prompt=None, duration_sec=44, require_subtitles=True)
    assert result["source"] == "ocr" and result["text"] == "字幕提供另一份待审核来源"
    assert result["quality_score"] < cfg.gold_story_ocr_quality_min
    assert {row["source"] for row in result["candidates"]} == {"asr", "ocr"}
    assert result["cross_check"]["passed"] is False


@pytest.mark.parametrize("mode", ["recovered", "empty", "disabled", "models_missing", "ocr_error", "network_error", "detected"])
def test_cloud_no_speech_recovers_subtitles_without_geometry_gate(tmp_path, monkeypatch, mode):
    from app.config import Config
    from app.services.gold_story.transcript import transcript as tx
    cfg = Config()
    cfg.gold_story_asr_provider = "fun-asr"
    cfg.gold_story_transcript_cross_check = False
    cfg.gold_story_ocr_enabled = mode != "disabled"
    calls = {"asr": 0, "ocr": 0}
    def asr(*args, **kwargs):
        calls["asr"] += 1
        if mode == "network_error":
            raise TimeoutError("cloud unavailable")
        raise tx.gs_aliyun.NoSpeechError("no words")
    def ocr(*args, **kwargs):
        calls["ocr"] += 1
        if mode == "ocr_error":
            raise RuntimeError("OCR engine unavailable")
        return {"source": "ocr", "text": "" if mode == "empty" else "妈妈问作业收好了吗，孩子答应收好。", "quality_score": .9, "segments": []}
    monkeypatch.setattr(tx.gs_aliyun, "transcribe_audio", asr)
    monkeypatch.setattr(tx.gs_subtitle_ocr, "ocr_models_ready", lambda *a: mode != "models_missing")
    monkeypatch.setattr(tx.gs_subtitle_ocr, "should_try_ocr", lambda *a, **k: mode == "detected")
    monkeypatch.setattr(tx.gs_subtitle_ocr, "transcribe_video_ocr_subprocess", ocr)
    def resolve():
        return tx._resolve_transcription(video_path=tmp_path/"v.mp4", audio_path=tmp_path/"a.wav",
            ref=parse_media_ref("BV1pA4m1378V"), cfg=cfg, workspace=tmp_path, prompt=None)
    if mode in {"recovered", "detected"}:
        result = resolve()
        assert result["source"] == "ocr"
        assert [row["source"] for row in result["candidates"]] == ["ocr"]
        assert result["cross_check"]["available"] is False
    elif mode == "ocr_error":
        with pytest.raises(RuntimeError, match="OCR engine unavailable"):
            resolve()
    elif mode == "network_error":
        with pytest.raises(TimeoutError, match="cloud unavailable"):
            resolve()
    else:
        with pytest.raises(tx.gs_aliyun.NoSpeechError):
            resolve()
    assert calls["asr"] == 1
    assert calls["ocr"] == int(mode in {"recovered", "empty", "ocr_error", "detected"})
