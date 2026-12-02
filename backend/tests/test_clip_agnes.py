from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.services.segment.clip.video_agnes import (
    AgnesClipProvider,
    _MouthMotionNotApplicable,
    _backoff_seconds,
    _encode_image_data_uri,
    _extract_speak_windows,
    _normalize_submit_ids,
    _parse_speaking_sides,
    _parse_mouth_recheck,
    _pick_seconds,
    _remap_prompt_timeline,
    _resolve_aspect_ratio,
    _resolve_i2v_image,
    _stabilize_motion_prompt,
    _vl_frame_batches,
)
from app.services.llm.llm_agnes import (
    AgnesApiKey,
    AgnesI2VError,
    AgnesQuotaExceeded,
    AgnesSourceUnavailable,
    AgnesUpstreamUnavailable,
)
from app.utils.job_info import normalize_video_provider, resolve_video_provider
from app.utils.media_path import resolve_media_public_base_url


def test_backoff_seconds_timeout() -> None:
    assert _backoff_seconds(0, is_timeout=True) >= 45.0


def test_extract_speak_windows_new_and_legacy_formats() -> None:
    prompt = (
        "画面左边是昭昭，右边是灿灿。"
        "0.0-3.4秒右侧女孩开口说话，口型自然开合，说完即闭嘴，同时右手点动后停止，"
        "此时左侧男孩嘴巴闭合不动；"
        "3.4-8.4秒左侧男孩开口说话，口型自然开合，说完即闭嘴，同时拇指摩挲后定格。"
    )
    windows = _extract_speak_windows(prompt)
    assert windows == [(0.0, 3.4, "右侧女孩"), (3.4, 8.4, "左侧男孩")]

    legacy = "0.0-1.4秒左侧女孩张嘴说话，同时点头；1.4-2.5秒右侧男孩张嘴说话，同时耸肩。"
    assert _extract_speak_windows(legacy) == [
        (0.0, 1.4, "左侧女孩"),
        (1.4, 2.5, "右侧男孩"),
    ]
    # 三人站位：角色名按站位映射到侧边身份
    trio = (
        "画面左边是昭昭，中间是妈妈，右边是灿灿。"
        "0.0-5.3秒昭昭开口说话，口型自然开合，说完即闭嘴，同时摊手后停止；"
        "5.3-8.7秒灿灿开口说话，口型自然开合，说完即闭嘴，同时点指后定格。"
    )
    assert _extract_speak_windows(trio) == [
        (0.0, 5.3, "左侧男孩"),
        (5.3, 8.7, "右侧女孩"),
    ]
    # ambient 无说话窗口
    assert _extract_speak_windows("窗帘轻轻飘动，人物姿势保持不变。") == []


def test_parse_speaking_sides() -> None:
    assert _parse_speaking_sides("左侧") == {"左侧"}
    assert _parse_speaking_sides("右侧。") == {"右侧"}
    assert _parse_speaking_sides("中间") == {"中间"}
    assert _parse_speaking_sides("两者") == {"左侧", "右侧"}
    assert _parse_speaking_sides("多人") == {"左侧", "右侧"}
    assert _parse_speaking_sides("左侧和右侧都在说") == {"左侧", "右侧"}
    assert _parse_speaking_sides("无人") == set()
    assert _parse_speaking_sides("都没有说话") == set()
    assert _parse_speaking_sides("") is None
    assert _parse_speaking_sides("无法判断画面内容") is None


@pytest.mark.parametrize("count", range(21))
def test_vl_batches_cover_all_frames_and_temporal_boundaries(count):
    frames = [f"frame{i}" for i in range(count)]
    batches = _vl_frame_batches(frames)
    assert all(1 <= len(batch) <= 4 for batch in batches)
    assert {frame for batch in batches for frame in batch} == set(frames)
    checked_pairs = {pair for batch in batches for pair in zip(batch, batch[1:])}
    assert set(zip(frames, frames[1:])) <= checked_pairs
    if count > 1:
        assert all(len(batch) >= 2 for batch in batches)
    if count >= 4:
        assert all(len(batch) == 4 for batch in batches)


@pytest.mark.parametrize("replies,expected", [
    (["左侧", "右侧"], {"左侧", "右侧"}),
    (["左侧", "无人"], {"左侧"}),
    (["无人", "左侧"], {"左侧"}),
    (["左侧", "无法判断"], None),
])
def test_mouth_checks_tail_frames_and_keeps_unknown(replies, expected):
    provider = AgnesClipProvider()
    with patch.object(provider, "_ask_vl_content", side_effect=replies) as vl:
        sides = provider._ask_vl_speaking_sides("检查", [f"frame{i}" for i in range(5)])
    assert sides == expected
    assert vl.call_count == 2
    assert all(len(call.kwargs["frames"]) <= 4 for call in vl.call_args_list)
    assert "frame4" in vl.call_args_list[-1].kwargs["frames"]


@pytest.mark.parametrize("last_reply", ["有字幕", "无法判断", "无字幕"])
def test_subtitle_checks_later_windows(last_reply):
    provider = AgnesClipProvider()
    with (
        patch.object(provider, "_ask_vl_content", side_effect=["无字幕", "无字幕", last_reply]) as vl,
        patch("app.services.segment.clip.video_agnes.opencode_visual_review", return_value=json.dumps({"complete": True, "frames": [{"index": i + 1, "clear": True, "texts": [{"text": "示例", "position": "下方", "category": "字幕"}]} for i in range(4)]})),
    ):
        if last_reply == "无法判断":
            with pytest.raises(AgnesI2VError, match="字幕质检未完成"):
                provider._verify_no_burned_subtitles([f"f{i}" for i in range(10)], segment_index=1)
        else:
            assert provider._verify_no_burned_subtitles([f"f{i}" for i in range(10)], segment_index=1) is (last_reply == "无字幕")
    assert vl.call_count == 3
    assert all(len(call.kwargs["frames"]) <= 4 for call in vl.call_args_list)
    assert "f9" in vl.call_args_list[-1].kwargs["frames"]


def test_parse_subtitle_hit() -> None:
    from app.services.segment.clip.video_agnes import _parse_subtitle_hit

    assert _parse_subtitle_hit("有字幕") is True
    assert _parse_subtitle_hit("有字幕。") is True
    assert _parse_subtitle_hit("无字幕") is False
    assert _parse_subtitle_hit("没有字幕") is False
    assert _parse_subtitle_hit("未见字幕") is False
    assert _parse_subtitle_hit("") is None
    assert _parse_subtitle_hit("看不清") is None


def test_subtitle_verify_hard_fails_after_retries(tmp_path: Path) -> None:
    from app.services.llm.llm_agnes import AgnesI2VError

    provider = AgnesClipProvider()
    image_path = tmp_path / "1.png"
    image_path.write_bytes(b"png")
    settings = SimpleNamespace(
        video_width=720,
        video_height=1280,
        agnes_video_mouth_verify=False,
        agnes_video_mouth_verify_attempts=2,
    )
    with (
        patch(
            "app.services.segment.clip.video_agnes.get_settings",
            return_value=settings,
        ),
        patch.object(provider, "_generate_raw") as mock_gen,
        patch(
            "app.services.segment.clip.video_agnes._sample_verify_windows",
            return_value=[(0.0, 3.0, "", ["data:image/jpeg;base64,xx"])],
        ),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=False),
        patch(
            "app.services.segment.clip.video_agnes.clip_mgr.cue_total_duration",
            return_value=3.0,
        ),
        pytest.raises(AgnesI2VError, match="烧录字幕"),
    ):
        provider.build_segment_clip(
            image_path=image_path,
            subtitle_cues=[("x", 3.0)],
            output_path=tmp_path / "clip.mp4",
            motion_preset="ken_burns_slow",
            work_dir=tmp_path / "work",
            segment_index=11,
            motion_prompt="镜头固定不推近不拉远",
        )
    assert mock_gen.call_count == 2


def test_normalize_submit_ids_drops_task_prefixed_video_id() -> None:
    video_id, task_id = _normalize_submit_ids(
        video_id="task_hmLXl8ALGUeArDTsu7xBZHBaqgZYVNji",
        task_id="task_hmLXl8ALGUeArDTsu7xBZHBaqgZYVNji",
    )
    assert video_id is None
    assert task_id == "task_hmLXl8ALGUeArDTsu7xBZHBaqgZYVNji"


def test_normalize_submit_ids_keeps_distinct_video_id() -> None:
    video_id, task_id = _normalize_submit_ids(
        video_id="video_real",
        task_id="task_test",
    )
    assert video_id == "video_real"
    assert task_id == "task_test"


def test_extract_video_url_from_metadata() -> None:
    """completed 返回体的地址可能嵌在 metadata.url（线上实测）。"""
    body = {
        "id": "task_x",
        "video_id": "task_x",
        "status": "completed",
        "metadata": {
            "size_mapping": {"adjusted": True},
            "url": "https://platform-outputs.agnes-ai.space/videos/task_x.mp4",
        },
    }
    url = AgnesClipProvider._extract_video_url(body)  # noqa: SLF001
    assert url == "https://platform-outputs.agnes-ai.space/videos/task_x.mp4"


def test_agnes_poll_url_prefers_video_id_with_model() -> None:
    provider = AgnesClipProvider()
    provider._model = "agnes-video-2.5-flash"  # noqa: SLF001
    url = provider._poll_url(  # noqa: SLF001
        video_id="video_real",
        task_id="task_test",
    )
    assert "agnesapi" in url
    assert "video_id=video_real" in url
    assert "model_name=agnes-video-2.5-flash" in url


def test_pick_seconds_rounds_half_up() -> None:
    assert _pick_seconds(2.5) == "4"  # 钳制下限
    assert _pick_seconds(4.4) == "4"
    assert _pick_seconds(4.5) == "5"  # 四舍五入
    assert _pick_seconds(5.0) == "5"
    assert _pick_seconds(11.5) == "12"
    assert _pick_seconds(20.0) == "12"  # 钳制上限


def test_resolve_aspect_ratio() -> None:
    assert _resolve_aspect_ratio(1280, 720) == "16:9"
    assert _resolve_aspect_ratio(720, 1280) == "9:16"
    assert _resolve_aspect_ratio(720, 720) == "1:1"
    assert _resolve_aspect_ratio(1680, 720) == "21:9"
    assert _resolve_aspect_ratio(960, 720) == "4:3"
    assert _resolve_aspect_ratio(720, 960) == "3:4"
    # 非标准尺寸取最近预设
    assert _resolve_aspect_ratio(1000, 700) == "4:3"


def test_remap_prompt_timeline() -> None:
    src = "0.0-3.4秒右侧女孩开口说话；3.4-5.3秒左侧男孩开口说话。"
    out = _remap_prompt_timeline(src, 5.3, 5.0)
    assert "0.0-3.2秒" in out
    assert "3.2-5.0秒" in out
    assert _remap_prompt_timeline(src, 5.0, 5.0) == src


def test_normalize_video_provider_agnes() -> None:
    assert normalize_video_provider("agnes_i2v") == "agnes_i2v"


def test_resolve_video_provider_agnes_override() -> None:
    settings = SimpleNamespace(clip_provider="ffmpeg")
    job = {"info": {"video_provider": "agnes_i2v"}}
    assert resolve_video_provider(job, visual_mode="static_motion", settings=settings) == "agnes_i2v"


def test_resolve_media_public_base_url_from_cors() -> None:
    settings = SimpleNamespace(
        media_public_base_url=None,
        get_cors_origins=lambda: ["http://localhost:5173", "https://example.com"],
    )
    assert resolve_media_public_base_url(settings) == "https://example.com"


