"""DeepSeek 分镜后处理测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.exceptions import JobStageFailureError
from app.services.llm import llm_deepseek
from app.services.llm.llm_deepseek import (
    DeepSeekClient,
    _assemble_storyboard_narration,
    _loads_llm_json,
)
from app.services.script.segment_split import apply_segments_from_voiceover
from app.utils.media import segment_text_char_cap


def _bare_client() -> DeepSeekClient:
    return object.__new__(DeepSeekClient)


def test_apply_segments_from_voiceover_respects_cap():
    narration = "第一句。" + "字" * 70 + "。第二句。"
    data = {"narration": narration, "visual_style": "写实", "title": "测试"}
    out = apply_segments_from_voiceover(data, segment_target_sec=15.0)
    cap = segment_text_char_cap(15.0)
    assert all(len(seg["text"].replace(" ", "")) <= cap for seg in out["segments"])
    assert out["narration"] == narration


def test_assemble_storyboard_narration_from_segments():
    data = {
        "title": "测试",
        "visual_style": "写实",
        "segments": [
            {"segment_index": 2, "text": "第二段"},
            {"segment_index": 1, "text": "第一段"},
        ],
    }
    out = _assemble_storyboard_narration(data)
    assert out["narration"] == "第一段第二段"
    assert out["word_count"] == 6


def test_loads_llm_json_escapes_unescaped_newlines_in_strings():
    raw = (
        '{\n'
        '  "title": "测试",\n'
        '  "visual_style": "写实",\n'
        '  "segments": [\n'
        '    {"segment_index": 1, "text": "第一行\n第二行", "visual_brief": "说明"}\n'
        "  ]\n"
        "}"
    )
    parsed = _loads_llm_json(raw)
    assert parsed["segments"][0]["text"] == "第一行\n第二行"


def test_loads_llm_json_strips_markdown_fence():
    raw = '```json\n{"title": "测试", "visual_style": "写实", "segments": []}\n```'
    parsed = _loads_llm_json(raw)
    assert parsed["title"] == "测试"


def test_loads_llm_json_repairs_speaker_line_colon_typo():
    raw = (
        '{"opening":[{"speaker":"灿灿","line":"蓝色抱枕怎么在你手里"},'
        '{"speaker":"昭昭":"我拽着一角你没看见吗"}]}'
    )
    parsed = _loads_llm_json(raw)
    assert parsed["opening"][1] == {
        "speaker": "昭昭",
        "line": "我拽着一角你没看见吗",
    }


def test_chat_json_retries_once_on_invalid_json(monkeypatch):
    """LLM 偶发坏 JSON 时，_chat_json 带格式提示重试一次并成功。"""
    client = _bare_client()
    calls: list[tuple[str, str]] = []

    def fake_chat(system, user, **kwargs):
        calls.append((system, user))
        if len(calls) == 1:
            return '{"segments": [{"segment_index": 1', "stop"
        return '{"segments": [{"segment_index": 1, "text": "ok"}]}', "stop"

    monkeypatch.setattr(client, "_chat", fake_chat)

    parsed, finish = client._chat_json("sys", "user")
    assert parsed == {"segments": [{"segment_index": 1, "text": "ok"}]}
    assert finish == "stop"
    assert len(calls) == 2
    assert "合法 JSON" in calls[1][1]


def test_chat_json_invalid_json_raises_after_retry(monkeypatch):
    """重试后仍坏 JSON 则保留原 ValueError 硬失败行为。"""
    client = _bare_client()

    def fake_chat(system, user, **kwargs):
        return '{"broken": ', "stop"

    monkeypatch.setattr(client, "_chat", fake_chat)

    with pytest.raises(ValueError, match="invalid JSON"):
        client._chat_json("sys", "user")


def test_daily_script_rejects_reordered_or_reassigned_dialogue(monkeypatch):
    client = _bare_client()
    source = {
        "dialogue": [
            {"speaker": "昭昭", "line": "这是第一句。"},
            {"speaker": "灿灿", "line": "这是第二句。"},
        ],
    }
    response = {
        "scenes": [
            {
                "shot_type": "特写",
                "dialogue": [
                    {"speaker": "昭昭", "text": "这是第二句。"},
                    {"speaker": "灿灿", "text": "这是第一句。"},
                ],
            },
        ],
    }
    monkeypatch.setattr(
        llm_deepseek,
        "get_settings",
        lambda: SimpleNamespace(script_qa_max_attempts=1),
    )
    monkeypatch.setattr(
        llm_deepseek,
        "build_daily_script_prompts",
        lambda *_args, **_kwargs: ("system", "user"),
    )
    monkeypatch.setattr(
        llm_deepseek,
        "enforce_daily_script_closeups",
        lambda _scenes: [],
    )
    monkeypatch.setattr(
        client,
        "_chat_json",
        lambda *_args, **_kwargs: (response, "stop"),
    )

    with pytest.raises(JobStageFailureError, match="分镜对白与原稿不一致"):
        client.generate_daily_script(source)


@pytest.mark.parametrize("content", ["", '{"broken": ', '{"ok": true}'])
def test_truncated_chat_json_never_retries_as_empty_or_bad_json(monkeypatch, content):
    client=_bare_client();calls=[]
    def chat(*args,**kwargs):
        calls.append(1);return content,"length"
    monkeypatch.setattr(client,"_chat",chat)
    monkeypatch.setattr(llm_deepseek.time,"sleep",lambda *_a:pytest.fail("truncation must not sleep or retry"))
    parsed,finish=client._chat_json("sys","user")
    assert finish=="length" and len(calls)==1
    assert parsed==({"ok":True} if content=='{"ok": true}' else {})


def test_format_retry_that_truncates_does_not_start_more_calls(monkeypatch):
    client=_bare_client();calls=[]
    def chat(*args,**kwargs):
        calls.append(1);return ('{"bad": ',"stop") if len(calls)==1 else ("","length")
    monkeypatch.setattr(client,"_chat",chat)
    parsed,finish=client._chat_json("sys","user")
    assert parsed=={} and finish=="length" and len(calls)==2


def test_genuine_empty_stop_can_still_recover(monkeypatch):
    client=_bare_client();calls=[]
    def chat(*args,**kwargs):
        calls.append(1);return ("","stop") if len(calls)==1 else ('{"ok": true}',"stop")
    monkeypatch.setattr(client,"_chat",chat)
    monkeypatch.setattr(llm_deepseek.time,"sleep",lambda *_a:None)
    assert client._chat_json("sys","user")==({"ok":True},"stop")
    assert len(calls)==2
