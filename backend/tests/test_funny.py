"""funny_signal 观众反应测试。"""

from __future__ import annotations


from app.services.gold_story.collect.funny import (
    AudienceFunnyMetrics,
    comment_laugh_ratio,
    danmaku_laugh_ratio,
    passes_funny_gate,
    passes_funny_gate_from_payload,
)


def test_passes_funny_gate_l2_accepts_moderate_danmaku_laugh():
    """一成弹幕在笑即可过 L2。"""
    metrics = AudienceFunnyMetrics(
        danmaku_total=100,
        danmaku_laugh_score=20.0,
        danmaku_laugh_ratio=0.12,
        comment_laugh_ratio=0.0,
        view_reply_ratio_norm=0.8,
        funny_signal=0.15,
        cute_not_funny=False,
        danmaku_fetch_ok=True,
    )
    ok, reason = passes_funny_gate(metrics, level="l2")
    assert ok is True
    assert reason == "ok"


def test_passes_funny_gate_l2_ignores_quiet_comments():
    """弹幕在笑即可过 L2，评论区没有哈哈不卡。"""
    metrics = AudienceFunnyMetrics(
        danmaku_total=80,
        danmaku_laugh_score=40.0,
        danmaku_laugh_ratio=0.25,
        comment_laugh_ratio=0.0,
        view_reply_ratio_norm=0.4,
        funny_signal=0.55,
        cute_not_funny=False,
        danmaku_fetch_ok=True,
    )
    ok, reason = passes_funny_gate(metrics, level="l2")
    assert ok is True
    assert reason == "ok"


def test_passes_funny_gate_from_payload():
    ok, _ = passes_funny_gate_from_payload(
        {
            "funny_signal": 0.55,
            "comment_laugh_ratio": 0.0,
            "danmaku_laugh_ratio": 0.25,
            "danmaku_total": 80,
            "danmaku_fetch_ok": True,
            "cute_not_funny": False,
        },
        level="l2",
    )
    assert ok is True
