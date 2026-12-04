"""image_prompt 分批与打回范围测试。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.services.llm.llm_deepseek import (
    DeepSeekClient,
)
from worker.stages.standard.script import ScriptValidationError, _validation_retry_scope


def test_validation_retry_scope_image_prompt():
    exc = ScriptValidationError("segment 2 image_prompt too short: 10 chars (need >= 50)")
    assert _validation_retry_scope(exc) == "image_prompts"


def test_validation_retry_scope_storyboard():
    exc = ScriptValidationError("segment text exceeds 28.0s cap")
    assert _validation_retry_scope(exc) == "storyboard"


def _make_segments(n: int) -> list[dict]:
    return [{"segment_index": i} for i in range(1, n + 1)]


def test_fill_image_prompts_retry_exhausted_still_raises(monkeypatch):
    """缺段重试耗尽后仍缺，则保留原 ValueError 硬失败行为。"""
    client = object.__new__(DeepSeekClient)
    script = {"title": "测试", "segments": _make_segments(3)}

    def fake_generate(script, **kwargs):
        return {"image_prompts": [{"segment_index": 1, "image_prompt": "a"}]}

    monkeypatch.setattr(get_settings(), "llm_image_prompt_batch_size", 4)
    monkeypatch.setattr(client, "_generate_image_prompts", fake_generate)

    with pytest.raises(ValueError, match="missing segments"):
        client.fill_image_prompts(script)