def test_stabilize_motion_prompt() -> None:
    out = _stabilize_motion_prompt("slow zoom")
    assert "slow zoom" not in out.lower()
    assert "镜头固定" in out or "不推近" in out
    assert "面部表情与静图一致" in out
    assert "颜色与首帧完全一致" in out
    assert "不补色不改色" in out
    # 旧稿推近用语提交前剔除，并补镜头锁定
    locked = _stabilize_motion_prompt("炉口青烟缓缓上升，镜头极缓推进")
    assert locked.startswith("纯视觉画面")
    assert locked.index("颜色与首帧完全一致") < locked.index("炉口青烟")
    assert "炉口青烟缓缓上升" in locked
    assert "面部表情与静图一致" in locked
    assert "不推近" in locked or "镜头固定" in locked
    # 已写表情锁定与固定机位则仍补无字 Style 前缀（无 clean 标记时）
    already = "妈妈举手停，面部表情与静图一致不微笑，镜头固定不推近不拉远"
    stabilized = _stabilize_motion_prompt(already)
    assert stabilized.startswith("纯视觉画面")
    assert already in stabilized
    assert "不补色不改色" in stabilized
    # 已写色彩锁则不重复补
    colored = _stabilize_motion_prompt(
        "所有区域颜色与首帧完全一致，不补色不改色，"
        "纱帘轻动，镜头固定不推近不拉远，面部表情与静图一致不微笑"
    )
    assert colored.count("不补色不改色") == 1
    # 站位句触发人数锁定（Style + 正面人数锁前置）
    casted = _stabilize_motion_prompt(
        "画面左边是灿灿，右边是昭昭。灿灿说话，同时点头。镜头固定不推近不拉远，"
        "面部表情与静图一致不微笑"
    )
    assert casted.startswith("纯视觉画面")
    assert "2人同框全程可见，灿灿、昭昭" in casted
    assert "无路人无额外人物" in casted
    assert "禁止路人" not in casted
    with_mom = _stabilize_motion_prompt(
        "画面左边是灿灿，右边是昭昭。妈妈说话，同时点头。镜头固定不推近不拉远，"
        "面部表情与静图一致不微笑"
    )
    assert "3人同框全程可见" in with_mom and "妈妈" in with_mom
    assert "从左到右是灿灿、昭昭、妈妈" in with_mom
    assert "禁止妈妈入画" not in with_mom
    assert "不被裁切" in with_mom


def test_stabilize_keyframe_tail_clean_hint_still_prefixes_visual_style() -> None:
    """尾部「无字幕」不能替代前置 Style；否则 I2V 仍易画出字幕。"""
    motion = (
        "画面左边是昭昭，右边是灿灿。"
        "0.0-3.3秒右侧女孩开口说话，口型自然开合，说完即闭嘴，同时双手叉腰时肩膀轻轻耸动后停止，"
        "此时左侧男孩嘴巴闭合不动；"
        "3.3-5.0秒左侧男孩开口说话，口型自然开合，说完即闭嘴，同时举起的右手手掌微微张开后定格，"
        "此时右侧女孩嘴巴闭合不动。"
        "说话时只动嘴唇和下巴，头部姿态与五官其余部分保持稳定。"
        "服装发型稳定，身高比例（昭昭比灿灿矮半个头）不变。"
        "镜头固定，不推近不拉远，两人全程在画面内，画面干净无字幕无文字。"
    )
    out = _stabilize_motion_prompt(motion)
    assert out.startswith("纯视觉画面")
    assert "无任何字幕、水印、对话框或文字叠加" in out


def test_stabilize_uses_three_person_still_when_motion_is_two() -> None:
    """静图三人、运动写成左右两人时，不得锁成共2人把边上人吃掉。"""
    motion = (
        "画面左边是昭昭，右边是灿灿。"
        "0.0-5.7秒左侧男孩开口说话，口型自然开合，说完即闭嘴，同时点头后停止，"
        "此时右侧女孩嘴巴闭合不动。"
        "镜头固定，不推近不拉远，面部表情与静图一致不微笑"
    )
    still = (
        "画面从左到右是昭昭、妈妈、灿灿。"
        "中近景三人特写，严格左蓝T恤男孩昭昭、中妈妈、右粉卫衣女孩灿灿。"
    )
    out = _stabilize_motion_prompt(motion, image_prompt=still)
    assert out.startswith("纯视觉画面")
    assert "从左到右是昭昭、妈妈、灿灿" in out.split("画面左边是")[0]
    assert "不被裁切" in out
    assert "禁止妈妈入画" not in out
    assert "额外小孩" not in out.split("画面左边是")[0]

    two = AgnesClipProvider()._build_i2v_payload(  # noqa: SLF001
        prompt=out,
        image_ref="https://example.com/a.png",
        seconds="5",
        aspect_ratio="9:16",
    )
    assert two["mode"] == "keyframe"
    assert two["first_frame"] == "https://example.com/a.png"
    assert "negative_prompt" not in two
    assert "多余小孩" not in two["prompt"]
    assert "第三个小孩" not in two["prompt"]


def test_cast_names_from_mom_in_middle() -> None:
    from app.services.segment.clip.video_agnes import _cast_names_from_text

    names = _cast_names_from_text(
        "画面左边是昭昭，右边是灿灿，妈妈在中间。"
    )
    assert names == ["昭昭", "妈妈", "灿灿"]


def test_stabilize_e_speakers_keep_mom_despite_two_person_motion() -> None:
    """E 粘性三人：运动写成左右两人时仍按 speakers 锁妈妈，禁止共2人。"""
    motion = (
        "画面左边是昭昭，右边是灿灿。"
        "0.0-5.7秒左侧男孩开口说话，口型自然开合，说完即闭嘴。"
        "镜头固定，不推近不拉远，面部表情与静图一致不微笑"
    )
    out = _stabilize_motion_prompt(
        motion,
        speakers=["昭昭", "灿灿", "妈妈"],
    )
    assert "3人同框全程可见，从左到右是昭昭、妈妈、灿灿" in out
    assert "禁止妈妈入画" not in out
    two = AgnesClipProvider()._build_i2v_payload(  # noqa: SLF001
        prompt=out,
        image_ref="https://example.com/a.png",
        seconds="5",
        aspect_ratio="9:16",
    )
    assert "negative_prompt" not in two
    assert "多余小孩" not in two["prompt"]


def test_build_i2v_payload_flash_keyframe() -> None:
    provider = AgnesClipProvider()
    payload = provider._build_i2v_payload(
        prompt="微动",
        image_ref="https://example.com/a.png",
        seconds="5",
        aspect_ratio="16:9",
    )
    assert payload["mode"] == "keyframe"
    assert payload["seconds"] == "5"
    assert payload["size"] == "720P"
    assert "aspect_ratio" not in payload
    assert payload["first_frame"] == "https://example.com/a.png"
    assert payload["n"] == 1
    assert "image" not in payload
    assert "num_frames" not in payload
    assert "frame_rate" not in payload
    assert "width" not in payload
    assert "height" not in payload
    assert "negative_prompt" not in payload
    assert payload["prompt"] == "微动"


def test_encode_image_data_uri(tmp_path: Path) -> None:
    image = tmp_path / "frame.png"
    image.write_bytes(b"png-bytes")
    uri = _encode_image_data_uri(image)
    assert uri.startswith("data:image/png;base64,")


def test_resolve_i2v_image_ignores_sidecar(tmp_path: Path) -> None:
    image = tmp_path / "1.png"
    image.write_bytes(b"png")
    sidecar = image.with_name(image.name + ".agnes_source_url")
    sidecar.write_text(
        "https://storage.googleapis.com/agnes-aigc/aigc/images/test.png",
        encoding="utf-8",
    )
    ref = _resolve_i2v_image(image)
    assert ref.startswith("data:image/png;base64,")
    assert "http" not in ref


def test_resolve_i2v_image_uses_data_uri(tmp_path: Path) -> None:
    image = tmp_path / "1.png"
    image.write_bytes(b"png")
    ref = _resolve_i2v_image(image)
    assert ref.startswith("data:image/png;base64,")


def test_agnes_i2v_poll_throttle_is_global() -> None:
    """多路并发共用全局 poll 间隔，避免状态查询 429。"""
    provider = AgnesClipProvider()
    provider._poll_interval_sec = 15.0  # noqa: SLF001
    AgnesClipProvider._last_poll_at = 0.0

    sleeps: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with (
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=[100.0, 100.0, 105.0, 115.0],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
    ):
        provider._throttle_poll()  # noqa: SLF001  # 首次不 sleep
        provider._throttle_poll()  # noqa: SLF001  # 距上次 5s，还需等 10s

    assert len(sleeps) == 1
    assert abs(sleeps[0] - 10.0) < 0.01


def test_agnes_i2v_submit_interval_by_pool() -> None:
    """限制池计时：付费池（TokenPlan 5 RPM）与免费池（1 RPM）各算各的。"""
    provider = AgnesClipProvider()
    provider._submit_interval = 12.0  # noqa: SLF001
    provider._free_submit_interval = 60.0  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()

    assert provider._pool_for_key("primary") == "paid_intl"  # noqa: SLF001
    assert provider._pool_for_key("cn_paid") == "paid_cn"  # noqa: SLF001
    assert provider._pool_for_key("free") == "free_intl"  # noqa: SLF001
    # 跨站点恒分池：国内免费与国际免费不再共用池
    assert provider._pool_for_key("cn_free") == "free_cn"  # noqa: SLF001
    assert provider._interval_for_pool("paid_intl") == 12.0  # noqa: SLF001
    assert provider._interval_for_pool("paid_cn") == 12.0  # noqa: SLF001
    assert provider._interval_for_pool("free_intl") == 60.0  # noqa: SLF001
    assert provider._interval_for_pool("free_cn") == 60.0  # noqa: SLF001

    sleeps: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with (
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=[100.0, 100.0, 100.0, 100.0],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
    ):
        provider._throttle_submit("primary")  # noqa: SLF001
        provider._throttle_submit("free")  # noqa: SLF001

    # 两个池首次都不 sleep
    assert sleeps == []

    with (
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=[115.0, 115.0, 115.0, 115.0],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
    ):
        # 付费池上次在 100，间隔 12 → 115 已够，不等
        provider._throttle_submit("primary")  # noqa: SLF001
        # 免费池上次在 100，间隔 60 → 还需等 45s
        provider._throttle_submit("free")  # noqa: SLF001

    assert len(sleeps) == 1
    assert abs(sleeps[0] - 45.0) < 0.01


def test_agnes_i2v_free_pools_split_across_sites() -> None:
    """跨站点两把免费 key 恒为两池（仅同站点多把才看 AGNES_FREE_POOL_SHARED）。"""
    provider = AgnesClipProvider()
    for shared in (False, True):
        provider._free_pool_shared = shared  # noqa: SLF001
        assert provider._pool_for_key("free") == "free_intl"  # noqa: SLF001
        assert provider._pool_for_key("cn_free") == "free_cn"  # noqa: SLF001


def test_agnes_i2v_submit_retries_http_429() -> None:
    """提交 429 应立刻冻结该池抛配额错误（交给 key 链换 key），不再原地睡窗口。"""
    provider = AgnesClipProvider()
    provider._submit_max_retries = 4  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()

    limited = MagicMock()
    limited.status_code = 429
    limited.ok = False
    limited.json.return_value = {
        "error": {
            "message": (
                "video generation rate limit exceeded: "
                "allows 1 requests per 1 minute(s)"
            ),
            "code": "rate_limit_exceeded",
        }
    }

    sleeps: list[float] = []

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            side_effect=[limited, limited, limited, limited],
        ) as mock_req,
        patch(
            "app.services.segment.clip.video_agnes.time.sleep",
            side_effect=lambda sec: sleeps.append(sec),
        ),
        pytest.raises(AgnesQuotaExceeded),
    ):
        provider._request(  # noqa: SLF001
            "POST",
            "https://example.com/videos",
            label="submit",
            key_label="free",
        )

    assert mock_req.call_count == 1, "429 不该在原地重试整轮"
    assert not [s for s in sleeps if s >= 60.0]
    assert provider._pool_cooldown_left("free") > 0  # noqa: SLF001


def test_agnes_i2v_submit_source_unavailable_does_not_retry_same_url() -> None:
    """400 source_unavailable 应立刻抛出，不要对同一个 CDN URL 睡满重试。"""
    provider = AgnesClipProvider()
    provider._submit_max_retries = 4  # noqa: SLF001

    limited = MagicMock()
    limited.status_code = 400
    limited.ok = False
    limited.json.return_value = {
        "code": "source_unavailable",
        "message": "素材 URL 下载失败（超时或源站异常），请确认链接可公开访问后重试",
        "data": {"param": "first_frame"},
    }

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            return_value=limited,
        ) as mock_req,
        patch("app.services.segment.clip.video_agnes.time.sleep") as mock_sleep,
        pytest.raises(AgnesSourceUnavailable),
    ):
        provider._request(  # noqa: SLF001
            "POST",
            "https://api.agnes-ai.cn/v1/videos",
            label="submit",
            key_label="cn_paid",
        )

    assert mock_req.call_count == 1
    mock_sleep.assert_not_called()


def test_i2v_submit_uses_local_frame_despite_sidecar(tmp_path: Path) -> None:
    image = tmp_path / "1.png"
    image.write_bytes(b"\x89PNG\r\n\x12\n" + b"x" * 8)
    sidecar = image.with_name(image.name + ".agnes_source_url")
    sidecar.write_text(
        "https://platform-outputs.agnes-ai.space/images/i2i/task_x/output.png",
        encoding="utf-8",
    )
    out = tmp_path / "out.mp4"
    out.write_bytes(b"mp4")
    provider = AgnesClipProvider()
    frames: list[str] = []

    def _submit(**kwargs: object) -> Path:
        payload = kwargs["payload"]
        assert isinstance(payload, dict)
        frame = payload["first_frame"]
        assert isinstance(frame, str)
        frames.append(frame)
        return out

    with patch.object(provider, "_submit_and_poll", side_effect=_submit):
        result = provider._generate_raw_with_key(  # noqa: SLF001
            AgnesApiKey("cn_paid", "k", "https://api.agnes-ai.cn/v1"),
            image,
            "prompt",
            out,
            seconds="8",
            aspect_ratio="16:9",
            segment_index=1,
        )

    assert result == out
    assert len(frames) == 1
    assert frames[0].startswith("data:image/png;base64,")


