"""Duration bounds for reviewed source dialogue, tied to unchanged spoken lines."""
from __future__ import annotations

from app.repositories import repo_daily_story
from app.services.gold_story.gold_chat.source_structure import has_complete_source_structure
from app.utils.job_info import parse_job_info
from app.utils.media import DEFAULT_SPEECH_CHARS_PER_SEC


def source_audio_min_duration(job: dict, segments: list[dict]) -> float | None:
    """Only an unchanged, reviewed source adaptation may use its natural length."""
    if job.get("pipeline") != "chat":
        return None
    script = job.get("script_json") or {}
    story_id = script.get("daily_story_id")
    if not story_id:
        return None
    row = repo_daily_story.get_story(int(story_id))
    story = (row or {}).get("story") or {}
    if not has_complete_source_structure(story) or (story.get("quality") or {}).get("pass") is not True:
        return None
    if script.get("source_raw") != story.get("source_raw"):
        return None
    expected = [(d.get("speaker"), d.get("line")) for d in story.get("dialogue") or []]
    actual = [(d.get("speaker"), d.get("text")) for s in segments for d in s.get("dialogue") or []]
    if not expected or actual != expected:
        return None
    text = "".join(str(line or "") for _, line in expected)
    if not text.strip() or script.get("narration") != text:
        return None
    info = parse_job_info(job.get("info"))
    cps = float((info.get("script") or {}).get("speech_chars_per_sec") or DEFAULT_SPEECH_CHARS_PER_SEC)
    # Allow normal voice/rate variation, while rejecting implausibly truncated audio.
    return max(0.5, len(text) / (max(1.0, cps) * 1.5))


def source_cues_complete(segments: list[dict], cues: list) -> bool:
    expected = [(s["segment_index"], str(d.get("text") or ""))
                for s in segments for d in s.get("dialogue") or [] if str(d.get("text") or "").strip()]
    actual = [(c.segment_index, c.text) for c in cues]
    return bool(expected) and expected == actual and all(c.duration_sec > 0 for c in cues)
