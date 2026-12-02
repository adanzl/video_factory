"""Conservative local-only AV confirmation after text duplicate recall.

A miss is not evidence of a different event. No downloads, models or DB writes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
import subprocess
import time
from tempfile import NamedTemporaryFile
from typing import Any

import numpy as np

from app.config import get_settings

logger = logging.getLogger(__name__)
_VERSION = "source_av_fingerprint_v1"
_CACHE_NAME = "source_event_fingerprint_v1.json"
_RATE = 8000
_HOP = 160  # 20ms RMS, not phase-sensitive raw waveform correlation.
_MIN_SECONDS = 8.0


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(value: Any, workspace: Path) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError("missing local path")
    path = Path(value).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError("source fingerprint path outside media workspace")
    return path


def _resolve(record: dict, workspace: Path) -> dict:
    evidence = record["evidence"]
    receipt_path = _inside(evidence["receipt_path"], workspace)
    receipt = json.loads(receipt_path.read_text())
    media = receipt["media"]
    video = _inside(media["prepared_path"], workspace)
    prepared_sha = media["prepared_sha256"]
    original_sha = media["original_sha256"]
    if (not isinstance(prepared_sha, str) or len(prepared_sha) != 64
            or record["input_video_sha256"] != original_sha
            or evidence["prepared_sha256"] != prepared_sha
            or evidence.get("original_sha256") != original_sha
            or record.get("event_window") != evidence.get("event_window")
            or evidence.get("event_window") != receipt.get("source_context", {}).get("event_window")
            or evidence.get("source_clip") != receipt.get("source_context", {}).get("source_clip")
            or not video.is_file() or _sha(video) != prepared_sha):
        raise ValueError("source receipt/media binding mismatch")
    duration = float(media["prepared_duration_sec"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("invalid prepared duration")
    for key in ("original_offset_sec", "playback_speed"):
        if key in evidence and evidence[key] != media.get(key):
            raise ValueError("source playback scope mismatch")
    cache = _inside(video.parent / _CACHE_NAME, workspace)
    if cache != video.parent / _CACHE_NAME:
        raise ValueError("cache must remain beside the prepared file")
    return {
        "video": video, "cache": cache,
        "prepared_sha256": prepared_sha, "original_sha256": original_sha,
        "input_video_sha256": record["input_video_sha256"],
        "record_hash": record.get("record_hash"), "receipt_path": str(receipt_path),
        "duration": duration,
        "scope": {"event_window": record.get("event_window"),
                  "source_clip": evidence.get("source_clip"),
                  "original_offset_sec": media.get("original_offset_sec"),
                  "playback_speed": media.get("playback_speed")},
    }


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        raise TimeoutError("source AV fingerprint budget exhausted")
    return remaining


def _run(args: list[str], *, deadline: float) -> bytes:
    return subprocess.run(args, check=True, capture_output=True,
                          timeout=_remaining(deadline)).stdout


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def _read_cache(source: dict) -> dict | None:
    try:
        cached = json.loads(source["cache"].read_text())
        checksum = cached.pop("fingerprint_sha256")
        if (cached.get("version") != _VERSION or cached.get("prepared_sha256") != source["prepared_sha256"]
                or cached.get("prepared_path") != str(source["video"])
                or cached.get("declared_duration_sec") != source["duration"]
                or checksum != _digest(cached)):
            return None
        envelope = np.asarray(cached["rms_envelope"], dtype=float)
        hashes = cached["visual_dhashes"]
        if (envelope.ndim != 1 or envelope.size < int(_MIN_SECONDS * 50)
                or not np.isfinite(envelope).all() or np.any(envelope < 0)
                or len(hashes) != 5
                or any(not isinstance(h, str) or len(h) != 16 for h in hashes)):
            return None
        for h in hashes:
            int(h, 16)
        return cached
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _fingerprint(source: dict, *, deadline: float) -> tuple[dict, bool]:
    _remaining(deadline)
    cached = _read_cache(source)
    _remaining(deadline)
    if cached is not None:
        return cached, True
    video = str(source["video"])
    metadata = json.loads(_run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "json", video], deadline=deadline))
    duration = float(metadata["format"]["duration"])
    if (not math.isfinite(duration) or duration < _MIN_SECONDS
            or abs(duration - source["duration"]) > max(.2, duration * .005)):
        raise ValueError("prepared duration not bound to decoded file")
    audio = _run(["ffmpeg", "-v", "error", "-nostdin", "-i", video, "-map", "0:a:0",
                  "-vn", "-ac", "1", "-ar", str(_RATE), "-t", str(duration),
                  "-f", "f32le", "pipe:1"], deadline=deadline)
    samples = np.frombuffer(audio, dtype="<f4")
    count = len(samples) // _HOP
    if count < int(_MIN_SECONDS * 50) or not np.isfinite(samples).all():
        raise ValueError("audio unavailable or too short")
    rms = np.sqrt(np.mean(np.square(samples[:count * _HOP].reshape(count, _HOP)), axis=1))
    visual = _run(["ffmpeg", "-v", "error", "-nostdin", "-i", video, "-an",
                   "-vf", f"fps=5/{duration}:start_time={duration / 10},"
                          "crop=iw*0.7:ih*0.7,scale=9:8,format=gray",
                   "-frames:v", "5", "-f", "rawvideo", "pipe:1"], deadline=deadline)
    if len(visual) != 5 * 9 * 8:
        raise ValueError("distributed visual frames incomplete")
    frames = np.frombuffer(visual, dtype=np.uint8).reshape(5, 8, 9)
    hashes = [f"{int.from_bytes(np.packbits(frame[:, 1:] > frame[:, :-1]).tobytes(), 'big'):016x}"
              for frame in frames]
    result = {"version": _VERSION, "prepared_sha256": source["prepared_sha256"],
              "prepared_path": video, "declared_duration_sec": source["duration"],
              "duration_sec": duration, "rms_envelope": rms.tolist(), "visual_dhashes": hashes}
    _remaining(deadline)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", dir=source["cache"].parent, prefix=".source-fingerprint-",
                                suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({**result, "fingerprint_sha256": _digest(result)}, handle, allow_nan=False)
        temporary.replace(source["cache"])
    except OSError:
        logger.debug("source fingerprint cache write unavailable")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return result, False


def _variable_audio(envelope: np.ndarray) -> bool:
    return (envelope.size >= _MIN_SECONDS * 50 and float(np.quantile(envelope, .95)) > .002
            and float(envelope.std()) > max(.0005, float(envelope.mean()) * .15))


def _corr(left: np.ndarray, right: np.ndarray) -> float:
    if min(float(left.std()), float(right.std())) < 1e-7:
        return -1.0
    return float(np.corrcoef(left, right)[0, 1])


def _audio_match(left: dict, right: dict) -> dict | None:
    a, b = np.asarray(left["rms_envelope"]), np.asarray(right["rms_envelope"])
    if not _variable_audio(a) or not _variable_audio(b):
        return None
    best: tuple[float, int, np.ndarray, np.ndarray] | None = None
    for shift in range(-25, 26):  # only +/- 0.5s, near-full overlap required
        x = a[max(0, shift):]
        y = b[max(0, -shift):]
        n = min(len(x), len(y))
        x, y = x[:n], y[:n]
        correlation = _corr(x, y)
        if best is None or correlation > best[0]:
            best = correlation, shift, x, y
    if best is None:
        return None
    correlation, shift, x, y = best
    overlap = len(x) * .02
    windows = [_corr(cx, cy) for cx, cy in zip(np.array_split(x, 3), np.array_split(y, 3))]
    if (correlation < .97 or min(windows) < .94
            or overlap < _MIN_SECONDS or overlap / (max(len(a), len(b)) * .02) < .975):
        return None
    return {"audio_correlation": correlation, "audio_window_correlations": windows,
            "overlap_sec": overlap, "audio_offset_sec": shift * .02}


def _source_evidence(source: dict, *, cache_hit: bool) -> dict:
    return {key: source[key] for key in
            ("prepared_sha256", "original_sha256", "input_video_sha256", "record_hash", "receipt_path")} | {
                "prepared_path": str(source["video"]), "cache_path": str(source["cache"]),
                "scope": source["scope"], "cache_hit": cache_hit}


def confirm_same_source_event(
    left_record: dict, right_record: dict, *, deadline: float | None = None,
) -> dict | None:
    """Return reproducible AV confirmation only; all missing/failed evidence is a miss."""
    try:
        deadline = time.monotonic() + 8.0 if deadline is None else deadline
        _remaining(deadline)
        workspace = Path(get_settings().gold_story_media_workspace).resolve()
        left = _resolve(left_record, workspace)
        _remaining(deadline)
        right = _resolve(right_record, workspace)
        _remaining(deadline)
        if abs(left["duration"] - right["duration"]) > max(.8, .015 * max(left["duration"], right["duration"])):
            return None
        common = {"kind": _VERSION, "same_underlying_event": True}
        if left["prepared_sha256"] == right["prepared_sha256"] and left["scope"] == right["scope"]:
            return {**common, "comparison": "identical_prepared_sha256", "audio_correlation": 1.0,
                    "overlap_sec": min(left["duration"], right["duration"]),
                    "visual_hamming_distances": [],
                    "sources": [_source_evidence(left, cache_hit=False),
                                _source_evidence(right, cache_hit=False)]}
        a, a_hit = _fingerprint(left, deadline=deadline)
        b, b_hit = _fingerprint(right, deadline=deadline)
        audio = _audio_match(a, b)
        _remaining(deadline)
        if audio is None:
            return None
        ah, bh = [int(h, 16) for h in a["visual_dhashes"]], [int(h, 16) for h in b["visual_dhashes"]]
        distances = [(x ^ y).bit_count() for x, y in zip(ah, bh)]
        # Static backgrounds and music alone cannot establish an underlying event.
        if (max(distances) > 12 or sum(distances) / 5 > 7
                or max((h ^ ah[0]).bit_count() for h in ah) < 6
                or max((h ^ bh[0]).bit_count() for h in bh) < 6):
            return None
        return {**common, "comparison": "audio_envelope_and_distributed_visual", **audio,
                "visual_hamming_distances": distances,
                "sources": [_source_evidence(left, cache_hit=a_hit),
                            _source_evidence(right, cache_hit=b_hit)]}
    except Exception as exc:
        logger.debug("source AV duplicate confirmation unavailable (%s)", type(exc).__name__)
        return None