def test_agnes_i2v_retry_gate_respects_pool_interval() -> None:
    """503 重试也要过闸门：付费池两次请求之间至少隔一个间隔。"""
    provider = AgnesClipProvider()
    provider._submit_interval = 12.0  # noqa: SLF001
    provider._submit_max_retries = 3  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()

    bad = MagicMock()
    bad.status_code = 503
    bad.ok = False
    bad.json.return_value = {}

    ok = MagicMock()
    ok.status_code = 200
    ok.ok = True
    ok.raise_for_status = MagicMock()

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        clock["now"] += sec

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            side_effect=[bad, ok],
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
    ):
        resp = provider._request(  # noqa: SLF001
            "POST",
            "https://example.com/videos",
            label="submit",
            key_label="primary",
        )

    assert resp is ok
    # 第一次请求无等待；503 退避 2s 后，第二次请求前闸门补到 12s
    assert sleeps[0] == 2.0
    assert abs(sleeps[1] - 10.0) < 0.01


def test_agnes_i2v_submit_429_exhausted_raises_quota() -> None:
    """提交 429 重试耗尽后再当配额，交给备用 Key。"""
    provider = AgnesClipProvider()
    provider._submit_max_retries = 2  # noqa: SLF001

    limited = MagicMock()
    limited.status_code = 429
    limited.ok = False
    limited.json.return_value = {
        "error": {"message": "rate limit", "code": "rate_limit_exceeded"}
    }

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            return_value=limited,
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep"),
        pytest.raises(AgnesQuotaExceeded),
    ):
        provider._request(  # noqa: SLF001
            "POST", "https://example.com/videos", label="submit"
        )


def test_agnes_clip_provider_submits_i2v_payload(tmp_path: Path) -> None:
    provider = AgnesClipProvider()
    image_path = tmp_path / "1.png"
    image_path.write_bytes(b"png")
    output_path = tmp_path / "clip.mp4"

    create_resp = MagicMock()
    create_resp.json.return_value = {
        "video_id": "video_test",
        "task_id": "task_test",
        "status": "queued",
    }
    create_resp.raise_for_status = MagicMock()

    poll_resp = MagicMock()
    poll_resp.json.return_value = {
        "status": "completed",
        "remixed_from_video_id": "https://example.com/out.mp4",
    }
    poll_resp.raise_for_status = MagicMock()

    video_resp = MagicMock()
    video_resp.content = b"mp4-bytes"
    video_resp.raise_for_status = MagicMock()

    with (
        patch(
            "app.services.segment.clip.video_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "test-key")],
        ),
        patch.object(provider, "_request", side_effect=[create_resp, poll_resp]) as mock_request,
        patch("app.services.segment.clip.video_agnes.requests.get", return_value=video_resp),
        patch("app.services.segment.clip.video_agnes.probe_duration", return_value=5.0),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=True),
        patch(
            "app.services.segment.clip.video_agnes.get_settings",
            return_value=SimpleNamespace(
                video_width=720,
                video_height=1280,
                ffmpeg_crf=23,
                agnes_video_mouth_verify=False,
                agnes_video_mouth_verify_attempts=1,
            ),
        ),
        patch(
            "app.services.segment.clip.video_agnes._scale_video_to_duration",
            side_effect=lambda src, dst, target: dst.write_bytes(b"scaled") or dst,
        ) as mock_scale,
        patch("app.services.segment.clip.video_agnes.fit_video_duration") as mock_fit,
    ):
        mock_fit.side_effect = lambda src, dst, *_args, **_kwargs: dst.write_bytes(b"fit")
        provider.build_segment_clip(
            image_path=image_path,
            subtitle_cues=[("hello", 5.3)],
            output_path=output_path,
            motion_preset="ken_burns_slow",
            work_dir=tmp_path / "work",
            segment_index=1,
            motion_prompt="slow zoom",
            image_prompt="画面主体是宇宙飞船",
            width=720,
            height=1280,
        )

    create_call = mock_request.call_args_list[0]
    payload = create_call.kwargs["json"]
    assert payload["model"] == provider._model  # noqa: SLF001
    assert payload["mode"] == "keyframe"
    assert payload["seconds"] == "5"  # 5.3 四舍五入
    assert payload["size"] == "720P"
    assert "aspect_ratio" not in payload  # keyframe 画幅跟随首帧
    assert payload["first_frame"].startswith("data:image/png;base64,")
    assert "num_frames" not in payload
    assert "slow zoom" not in payload["prompt"].lower()
    assert "不推近" in payload["prompt"] or "镜头固定" in payload["prompt"]
    assert "宇宙飞船" not in payload["prompt"]

    poll_call = mock_request.call_args_list[1]
    assert poll_call.args[0] == "GET"
    assert "agnesapi" in poll_call.args[1]
    assert "video_id=video_test" in poll_call.args[1]
    assert f"model_name={provider._model}" in poll_call.args[1]  # noqa: SLF001
    assert mock_scale.called
    assert mock_scale.call_args.args[2] == 5.3


