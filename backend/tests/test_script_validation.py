import pytest

from app.utils.media import (
    default_narration_target_words,
    narration_accept_min_chars,
    segment_text_char_cap,
)
from worker.stages.standard.script import (
    ScriptValidationError,
    _accept_narration_chars,
    _min_narration_chars,
    _narration_chars,
    _narration_retry_min_chars,
    _narration_short_retryable,
    _validate_script,
)

_IMAGE_PROMPT = "x" * 300
_VISUAL_BRIEF = "测试画面描述用于分镜校验。"
_DEFAULT_TARGET = default_narration_target_words()
_DEFAULT_MIN = _min_narration_chars(_DEFAULT_TARGET)
_DEFAULT_ACCEPT = _accept_narration_chars(_DEFAULT_TARGET)


def _valid_script(**overrides: object) -> dict:
    script = {
        "title": "短标题",
        "narration": "x" * _DEFAULT_TARGET,
        "visual_style": "测试画风定调",
        "segments": [
            {
                "segment_index": 1,
                "text": "x" * 120,
                "visual_brief": _VISUAL_BRIEF,
                "image_prompt": _IMAGE_PROMPT,
            }
        ],
    }
    script.update(overrides)
    return script


def test_narration_short_retryable_threshold():
    retry_min = _narration_retry_min_chars(_DEFAULT_TARGET)
    assert _narration_short_retryable(retry_min, narration_target_words=_DEFAULT_TARGET) is True
    assert (
        _narration_short_retryable(retry_min - 1, narration_target_words=_DEFAULT_TARGET)
        is False
    )


def test_validate_script_accepts_fewer_segments_than_word_budget(monkeypatch):
    monkeypatch.setattr(
        "worker.stages.standard.script.get_settings",
        lambda: type("S", (), {"segment_target_sec": 28, "max_title_length": 20})(),
    )
    target = 1350
    cap = segment_text_char_cap(28)
    min_chars = narration_accept_min_chars(target)
    seg_count = 20
    per = min(cap - 2, (min_chars + seg_count - 1) // seg_count)
    segments = [
        {
            "segment_index": i,
            "text": chr(0x4e00 + i) * per,
            "visual_brief": _VISUAL_BRIEF,
            "image_prompt": _IMAGE_PROMPT,
        }
        for i in range(1, seg_count + 1)
    ]
    narration = "".join(seg["text"] for seg in segments)
    assert _narration_chars(narration) >= min_chars
    script = _valid_script(narration=narration, segments=segments)
    _validate_script(
        script,
        min_narration_chars=_min_narration_chars(target),
        accept_narration_chars=narration_accept_min_chars(target),
        narration_target_words=target,
        segment_target_sec=28,
    )


def test_validate_script_narration_slightly_short_is_retryable(monkeypatch):
    monkeypatch.setattr(
        "worker.stages.standard.script.get_settings",
        lambda: type("S", (), {"segment_target_sec": 0, "max_title_length": 20})(),
    )
    required = 882
    soft = int(required * 0.89)
    script = _valid_script(
        narration="x" * (soft - 20),
        segments=[
            {
                "segment_index": 1,
                "text": "ok",
                "visual_brief": _VISUAL_BRIEF,
                "image_prompt": _IMAGE_PROMPT,
            }
        ],
    )
    with pytest.raises(ScriptValidationError) as exc_info:
        _validate_script(script, min_narration_chars=required)
    assert exc_info.value.retryable is True
