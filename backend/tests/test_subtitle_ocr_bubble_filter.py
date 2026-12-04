"""多数派字色过滤（白底只是特征）。"""

import numpy as np
import pytest

from app.services.gold_story.transcript.ocr import (
    _box_white_bg_ratio,
)


def _box(y0: float, y1: float, x1: float = 200.0) -> np.ndarray:
    return np.array([[0.0, y0], [x1, y0], [x1, y1], [0.0, y1]])


def _bubble_patch(h: int = 36, w: int = 220) -> np.ndarray:
    import cv2

    img = np.full((h, w, 3), 40, dtype=np.uint8)
    cv2.rectangle(img, (4, 4), (w - 5, h - 5), (235, 232, 236), thickness=-1)
    cv2.putText(
        img,
        "woai",
        (16, h - 12),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (30, 28, 32),
        1,
        cv2.LINE_AA,
    )
    return img


def _stroke_patch(h: int = 36, w: int = 220) -> np.ndarray:
    import cv2

    img = np.full((h, w, 3), 40, dtype=np.uint8)
    cv2.putText(
        img,
        "hello",
        (8, h - 12),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (245, 245, 245),
        2,
        cv2.LINE_AA,
    )
    return img


def test_white_bg_is_feature_not_gate():
    bubble = _bubble_patch()
    stroke = _stroke_patch()
    assert _box_white_bg_ratio(bubble, _box(4, 32)) > _box_white_bg_ratio(
        stroke, _box(4, 32)
    )


@pytest.mark.parametrize("quality", [0.2, 0.9])
def test_ocr_preserves_search_band_even_when_quality_looks_high(monkeypatch, tmp_path, quality):
    from app.config import Config
    from app.services.gold_story.transcript import ocr
    import cv2
    import numpy as np
    cfg = Config()
    cfg.gold_story_ocr_region_detect = True
    cfg.gold_story_ocr_region_search_ratio = 0.5
    original = np.full((540, 960, 3), 180, dtype=np.uint8)
    path = tmp_path / "frame.png"
    cv2.imwrite(str(path), original)
    frames = [ocr.OcrFrame(0, path)]
    calls = []
    def extract(*a, **kw):
        calls.append(kw)
        return frames
    def recognize(frames, config, *, search_top_ratio):
        assert search_top_ratio == .5
        # 窄裁切即使产生高质量分，也不能先破坏送入识别器的字形。
        assert np.array_equal(cv2.imread(str(frames[0].image_path)), original)
        return [_layout_row(0, [_layout_hit("完整对白", y=410, height=40)],
                            width=960, height=540)]
    monkeypatch.setattr(ocr, "extract_subtitle_frames", extract)
    monkeypatch.setattr(ocr, "ocr_frames_parallel", recognize)
    def locate(paths, **kwargs):
        assert paths == [path]
        assert np.array_equal(cv2.imread(str(paths[0])), original)
        return ocr.SubtitleRegion(.70, .12, method="test_band")
    monkeypatch.setattr(ocr, "detect_subtitle_region_from_images", locate)
    monkeypatch.setattr(ocr.gs_merge, "score_transcript_text", lambda *a, **kw: quality)
    result = ocr.transcribe_video_ocr(tmp_path / "video.mp4", config=cfg, workspace=tmp_path,
                                    source_id="example", duration_sec=30)
    assert len(calls) == 1
    assert calls[0]["crop_bottom_ratio"] == 1.0
    assert result["text"] == "完整对白"
    assert result["quality_score"] == quality
    assert result["subtitle_region"]["y_ratio"] == .70
    assert result["subtitle_region"]["h_ratio"] == .12


def _layout_hit(text, *, x=500, y=820, width=340, height=40, color="white", angle=0, score=.98):
    radians = np.deg2rad(angle)
    rotation = np.array([[np.cos(radians), -np.sin(radians)],
                         [np.sin(radians), np.cos(radians)]])
    box = np.array([[-width / 2, -height / 2], [width / 2, -height / 2],
                    [width / 2, height / 2], [-width / 2, height / 2]])
    return {"text": text, "score": score, "box_h": height, "color_key": color,
            "box": (box @ rotation.T + [x, y]).tolist()}


def _layout_row(ts, hits, *, width=1000, height=1000):
    return {"timestamp_sec": ts, "hits": hits, "frame_width": width,
            "frame_height": height, "image_path": f"frame_{ts}.png"}


def _materialize_layout(rows, y=.78, h=.12):
    from app.services.gold_story.transcript.ocr import materialize_ocr_rows, SubtitleRegion
    return materialize_ocr_rows(rows, color_key="white", min_height_ratio=.65,
                                min_dialogue_box_px=22, subtitle_region=SubtitleRegion(y, h))


@pytest.mark.parametrize("variants", [
    ["广告联系账号"] * 7,
    ["广告联系账号", "广告联系账另", "广告联系账号", "广告联系账另",
     "广告联系账号", "广告联系账另", "广告联系账号"],
    ["鲜奶米蛋糕"] * 7,
])
def test_moving_ad_or_package_is_rejected_even_inside_subtitle_band(variants):
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    dialogue = [f"现在轮到第{i}个人" for i in range(len(variants))]
    rows = [_layout_row(i, [
        _layout_hit(text, x=140 + i * 120, y=865, width=180),
        _layout_hit(dialogue[i], y=805, color="yellow"),
    ]) for i, text in enumerate(variants)]
    text, _, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text.splitlines() == dialogue
