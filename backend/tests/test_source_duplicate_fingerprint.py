"""Local synthetic AV tests, no downloads or LLMs; original hash alone is not identity."""
from __future__ import annotations

import hashlib
import json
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


def test_media_bytes_changed_invalidates_cache_even_if_receipt_stays(clips, pair):
    old = clips["base"].read_bytes()
    try:
        clips["base"].write_bytes(old + b"unexpected-corruption")
        with patch.object(dup, "_run") as decode:
            assert dup.confirm_same_source_event(*pair) is None
        decode.assert_not_called()
    finally:
        clips["base"].write_bytes(old)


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
