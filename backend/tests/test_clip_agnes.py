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
    _pick_seconds,
)
from app.services.llm.llm_agnes import (
    AgnesApiKey,
    AgnesI2VError,
    AgnesSourceUnavailable,
    AgnesUpstreamUnavailable,
)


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


def _upstream_reset() -> None:
    AgnesClipProvider._upstream_retry_at = 0.0  # noqa: SLF001
    AgnesClipProvider._upstream_fail_streak = 0  # noqa: SLF001
    AgnesClipProvider._upstream_queue_full = False  # noqa: SLF001
    AgnesClipProvider._last_submit_at_by_pool.clear()
    AgnesClipProvider._cooldown_until_by_pool.clear()
    AgnesClipProvider._pool_cooldown_reason.clear()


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


def _mouth_review(positions=("左侧", "右侧"), speaking=("右侧",), count=4):
    return json.dumps({"can_see_images": True, "complete": True, "people": [
        {"position": side, "mouth_states": ["张开" if side in speaking and i == 1 else "闭合" for i in range(count)],
         "speaking_motion": side in speaking, "evidence": "逐帧嘴部开合" if side in speaking else "各帧闭合不变"}
        for side in positions
    ]}, ensure_ascii=False)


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


def test_primary_pass_does_not_recheck_and_rescued_window_continues():
    provider = AgnesClipProvider()
    with (
        patch.object(provider, "_ask_vl_speaking_sides", side_effect=[{"左侧", "右侧"}, {"右侧"}]) as primary,
        patch.object(provider, "_recheck_mouth_motion", return_value={"左侧"}) as recheck,
    ):
        assert provider._verify_mouth_motion([(0, 3, "左侧男孩", ["f1", "f2"]), (3, 6, "右侧女孩", ["f3", "f4"])], segment_index=1)
    assert primary.call_count == 2
    recheck.assert_called_once()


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