def test_clip_batch_i2v_concurrency_respects_max_workers(tmp_path: Path) -> None:
    """单任务内 I2V 分镜应按 VIDEO_MAX_WORKERS 并行，且峰值不超过并发数。"""
    import gevent

    from app.config import get_settings
    from app.services.media import media_mgr as media_mgr_mod
    from app.services.media.media_mgr import media_mgr

    workers = 3
    media_mgr_mod._reset_i2v_semaphore_for_tests()
    settings = get_settings()

    media_dir = tmp_path / "job"
    images_dir = media_dir / "images"
    images_dir.mkdir(parents=True)
    image_path = images_dir / "1.png"
    image_path.write_bytes(b"png")

    segments = [
        {
            "id": 100 + i,
            "segment_index": i,
            "visual_mode": "wan_i2v",
            "image_path": str(image_path),
            "duration_sec": 3.0,
            "text": f"分镜{i}",
            "image_prompt": "test",
            "motion_prompt": "slow pan",
        }
        for i in range(1, 7)
    ]

    active = 0
    peak = 0

    def fake_build_segment_clip(**kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        gevent.sleep(0.12)
        active -= 1
        out = kwargs["output_path"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")

    persisted: list[int] = []

    with (
        patch.object(settings, "video_max_workers", workers),
        patch.object(settings, "mock_mode", False),
        patch.object(
            media_mgr_mod.clip_mgr,
            "build_segment_clip",
            side_effect=fake_build_segment_clip,
        ),
        patch.object(media_mgr, "_load_subtitle_cues", return_value=[]),
    ):
        result = media_mgr.build_segment_clips(
            media_dir=media_dir,
            segments=segments,
            on_clip_done=lambda seg_id, _path, *_unused: persisted.append(seg_id),
        )

    assert peak == workers
    assert len(result.segment_clip_paths) == 6
    assert sorted(persisted) == [101, 102, 103, 104, 105, 106]


def test_clip_batch_waits_for_all_workers_before_raise_on_partial_failure(
    tmp_path: Path,
) -> None:
    """有分镜失败时仍等其它路完成，成功的分镜应先 on_clip_done，最后再抛错。"""
    import gevent

    from app.config import get_settings
    from app.services.media import media_mgr as media_mgr_mod
    from app.services.media.media_mgr import media_mgr

    workers = 3
    media_mgr_mod._reset_i2v_semaphore_for_tests()
    settings = get_settings()

    media_dir = tmp_path / "job"
    images_dir = media_dir / "images"
    images_dir.mkdir(parents=True)
    image_path = images_dir / "1.png"
    image_path.write_bytes(b"png")

    segments = [
        {
            "id": 201,
            "segment_index": 1,
            "visual_mode": "wan_i2v",
            "image_path": str(image_path),
            "duration_sec": 3.0,
            "text": "a",
            "image_prompt": "test",
            "motion_prompt": "slow pan",
        },
        {
            "id": 202,
            "segment_index": 2,
            "visual_mode": "wan_i2v",
            "image_path": str(image_path),
            "duration_sec": 3.0,
            "text": "b",
            "image_prompt": "test",
            "motion_prompt": "slow pan",
        },
        {
            "id": 203,
            "segment_index": 3,
            "visual_mode": "wan_i2v",
            "image_path": str(image_path),
            "duration_sec": 3.0,
            "text": "c",
            "image_prompt": "test",
            "motion_prompt": "slow pan",
        },
    ]

    finished: list[int] = []

    def fake_build_segment_clip(**kwargs):
        index = kwargs["segment_index"]
        gevent.sleep(0.05 if index != 2 else 0.15)
        if index == 2:
            raise RuntimeError("segment 2 boom")
        out = kwargs["output_path"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        finished.append(index)

    persisted: list[int] = []

    with (
        patch.object(settings, "video_max_workers", workers),
        patch.object(settings, "mock_mode", False),
        patch.object(
            media_mgr_mod.clip_mgr,
            "build_segment_clip",
            side_effect=fake_build_segment_clip,
        ),
        patch.object(media_mgr, "_load_subtitle_cues", return_value=[]),
    ):
        with pytest.raises(RuntimeError, match="segment 2 boom"):
            media_mgr.build_segment_clips(
                media_dir=media_dir,
                segments=segments,
                on_clip_done=lambda seg_id, _path, *_unused: persisted.append(seg_id),
            )

    assert sorted(finished) == [1, 3]
    assert sorted(persisted) == [201, 203]


def test_on_clip_done_fires_before_all_spawns_finish(tmp_path: Path) -> None:
    """首个 clip 完成须立刻落库；不得等 Pool 列表推导把剩余任务都 spawn 完。"""
    import gevent
    from gevent.event import Event

    from app.config import get_settings
    from app.services.media import media_mgr as media_mgr_mod
    from app.services.media.media_mgr import media_mgr

    media_mgr_mod._reset_i2v_semaphore_for_tests()
    settings = get_settings()

    media_dir = tmp_path / "job"
    images_dir = media_dir / "images"
    images_dir.mkdir(parents=True)
    image_path = images_dir / "1.png"
    image_path.write_bytes(b"png")

    segments = [
        {
            "id": 300 + i,
            "segment_index": i,
            "visual_mode": "wan_i2v",
            "image_path": str(image_path),
            "duration_sec": 3.0,
            "text": f"分镜{i}",
            "image_prompt": "test",
            "motion_prompt": "slow pan",
        }
        for i in range(1, 7)
    ]

    first_callback = Event()
    allow_slow = Event()
    callbacks: list[int] = []

    def fake_build_segment_clip(**kwargs):
        index = int(kwargs["segment_index"])
        if index <= 2:
            gevent.sleep(0.05)
            out = kwargs["output_path"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"mp4")
            return
        assert first_callback.wait(timeout=2), "on_clip_done never fired"
        assert allow_slow.wait(timeout=2), "test did not release slow tasks"
        out = kwargs["output_path"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")

    def on_done(seg_id: int, *_args) -> None:
        callbacks.append(seg_id)
        if len(callbacks) == 1:
            first_callback.set()

    with (
        patch.object(settings, "video_max_workers", 2),
        patch.object(settings, "mock_mode", False),
        patch.object(
            media_mgr_mod.clip_mgr,
            "build_segment_clip",
            side_effect=fake_build_segment_clip,
        ),
        patch.object(media_mgr, "_load_subtitle_cues", return_value=[]),
    ):
        worker = gevent.spawn(
            media_mgr.build_segment_clips,
            media_dir=media_dir,
            segments=segments,
            on_clip_done=on_done,
        )
        assert first_callback.wait(timeout=2), "callback blocked by Pool.spawn"
        allow_slow.set()
        result = worker.get(timeout=5)

    assert len(callbacks) == 6
    assert sorted(seg_id for seg_id, _ in result.segment_clip_paths) == list(
        range(301, 307)
    )


def test_agnes_i2v_poll_stops_on_job_abort(tmp_path: Path) -> None:
    """abort 后轮询应立刻抛 JobCancelledError，不再继续拉状态。"""
    from app.utils.job_cancel import JobCancelledError, job_cancel

    job_id = 9001
    job_cancel.clear(job_id)
    provider = AgnesClipProvider()
    provider._poll_interval_sec = 0.0  # noqa: SLF001
    provider._active_job_id = job_id  # noqa: SLF001
    AgnesClipProvider._last_poll_at = 0.0

    poll_calls = {"n": 0}

    def fake_request(method, url, **kwargs):
        _ = method, url, kwargs
        poll_calls["n"] += 1
        if poll_calls["n"] == 1:
            job_cancel.request(job_id)
        resp = MagicMock()
        resp.json.return_value = {"status": "in_progress"}
        resp.raise_for_status = MagicMock()
        return resp

    with (
        patch.object(provider, "_request", side_effect=fake_request),
        patch("app.services.segment.clip.video_agnes.time.sleep"),
    ):
        try:
            with pytest.raises(JobCancelledError):
                provider._poll_task(  # noqa: SLF001
                    headers={"Authorization": "Bearer x"},
                    video_id="task_abort_test",
                    task_id=None,
                    output_path=tmp_path / "out.mp4",
                )
        finally:
            job_cancel.clear(job_id)
            provider._active_job_id = None  # noqa: SLF001

    # 第 1 次 poll 后设置 abort，下一轮循环开头应立刻退出
    assert poll_calls["n"] == 1


def test_agnes_key_chain_switches_on_429_without_waiting() -> None:
    """429（含免费档报文）应立刻换下一把 key，不在被限的池上等满窗口。"""
    provider = AgnesClipProvider()
    provider._rate_limit_cooldown_sec = 60.0  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()
    keys = [
        AgnesApiKey("primary", "k-paid", "https://apihub.agnes-ai.com/v1"),
        AgnesApiKey("free", "k-free", "https://apihub.agnes-ai.com/v1"),
    ]
    calls: list[str] = []
    sleeps: list[float] = []

    def operation(key: AgnesApiKey) -> str:
        calls.append(key.label)
        if key.label == "primary":
            provider._mark_pool_cooldown("primary", seconds=60.0)  # noqa: SLF001
            raise AgnesQuotaExceeded("429 rate_limit_exceeded")
        return "ok"

    with (
        patch(
            "app.services.segment.clip.video_agnes.agnes_api_keys",
            return_value=keys,
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: 1000.0,
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.sleep",
            side_effect=lambda sec: sleeps.append(sec),
        ),
    ):
        assert provider._with_api_key_fallback(operation) == "ok"  # noqa: SLF001

    assert calls == ["primary", "free"]
    assert sleeps == [], "换 key 前不该先睡一个 RPM 窗口"


def test_agnes_key_chain_waits_when_all_pools_cooling() -> None:
    """所有池都在冷却时整批等待最早恢复，而不是把 stage 判失败。"""
    provider = AgnesClipProvider()
    provider._key_wait_budget_sec = 300.0  # noqa: SLF001
    AgnesClipProvider._cooldown_until_by_pool.clear()
    AgnesClipProvider._last_submit_at_by_pool.clear()
    keys = [AgnesApiKey("primary", "k-paid", "https://apihub.agnes-ai.com/v1")]
    clock = {"now": 1000.0}
    sleeps: list[float] = []
    attempts = {"n": 0}

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        clock["now"] += sec

    def operation(_key: AgnesApiKey) -> str:
        attempts["n"] += 1
        return "ok"

    with (
        patch(
            "app.services.segment.clip.video_agnes.agnes_api_keys",
            return_value=keys,
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
    ):
        provider._mark_pool_cooldown("primary", seconds=30.0)  # noqa: SLF001
        assert provider._with_api_key_fallback(operation) == "ok"  # noqa: SLF001

    assert sleeps == [30.0]
    assert attempts["n"] == 1


def test_agnes_key_chain_gives_up_after_wait_budget() -> None:
    """冷却窗口超过等待预算时放弃（有界等待，避免无限挂住 worker）。"""
    provider = AgnesClipProvider()
    provider._key_wait_budget_sec = 5.0  # noqa: SLF001
    AgnesClipProvider._cooldown_until_by_pool.clear()
    keys = [AgnesApiKey("primary", "k-paid", "https://apihub.agnes-ai.com/v1")]

    with (
        patch(
            "app.services.segment.clip.video_agnes.agnes_api_keys",
            return_value=keys,
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: 1000.0,
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep") as mock_sleep,
        pytest.raises(AgnesI2VError),
    ):
        provider._mark_pool_cooldown("primary", seconds=60.0)  # noqa: SLF001
        provider._with_api_key_fallback(lambda key: "ok")  # noqa: SLF001

    mock_sleep.assert_not_called()


def test_agnes_poll_request_not_gated_by_submit_throttle() -> None:
    """轮询请求不带 key_label，不应触发提交闸门。"""
    provider = AgnesClipProvider()
    ok = MagicMock()
    ok.status_code = 200
    ok.ok = True
    ok.raise_for_status = MagicMock()

    with (
        patch("app.services.segment.clip.video_agnes.requests.request", return_value=ok),
        patch.object(provider, "_throttle_submit") as mock_gate,
    ):
        provider._request("GET", "https://example.com/poll", label="poll")  # noqa: SLF001

    mock_gate.assert_not_called()


def _upstream_reset() -> None:
    AgnesClipProvider._upstream_retry_at = 0.0  # noqa: SLF001
    AgnesClipProvider._upstream_fail_streak = 0  # noqa: SLF001
    AgnesClipProvider._upstream_queue_full = False  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()
    AgnesClipProvider._pool_cooldown_reason.clear()


def test_request_retry_exhaustion_raises_upstream_unavailable() -> None:
    """重试耗尽且全程 5xx：须抛上游不可用，而不是 NameError（last_status 未定义）。"""
    provider = AgnesClipProvider()
    provider._http_max_retries = 2  # noqa: SLF001
    provider._submit_max_retries = 2  # noqa: SLF001
    _upstream_reset()

    limited = MagicMock()
    limited.status_code = 503
    limited.ok = False
    limited.json.return_value = {"code": "video_queue_unavailable", "message": "队列暂不可用"}

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            return_value=limited,
        ) as mock_req,
        patch("app.services.segment.clip.video_agnes.time.sleep"),
        pytest.raises(AgnesUpstreamUnavailable) as excinfo,
    ):
        # poll 走 http_max_retries 路径：不带 key_label，不会提前 raise
        provider._request("GET", "https://apihub.agnes-ai.com/v1/agnesapi?video_id=x")  # noqa: SLF001

    assert "last_status=503" in str(excinfo.value)
    assert mock_req.call_count == 2


def test_submit_two_5xx_raises_upstream_unavailable() -> None:
    """提交遇到两个域名都 5xx：立刻判为上游不可用，不再连打 4 次。"""
    provider = AgnesClipProvider()
    provider._submit_max_retries = 4  # noqa: SLF001
    _upstream_reset()

    first = MagicMock()
    first.status_code = 503
    first.ok = False
    first.json.return_value = {}
    second = MagicMock()
    second.status_code = 503
    second.ok = False
    second.json.return_value = {}
    ok = MagicMock()
    ok.status_code = 200
    ok.ok = True
    ok.raise_for_status = MagicMock()

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            side_effect=[first, second, ok],
        ) as mock_req,
        patch("app.services.segment.clip.video_agnes.time.sleep"),
        pytest.raises(AgnesUpstreamUnavailable),
    ):
        provider._request(  # noqa: SLF001
            "POST",
            "https://apihub.agnes-ai.com/v1/videos",
            label="submit",
            key_label="primary",
        )

    # 第一次 503 换域名，第二次 503 即停：只打 2 次
    assert mock_req.call_count == 2


def test_upstream_unavailable_does_not_burn_keys() -> None:
    """503 不该被当成「这把 key 坏了」：不换 key，冷却后原 key 重试。"""
    provider = AgnesClipProvider()
    provider._upstream_cooldown_base_sec = 20.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    provider._upstream_wait_budget_sec = 3600.0  # noqa: SLF001
    _upstream_reset()
    keys = [
        AgnesApiKey("primary", "k-paid", "https://apihub.agnes-ai.com/v1"),
        AgnesApiKey("free", "k-free", "https://apihub.agnes-ai.com/v1"),
    ]
    calls: list[str] = []
    sleeps: list[float] = []
    clock = {"now": 1000.0}

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        clock["now"] += sec

    def operation(key: AgnesApiKey) -> str:
        calls.append(key.label)
        if len(calls) == 1:
            raise AgnesUpstreamUnavailable("agnes upstream unavailable: HTTP 503")
        return "ok"

    with (
        patch("app.services.segment.clip.video_agnes.agnes_api_keys", return_value=keys),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
        patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0),
    ):
        assert provider._with_api_key_fallback(operation) == "ok"  # noqa: SLF001

    # 只用回 key 链第一把（没被烧掉），且中途等过一次冷却
    assert calls == ["primary", "primary"]
    assert len(sleeps) == 1
    assert sleeps[0] >= 20.0
    assert provider._upstream_cooldown_left() == 0.0  # noqa: SLF001  # 成功后清零


def test_upstream_wait_budget_exceeded_raises() -> None:
    """上游长期不可用：等待超出预算后失败，不无限挂住 worker。"""
    provider = AgnesClipProvider()
    provider._upstream_cooldown_base_sec = 300.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    provider._upstream_wait_budget_sec = 60.0  # noqa: SLF001
    _upstream_reset()
    keys = [AgnesApiKey("primary", "k-paid", "https://apihub.agnes-ai.com/v1")]
    clock = {"now": 1000.0}

    def operation(_key: AgnesApiKey) -> str:
        raise AgnesUpstreamUnavailable("agnes upstream unavailable: HTTP 503")

    with (
        patch("app.services.segment.clip.video_agnes.agnes_api_keys", return_value=keys),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep") as mock_sleep,
        patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0),
        pytest.raises(AgnesUpstreamUnavailable),
    ):
        provider._with_api_key_fallback(operation)  # noqa: SLF001

    mock_sleep.assert_not_called()


def test_upstream_streak_backs_off_and_resets_on_success() -> None:
    """冷却指数退避（20→40→80…封顶），成功一次即清零。"""
    provider = AgnesClipProvider()
    provider._upstream_cooldown_base_sec = 20.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    _upstream_reset()

    with (
        patch("app.services.segment.clip.video_agnes.time.monotonic", return_value=1000.0),
        patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0),
    ):
        delays = [provider._note_upstream_failure() for _ in range(6)]  # noqa: SLF001

    assert delays == [20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
    with patch("app.services.segment.clip.video_agnes.time.monotonic", return_value=1000.0):
        provider._note_upstream_success()  # noqa: SLF001
    assert AgnesClipProvider._upstream_fail_streak == 0  # noqa: SLF001
    assert provider._upstream_cooldown_left() >= 0.0  # noqa: SLF001


def test_queue_pressure_body_recognized() -> None:
    """两种容量型 503（国际 video_queue_full、国内 video_queue_unavailable）都要识别。"""
    from app.services.segment.clip.video_agnes import (
        _body_summary_for_log,
        _is_queue_pressure_body,
    )

    intl = {
        "code": "video_queue_full",
        "message": "video queue is full, please retry later",
        "data": None,
    }
    cn = {
        "code": "video_queue_unavailable",
        "message": "视频队列暂不可用，请稍后重试",
        "data": None,
    }
    assert _is_queue_pressure_body(intl)
    assert _is_queue_pressure_body(cn)
    # 国内站曾以纯文本 body 返回，同样要认
    assert _is_queue_pressure_body("video_queue_unavailable")
    assert "video_queue_unavailable" in _body_summary_for_log(cn)
    # 网关故障、参数错误不应误判成容量型
    assert not _is_queue_pressure_body({"code": "invalid_request", "message": "prompt is required"})
    assert not _is_queue_pressure_body(None)
    assert not _is_queue_pressure_body("<html>520 unknown error</html>")


def test_submit_queue_full_stops_immediately_without_host_failover() -> None:
    """队列满：不换域名（同后端）、不在原地重试，直接进冷却。"""
    provider = AgnesClipProvider()
    provider._submit_max_retries = 4  # noqa: SLF001
    provider._queue_full_cooldown_base_sec = 120.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    _upstream_reset()

    limited = MagicMock()
    limited.status_code = 503
    limited.ok = False
    limited.json.return_value = {
        "code": "video_queue_full",
        "message": "video queue is full, please retry later",
    }

    with (
        patch(
            "app.services.segment.clip.video_agnes.requests.request",
            side_effect=[limited, limited, limited, limited],
        ) as mock_req,
        patch("app.services.segment.clip.video_agnes.time.sleep"),
        pytest.raises(AgnesUpstreamUnavailable) as excinfo,
    ):
        provider._request(  # noqa: SLF001
            "POST",
            "https://apihub.agnes-ai.com/v1/videos",
            label="submit",
            key_label="primary",
        )

    assert excinfo.value.queue_full is True
    assert "video_queue_full" in str(excinfo.value)
    assert mock_req.call_count == 1, "队列满不该再换域名重试"


def test_queue_full_rotates_to_next_pool_instead_of_global_cooldown() -> None:
    """某池队列满只冻结该池，同轮轮换到下一池，不升级为全局冷却。"""
    provider = AgnesClipProvider()
    provider._queue_full_cooldown_base_sec = 120.0  # noqa: SLF001
    _upstream_reset()
    keys = [
        AgnesApiKey("primary", "k-paid-intl", "https://apihub.agnes-ai.com/v1"),
        AgnesApiKey("cn_paid", "k-paid-cn", "https://api.agnes-ai.cn/v1"),
        AgnesApiKey("free", "k-free-intl", "https://apihub.agnes-ai.com/v1"),
    ]
    calls: list[str] = []
    sleeps: list[float] = []

    def operation(key: AgnesApiKey) -> str:
        calls.append(key.label)
        if key.label != "free":
            raise AgnesUpstreamUnavailable(
                "agnes upstream unavailable: HTTP 503 (queue full)",
                queue_full=True,
            )
        return "ok"

    with (
        patch("app.services.segment.clip.video_agnes.agnes_api_keys", return_value=keys),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: 1000.0,
        ),
        patch(
            "app.services.segment.clip.video_agnes.time.sleep",
            side_effect=lambda sec: sleeps.append(sec),
        ),
    ):
        assert provider._with_api_key_fallback(operation) == "ok"  # noqa: SLF001

    assert calls == ["primary", "cn_paid", "free"], "两个满池应依次轮换到可用池"
    assert sleeps == [], "还有可用池时不该整体等待"
    assert provider.upstream_backpressure_active() is False  # noqa: SLF001
    assert (  # noqa: SLF001
        AgnesClipProvider._pool_cooldown_reason["paid_intl"] == "queue_full"
    )
    assert (  # noqa: SLF001
        AgnesClipProvider._pool_cooldown_reason["paid_cn"] == "queue_full"
    )


