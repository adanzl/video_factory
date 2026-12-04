from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from app.services.llm.llm_agnes import (
    AgnesQuotaExceeded,
    agnes_alternate_host_url,
    agnes_quota_exceeded_from_exception,
    raise_if_agnes_quota,
)


def test_agnes_alternate_host_url() -> None:
    com = "https://apihub.agnes-ai.com/v1/images/generations"
    cn = "https://apihub.agnes-ai.cn/v1/images/generations"
    assert agnes_alternate_host_url(com) == cn
    assert agnes_alternate_host_url(cn) == com
    assert agnes_alternate_host_url("https://example.com/v1") is None
    assert agnes_alternate_host_url(
        "https://apihub.agnes-ai.com/v1/chat/completions"
    ) == "https://apihub.agnes-ai.cn/v1/chat/completions"
    assert agnes_alternate_host_url(
        "https://apihub.agnes-ai.cn/v1/videos"
    ) == "https://apihub.agnes-ai.com/v1/videos"


def test_raise_if_agnes_quota_raises() -> None:
    with pytest.raises(AgnesQuotaExceeded):
        raise_if_agnes_quota(status_code=429)


def test_agnes_quota_exceeded_from_http_error() -> None:
    response = MagicMock()
    response.status_code = 403
    response.json.return_value = {"error": {"message": "quota exceeded"}}
    exc = requests.HTTPError(response=response)
    assert agnes_quota_exceeded_from_exception(exc)
