"""Raw-candidate resume is input-bound and never caches a QC pass (zero models)."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services.llm.llm_agnes import AgnesI2VError
from app.services.segment.clip.video_agnes import AgnesClipProvider, _write_pending_candidate

MOD = "app.services.segment.clip.video_agnes"
UNKNOWN = "口型复检未完成，未取得完整有效证据"


@pytest.fixture
def rig(tmp_path):
    image = tmp_path / "source.png"
    image.write_bytes(b"real-existing-source-content")
    provider = AgnesClipProvider()
    provider._model = "test-keyframe-model"
    settings = SimpleNamespace(video_width=720, video_height=1280,
                               agnes_video_mouth_verify=True, agnes_video_mouth_verify_attempts=2)
    kwargs = dict(image_path=image, subtitle_cues=[("原话", 3)], output_path=tmp_path / "clip.mp4",
                  motion_preset="none", work_dir=tmp_path, segment_index=1, job_id=9161,
                  motion_prompt="0.0-3.0秒左侧男孩开口说话")
    with ExitStack() as stack:
        stack.enter_context(patch(f"{MOD}.get_settings", return_value=settings))
        stack.enter_context(patch.object(provider, "_raise_if_job_cancelled"))
        generate = stack.enter_context(patch.object(provider, "_generate_raw"))
        def write_raw(image_path, prompt, output_path, **kw):
            output_path.write_bytes(f"raw-generation-{generate.call_count}".encode())
            return output_path
        generate.side_effect = write_raw
        sample = stack.enter_context(patch(f"{MOD}._sample_verify_windows",
            return_value=[(0, 3, "左侧男孩", ["frame1", "frame2"])]))
        mouth = stack.enter_context(patch.object(provider, "_verify_mouth_motion", return_value=True))
        subtitle = stack.enter_context(patch.object(provider, "_verify_no_burned_subtitles", return_value=True))
        stack.enter_context(patch(f"{MOD}.clip_mgr.cue_total_duration", return_value=3.0))
        stack.enter_context(patch(f"{MOD}._scale_video_to_duration",
                                  side_effect=lambda path, target, duration: path))
        stack.enter_context(patch(f"{MOD}._loop_video_to_duration", side_effect=lambda path, **kw: path))
        fit = stack.enter_context(patch(f"{MOD}.fit_video_duration",
            side_effect=lambda path, target, *a, **kw: target.write_bytes(b"freshly-encoded")))
        stack.enter_context(patch(f"{MOD}.record_llm_decision"))
        yield SimpleNamespace(provider=provider, kwargs=kwargs, image=image, settings=settings,
                              generate=generate, sample=sample, mouth=mouth, subtitle=subtitle, fit=fit,
                              manifest=tmp_path / "1.agnes_candidate.json",
                              candidate=tmp_path / "1.agnes_unverified.mp4")


def fail_unknown(rig):
    rig.mouth.side_effect = AgnesI2VError(UNKNOWN)
    with pytest.raises(AgnesI2VError, match="口型复检未完成"):
        rig.provider.build_segment_clip(**rig.kwargs)
    rig.mouth.side_effect = None


def test_unknown_resume_reuses_raw_zero_new_generations_and_fresh_full_review(rig):
    fail_unknown(rig)
    record = json.loads(rig.manifest.read_text())
    assert record["state"] == "review_unavailable"
    assert record["video_sha256"] == hashlib.sha256(rig.candidate.read_bytes()).hexdigest()
    assert record["binding"]["image_sha256"] == hashlib.sha256(rig.image.read_bytes()).hexdigest()
    assert record["binding"]["submitted_prompt"] == rig.generate.call_args.args[1]
    assert record["binding"]["model"] == rig.provider._model
    assert record["binding"]["seconds"] == rig.generate.call_args.kwargs["seconds"]
    assert record["binding"]["aspect_ratio"] == rig.generate.call_args.kwargs["aspect_ratio"]
    assert record["binding"]["mode"] == "keyframe"
    assert not rig.kwargs["output_path"].exists()
    result = rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 1  # zero additional generation on resume
    assert rig.sample.call_count == 2
    assert rig.mouth.call_count == 2
    rig.subtitle.assert_called_once()
    rig.fit.assert_called_once()
    assert result.read_bytes() == b"freshly-encoded"
    assert not rig.manifest.exists()
    assert not rig.candidate.exists()


@pytest.mark.parametrize("failure", ["mouth", "subtitle"])
def test_explicit_false_marks_rejected_and_resume_generates_new_raw(rig, failure):
    rig.settings.agnes_video_mouth_verify_attempts = 1
    getattr(rig, failure).return_value = False
    with pytest.raises(AgnesI2VError):
        rig.provider.build_segment_clip(**rig.kwargs)
    assert json.loads(rig.manifest.read_text())["state"] == "rejected"
    getattr(rig, failure).return_value = True
    rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 2
    rig.fit.assert_called_once()


@pytest.mark.parametrize("mutation", ["image", "prompt", "model", "seconds", "aspect", "video",
                                      "empty_video", "missing_manifest", "bad_manifest", "missing_video"])
def test_changed_or_unverifiable_candidate_is_not_reused(rig, mutation):
    fail_unknown(rig)
    if mutation == "image":
        rig.image.write_bytes(b"different-source-image")
    elif mutation == "prompt":
        rig.kwargs["motion_prompt"] += " 女孩抬手。"
    elif mutation == "model":
        rig.provider._model = "different-model"
    elif mutation in {"seconds", "aspect"}:
        record = json.loads(rig.manifest.read_text())
        record["binding"][mutation if mutation == "seconds" else "aspect_ratio"] = "wrong"
        rig.manifest.write_text(json.dumps(record))
    elif mutation == "video":
        rig.candidate.write_bytes(b"corrupted-replaced-video")
    elif mutation == "empty_video":
        rig.candidate.write_bytes(b"")
    elif mutation == "missing_manifest":
        rig.manifest.unlink()
    elif mutation == "bad_manifest":
        rig.manifest.write_text("{broken-json")
    else:
        rig.candidate.unlink()
    rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 2


def test_legacy_unverified_without_manifest_is_not_adopted(rig):
    rig.candidate.write_bytes(b"historical-unbound-candidate")
    rig.provider.build_segment_clip(**rig.kwargs)
    rig.generate.assert_called_once()
    rig.mouth.assert_called_once()
    rig.subtitle.assert_called_once()


def test_reused_candidate_false_uses_existing_attempt_budget_not_extra_attempt(rig):
    fail_unknown(rig)
    rig.generate.reset_mock()
    rig.mouth.return_value = False
    with pytest.raises(AgnesI2VError, match="2 次生成后"):
        rig.provider.build_segment_clip(**rig.kwargs)
    # Two existing loop slots: cached candidate first, only one fresh generation second.
    assert rig.generate.call_count == 1
    assert json.loads(rig.manifest.read_text())["state"] == "rejected"


def test_known_wrong_speaker_stays_rejected_if_later_subtitle_review_throws(rig):
    rig.mouth.return_value = False
    rig.subtitle.side_effect = AgnesI2VError("字幕复检未完成")
    with pytest.raises(AgnesI2VError, match="字幕复检未完成"):
        rig.provider.build_segment_clip(**rig.kwargs)
    assert json.loads(rig.manifest.read_text())["state"] == "rejected"
    rig.mouth.return_value = True
    rig.subtitle.side_effect = None
    rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 2


def test_encode_failure_never_caches_pass_resume_rechecks_both(rig):
    rig.fit.side_effect = RuntimeError("local encoder failed")
    with pytest.raises(RuntimeError, match="encoder failed"):
        rig.provider.build_segment_clip(**rig.kwargs)
    assert json.loads(rig.manifest.read_text())["state"] == "pending_review"
    assert not rig.kwargs["output_path"].exists()
    rig.fit.side_effect = lambda path, target, *a, **kw: target.write_bytes(b"encoded-after-review")
    rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 1
    assert rig.mouth.call_count == 2
    assert rig.subtitle.call_count == 2
    assert rig.fit.call_count == 2


def test_no_real_source_file_disables_cache_for_legacy_mock_fixtures(rig):
    rig.image.unlink()
    fail_unknown(rig)
    assert not rig.manifest.exists()
    rig.provider.build_segment_clip(**rig.kwargs)
    assert rig.generate.call_count == 2


def test_atomic_sidecar_replace_has_complete_json_and_no_credentials(tmp_path):
    video = tmp_path / "raw.mp4"
    video.write_bytes(b"raw")
    manifest = tmp_path / "candidate.json"
    manifest.write_text('{"old":true}')
    original_replace = Path.replace
    writes = []
    def check_atomic(source, target):
        assert target == manifest
        assert json.loads(manifest.read_text()) == {"old": True}
        record = json.loads(source.read_text())
        assert record["state"] == "pending_review"
        assert record["video_sha256"] == hashlib.sha256(b"raw").hexdigest()
        writes.append(record)
        return original_replace(source, target)
    with patch.object(Path, "replace", check_atomic):
        _write_pending_candidate(manifest, {"model": "test", "image_sha256": "hash"},
                                 video, "pending_review")
    assert len(writes) == 1
    assert json.loads(manifest.read_text()) == writes[0]
    assert not list(tmp_path.glob(".*.tmp"))
    assert "api_key" not in manifest.read_text().lower()


def test_failed_atomic_write_does_not_leave_stale_reusable_manifest(tmp_path):
    video = tmp_path / "raw.mp4"
    video.write_bytes(b"raw")
    manifest = tmp_path / "candidate.json"
    manifest.write_text('{"state":"pending_review","old":true}')
    with patch.object(Path, "replace", side_effect=OSError("disk write failed")):
        _write_pending_candidate(manifest, {}, video, "rejected")
    assert not manifest.exists()
    assert not list(tmp_path.glob(".*.tmp"))
