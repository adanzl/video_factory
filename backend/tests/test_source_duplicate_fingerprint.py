"""Local synthetic AV tests, no downloads or LLMs; original hash alone is not identity."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
import wave

import numpy as np
import pytest

from app.services.gold_story.collect import source_duplicate as dup


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(args):
    subprocess.run(args, check=True, capture_output=True, timeout=30)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("existing ffmpeg/ffprobe required")
    root = tmp_path_factory.mktemp("source-av-fingerprint")
    duration, rate = 12, 8000
    t = np.arange(rate * duration) / rate
    paths = {}
    for name, seed, flat in [("voice", 12, False), ("other", 29, False),
                              ("silence", 1, True), ("flat", 2, True)]:
        rng = np.random.default_rng(seed)
        controls = rng.uniform(.02, .8, 100)
        envelope = np.interp(t, np.linspace(0, duration, 100), controls)
        if flat:
            envelope[:] = 0 if name == "silence" else .3
        signal = .7 * envelope * np.sin(2 * np.pi * (331 * t + 9 * t * t))
        audio = root / (name + ".wav")
        with wave.open(str(audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes((signal * 32767).astype("<i2").tobytes())
        paths[name] = audio
    def encode(name, audio, pattern="testsrc", duration=12):
        directory = root / name
        directory.mkdir()
        output = directory / "source.mp4"
        run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
             f"{pattern}=size=160x120:rate=12", "-i", str(audio), "-t", str(duration),
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "64k", str(output)])
        return output
    paths["base"] = encode("base", paths["voice"])
    target_dir = root / "transcoded"
    target_dir.mkdir()
    paths["transcoded"] = target_dir / "source.mp4"
    run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(paths["base"]),
         "-vf", "scale=176:132", "-af", "volume=1.5", "-c:v", "libx264",
         "-preset", "ultrafast", "-crf", "25", "-c:a", "aac", str(paths["transcoded"])])
    paths["different_audio"] = encode("different_audio", paths["other"])
    paths["different_visual"] = encode("different_visual", paths["voice"], "testsrc2")
    paths["silent"] = encode("silent", paths["silence"])
    paths["flat_audio"] = encode("flat_audio", paths["flat"])
    paths["short"] = encode("short", paths["voice"], duration=3)
    paths["root"] = root
    return paths


def record(video, *, original=None, event_window=None, duration=12.0):
    prepared = sha(video)
    original = original or hashlib.sha256(("original:" + prepared).encode()).hexdigest()
    receipt = video.parent / "receipt.json"
    receipt.write_text(json.dumps({
        "media": {"prepared_path": str(video), "prepared_sha256": prepared,
                  "original_sha256": original, "prepared_duration_sec": duration,
                  "original_offset_sec": 0, "playback_speed": .5},
        "source_context": {"event_window": event_window, "source_clip": None},
    }))
    return {
        "input_video_sha256": original, "event_window": event_window, "record_hash": "test-record",
        "evidence": {"receipt_path": str(receipt), "prepared_sha256": prepared,
                     "original_sha256": original, "event_window": event_window, "source_clip": None,
                     "original_offset_sec": 0, "playback_speed": .5},
    }


@pytest.fixture
def pair(clips, monkeypatch):
    monkeypatch.setattr(dup, "get_settings", lambda: SimpleNamespace(gold_story_media_workspace=clips["root"]))
    return record(clips["base"]), record(clips["transcoded"])


def test_same_audio_visual_transcode_gain_matches_with_proof(clips, pair):
    result = dup.confirm_same_source_event(*pair)
    assert result is not None
    assert result["kind"] == "source_av_fingerprint_v1"
    assert result["same_underlying_event"] is True
    assert result["audio_correlation"] >= .97
    assert min(result["audio_window_correlations"]) >= .94
    assert result["overlap_sec"] >= 11.5
    assert len(result["visual_hamming_distances"]) == 5
    assert result["sources"][0]["prepared_sha256"] != result["sources"][1]["prepared_sha256"]
    for source in result["sources"]:
        assert Path(source["cache_path"]).is_relative_to(clips["root"])
        assert Path(source["cache_path"]).is_file()


@pytest.mark.parametrize("other", ["different_audio", "different_visual"])
def test_only_one_matching_channel_cannot_confirm_event(clips, pair, other):
    assert dup.confirm_same_source_event(pair[0], record(clips[other])) is None


def test_event_windows_same_original_sha_but_different_prepared_do_not_shortcut(clips, pair):
    left = record(clips["base"], original="a" * 64, event_window={"start": 0, "end": 12})
    right = record(clips["different_audio"], original="a" * 64, event_window={"start": 20, "end": 32})
    assert left["input_video_sha256"] == right["input_video_sha256"]
    assert dup.confirm_same_source_event(left, right) is None


def test_bound_warm_cache_does_not_decode_again(clips, pair):
    assert dup.confirm_same_source_event(*pair) is not None
    with patch.object(dup, "_run", side_effect=AssertionError("warm cache must not decode")):
        result = dup.confirm_same_source_event(*pair)
    assert result is not None
    assert all(source["cache_hit"] for source in result["sources"])


@pytest.mark.parametrize("corrupt", ["sha", "checksum", "json"])
def test_corrupt_cache_binding_rebuilds_instead_of_trusting_vectors(clips, pair, corrupt):
    assert dup.confirm_same_source_event(*pair) is not None
    cache = clips["base"].parent / "source_event_fingerprint_v1.json"
    content = json.loads(cache.read_text())
    if corrupt == "sha":
        content["prepared_sha256"] = "0" * 64
    else:
        content["rms_envelope"][0] += .1
    cache.write_text("not-json" if corrupt == "json" else json.dumps(content))
    original = dup._run
    with patch.object(dup, "_run", wraps=original) as decode:
        result = dup.confirm_same_source_event(*pair)
    assert result is not None
    assert decode.call_count == 3
    assert result["sources"][0]["cache_hit"] is False


@pytest.mark.parametrize("field", ["input_video_sha256", "prepared_sha256", "receipt_path"])
def test_missing_or_wrong_record_binding_is_fail_open(pair, field):
    left = copy.deepcopy(pair[0])
    if field == "input_video_sha256":
        left[field] = "0" * 64
    elif field == "receipt_path":
        left["evidence"][field] += ".missing"
    else:
        left["evidence"][field] = "0" * 64
    assert dup.confirm_same_source_event(left, pair[1]) is None


def test_missing_media_does_not_fail_collection(clips, pair):
    receipt_path = Path(pair[0]["evidence"]["receipt_path"])
    receipt = json.loads(receipt_path.read_text())
    receipt["media"]["prepared_path"] = str(clips["root"] / "missing.mp4")
    receipt_path.write_text(json.dumps(receipt))
    assert dup.confirm_same_source_event(*pair) is None


def test_decode_error_does_not_fail_collection(clips, pair):
    cache = clips["base"].parent / "source_event_fingerprint_v1.json"
    cache.unlink(missing_ok=True)
    with patch.object(dup, "_run", side_effect=subprocess.CalledProcessError(1, ["ffmpeg"])):
        assert dup.confirm_same_source_event(*pair) is None


def test_media_bytes_changed_invalidates_cache_even_if_receipt_stays(clips, pair):
    old = clips["base"].read_bytes()
    try:
        clips["base"].write_bytes(old + b"unexpected-corruption")
        with patch.object(dup, "_run") as decode:
            assert dup.confirm_same_source_event(*pair) is None
        decode.assert_not_called()
    finally:
        clips["base"].write_bytes(old)


@pytest.mark.parametrize("other", ["silent", "flat_audio", "short"])
def test_silence_low_variation_and_short_media_cannot_match_on_correlation(clips, pair, other):
    source = record(clips[other], duration=3 if other == "short" else 12)
    # Different prepared hashes: no exact-byte shortcut.
    with patch.object(dup, "_resolve", side_effect=[
        dup._resolve(source, clips["root"]),
        dup._resolve(pair[1], clips["root"]),
    ]):
        assert dup.confirm_same_source_event(source, pair[1]) is None


def test_same_prepared_bytes_and_scope_shortcut_has_bound_hash_proof(pair):
    with patch.object(dup, "_run", side_effect=AssertionError("exact media hash needs no decode")):
        result = dup.confirm_same_source_event(pair[0], copy.deepcopy(pair[0]))
    assert result is not None
    assert result["comparison"] == "identical_prepared_sha256"


def test_scope_change_prevents_exact_sha_shortcut(clips, pair):
    original = dup._resolve(pair[0], clips["root"])
    changed = dict(original, scope={**original["scope"], "event_window": {"start": 10, "end": 22}})
    with patch.object(dup, "_resolve", side_effect=[original, changed]), patch.object(
        dup, "_fingerprint", side_effect=RuntimeError("must compare AV instead of hash shortcut")
    ) as fingerprint:
        assert dup.confirm_same_source_event(pair[0], pair[0]) is None
    fingerprint.assert_called_once()


def test_receipt_outside_workspace_is_never_read(pair, tmp_path):
    outside = tmp_path / "receipt.json"
    outside.write_text("{}")
    left = copy.deepcopy(pair[0])
    left["evidence"]["receipt_path"] = str(outside)
    with patch.object(dup, "_run") as decode:
        assert dup.confirm_same_source_event(left, pair[1]) is None
    decode.assert_not_called()


def test_symlink_cache_cannot_escape_workspace(clips, pair, tmp_path):
    cache = clips["base"].parent / "source_event_fingerprint_v1.json"
    old = cache.read_bytes() if cache.exists() else None
    cache.unlink(missing_ok=True)
    outside = tmp_path / "untouched.json"
    outside.write_text("untouched")
    cache.symlink_to(outside)
    try:
        assert dup.confirm_same_source_event(*pair) is None
        assert outside.read_text() == "untouched"
    finally:
        cache.unlink()
        if old is not None:
            cache.write_bytes(old)


def test_low_raw_sample_correlation_is_not_low_envelope_correlation():
    # Phase changes can destroy raw waveform correlation while loudness is identical.
    time = np.arange(8000 * 12) / 8000
    envelope = .4 + .3 * np.sin(2 * np.pi * .7 * time)
    a = envelope * np.sin(2 * np.pi * 400 * time)
    b = envelope * np.sin(2 * np.pi * 400 * time + np.arccos(.16))
    assert .15 < dup._corr(a, b) < .17
    def rms(audio):
        return np.sqrt(np.mean(audio.reshape(-1, 160) ** 2, axis=1)).tolist()
    result = dup._audio_match({"rms_envelope": rms(a)}, {"rms_envelope": rms(b)})
    assert result is not None
    assert result["audio_correlation"] > .999


def test_bad_root_record_types_fail_open(pair):
    for value in ({}, None, [], {"evidence": "garbage"}):
        assert dup.confirm_same_source_event(value, pair[1]) is None

def test_cache_symlink_cannot_redirect_to_another_prepared_directory(clips, pair):
    cache = clips["base"].parent / "source_event_fingerprint_v1.json"
    old = cache.read_bytes() if cache.exists() else None
    cache.unlink(missing_ok=True)
    target = clips["root"] / "other-prepared-cache.json"
    target.write_text("untouched-other-directory")
    cache.symlink_to(target)
    try:
        assert dup.confirm_same_source_event(*pair) is None
        assert target.read_text() == "untouched-other-directory"
    finally:
        cache.unlink()
        target.unlink()
        if old is not None:
            cache.write_bytes(old)

def test_expired_confirmation_deadline_does_no_io_or_decode(pair):
    with patch.object(dup.time, "monotonic", return_value=100.0), patch.object(
        dup, "_resolve"
    ) as resolve, patch.object(dup, "_run") as decode:
        assert dup.confirm_same_source_event(*pair, deadline=99.0) is None
    resolve.assert_not_called()
    decode.assert_not_called()


def test_subprocess_timeout_is_only_remaining_total_budget():
    with patch.object(dup.time, "monotonic", return_value=100.0), patch.object(
        dup.subprocess, "run", return_value=SimpleNamespace(stdout=b"ok")
    ) as process:
        assert dup._run(["ffprobe"], deadline=100.25) == b"ok"
        assert process.call_args.kwargs["timeout"] == .25
        with pytest.raises(TimeoutError):
            dup._run(["ffmpeg"], deadline=100.0)
    process.assert_called_once()


def test_decode_timeout_returns_none_and_stops_remaining_decoders(clips, pair):
    (clips["base"].parent / "source_event_fingerprint_v1.json").unlink(missing_ok=True)
    with patch.object(dup, "_run", side_effect=subprocess.TimeoutExpired("ffprobe", .2)) as decode:
        assert dup.confirm_same_source_event(*pair) is None
    decode.assert_called_once()


def test_default_eight_second_budget_is_shared_across_fingerprints(pair):
    with patch.object(dup.time, "monotonic", return_value=100.0), patch.object(
        dup, "_fingerprint", side_effect=TimeoutError("exhausted")
    ) as fingerprint:
        assert dup.confirm_same_source_event(*pair) is None
    assert fingerprint.call_args.kwargs["deadline"] == 108.0
    fingerprint.assert_called_once()


def test_expiry_during_cache_read_does_not_start_decode(pair):
    clock = [100.0]
    def expired_cache(_source):
        clock[0] = 109.0
        return None
    with patch.object(dup.time, "monotonic", side_effect=lambda: clock[0]), patch.object(
        dup, "_read_cache", side_effect=expired_cache
    ), patch.object(dup, "_run") as decode:
        assert dup.confirm_same_source_event(*pair, deadline=108.0) is None
    decode.assert_not_called()
