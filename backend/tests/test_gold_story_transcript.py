"""金故事 H0b 逐字稿工具测试。"""

from __future__ import annotations

import pytest

from app.services.gold_story.transcript.download import parse_media_ref
from app.services.gold_story.transcript import (
    format_dialogue_transcript,
)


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
