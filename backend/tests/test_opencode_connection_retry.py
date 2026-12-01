import requests
import pytest
from app.services.llm import llm_opencode_go as go

def test_connection_failures_retry_identical_request_and_record_attempts(monkeypatch):
    calls=[];waits=[];response=object()
    def post(url,**kwargs):
        calls.append((url,kwargs))
        if len(calls)<3:raise requests.ConnectionError("temporary connect failure")
        return response
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,3))
    monkeypatch.setattr(go,"remaining_llm_time",lambda **kw:30);monkeypatch.setattr(go.time,"sleep",waits.append)
    assert go._post_with_connect_retry("https://example.test",provider="opencode_go",operation="text_chat",key_label="go",json={"model":"deepseek-v4.1-flash"}) is response
    assert [x[1]["attempt"] for x in calls]==[1,2,3] and waits==[2,4]
    assert calls[0][1]["json"]==calls[1][1]["json"]==calls[2][1]["json"]
    assert calls[2][1]["retry_reason"]=="connection_retry"

@pytest.mark.parametrize("error",[requests.ReadTimeout("read timeout"),ValueError("invalid payload")])
def test_read_or_content_failures_are_not_blindly_retried(monkeypatch,error):
    calls=[]
    def post(*a,**k):calls.append(1);raise error
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,3))
    with pytest.raises(type(error)):go._post_with_connect_retry("https://example.test")
    assert calls==[1]

def test_http_refusals_are_returned_once_without_retry(monkeypatch):
    calls=[];response=object()
    monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,3))
    monkeypatch.setattr(go,"llm_http_post",lambda *a,**k:(calls.append(1),response)[1])
    assert go._post_with_connect_retry("https://example.test") is response and calls==[1]

def test_existing_deadline_stops_retry_before_any_wait(monkeypatch):
    from app.services.llm.llm_mgr import LLMTimeBudgetExceeded
    calls=[]
    def post(*a,**k):calls.append(1);raise requests.ConnectTimeout("offline")
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,3))
    def exhausted(**kw):raise LLMTimeBudgetExceeded("deadline")
    monkeypatch.setattr(go,"remaining_llm_time",exhausted);monkeypatch.setattr(go.time,"sleep",lambda x:pytest.fail("deadline cannot be extended"))
    with pytest.raises(LLMTimeBudgetExceeded):go._post_with_connect_retry("https://example.test")
    assert calls==[1]
