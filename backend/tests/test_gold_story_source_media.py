import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.gold_story.collect import source_media as media
from app.services.gold_story.collect.llm import ModelOutputTruncated


def test_prepare_preserves_all_audio_video_and_is_shared_between_stages(tmp_path, monkeypatch):
    original = tmp_path / "original.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=160x120:r=10:d=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-threads", "1",
                    "-c:a", "aac", "-shortest", str(original)], check=True, capture_output=True)
    cfg = SimpleNamespace(gold_story_media_workspace=tmp_path / "workspace")
    monkeypatch.setattr(media, "get_settings", lambda: cfg)
    descriptor = {"source_id":"BV_TEST", "video_path":str(original), "source_clip":{"start_sec":12}}
    before = original.read_bytes()
    first = media.prepare(descriptor)
    assert 5.8 <= media._probe(Path(first["prepared_path"]))["duration_sec"] <= 6.8
    assert first["has_audio"] and first["original_offset_sec"] == 12
    assert original.read_bytes() == before
    def repeated(*a, **k): pytest.fail("H3 and H4 must reuse prepared media without ffmpeg or ffprobe")
    monkeypatch.setattr(media.subprocess,"run",repeated)
    assert media.prepare(descriptor) == first
    shared = media.prepare({"source_id":"BV_TEST", "video_path":str(original)})
    assert shared["prepared_sha256"] == first["prepared_sha256"]
    assert shared["original_offset_sec"] == 0


def response(content='{"pass":true}', finish="stop", video=12, audio=7):
    body={"choices":[{"finish_reason":finish,"message":{"content":content}}],
          "usage":{"prompt_tokens_details":{"video_tokens":video,"audio_tokens":audio}}}
    return SimpleNamespace(status_code=200,raise_for_status=lambda:None,json=lambda:body)


@pytest.fixture
def transport(tmp_path,monkeypatch):
    video=tmp_path/"source.mp4";video.write_bytes(b"synthetic input; no external request")
    prepared={"prepared_path":str(video),"prepared_sha256":media._sha(video),"original_sha256":"a"*64,
              "prepared_duration_sec":6,"original_offset_sec":12,"playback_speed":.5,"has_audio":True}
    monkeypatch.setattr(media,"prepare",lambda _d:prepared)
    monkeypatch.setattr(media,"get_settings",lambda:SimpleNamespace(dashscope_api_key="test-key",tts_api_key=None))
    return {"source_id":"BV_TEST","video_path":str(video)}


def test_transport_json_mode_and_provenance_are_real_consumer_receipts(transport,monkeypatch):
    calls=[]
    def post(*a,**kw): calls.append(kw);return response()
    monkeypatch.setattr(media,"llm_http_post",post)
    result=media.chat_json("rules","actual source",descriptor=transport,operation="H3")
    assert calls[0]["json"]["response_format"]=={"type":"json_object"}
    assert calls[0]["json"]["stream"] is False
    assert result["_source_video_evidence"]["usage"]["prompt_tokens_details"]["audio_tokens"]==7
    receipt=json.loads(Path(result["_source_video_evidence"]["receipt_path"]).read_text())
    assert receipt["response"]=='{"pass":true}' and "test-key" not in json.dumps(receipt)


def test_truncation_is_not_reinterpreted_as_bad_json_or_pass(transport,monkeypatch):
    monkeypatch.setattr(media,"llm_http_post",lambda *a,**k:response(content="{",finish="length"))
    with pytest.raises(ModelOutputTruncated):
        media.chat_json("rules","draft",descriptor=transport,operation="audit")










@pytest.mark.parametrize("code,kind", [("data_inspection_failed", "blocked"), ("invalid_parameter", "error")])
def test_provider_refusal_is_nonretryable_processing_failure_not_content_rejection(transport, monkeypatch, code, kind):
    import requests
    calls = []
    def post(*a, **kw):
        calls.append(1)
        return SimpleNamespace(status_code=400, reason="Bad Request", json=lambda: {
            "error": {"code": code, "message": "provider specific reason"}, "request_id": "request-123"})
    monkeypatch.setattr(media, "llm_http_post", post)
    expected = media.SourceVideoProviderBlocked if kind == "blocked" else requests.HTTPError
    with pytest.raises(expected, match="provider specific reason") as captured:
        media.chat_json("rules", "actual source", descriptor=transport, operation="source")
    assert len(calls) == 1
    receipts = list(Path(transport["video_path"]).parent.glob("source-*.json"))
    assert len(receipts) == 1
    receipt = json.loads(receipts[0].read_text())
    assert receipt["provider_error"] == {"http_status": 400, "code": code,
        "message": "provider specific reason", "request_id": "request-123"}
    assert "test-key" not in json.dumps(receipt)
    if kind == "blocked":
        assert captured.value.diagnostics["source_video_provider_error"] == receipt["provider_error"]


def test_transcode_timeout_is_retryable_execution_and_cleans_partial_file(tmp_path,monkeypatch):
    from app.services.gold_story.collect.pipeline import _execution_failure
    original=tmp_path/"original.mp4";original.write_bytes(b"synthetic source")
    monkeypatch.setattr(media,"get_settings",lambda:SimpleNamespace(gold_story_media_workspace=tmp_path/"cache"))
    monkeypatch.setattr(media,"_probe",lambda _p:{"duration_sec":500,"has_audio":True})
    def timeout(args,**_kwargs):
        Path(args[-1]).write_bytes(b"partial output")
        raise subprocess.TimeoutExpired(args,_kwargs["timeout"])
    monkeypatch.setattr(media.subprocess,"run",timeout)
    with pytest.raises(TimeoutError,match="preparation timed out") as caught:
        media.prepare({"source_id":"synthetic","video_path":str(original)})
    failure=_execution_failure(caught.value,"source_facts")
    assert failure["retryable"] is True and failure["failure_kind"]=="execution"
    assert not list((tmp_path/"cache/source_video").glob("*/*.mp4"))


def test_provider_block_preserves_evidence_and_never_replays_or_rejects_content():
    from app.services.gold_story.collect.pipeline import _execution_failure, _allows_material_replay, _stops_collection
    from app.services.gold_story.review_outcome import review_outcome
    details = {"source_video_provider_error": {"code": "data_inspection_failed", "request_id": "proof-1"}, "receipt_path": "original-receipt.json"}
    exc = media.SourceVideoProviderBlocked("source_video_provider_blocked: input not evaluated", diagnostics=details)
    outcome = _execution_failure(exc, "source_facts")
    assert outcome["action"] == "error"
    assert outcome["failure_kind"] == "provider_blocked" and outcome["retryable"] is False
    assert outcome["diagnostics"] == details
    assert not _allows_material_replay(outcome) and _stops_collection(outcome)
    assert review_outcome({"audit": {"pass": True}, "collect_failure": outcome}) == {"kind": "supplier_blocked", "label": "模型服务拦截"}
