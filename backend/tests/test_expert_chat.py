"""专家对话：组消息、续聊、解析 LLM 响应。不访问网络。"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.expert_chat import (
    ExpertError,
    ask,
    compose_user_message,
    history_of,
    load_session,
)


def test_compose_user_message_truncates_long_question() -> None:
    text = compose_user_message("字" * 30000, [])
    assert "问题超长" in text
    assert len(text) < 30000


def _stub_complete(monkeypatch, answer: str = "答", finish: str = "stop") -> list[list[dict[str, str]]]:
    """替掉 complete，记录每次实际发出的 messages。"""
    import scripts.expert_chat as mod

    calls: list[list[dict[str, str]]] = []

    def fake_complete(messages, *, model=None, max_tokens=None, thinking=None):  # noqa: ANN001
        _ = model, max_tokens, thinking
        calls.append(messages)
        return answer, finish, "test-model", 1024

    monkeypatch.setattr(mod, "complete", fake_complete)
    return calls


def test_ask_new_conversation_persists(tmp_path: Path, monkeypatch) -> None:
    calls = _stub_complete(monkeypatch)
    session = tmp_path / "expert_sessions.json"
    result = ask("第一问", session_path=session)
    assert result["answer"] == "答"
    assert len(calls) == 1
    stored = history_of(load_session(session), result["conversation_id"])
    assert [item["role"] for item in stored] == ["user", "assistant"]
    payload = load_session(session)["conversations"][result["conversation_id"]]
    assert payload["updated_at"]
    assert payload["turns"] == 1


def test_ask_does_not_persist_empty_answer(tmp_path: Path, monkeypatch) -> None:
    import scripts.expert_chat as mod

    def fake_complete(messages, *, model=None, max_tokens=None, thinking=None):  # noqa: ANN001
        _ = messages, model, max_tokens, thinking
        raise ExpertError("思考 token 已吃满")

    monkeypatch.setattr(mod, "complete", fake_complete)
    session = tmp_path / "expert_sessions.json"
    with pytest.raises(ExpertError):
        ask("空答", session_path=session)
    assert load_session(session)["conversations"] == {}