def test_all_pools_queue_full_escalates_to_global_cooldown() -> None:
    """四个限制池全满：升级为全局冷却，并在超预算时以队列满原因失败。"""
    provider = AgnesClipProvider()
    provider._queue_full_cooldown_base_sec = 120.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    provider._upstream_wait_budget_sec = 60.0  # noqa: SLF001
    _upstream_reset()
    keys = [
        AgnesApiKey("primary", "k-paid-intl", "https://apihub.agnes-ai.com/v1"),
        AgnesApiKey("cn_paid", "k-paid-cn", "https://api.agnes-ai.cn/v1"),
    ]
    clock = {"now": 1000.0}
    calls: list[str] = []

    def _fake_sleep(sec: float) -> None:
        clock["now"] += sec

    def operation(key: AgnesApiKey) -> str:
        calls.append(key.label)
        raise AgnesUpstreamUnavailable(
            "agnes upstream unavailable: HTTP 503 (queue full)",
            queue_full=True,
        )

    with (
        patch("app.services.segment.clip.video_agnes.agnes_api_keys", return_value=keys),
        patch(
            "app.services.segment.clip.video_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch("app.services.segment.clip.video_agnes.time.sleep", side_effect=_fake_sleep),
        patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0),
        pytest.raises(AgnesUpstreamUnavailable) as excinfo,
    ):
        provider._with_api_key_fallback(operation)  # noqa: SLF001

    assert excinfo.value.queue_full is True
    assert calls == ["primary", "cn_paid"] * (len(calls) // 2), "每轮都该轮换两池"


def test_queue_full_uses_longer_cooldown_base() -> None:
    """队列满冷却基准更长（默认 120s），排空是分钟级。"""
    provider = AgnesClipProvider()
    provider._upstream_cooldown_base_sec = 20.0  # noqa: SLF001
    provider._queue_full_cooldown_base_sec = 120.0  # noqa: SLF001
    provider._upstream_cooldown_max_sec = 300.0  # noqa: SLF001
    _upstream_reset()

    with (
        patch("app.services.segment.clip.video_agnes.time.monotonic", return_value=1000.0),
        patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0),
    ):
        first = provider._note_upstream_failure(queue_full=True)  # noqa: SLF001
        second = provider._note_upstream_failure(queue_full=True)  # noqa: SLF001
        assert provider.upstream_queue_full_active() is True
        provider._note_upstream_success()  # noqa: SLF001
        third = provider._note_upstream_failure(queue_full=False)  # noqa: SLF001

    assert first == 120.0
    assert second == 240.0
    assert third == 20.0, "普通 5xx 仍用 20s 基准"
    assert provider.upstream_queue_full_active() is False


def test_clip_batch_workers_backs_off_on_backpressure() -> None:
    """i2v 上游背压时本批并发退回 1（队列满时提交越多越糟）。"""
    from app.services.media.media_mgr import _clip_batch_workers

    with (
        patch("app.services.media.media_mgr._agnes_i2v_backpressure_active", return_value=True),
        patch("app.services.media.media_mgr.get_settings") as mock_settings,
    ):
        mock_settings.return_value.video_max_workers = 2
        assert _clip_batch_workers(uses_i2v=True, mock=False) == 1

    with (
        patch("app.services.media.media_mgr._agnes_i2v_backpressure_active", return_value=False),
        patch("app.services.media.media_mgr.get_settings") as mock_settings,
    ):
        mock_settings.return_value.video_max_workers = 2
        assert _clip_batch_workers(uses_i2v=True, mock=False) == 2
        # 非 i2v / mock 恒为 1
        assert _clip_batch_workers(uses_i2v=False, mock=False) == 1
        assert _clip_batch_workers(uses_i2v=True, mock=True) == 1


def test_upstream_backpressure_flag_feeds_media_mgr() -> None:
    """真实 provider 的背压标志能传到并发层判定。"""
    from app.services.media.media_mgr import _agnes_i2v_backpressure_active

    _upstream_reset()
    with patch(
        "app.services.segment.clip.video_agnes.time.monotonic", return_value=1000.0
    ):
        assert _agnes_i2v_backpressure_active() is False
        with patch("app.services.segment.clip.video_agnes.random.uniform", return_value=1.0):
            AgnesClipProvider()._note_upstream_failure(queue_full=True)  # noqa: SLF001
        # 冷却期内（1000 < retry_at=1120）应报背压
        assert _agnes_i2v_backpressure_active() is True


def test_prioritize_non_i2v_keeps_ffmpeg_first() -> None:
    """i2v 会冷却等待，非 i2v 段应先建，免被占槽拖住。"""
    from app.services.media.media_mgr import MediaMgr

    mgr = MediaMgr.__new__(MediaMgr)  # 不跑 __init__，只测纯排序逻辑
    segs = [
        {"segment_index": 1, "visual_mode": "static_motion"},
        {"segment_index": 2, "visual_mode": "static_motion"},
        {"segment_index": 3, "visual_mode": "static_motion"},
        {"segment_index": 4, "visual_mode": "static_motion"},
    ]
    providers = {1: "agnes_i2v", 2: "ffmpeg", 3: "agnes_i2v", 4: "ffmpeg"}

    def _resolve(*, visual_mode, job=None, segment=None):
        return providers[segment["segment_index"]]

    mgr._resolve_clip_provider = _resolve  # type: ignore[method-assign]  # noqa: SLF001
    ordered = mgr._prioritize_non_i2v(segs, job=None)  # noqa: SLF001
    assert [s["segment_index"] for s in ordered] == [2, 4, 1, 3]

    # 全是 i2v 或全是 ffmpeg 时保持原序（不做无谓重排）
    providers.clear()
    providers.update({1: "agnes_i2v", 2: "agnes_i2v", 3: "agnes_i2v", 4: "agnes_i2v"})
    assert [s["segment_index"] for s in mgr._prioritize_non_i2v(segs, job=None)] == [  # noqa: SLF001
        1, 2, 3, 4
    ]
    providers.clear()
    providers.update({1: "ffmpeg", 2: "ffmpeg", 3: "ffmpeg", 4: "ffmpeg"})
    assert [s["segment_index"] for s in mgr._prioritize_non_i2v(segs, job=None)] == [  # noqa: SLF001
        1, 2, 3, 4
    ]


def test_resume_job_does_not_prepare() -> None:
    """续跑入口必须 prepare=False（否则会清空已完成产物）。"""
    from app.services.job.job_mgr import JobMgr

    calls: dict = {}

    def _fake_submit(self, job_id, action, run, **kwargs):  # noqa: ANN001
        calls["job_id"] = job_id
        calls["action"] = action
        calls.update(kwargs)
        return {"id": job_id, "stage": action, "status": "running"}

    with (
        patch.object(JobMgr, "get_job", return_value={"id": 7, "stage": "segment"}),
        patch.object(JobMgr, "submit_action", _fake_submit),
    ):
        JobMgr().resume_job(7, sync=True)

    assert calls["job_id"] == 7
    assert calls["action"] == "segment"
    assert calls["prepare"] is False, "续跑不能清产物"
    assert calls["sync"] is True
    assert calls["resume_after_abort"] is False


@pytest.mark.parametrize("sides,expected", [({"左侧"}, True), ({"右侧"}, False), ({"中间"}, False), ({"左侧", "右侧"}, False), (set(), False)])
def test_mouth_requires_only_expected_speaker(sides, expected):
    provider = AgnesClipProvider()
    with (
        patch.object(provider, "_ask_vl_speaking_sides", return_value=sides),
        patch.object(provider, "_recheck_mouth_motion", return_value=sides),
    ):
        assert provider._verify_mouth_motion([(0, 3, "左侧男孩", ["frame1", "frame2"])], segment_index=1) is expected


@pytest.mark.parametrize("frames", [[], ["frame1"], ["frame1", "frame2"]])
def test_mouth_missing_evidence_does_not_pass(frames):
    provider = AgnesClipProvider()
    with patch.object(provider, "_ask_vl_speaking_sides", return_value=None), patch.object(provider, "_recheck_mouth_motion", return_value=None), pytest.raises(AgnesI2VError, match="口型.*检未完成"):
        provider._verify_mouth_motion([(0, 3, "右侧女孩", frames)], segment_index=1)


@pytest.mark.parametrize("reply,frames", [(None, ["frame"]), ("看不清", ["frame"]), ("无字幕", [])])
def test_subtitle_missing_evidence_does_not_pass(reply, frames):
    provider = AgnesClipProvider()
    with patch.object(provider, "_ask_vl_content", return_value=reply), pytest.raises(AgnesI2VError, match="字幕质检未完成"):
        provider._verify_no_burned_subtitles(frames, segment_index=1)


@pytest.mark.parametrize("unavailable", [False, True])
@pytest.mark.parametrize("existing", [False, True])
def test_failed_mouth_never_publishes_clip(tmp_path, unavailable, existing):
    provider = AgnesClipProvider()
    out = tmp_path / "clip.mp4"
    if existing:
        out.write_bytes(b"previous verified clip")
    settings = SimpleNamespace(video_width=720, video_height=1280, agnes_video_mouth_verify=True, agnes_video_mouth_verify_attempts=2)
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=settings),
        patch.object(provider, "_generate_raw") as generate,
        patch("app.services.segment.clip.video_agnes._sample_verify_windows", return_value=[(0, 3, "左侧男孩", ["frame1", "frame2"])]),
        patch.object(provider, "_ask_vl_speaking_sides", return_value=None if unavailable else {"右侧"}),
        patch.object(provider, "_recheck_mouth_motion", return_value=None if unavailable else {"右侧"}),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=True),
        patch("app.services.segment.clip.video_agnes.clip_mgr.cue_total_duration", return_value=3.0),
        patch("app.services.segment.clip.video_agnes.fit_video_duration") as fit,
        pytest.raises(AgnesI2VError, match="口型.*检"),
    ):
        provider.build_segment_clip(image_path=tmp_path / "1.png", subtitle_cues=[("x", 3)], output_path=out, motion_preset="none", work_dir=tmp_path, segment_index=1, motion_prompt="0.0-3.0秒左侧男孩开口说话")
    assert generate.call_count == (1 if unavailable else 2)
    fit.assert_not_called()
    assert out.read_bytes() == b"previous verified clip" if existing else not out.exists()


