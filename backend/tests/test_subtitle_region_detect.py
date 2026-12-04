"""字幕带 ROI 检测测试。"""


import numpy as np

from app.services.gold_story.transcript.detect import (
    SubtitleRegion,
    band_edge_side_contrast_score,
    compute_edge_density_profile,
    sliding_window_subtitle_band,
)


def test_sliding_window_finds_bottom_subtitle_band():
    """边缘密度投影 + 滑动窗口应圈住底部字幕带。"""
    h, w = 720, 1280
    gray = np.full((h, w), 20, dtype=np.uint8)
    # 底部字幕：横向高对比条纹
    y0, y1 = int(h * 0.90), int(h * 0.95)
    for y in range(y0, y1):
        gray[y, 100:1180] = 200 if (y % 2 == 0) else 40
    profile = compute_edge_density_profile(gray)
    hit = sliding_window_subtitle_band(
        profile,
        search_y0=int(h * 0.65),
        min_h=int(h * 0.02),
        max_h=int(h * 0.12),
        step=2,
    )
    assert hit is not None
    by0, by1, _ = hit
    center = 0.5 * (by0 + by1) / h
    assert center >= 0.85


def test_band_contrast_prefers_sharp_text_over_gradient():
    """字幕字/底高对比分应明显高于地板渐变边缘。"""
    h, w = 240, 640
    text = np.full((h, w), 30, dtype=np.uint8)
    text[100:140, 80:560] = 30
    # 白字：每隔几列画竖笔，两侧差大
    for x in range(100, 540, 12):
        text[105:135, x : x + 4] = 230

    grad = np.zeros((h, w), dtype=np.uint8)
    for y in range(h):
        grad[y, :] = int(40 + 160 * y / max(h - 1, 1))

    text_score = band_edge_side_contrast_score(text, 100, 140)
    grad_score = band_edge_side_contrast_score(grad, 100, 140)
    assert text_score > grad_score
    assert text_score >= 0.35


def test_region_crop_vf_must_pass_max_h_for_detect_samples():
    """detect 抽样切图须传 config max_h，否则默认 0.12 压扁 ROI。"""
    region = SubtitleRegion(y_ratio=0.8, h_ratio=0.2)
    assert region.crop_vf_expr(max_h_ratio=0.20) == "crop=iw:ih*0.2:0:ih*0.8"
    assert "0.12" in region.crop_vf_expr()
