"""聚合视频片段搜索单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.clip_search.aggregator import search_clips
from app.services.clip_search.providers.pexels import search_pexels
from app.services.clip_search.providers.pixabay import search_pixabay


@pytest.fixture
def settings():
    return SimpleNamespace(
        pexels_api_key="pexels-key",
        pixabay_api_key="pixabay-key",
        clip_search_timeout_sec=8.0,
    )


def test_validate_preview_url():
    from app.services.clip_search.preview_proxy import validate_preview_url

    ok = validate_preview_url("https://videos.pexels.com/video-files/abc/abc.mp4")
    assert ok.startswith("https://videos.pexels.com")

    vimeo = validate_preview_url(
        "https://player.vimeo.com/external/342571552.sd.mp4?s=abc&profile_id=165"
    )
    assert vimeo.startswith("https://player.vimeo.com")

    with pytest.raises(ValueError, match="not allowed"):
        validate_preview_url("https://evil.example/video.mp4")


def test_download_stock_clip_to_segment(tmp_path, monkeypatch):
    from app.services.clip_search.download import download_stock_clip_to_segment

    media_dir = tmp_path / "42"
    segment = {"segment_index": 3, "duration_sec": 5.0}
    job = {"id": 42, "pipeline": "standard", "info": '{"orientation":"portrait"}'}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=0):
            _ = chunk_size
            yield b"fake-video"

    monkeypatch.setattr(
        "app.services.clip_search.download.requests.get",
        lambda *args, **kwargs: FakeResponse(),
    )
    monkeypatch.setattr(
        "app.services.clip_search.download.probe_duration",
        lambda path: 8.0,
    )

    captured: dict[str, object] = {}

    def fake_fit(src, dst, duration, *, width, height):
        captured["duration"] = duration
        captured["size"] = (width, height)
        dst.write_bytes(b"normalized")
        return dst

    monkeypatch.setattr(
        "app.services.clip_search.download.fit_video_duration",
        fake_fit,
    )

    output = download_stock_clip_to_segment(
        job=job,
        media_dir=media_dir,
        segment=segment,
        video_url="https://videos.pexels.com/video-files/abc/abc.mp4",
    )

    assert output == media_dir / "segments" / "3.mp4"
    assert output.is_file()
    assert captured["duration"] == 5.0


def test_search_clips_original_mode(monkeypatch, settings):
    captured: dict[str, str] = {}

    def fail(*args, **kwargs):
        raise AssertionError("LLM should not be called in original mode")

    def fake_pexels(query, **kwargs):
        from app.services.clip_search.models import StockClip

        captured["pexels"] = query
        captured["pexels_lang"] = kwargs.get("locale")  # type: ignore[arg-type,index]
        return [
            StockClip(
                id="pexels:1",
                provider="pexels",
                title="p",
                preview_url="https://example.com/p.jpg",
                video_url="https://example.com/p.mp4",
                page_url="https://pexels.com/v/1",
                license="Pexels License",
            )
        ]

    monkeypatch.setattr(
        "app.services.clip_search.aggregator.rewrite_ai_search_query",
        fail,
    )
    monkeypatch.setattr("app.services.clip_search.aggregator.search_pexels", fake_pexels)
    monkeypatch.setattr("app.services.clip_search.aggregator.search_pixabay", lambda *a, **k: [])
    monkeypatch.setattr("app.services.clip_search.aggregator.search_nasa", lambda *a, **k: [])

    result = search_clips("磁铁", language="zh", search_mode="original", per_page=10, settings=settings)
    assert captured["pexels"] == "磁铁"
    assert captured["pexels_lang"] == "zh-CN"
    assert result.search_mode == "original"
    assert result.resolved_query is None