@pytest.mark.parametrize("rescued", [False, True])
def test_mouth_retry_publishes_only_after_pass(tmp_path, rescued):
    provider = AgnesClipProvider()
    out = tmp_path / "clip.mp4"
    settings = SimpleNamespace(video_width=720, video_height=1280, agnes_video_mouth_verify=True, agnes_video_mouth_verify_attempts=2)
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=settings),
        patch.object(provider, "_generate_raw") as generate,
        patch("app.services.segment.clip.video_agnes._sample_verify_windows", return_value=[(0, 3, "左侧男孩", ["frame1", "frame2"])]),
        patch.object(provider, "_ask_vl_speaking_sides", side_effect=[{"右侧"}, {"左侧"}]),
        patch.object(provider, "_recheck_mouth_motion", return_value={"左侧"} if rescued else {"右侧"}),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=True),
        patch("app.services.segment.clip.video_agnes.clip_mgr.cue_total_duration", return_value=3.0),
        patch("app.services.segment.clip.video_agnes._loop_video_to_duration", side_effect=lambda path, **kw: path),
        patch("app.services.segment.clip.video_agnes._scale_video_to_duration", side_effect=lambda path, target, duration: target),
        patch("app.services.segment.clip.video_agnes.fit_video_duration", side_effect=lambda path, target, *a, **kw: target.write_bytes(b"verified clip")) as fit,
    ):
        result = provider.build_segment_clip(image_path=tmp_path / "1.png", subtitle_cues=[("x", 3)], output_path=out, motion_preset="none", work_dir=tmp_path, segment_index=1, motion_prompt="0.0-3.0秒左侧男孩开口说话")
    assert generate.call_count == (1 if rescued else 2)
    fit.assert_called_once()
    assert result.read_bytes() == b"verified clip"


@pytest.mark.parametrize('reply', ['无法判断', '无法判断左侧是否在说话', '可能是右侧，但无法确定', '左侧没有说话', '左侧？', '左侧或右侧', '不是左侧，是右侧', '左侧\n无人'])
def test_ambiguous_mouth_answer_is_unknown(reply):
    assert _parse_speaking_sides(reply) is None
    provider = AgnesClipProvider()
    with patch.object(provider, '_ask_vl_content', return_value=reply), patch.object(provider, '_recheck_mouth_motion', return_value=None), pytest.raises(AgnesI2VError, match='复检未完成'):
        provider._verify_mouth_motion([(0, 3, '左侧男孩', ['frame1', 'frame2'])], segment_index=1)


@pytest.mark.parametrize('reply', ['无法确定有字幕还是无字幕', '第一帧有字幕，第二帧无字幕', '可能无字幕', '无字幕？', '无字幕\n有字幕', '没有字幕吗'])
def test_ambiguous_subtitle_answer_is_unknown(reply):
    from app.services.segment.clip.video_agnes import _parse_subtitle_hit
    assert _parse_subtitle_hit(reply) is None
    provider = AgnesClipProvider()
    with patch.object(provider, '_ask_vl_content', return_value=reply), pytest.raises(AgnesI2VError, match='质检未完成'):
        provider._verify_no_burned_subtitles(['frame1', 'frame2'], segment_index=1)


@pytest.mark.parametrize('prompt', [
    '爸爸说话，同时微微点头。',
    '0.0-3.0秒爷爷开口说话。',
    '0.0-2.0秒左侧男孩开口说话；2.0-3.0秒爷爷开口说话。',
    '3.0-1.0秒右侧女孩开口说话。',
    '-1.0-3.0秒右侧女孩开口说话。',
])
def test_invalid_speaking_window_stops_before_generation(tmp_path, prompt):
    provider = AgnesClipProvider()
    settings = SimpleNamespace(video_width=720, video_height=1280, agnes_video_mouth_verify=True)
    with (
        patch('app.services.segment.clip.video_agnes.get_settings', return_value=settings),
        patch.object(provider, '_generate_raw') as generate,
        pytest.raises(AgnesI2VError, match='口型质检未完成'),
    ):
        provider.build_segment_clip(image_path=tmp_path/'1.png', subtitle_cues=[('台词',3)], output_path=tmp_path/'out.mp4', motion_preset='none', work_dir=tmp_path, segment_index=1, motion_prompt=prompt)
    generate.assert_not_called()


def test_missing_sampled_window_does_not_become_ambient(tmp_path):
    provider = AgnesClipProvider()
    settings = SimpleNamespace(video_width=720, video_height=1280, agnes_video_mouth_verify=True, agnes_video_mouth_verify_attempts=2)
    with (
        patch('app.services.segment.clip.video_agnes.get_settings', return_value=settings),
        patch.object(provider,'_generate_raw') as generate,
        patch('app.services.segment.clip.video_agnes._sample_verify_windows',return_value=[(0,3,'',['frame1','frame2'])]),
        patch.object(provider,'_verify_mouth_motion') as verify,
        pytest.raises(AgnesI2VError,match='窗口抽帧缺失'),
    ):
        provider.build_segment_clip(image_path=tmp_path/'1.png',subtitle_cues=[('台词',3)],output_path=tmp_path/'out.mp4',motion_preset='none',work_dir=tmp_path,segment_index=1,motion_prompt='0.0-3.0秒中间爸爸开口说话')
    generate.assert_called_once()
    verify.assert_not_called()


def test_ambient_frames_skip_mouth_but_still_require_subtitle_qc():
    provider = AgnesClipProvider()
    assert _extract_speak_windows('窗帘随风摆动，人物嘴巴闭合。') == []
    with patch.object(provider,'_ask_vl_speaking_sides') as mouth, patch.object(provider,'_ask_vl_content',return_value='无字幕') as subtitle:
        assert provider._verify_mouth_motion([(0,3,'',['frame1','frame2'])],segment_index=1)
        assert provider._verify_no_burned_subtitles(['frame1','frame2'],segment_index=1)
    mouth.assert_not_called()
    subtitle.assert_called_once()


@pytest.mark.parametrize("verify", [True, False])
@pytest.mark.parametrize("prompt", [
    "0.0-2.0秒左侧男孩开口说话；1.0-3.0秒右侧女孩开口说话。",
    "2.0-3.0秒左侧男孩开口说话；0.0-1.0秒右侧女孩开口说话。",
    "7.0-8.0秒左侧男孩开口说话。",
    "0.0-3.1秒左侧男孩开口说话。",
    # 时间映射舍入可能把微小重叠隐藏掉，必须先检查原轴。
    "0.0-1.04秒左侧男孩开口说话；1.03-3.0秒右侧女孩开口说话。",
])
def test_invalid_timeline_rejected_before_generation(tmp_path, verify, prompt):
    provider = AgnesClipProvider()
    settings = SimpleNamespace(video_width=64, video_height=64, agnes_video_mouth_verify=verify)
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=settings),
        patch.object(provider, "_generate_raw") as generate,
        pytest.raises(AgnesI2VError, match="时间窗口"),
    ):
        provider.build_segment_clip(
            image_path=tmp_path / "1.png", subtitle_cues=[("台词", 3.0)],
            output_path=tmp_path / "clip.mp4", motion_preset="none",
            work_dir=tmp_path, segment_index=1, motion_prompt=prompt,
        )
    generate.assert_not_called()


@pytest.mark.parametrize("duration", [4.0, 0.0, float("nan"), float("inf")])
def test_bad_raw_duration_cannot_clamp_speaking_window(tmp_path, duration):
    from app.services.segment.clip.video_agnes import _sample_verify_windows

    with (
        patch("app.services.segment.clip.video_agnes.probe_duration", return_value=duration),
        patch("app.services.segment.clip.video_agnes._frame_data_uri") as frame,
        pytest.raises(AgnesI2VError, match="超出视频时长"),
    ):
        _sample_verify_windows(
            tmp_path / "raw.mp4", "7.0-8.0秒左侧男孩开口说话",
            work_dir=tmp_path, segment_index=1,
        )
    frame.assert_not_called()


def test_sample_times_deduplicate_at_ffmpeg_seek_precision(tmp_path):
    from app.services.segment.clip.video_agnes import _sample_window_frames

    with patch("app.services.segment.clip.video_agnes._frame_data_uri", return_value=("frame", 0.0)) as frame:
        frames = _sample_window_frames(tmp_path / "raw.mp4", 0.0, 0.01, 4.0, tmp_path, 1, 0)
    assert [call.args[1] for call in frame.call_args_list] == [0.0]
    provider = AgnesClipProvider()
    with patch.object(provider, "_ask_vl_speaking_sides") as vl, pytest.raises(AgnesI2VError, match="未完成"):
        provider._verify_mouth_motion([(0.0, 0.01, "左侧男孩", frames)], segment_index=1)
    vl.assert_not_called()


def test_valid_sampling_keeps_order_and_distinct_times(tmp_path):
    from app.services.segment.clip.video_agnes import _sample_verify_windows

    prompt = "0.0-2.0秒左侧男孩开口说话；2.0-4.0秒右侧女孩开口说话。"
    with (
        patch("app.services.segment.clip.video_agnes.probe_duration", return_value=4.0),
        patch("app.services.segment.clip.video_agnes._frame_data_uri", side_effect=lambda path, t, out: (str(t), t)) as frame,
    ):
        sampled = _sample_verify_windows(tmp_path / "raw.mp4", prompt, work_dir=tmp_path, segment_index=1)
    times = [call.args[1] for call in frame.call_args_list]
    assert times == [0.3, 0.7, 1.0, 1.3, 1.7, 2.3, 2.7, 3.0, 3.3, 3.7]
    assert [len(window[3]) for window in sampled] == [5, 5]


@pytest.mark.parametrize("duration", [2.451, 3.049, 5.01, 5.051, 12.049, 18.951])
def test_timeline_mapping_respects_rounded_speech_endpoint(duration):
    api_duration = float(_pick_seconds(duration))
    prompt = f"0.0-{duration:.1f}秒左侧男孩开口说话。"
    _extract_speak_windows(prompt, duration=max(duration, round(duration, 1)))
    mapped = _remap_prompt_timeline(prompt, duration, api_duration)
    assert _extract_speak_windows(mapped, duration=api_duration) == [(0.0, api_duration, "左侧男孩")]


@pytest.mark.parametrize("target,verify", [(3.0, True), (5.3, True), (18.0, True), (30.0, False)])
def test_dialogue_final_video_preserves_timeline_with_real_ffmpeg(tmp_path, target, verify):
    """只替代上游生成/VL；实际抽帧、拉伸及最终编码验证 A→B 的时间顺序。"""
    import json
    import shutil
    import subprocess

    from app.services.media.ffmpeg_utils import probe_duration

    api_duration = float(_pick_seconds(target))
    source = tmp_path / "source.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=red:s=64x64:r=25:d={api_duration / 2}",
        "-f", "lavfi", "-i", f"color=c=blue:s=64x64:r=25:d={api_duration / 2}",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-c:v", "libx264", str(source),
    ], check=True, capture_output=True)
    provider = AgnesClipProvider()
    settings = SimpleNamespace(
        video_width=64, video_height=64, ffmpeg_crf=23,
        agnes_video_mouth_verify=verify, agnes_video_mouth_verify_attempts=1,
    )
    prompt = f"0.0-{target / 2}秒左侧男孩开口说话；{target / 2}-{target}秒右侧女孩开口说话。"
    out = tmp_path / "clip.mp4"
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=settings),
        patch.object(provider, "_generate_raw", side_effect=lambda image, prompt, path, **kw: shutil.copyfile(source, path)) as generate,
        patch.object(provider, "_ask_vl_speaking_sides", side_effect=[{"左侧"}, {"右侧"}]),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=True),
        patch("app.services.segment.clip.video_agnes._loop_video_to_duration", side_effect=AssertionError("对白不得循环")),
    ):
        result = provider.build_segment_clip(
            image_path=tmp_path / "1.png", subtitle_cues=[("甲", target / 2), ("乙", target / 2)],
            output_path=out, motion_preset="none", work_dir=tmp_path,
            segment_index=1, motion_prompt=prompt,
        )
    generate.assert_called_once()
    assert result == out
    assert probe_duration(out) == pytest.approx(target, abs=0.08)
    observed = []
    sample_times = [target * fraction for fraction in (0.1, 0.4, 0.6, 0.9)]
    for t in sample_times:
        rgb = subprocess.check_output([
            "ffmpeg", "-loglevel", "error", "-ss", str(t), "-i", str(out),
            "-frames:v", "1", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ])
        assert len(rgb) == 3
        observed.append("A" if rgb[0] > rgb[2] else "B")
    assert observed == ["A", "A", "B", "B"]
    (tmp_path / "timeline-result.json").write_text(json.dumps({
        "target_seconds": target, "api_seconds": api_duration,
        "output_seconds": probe_duration(out), "sample_seconds": sample_times,
        "observed": observed, "mouth_verify_enabled": verify,
        "generation_and_vl_mocked": True, "real_ffmpeg": True,
    }, indent=2))


