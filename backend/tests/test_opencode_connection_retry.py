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


@pytest.mark.parametrize("retry_after,expected_wait", [("15",15.0),("19",19.0),("invalid",15.0)])
def test_rate_limit_retries_same_request_after_provider_cooldown(monkeypatch,retry_after,expected_wait):
    limited=requests.Response();limited.status_code=429;limited.headers["Retry-After"]=retry_after
    success=requests.Response();success.status_code=200
    calls=[];waits=[]
    def post(url,**kwargs):
        calls.append(kwargs)
        return limited if len(calls)==1 else success
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,30))
    monkeypatch.setattr(go,"remaining_llm_time",lambda **kw:90);monkeypatch.setattr(go.time,"sleep",waits.append)
    assert go._post_with_connect_retry("https://example.test",json={"model":"deepseek-v4.1-flash","messages":["same"]}) is success
    assert waits==[expected_wait]
    assert calls[0]["json"]==calls[1]["json"]
    assert calls[1]["retry_reason"]=="rate_limit_retry"


def test_rate_limit_preserves_http_error_when_caller_deadline_cannot_cover_wait(monkeypatch):
    from app.services.llm.llm_mgr import LLMTimeBudgetExceeded
    limited=requests.Response();limited.status_code=429;limited.headers["Retry-After"]="19"
    monkeypatch.setattr(go,"llm_http_post",lambda *a,**kw:limited)
    monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,3))
    def exhausted(**kw):raise LLMTimeBudgetExceeded("deadline")
    monkeypatch.setattr(go,"remaining_llm_time",exhausted)
    monkeypatch.setattr(go.time,"sleep",lambda x:pytest.fail("must not extend deadline"))
    assert go._post_with_connect_retry("https://example.test") is limited


def test_persistent_rate_limit_is_bounded_to_three_requests(monkeypatch):
    limited=requests.Response();limited.status_code=429;limited.headers["Retry-After"]="15"
    calls=[];waits=[]
    monkeypatch.setattr(go,"llm_http_post",lambda *a,**kw:(calls.append(kw),limited)[1])
    monkeypatch.setattr(go,"llm_request_timeout",lambda:(2,30));monkeypatch.setattr(go,"remaining_llm_time",lambda **kw:90)
    monkeypatch.setattr(go.time,"sleep",waits.append)
    assert go._post_with_connect_retry("https://example.test") is limited
    assert len(calls)==3 and waits==[15.0,15.0]


def test_chat_read_timeout_retries_identical_request_without_replaying_upstream(monkeypatch):
    calls=[];waits=[];success=object()
    body={"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"same source stage"}]}
    def post(url,**kwargs):
        calls.append((url,kwargs))
        if len(calls)<3:raise requests.ReadTimeout("transient read timeout")
        return success
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(10,60))
    monkeypatch.setattr(go,"remaining_llm_time",lambda **kw:180);monkeypatch.setattr(go.time,"sleep",waits.append)
    assert go._post_with_connect_retry("https://example.test/chat/completions",json=body,headers={"x-opencode-session":"same"}) is success
    assert len(calls)==3 and waits==[2,4]
    assert all(call[1]["json"]==body and call[1]["headers"]=={"x-opencode-session":"same"} for call in calls)
    assert [call[1]["retry_reason"] for call in calls]==[None,"read_timeout_retry","read_timeout_retry"]


def test_persistent_chat_read_timeout_is_bounded_and_keeps_original_exception(monkeypatch):
    calls=[];waits=[];error=requests.ReadTimeout("still offline")
    def post(*args,**kwargs):calls.append(1);raise error
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(10,60))
    monkeypatch.setattr(go,"remaining_llm_time",lambda **kw:180);monkeypatch.setattr(go.time,"sleep",waits.append)
    with pytest.raises(requests.ReadTimeout) as caught:
        go._post_with_connect_retry("https://example.test/chat/completions",json={"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"same"}]})
    assert caught.value is error and len(calls)==3 and waits==[2,4]


def test_chat_read_timeout_cannot_extend_existing_deadline(monkeypatch):
    from app.services.llm.llm_mgr import LLMTimeBudgetExceeded
    calls=[]
    def post(*args,**kwargs):calls.append(1);raise requests.ReadTimeout("transient")
    def expired(**kwargs):raise LLMTimeBudgetExceeded("deadline")
    monkeypatch.setattr(go,"llm_http_post",post);monkeypatch.setattr(go,"llm_request_timeout",lambda:(1,2))
    monkeypatch.setattr(go,"remaining_llm_time",expired);monkeypatch.setattr(go.time,"sleep",lambda _:pytest.fail("must not wait beyond deadline"))
    with pytest.raises(LLMTimeBudgetExceeded):
        go._post_with_connect_retry("https://example.test/chat/completions",json={"model":"deepseek-v4.1-flash","messages":["same"]})
    assert calls==[1]
