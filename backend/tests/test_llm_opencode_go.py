"""OpenCode Go LLM 传输层测试。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.services.llm.llm_opencode_go import OpenCodeGoClient, _session_id_for_chat


def test_deadline_limits_each_request_and_expired_budget_makes_no_request(monkeypatch):
    import pytest
    import importlib
    budget = importlib.import_module("app.services.llm.llm_mgr")

    from app.config import config
    monkeypatch.setattr(config, "opencode_go_api_key", "test-key")
    monkeypatch.setattr(budget.time, "monotonic", lambda: 100.0)
    token = budget.llm_deadline.set(107.0)
    try:
        timeout = budget.llm_request_timeout()
        assert isinstance(timeout, tuple)
        assert sum(timeout) == 7.0
        assert min(timeout) > 0
        budget.llm_deadline.set(99.0)
        with patch("requests.post") as post:
            with pytest.raises(budget.LLMTimeBudgetExceeded):
                OpenCodeGoClient()._chat("system", "user", json_mode=False)
        post.assert_not_called()
    finally:
        budget.llm_deadline.reset(token)
    assert budget.llm_request_timeout() == 300.0


def test_usage_records_actual_tokens_and_context_without_secrets(caplog):
    import json,logging
    from app.services.llm.llm_mgr import llm_call_context,llm_http_post,llm_usage_context
    response=MagicMock(status_code=200)
    response.json.return_value={'choices':[{'finish_reason':'stop'}],'usage':{'prompt_tokens':123,'completion_tokens':45,'total_tokens':168,'cost':0,'api_key':'must-not-log','opencode':{'billing_source':'go'}}}
    with caplog.at_level(logging.INFO),llm_call_context(job_id=150,stage='image_recheck'):
        result=llm_http_post('https://private.invalid',provider='opencode_go',operation='text_chat',key_label='go',headers={'Authorization':'Bearer secret'},json={'model':'test','messages':[{'content':'private source text'}],'max_tokens':16384},post=MagicMock(return_value=response))
    assert result is response
    row=json.loads(next(r.message.split('[LLM_USAGE] ',1)[1] for r in caplog.records if '[LLM_USAGE]' in r.message))
    assert row['job_id']==150 and row['stage']=='image_recheck'
    assert row['usage']=={'prompt_tokens':123,'completion_tokens':45,'total_tokens':168,'cost':0}
    assert row['billing_source']=='go'
    assert not any(secret in caplog.text for secret in ['Bearer secret','private source text','must-not-log','private.invalid','16384'])
    assert llm_usage_context.get()=={}


def test_usage_timeout_and_missing_usage_remain_unknown(caplog):
    import logging,json,requests
    from app.services.llm.llm_mgr import llm_http_post
    with caplog.at_level(logging.INFO),pytest.raises(requests.Timeout):
        llm_http_post('private',provider='agnes',operation='image_verify',key_label='free',attempt=2,retry_reason='upstream_retry',json={'model':'test'},post=MagicMock(side_effect=requests.Timeout('secret body')))
    row=json.loads(next(r.message.split('[LLM_USAGE] ',1)[1] for r in caplog.records if '[LLM_USAGE]' in r.message))
    assert row['usage'] is None and row['http_status'] is None
    assert row['retry_reason']=='upstream_retry' and row['error_type']=='Timeout'
    assert 'secret body' not in caplog.text


def test_usage_context_isolated_between_greenlets():
    import gevent
    from app.services.llm.llm_mgr import llm_call_context,llm_usage_context
    def check(job):
        with llm_call_context(job_id=job):
            gevent.sleep(0)
            return llm_usage_context.get()['job_id']
    a,b=gevent.spawn(check,1),gevent.spawn(check,2);gevent.joinall([a,b],raise_error=True)
    assert (a.value,b.value)==(1,2)
    assert llm_usage_context.get()=={}


@pytest.mark.parametrize("stop,expected", [("end_turn", "stop"), ("max_tokens", "length")])
def test_qwen_reasoning_native_budget_and_text_only_content(monkeypatch, stop, expected):
    from app.config import config
    monkeypatch.setattr(config, "opencode_go_api_key", "test-key")
    monkeypatch.setattr(config, "opencode_go_base_url", "https://opencode.ai/inference/go/openai/v1")
    response = MagicMock()
    response.json.return_value = {"content": [{"type": "thinking", "thinking": "private reasoning"},
                                             {"type": "text", "text": '{"answer":7}'}],
                                  "stop_reason": stop, "usage": {"input_tokens": 10, "output_tokens": 20}}
    with patch("requests.post", return_value=response) as post:
        result = OpenCodeGoClient()._chat_json("source system", "source words", model="qwen3.8-max",
                                               thinking_enabled=True, max_tokens=4096)
    assert result == ({"answer": 7}, expected)
    post.assert_called_once()
    request = post.call_args
    assert request.args[0] == "https://opencode.ai/inference/go/anthropic/v1/messages"
    body = request.kwargs["json"]
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 1024}
    assert body["max_tokens"] == 4096
    assert body["messages"] == [{"role": "user", "content": "source words"}]
    assert "source system" in body["system"]
    assert "response_format" not in body
    assert request.kwargs["headers"]["x-opencode-session"] == _session_id_for_chat("source system", "source words")
    assert request.kwargs["headers"]["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize("model,thinking", [("qwen3.8-max", False), ("deepseek-v4.1-flash", True)])
def test_unaffected_models_and_nonreasoning_keep_existing_protocol(monkeypatch, model, thinking):
    from app.config import config
    monkeypatch.setattr(config, "opencode_go_api_key", "test-key")
    monkeypatch.setattr(config, "opencode_go_base_url", "https://opencode.ai/inference/go/openai/v1")
    response = MagicMock(); response.json.return_value = {"choices": [
        {"message": {"content": "OK"}, "finish_reason": "stop"}]}
    with patch("requests.post", return_value=response) as post:
        assert OpenCodeGoClient()._chat("sys", "usr", model=model, thinking_enabled=thinking)[0] == "OK"
    assert post.call_args.args[0].endswith("/openai/v1/chat/completions")
    assert "budget_tokens" not in post.call_args.kwargs["json"]["thinking"]