def test_actual_frame_timestamps_deduplicate_and_exclude_next_window(tmp_path):
    import subprocess
    from app.services.segment.clip.video_agnes import _sample_window_frames

    source = tmp_path / "frames.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
        "testsrc2=size=64x64:rate=25:duration=1", "-c:v", "libx264", str(source),
    ], check=True, capture_output=True)
    # 三个不同 seek 都返回 0.04 秒帧，属于下一窗口，不得冒充本窗口的三帧。
    assert _sample_window_frames(source, 0, 0.04, 1, tmp_path, 1, 0) == []
    # 此窗口能取得多个请求，但只有一张有效源帧（0.04 秒）。
    frames = _sample_window_frames(source, 0, 0.08, 1, tmp_path, 1, 1)
    assert len(frames) == 1
    provider = AgnesClipProvider()
    with patch.object(provider, "_ask_vl_speaking_sides") as vl, pytest.raises(AgnesI2VError, match="抽帧不足"):
        provider._verify_mouth_motion([(0, 0.08, "左侧男孩", frames)], segment_index=1)
    vl.assert_not_called()


def test_identical_pixels_at_distinct_frame_times_are_kept(tmp_path):
    import subprocess
    from app.services.segment.clip.video_agnes import _sample_window_frames

    source = tmp_path / "still.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
        "color=c=red:s=64x64:r=25:d=1", "-c:v", "libx264", str(source),
    ], check=True, capture_output=True)
    # 画面不动也是真实时间证据；不能按图片内容去重。
    frames = _sample_window_frames(source, 0, 1, 1, tmp_path, 1, 0)
    assert len(frames) == 5
    assert len(set(frames)) == 1


@pytest.mark.parametrize("stderr", ["", "n: 0 pts: 12 pts_time:N/A", "n: 0 pts: 12 pts_time:nan"])
def test_missing_actual_frame_timestamp_is_not_evidence(tmp_path, stderr):
    from app.services.segment.clip.video_agnes import _frame_data_uri

    frame = tmp_path / "frame.jpg"
    def fake_extract(args):
        frame.write_bytes(b"jpeg")
        return SimpleNamespace(stderr=stderr)

    with patch("app.services.segment.clip.video_agnes.run_ffmpeg", side_effect=fake_extract):
        assert _frame_data_uri(tmp_path / "raw.mp4", 0.2, frame) is None
    assert not frame.exists()


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("outcome", ["error", "cancel", "empty", "success"])
def test_final_encoding_publishes_atomically_and_cleans_own_temp(tmp_path, existing, outcome):
    from app.utils.job_cancel import JobCancelledError

    provider = AgnesClipProvider()
    out = tmp_path / "clip.mp4"
    unrelated = tmp_path / ".another-task.mp4"
    unrelated.write_bytes(b"other task")
    if existing:
        out.write_bytes(b"old verified clip")
    settings = SimpleNamespace(video_width=64, video_height=64, agnes_video_mouth_verify=True, agnes_video_mouth_verify_attempts=1)
    pending_files = []

    def fake_fit(src, target, *args, **kwargs):
        assert target != out and target.parent == out.parent
        assert out.read_bytes() == b"old verified clip" if existing else not out.exists()
        pending_files.append(target)
        if outcome != "empty":
            target.write_bytes(b"new verified clip" if outcome == "success" else b"partial bytes")
        if outcome == "error":
            raise RuntimeError("encoder failed")

    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=settings),
        patch.object(provider, "_generate_raw"),
        patch("app.services.segment.clip.video_agnes._sample_verify_windows", return_value=[(0, 4, "左侧男孩", ["frame1", "frame2"])]),
        patch.object(provider, "_ask_vl_speaking_sides", return_value={"左侧"}),
        patch.object(provider, "_verify_no_burned_subtitles", return_value=True),
        patch("app.services.segment.clip.video_agnes._scale_video_to_duration", side_effect=lambda path, *args: path),
        patch("app.services.segment.clip.video_agnes.fit_video_duration", side_effect=fake_fit),
        patch.object(provider, "_raise_if_job_cancelled", side_effect=[None, None, JobCancelledError("cancel") if outcome == "cancel" else None]),
    ):
        def build():
            return provider.build_segment_clip(
                image_path=tmp_path / "1.png", subtitle_cues=[("台词", 4.0)],
                output_path=out, motion_preset="none", work_dir=tmp_path,
                segment_index=1, motion_prompt="0.0-4.0秒左侧男孩开口说话。",
            )
        if outcome == "success":
            assert build() == out
        else:
            error = {"error": RuntimeError, "cancel": JobCancelledError, "empty": AgnesI2VError}[outcome]
            with pytest.raises(error):
                build()
    assert len(pending_files) == 1
    assert not pending_files[0].exists()
    assert unrelated.read_bytes() == b"other task"
    if outcome == "success":
        assert out.read_bytes() == b"new verified clip"
    else:
        assert out.read_bytes() == b"old verified clip" if existing else not out.exists()


@pytest.mark.parametrize('cancel_before', [True, False])
@pytest.mark.parametrize('timeout', [True, False])
def test_video_vl_cancel_stops_retry_and_key_switch(cancel_before, timeout):
    import requests
    from app.utils.job_cancel import JobCancelledError, job_cancel

    provider = AgnesClipProvider()
    job_id = 9143
    provider._active_job_id = job_id
    job_cancel.clear(job_id)
    if cancel_before:
        job_cancel.request(job_id)

    def respond(*args, **kwargs):
        job_cancel.request(job_id)
        if timeout:
            raise requests.Timeout('cancelled during request')
        return MagicMock(status_code=503, ok=False)

    try:
        with (
            patch('app.services.segment.clip.video_agnes.agnes_api_keys', return_value=[AgnesApiKey('cn_free','first'), AgnesApiKey('cn_paid','second')]),
            patch('app.services.segment.clip.video_agnes.requests.post', side_effect=respond) as post,
            patch('app.services.segment.clip.video_agnes.time.sleep') as sleep,
            pytest.raises(JobCancelledError),
        ):
            provider._ask_vl_content(system='质检', question='检查', frames=['frame'], tag='test')
        assert post.call_count == (0 if cancel_before else 1)
        sleep.assert_not_called()
    finally:
        job_cancel.clear(job_id)


@pytest.mark.parametrize('finish_reason', ['length', 'content_filter', 'tool_calls', 'stop', None])
@pytest.mark.parametrize('field', ['content', 'reasoning_content'])
def test_video_qc_requires_completed_response(finish_reason, field):
    provider = AgnesClipProvider()
    response = MagicMock(status_code=200,ok=True)
    response.json.return_value = {'choices':[{'finish_reason':finish_reason,'message':{field:'左侧'}}]}
    with (
        patch('app.services.segment.clip.video_agnes.agnes_api_keys',return_value=[AgnesApiKey('cn_free','test-key')]),
        patch('app.services.segment.clip.video_agnes.requests.post',return_value=response) as post,
    ):
        result = provider._ask_vl_content(system='质检',question='检查',frames=['frame'],tag='test')
    assert result == ('左侧' if finish_reason in {None,'stop'} else None)
    post.assert_called_once()


def _mouth_review(positions=("左侧", "右侧"), speaking=("右侧",), count=4):
    return json.dumps({"can_see_images": True, "complete": True, "people": [
        {"position": side, "mouth_states": ["张开" if side in speaking and i == 1 else "闭合" for i in range(count)],
         "speaking_motion": side in speaking, "evidence": "逐帧嘴部开合" if side in speaking else "各帧闭合不变"}
        for side in positions
    ]}, ensure_ascii=False)


@pytest.mark.parametrize("kind", ["valid", "no_images", "incomplete", "missing_frame", "duplicate", "occluded", "unknown", "state_change_without_speech", "static_open", "bad_json", "bad_type"])
def test_mouth_recheck_requires_complete_consistent_evidence(kind):
    body = json.loads(_mouth_review())
    if kind == "no_images": body["can_see_images"] = False
    if kind == "incomplete": body["complete"] = False
    if kind == "missing_frame": body["people"][0]["mouth_states"].pop()
    if kind == "duplicate": body["people"][1]["position"] = "左侧"
    if kind == "occluded": body["people"][0]["mouth_states"][0] = "遮挡"
    if kind == "unknown": body["people"][0]["speaking_motion"] = None
    if kind == "state_change_without_speech": body["people"][1]["speaking_motion"] = False
    if kind == "static_open": body["people"][1]["mouth_states"] = ["张开"] * 4
    if kind == "bad_type": body["people"][0]["position"] = []
    content = "not JSON" if kind == "bad_json" else json.dumps(body)
    # One obscured frame on the idle left person leaves three clear closed
    # frames. It neither invents left speech nor erases observed right speech.
    expected = ({"右侧"}, {"左侧", "右侧"}) if kind in {"valid", "occluded"} else None
    if kind == "state_change_without_speech": expected = (set(), {"左侧", "右侧"})
    assert _parse_mouth_recheck(content, 4) == expected


@pytest.mark.parametrize("last_reply,expected", [
    (_mouth_review(speaking=("左侧",)), {"左侧", "右侧"}),
    (_mouth_review(speaking=()), {"右侧"}),
    (_mouth_review(positions=("左侧", "中间", "右侧")), None),
    ("无法判断", None),
])
def test_opencode_recheck_covers_tail_and_all_people(last_reply, expected):
    from app.services.llm.llm_opencode_go import OpenCodeGoClient
    provider = AgnesClipProvider()
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=SimpleNamespace(opencode_go_api_key="configured")),
        patch.object(OpenCodeGoClient, "__init__", return_value=None),
        patch.object(OpenCodeGoClient, "chat_messages", side_effect=[(_mouth_review(), "stop"), (last_reply, "stop")]) as chat,
    ):
        assert provider._recheck_mouth_motion([f"frame{i}" for i in range(5)]) == expected
    assert chat.call_count == 2
    assert "frame4" in str(chat.call_args_list[-1])
    for call in chat.call_args_list:
        messages = call.args[0]
        assert len(messages[1]["content"]) == 5  # 文字 + 4 帧
        assert "expected" not in str(messages)
        assert call.kwargs["thinking_enabled"] is False


@pytest.mark.parametrize("mode", ["exception", "truncated", "missing_key"])
def test_opencode_recheck_unavailable_never_falls_back_to_direct_deepseek(mode):
    from app.services.llm.llm_opencode_go import OpenCodeGoClient
    provider = AgnesClipProvider()
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=SimpleNamespace(opencode_go_api_key=None if mode == "missing_key" else "configured")),
        patch.object(OpenCodeGoClient, "__init__", return_value=None),
        patch.object(OpenCodeGoClient, "chat_messages", side_effect=TimeoutError if mode == "exception" else None, return_value=(_mouth_review(), "length")) as chat,
        patch("requests.post") as network,
    ):
        assert provider._recheck_mouth_motion(["frame1", "frame2"]) is None
    assert chat.call_count == (0 if mode == "missing_key" else 1)
    network.assert_not_called()


@pytest.mark.parametrize("rechecked,expected", [({"左侧"}, True), ({"右侧"}, False), ({"左侧", "右侧"}, False), (set(), False), (None, None)])
def test_failed_primary_has_only_one_independent_recheck(rechecked, expected):
    provider = AgnesClipProvider()
    frames = ["f1", "f2"]
    with (
        patch.object(provider, "_ask_vl_speaking_sides", return_value={"左侧", "右侧"}),
        patch("app.services.segment.clip.video_agnes._sample_window_frames") as sample,
        patch.object(provider, "_recheck_mouth_motion", return_value=rechecked) as recheck,
    ):
        if expected is None:
            with pytest.raises(AgnesI2VError, match="复检未完成"):
                provider._verify_mouth_motion([(0, 3, "左侧男孩", frames)], segment_index=1)
        else:
            assert provider._verify_mouth_motion([(0, 3, "左侧男孩", frames)], segment_index=1) is expected
    recheck.assert_called_once_with(frames, expected_side="左侧", expected_role="男孩")
    assert recheck.call_args.args[0] is frames
    sample.assert_not_called()


def test_primary_pass_does_not_recheck_and_rescued_window_continues():
    provider = AgnesClipProvider()
    with (
        patch.object(provider, "_ask_vl_speaking_sides", side_effect=[{"左侧", "右侧"}, {"右侧"}]) as primary,
        patch.object(provider, "_recheck_mouth_motion", return_value={"左侧"}) as recheck,
    ):
        assert provider._verify_mouth_motion([(0, 3, "左侧男孩", ["f1", "f2"]), (3, 6, "右侧女孩", ["f3", "f4"])], segment_index=1)
    assert primary.call_count == 2
    recheck.assert_called_once()


def test_incomplete_primary_frames_stop_without_recheck():
    provider = AgnesClipProvider()
    with (
        patch.object(provider, "_ask_vl_speaking_sides", return_value={"右侧"}),
        patch.object(provider, "_recheck_mouth_motion") as recheck,
        pytest.raises(AgnesI2VError, match="抽帧不足"),
    ):
        provider._verify_mouth_motion([(0, 3, "左侧男孩", ["f1"])], segment_index=1)
    recheck.assert_not_called()


@pytest.mark.parametrize('kind', ['absent', 'subtitle', 'prop', 'unknown', 'missing', 'truncated'])
def test_subtitle_independent_recheck_never_exempts_prop_text(kind):
    provider = AgnesClipProvider()
    rows = [{'index':i+1,'clear':True,'texts':[]} for i in range(2)]
    if kind in {'subtitle','prop'}:
        rows[0]['texts'] = [{'text':'限重四十斤','position':'椅背','category':'道具' if kind=='prop' else '字幕'}]
    if kind=='unknown': rows[0]['clear']=False
    if kind=='missing': rows.pop()
    reply = None if kind=='truncated' else json.dumps({'complete':True,'frames':rows})
    with (
        patch.object(provider,'_ask_vl_content',return_value='有字幕'),
        patch('app.services.segment.clip.video_agnes.opencode_visual_review',return_value=reply) as ds,
    ):
        if kind in {'unknown','missing','truncated'}:
            with pytest.raises(AgnesI2VError,match='字幕复检未完成'):
                provider._verify_no_burned_subtitles(['f1','f2'],segment_index=4)
        else:
            assert provider._verify_no_burned_subtitles(['f1','f2'],segment_index=4) is (kind=='absent')
    ds.assert_called_once()
    assert ds.call_args.kwargs['frames']==['f1','f2']


def test_subtitle_primary_pass_never_calls_ds():
    provider=AgnesClipProvider()
    with patch.object(provider,'_ask_vl_content',return_value='无字幕'),patch('app.services.segment.clip.video_agnes.opencode_visual_review') as ds:
        assert provider._verify_no_burned_subtitles(['f1','f2'],segment_index=1)
    ds.assert_not_called()


def test_unknown_recheck_retains_raw_candidate_without_accepting_clip(tmp_path):
    provider=AgnesClipProvider();out=tmp_path/'clip.mp4';out.write_bytes(b'previous verified clip')
    def generate(image,prompt,raw,**kwargs):raw.write_bytes(b'unverified candidate')
    settings=SimpleNamespace(video_width=720,video_height=1280,agnes_video_mouth_verify=True,agnes_video_mouth_verify_attempts=2)
    with (
        patch('app.services.segment.clip.video_agnes.get_settings',return_value=settings),
        patch.object(provider,'_generate_raw',side_effect=generate) as create,
        patch('app.services.segment.clip.video_agnes._sample_verify_windows',return_value=[(0,3,'左侧男孩',['f1','f2'])]),
        patch.object(provider,'_ask_vl_speaking_sides',return_value={'右侧'}),
        patch.object(provider,'_recheck_mouth_motion',return_value=None),
        patch('app.services.segment.clip.video_agnes.clip_mgr.cue_total_duration',return_value=3.),
        patch('app.services.segment.clip.video_agnes.fit_video_duration') as fit,
        pytest.raises(AgnesI2VError,match='复检未完成'),
    ):
        provider.build_segment_clip(image_path=tmp_path/'1.png',subtitle_cues=[('x',3)],output_path=out,motion_preset='none',work_dir=tmp_path,segment_index=1,motion_prompt='0.0-3.0秒左侧男孩开口说话')
    create.assert_called_once();fit.assert_not_called()
    assert out.read_bytes()==b'previous verified clip'
    assert (tmp_path/'1.agnes_unverified.mp4').read_bytes()==b'unverified candidate'


@pytest.mark.parametrize('headers,message,expected', [
    ({}, "you have used up today's video generation quota and are now limited to 1 request every 5 minutes. try again after 07:41:22.", 300),
    ({'Retry-After': '420'}, 'rate limit', 420),
    ({'Date': 'Wed, 11 Nov 2026 07:00:00 GMT', 'Retry-After': 'Wed, 11 Nov 2026 07:06:00 GMT'}, 'rate limit', 360),
    ({'Retry-After': 'NaN'}, 'rate limit', 60),
    ({'Retry-After': '-1'}, 'rate limit', 60),
    ({'Retry-After': 'bad date'}, 'rate limit', 60),
])
def test_rate_limit_respects_upstream_wait(headers, message, expected):
    from app.services.segment.clip.video_agnes import _rate_limit_wait_seconds
    response = requests.Response()
    response.status_code = 429
    response.headers.update(headers)
    response._content = json.dumps({'error': {'message': message}}).encode()
    assert _rate_limit_wait_seconds(response, 60) == expected


def test_daily_quota_cools_paid_pool_for_five_minutes():
    provider = AgnesClipProvider()
    AgnesClipProvider._cooldown_until_by_pool.clear()
    response = requests.Response()
    response.status_code = 429
    response._content = json.dumps({'error': {'message': "you have used up today's video generation quota and are now limited to 1 request every 5 minutes.", 'code': 'rate_limit_exceeded'}}).encode()
    with patch('app.services.segment.clip.video_agnes.requests.request', return_value=response), patch.object(provider, '_throttle_submit'):
        with pytest.raises(AgnesQuotaExceeded):
            provider._request('POST', 'https://example.com/videos', label='submit', key_label='primary')
    assert 295 <= provider._pool_cooldown_left('primary') <= 300
    AgnesClipProvider._cooldown_until_by_pool.clear()


def test_quota_wait_budget_starts_after_request_latency():
    provider = AgnesClipProvider()
    _upstream_reset()
    provider._key_wait_budget_sec = 300
    clock = {'now': 1000.0}
    keys = [AgnesApiKey('primary', 'test')]
    calls = []

    def operation(key):
        calls.append(key.label)
        if len(calls) == 1:
            clock['now'] += 4
            provider._mark_pool_cooldown(key.label, seconds=300)
            raise AgnesQuotaExceeded('daily quota')
        return 'accepted'

    def sleep(seconds):
        clock['now'] += seconds

    with (
        patch('app.services.segment.clip.video_agnes.agnes_api_keys', return_value=keys),
        patch('app.services.segment.clip.video_agnes.time.monotonic', side_effect=lambda: clock['now']),
        patch('app.services.segment.clip.video_agnes.time.sleep', side_effect=sleep),
    ):
        assert provider._with_api_key_fallback(operation) == 'accepted'
    assert calls == ['primary', 'primary']
    assert clock['now'] == 1304
    _upstream_reset()


def test_existing_free_queue_cooldown_keeps_upstream_wait_budget():
    provider = AgnesClipProvider()
    _upstream_reset()
    provider._key_wait_budget_sec = 60
    provider._upstream_wait_budget_sec = 600
    clock = {'now': 1000.0}
    keys = [AgnesApiKey('primary', 'paid'), AgnesApiKey('free', 'free')]
    calls = []

    def operation(key):
        calls.append(key.label)
        if len(calls) == 1:
            provider._mark_pool_cooldown(key.label, seconds=300)
            raise AgnesQuotaExceeded('daily quota')
        return 'accepted'

    def sleep(seconds):
        clock['now'] += seconds

    with (
        patch('app.services.segment.clip.video_agnes.agnes_api_keys', return_value=keys),
        patch('app.services.segment.clip.video_agnes.time.monotonic', side_effect=lambda: clock['now']),
        patch('app.services.segment.clip.video_agnes.time.sleep', side_effect=sleep),
    ):
        provider._mark_pool_cooldown('free', seconds=120, reason='queue_full')
        assert provider._with_api_key_fallback(operation) == 'accepted'
    assert calls == ['primary', 'free']
    assert clock['now'] == 1120
    _upstream_reset()


def test_i2v_invalid_request_is_not_retried_or_rotated() -> None:
    from app.services.segment.clip.video_agnes import AgnesInvalidRequest
    provider = AgnesClipProvider()
    response = MagicMock()
    response.status_code = 400
    response.ok = False
    response.json.return_value = {"code":"invalid_request", "message":"keyframe mode cannot set aspect_ratio", "data":{"param":"aspect_ratio"}}
    keys = [AgnesApiKey("primary","test-one"), AgnesApiKey("free","test-two")]
    with (
        patch("app.services.segment.clip.video_agnes.agnes_api_keys",return_value=keys),
        patch("app.services.segment.clip.video_agnes.requests.request",return_value=response) as request,
        patch.object(provider,"_wait_for_upstream"),
        patch.object(provider,"_pool_cooldown_left",return_value=0),
        patch.object(provider,"_throttle_submit"),
        patch("app.services.segment.clip.video_agnes.time.sleep") as sleep,
        pytest.raises(AgnesInvalidRequest,match="aspect_ratio"),
    ):
        provider._with_api_key_fallback(lambda key:provider._request("POST","https://example.com/videos",label="submit",key_label=key.label))
    assert request.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize("expected_side,first_speaking,last_speaking,expected", [
    ("左侧", (), (), set()),
    ("右侧", (), (), _MouthMotionNotApplicable()),
    ("左侧", (), ("左侧",), _MouthMotionNotApplicable({"左侧"})),
    ("左侧", ("中间",), (), {"中间"}),
    (None, (), (), None),
])
def test_partial_mouth_evidence_distinguishes_occlusion_and_wrong_speaker(
    expected_side, first_speaking, last_speaking, expected,
):
    from app.services.llm.llm_opencode_go import OpenCodeGoClient

    replies = []
    for speaking in (first_speaking, last_speaking):
        body = json.loads(_mouth_review(positions=("左侧", "中间", "右侧"), speaking=speaking))
        body["people"][2].update(mouth_states=["遮挡"] * 4, speaking_motion=None, evidence="手部遮挡嘴部")
        replies.append((json.dumps(body, ensure_ascii=False), "stop"))
    provider = AgnesClipProvider()
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=SimpleNamespace(opencode_go_api_key="configured")),
        patch.object(OpenCodeGoClient, "__init__", return_value=None),
        patch.object(OpenCodeGoClient, "chat_messages", side_effect=replies) as chat,
    ):
        assert provider._recheck_mouth_motion([f"frame{i}" for i in range(5)], expected_side=expected_side) == expected
    assert chat.call_count == 2


def test_speaking_windows_allow_natural_occlusion():
    plain = _stabilize_motion_prompt("男孩抬手，女孩捂嘴笑。")
    speaking = _stabilize_motion_prompt("0.0-2.5秒左侧男孩开口说话，口型自然开合。女孩捂嘴笑。")
    assert "发言前先移开" not in plain
    assert "发言前先移开" not in speaking
    assert "可自然遮挡口部" in speaking
    assert "非发言者保持原有动作和闭嘴" in speaking
    assert "女孩捂嘴笑" in speaking


@pytest.mark.parametrize("state", ["遮挡", "不清晰"])
@pytest.mark.parametrize("other_speaking", [False, True])
def test_occluded_expected_speaker_skips_only_without_visible_wrong_speaker(state, other_speaking):
    from app.services.llm.llm_opencode_go import OpenCodeGoClient
    provider = AgnesClipProvider()
    body = json.loads(_mouth_review(positions=("左侧", "中间", "右侧"), speaking=("右侧",) if other_speaking else ()))
    body["people"][1].update(mouth_states=[state]*4, speaking_motion=None, evidence="男孩口部被手遮挡或不清晰")
    with (
        patch("app.services.segment.clip.video_agnes.get_settings", return_value=SimpleNamespace(opencode_go_api_key="configured")),
        patch.object(OpenCodeGoClient,"__init__",return_value=None),
        patch.object(OpenCodeGoClient,"chat_messages",return_value=(json.dumps(body,ensure_ascii=False),"stop")),
        patch.object(provider,"_ask_vl_speaking_sides",return_value=None),
        patch("app.services.segment.clip.video_agnes.record_llm_decision") as decision,
    ):
        result=provider._verify_mouth_motion([(0,3,"中间男孩",["f1","f2","f3","f4"])],segment_index=1)
    assert result is (not other_speaking)
    if other_speaking:decision.assert_not_called()
    else:
        assert decision.call_args.kwargs["action"]=="not_applicable"
        assert decision.call_args.kwargs["attempt"]==1


def test_occluded_window_does_not_hide_next_wrong_speaker():
    provider=AgnesClipProvider()
    with (
        patch.object(provider,"_ask_vl_speaking_sides",side_effect=[set(),{"左侧"}]),
        patch.object(provider,"_recheck_mouth_motion",side_effect=[_MouthMotionNotApplicable(),{"左侧"}]),
        patch("app.services.segment.clip.video_agnes.record_llm_decision") as decision,
    ):
        assert not provider._verify_mouth_motion([(0,3,"左侧男孩",["f1","f2"]),(3,6,"右侧女孩",["f3","f4"])],segment_index=1)
    assert decision.call_count==1
