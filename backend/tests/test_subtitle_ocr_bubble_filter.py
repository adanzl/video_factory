"""多数派字色过滤（白底只是特征）。"""

import numpy as np
import pytest

from app.services.gold_story.transcript.ocr import (
    _box_ink_color_key,
    _box_white_bg_ratio,
    _preprocess_subtitle_crop,
    filter_hits_by_majority_color,
    filter_repeat_watermark_hits,
    infer_majority_ink_color,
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


def test_infer_majority_ink_by_char_weight():
    hits = [
        {"text": "北京", "color_key": "yellow"},
        {"text": "你这样说我还觉得你很讨厌呢", "color_key": "white"},
    ]
    assert infer_majority_ink_color(hits) == "white"


def test_filter_keeps_majority_color_only():
    hits = [
        {"text": "北京", "color_key": "yellow", "score": 0.9},
        {"text": "你比我还讨厌", "color_key": "white", "score": 0.95},
    ]
    kept = filter_hits_by_majority_color(hits, color_key="white")
    assert [h["text"] for h in kept] == ["你比我还讨厌"]


def test_words_associated_with_watermarks_can_be_real_dialogue():
    hits = [
        {"text": "你比我还讨厌", "color_key": "white"},
        {"text": "联系删除", "color_key": "white"},
        {"text": "联系删除", "color_key": "white"},
        {"text": "联系删除", "color_key": "white"},
    ]
    kept = filter_repeat_watermark_hits(hits)
    assert kept == hits


def test_usernames_are_not_a_text_blacklist():
    hits = [
        {"text": "你为什么不能背上来啊", "color_key": "white"},
        {"text": "陶泥小猴子", "color_key": "white"},
        {"text": "陶泥小猴子Do", "color_key": "white"},
    ]
    kept = filter_repeat_watermark_hits(hits)
    assert kept == hits


def test_preprocess_upscales_thin_crop():
    import cv2

    thin = np.full((40, 320, 3), 40, dtype=np.uint8)
    cv2.putText(
        thin,
        "test",
        (8, 28),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (245, 245, 245),
        2,
        cv2.LINE_AA,
    )
    out = _preprocess_subtitle_crop(thin, min_height_px=72)
    assert out.shape[0] >= 72
    assert out.shape[1] >= thin.shape[1]
    canvas = np.full((96, 320, 3), 40, dtype=np.uint8)
    canvas[0:36, :] = _stroke_patch(h=36, w=320)
    canvas[54:90, :] = _bubble_patch(h=36, w=320)
    txts = ("哼", "我爱学习你爱吗别抢遥控器了呀呀")
    scores = (0.95, 0.98)
    boxes = [_box(4, 32), _box(58, 86)]
    hits = [
        {
            "text": str(txts[i]),
            "score": float(scores[i]),
            "white_bg": _box_white_bg_ratio(canvas, boxes[i]),
            "color_key": _box_ink_color_key(canvas, boxes[i]),
        }
        for i in range(len(txts))
    ]
    key = infer_majority_ink_color(hits)
    kept = filter_hits_by_majority_color(hits, color_key=key)
    kept_txts = [str(h["text"]) for h in kept]
    assert len(kept_txts) >= 1


def test_materialize_preserves_multicolor_dialogue_and_repeated_short_subtitles():
    from app.services.gold_story.transcript.ocr import materialize_ocr_rows, merge_ocr_rows
    rows = [{"timestamp_sec": i, "hits": [{"text": text, "color_key": color,
             "score": 0.98, "box_h": 36.0}]} for i, (text, color) in enumerate([
                 ("轮到你了吗", "yellow"), ("轮到你了吗", "yellow"),
                 ("还没有", "white"), ("还没有", "white"),
                 ("那我再等一会", "yellow"), ("联系删除", "white"),
             ])]
    result = materialize_ocr_rows(rows, color_key="yellow", min_height_ratio=0.65,
                                  min_dialogue_box_px=22)
    text, _, _ = merge_ocr_rows(result)
    assert text.splitlines() == ["轮到你了吗", "还没有", "那我再等一会", "联系删除"]


def test_repeated_dialogue_is_not_a_watermark():
    hits = [{"text": "知道了", "color_key": "white"}] * 8
    assert filter_repeat_watermark_hits(hits) == hits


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


def test_ocr_recognizes_whole_glyphs_before_search_band_filter(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.services.gold_story.transcript import ocr
    import cv2
    import numpy as np

    image = np.full((720, 1280, 3), 180, dtype=np.uint8)
    path = tmp_path / "frame.png"
    cv2.imwrite(str(path), image)
    def recognize(path, **kwargs):
        assert cv2.imread(path).shape == image.shape
        return SimpleNamespace(
            txts=["上方标题", "跨边界的完整对白", "底部对白"], scores=[.99] * 3,
            boxes=[[[20, 30], [400, 30], [400, 80], [20, 80]],
                   [[294, 390], [986, 307], [994, 371], [302, 454]],
                   [[20, 550], [400, 550], [400, 600], [20, 600]]])
    monkeypatch.setattr(ocr, "_worker_engine", recognize)
    row = ocr._ocr_single_frame((0.0, str(path)), search_top_ratio=.5)
    assert [hit["text"] for hit in row["hits"]] == ["跨边界的完整对白", "底部对白"]
    assert row["hits"][0]["box"] == [[294, 390], [986, 307], [994, 371], [302, 454]]
    assert (row["frame_width"], row["frame_height"]) == (1280, 720)
    assert row["image_path"] == str(path)


@pytest.mark.parametrize("angle", [-30, 0, 30])
def test_dialogue_font_height_is_invariant_to_line_rotation(angle):
    from app.services.gold_story.transcript.ocr import _box_height, compose_frame_text
    import numpy as np
    radians = np.deg2rad(angle)
    rotation = np.array([[np.cos(radians), -np.sin(radians)],
                         [np.sin(radians), np.cos(radians)]])
    box = np.array([[0, 0], [600, 0], [600, 40], [0, 40]], dtype=float)
    tilted = box @ rotation.T + [320, 400]
    assert _box_height(tilted) == pytest.approx(40)
    text, _ = compose_frame_text(["第一行对白", "第二行对白"], [.99, .99],
                                  [tilted, box], min_height_ratio=.65, min_dialogue_box_px=22)
    assert text == "第一行对白\n第二行对白"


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


@pytest.mark.parametrize("label", ["广告加我wx1234", "乐秀", "用户甲", "食品包装"])
def test_layout_rejects_arbitrary_background_text_without_a_wordlist(label):
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    dialogue = ["你把什么拿来了", "这里有十五份", "那就分给大家吧"]
    rows = [_layout_row(i, [
        _layout_hit(label, x=500, y=610, height=80),  # 包装/广告，字号甚至大于对白
        _layout_hit(label, x=930, y=820, width=120),  # 与字幕同带同字号的边角标记
        _layout_hit(text, color="yellow" if i % 2 else "white"),
    ]) for i, text in enumerate(dialogue)]
    materialized = _materialize_layout(rows)
    text, segments, _ = merge_ocr_rows(materialized)
    assert text.splitlines() == dialogue
    assert [s["timestamp_sec"] for s in segments] == [0, 1, 2]
    # 取证保留被拒绝的 OCR 原框；对白观察也指向其真实来源。
    assert materialized[0]["hits"] == rows[0]["hits"]
    assert segments[0]["observations"][0]["box"] == rows[0]["hits"][2]["box"]


def test_stationary_subtitle_and_watermark_are_not_removed_together():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(i, [_layout_hit("这句话一直停在这里"),
                            _layout_hit("任意作者标识", x=940, width=100)]) for i in range(12)]
    text, segments, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text == "这句话一直停在这里"
    assert (segments[0]["timestamp_sec"], segments[0]["end_sec"]) == (0, 11)
    assert len(segments[0]["observations"]) == 12


@pytest.mark.parametrize("angle", [-30, 30])
def test_band_selects_complete_tilted_boxes_and_multicolor_roles(angle):
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(i, [
        _layout_hit(a, x=300, y=805, width=500, angle=angle, height=55, color="yellow"),
        _layout_hit(b, x=710, y=870, width=300, height=28, color="black"),
    ]) for i, (a, b) in enumerate([("你来问我吧", "好的"), ("有多少份", "十五份")])]
    result = _materialize_layout(rows, y=.80, h=.10)
    text, segments, _ = merge_ocr_rows(result)
    assert text.splitlines() == ["你来问我吧", "好的", "有多少份", "十五份"]
    assert segments[0]["observations"][0]["box"] == rows[0]["hits"][0]["box"]


def test_static_line_in_changing_slot_and_static_second_role_survive():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(i, [
        _layout_hit(text, y=805, color="yellow"),
        _layout_hit("我先等着", x=650, y=865, width=200, color="white"),
        _layout_hit("某个账号", x=940, y=865, width=100),
    ]) for i, text in enumerate(["先别着急"] * 8 + ["现在可以了"])]
    text, segments, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text.splitlines() == ["先别着急", "我先等着", "现在可以了"]
    assert segments[0]["end_sec"] == 7
    assert segments[1]["end_sec"] == 8


def test_multiple_reliable_dialogue_positions_survive_imperfect_band():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(i, [_layout_hit(a, y=650, color="yellow"),
                            _layout_hit(b, y=850, color="white")])
            for i, (a, b) in enumerate([("上面是谁", "是我"), ("可以出发吗", "可以"),
                                        ("那就走吧", "等一会")])]
    text, _, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text.splitlines() == ["上面是谁", "是我", "可以出发吗", "可以", "那就走吧", "等一会"]


def test_no_subtitle_evidence_does_not_fall_back_to_all_lower_half_text():
    rows = [_layout_row(i, [_layout_hit("任意包装文字", y=580),
                            _layout_hit("边缘账号", x=940, width=100)]) for i in range(4)]
    assert all(row["text"] == "" for row in _materialize_layout(rows))


def test_same_words_rejected_at_edge_are_kept_as_dialogue():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    lines = ["请加微信联系我", "打开乐秀看看", "我的用户名是甲", "食品包装写了什么", "侵权联系删除"]
    rows = [_layout_row(i, [_layout_hit(text),
                            _layout_hit(text, x=950, width=80, y=960)])
            for i, text in enumerate(lines)]
    text, _, _ = merge_ocr_rows(_materialize_layout(rows))
    # 边角文字即使随帧变化，也不能仅凭文字改变被恢复为第二条对白。
    assert text.splitlines() == lines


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


def test_stationary_ending_multiline_card_keeps_its_own_size_and_timing():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(0, [_layout_hit("先说一句", y=800, height=28)]),
            _layout_row(.5, [_layout_hit("再说一句", y=800, height=28)])]
    for ts in [3, 3.5, 4, 4.5, 5]:
        rows.append(_layout_row(ts, [
            _layout_hit("结尾第一行", y=815, height=65, color="yellow"),
            _layout_hit("结尾第二行", y=885, height=45, color="white"),
            _layout_hit("边角台标", x=950, y=885, width=80),
        ]))
    text, segments, _ = merge_ocr_rows(_materialize_layout(list(reversed(rows))))
    assert text.splitlines() == ["先说一句", "再说一句", "结尾第一行", "结尾第二行"]
    assert [(s["timestamp_sec"], s["end_sec"]) for s in segments[-2:]] == [(3, 5), (3, 5)]


def test_same_short_utterance_from_two_fixed_roles_is_not_moving_text():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(i, [_layout_hit("好", x=250, width=40, y=810, color="yellow"),
                            _layout_hit("好", x=750, width=40, y=870, color="white")])
            for i in range(5)]
    text, segments, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text == "好\n好"
    assert len(segments) == 2
    assert all(s["end_sec"] == 4 for s in segments)


def test_short_static_last_sentence_is_preserved_without_later_replacement():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    rows = [_layout_row(0, [_layout_hit("你想怎么办", y=800, height=60)]),
            _layout_row(.5, [_layout_hit("我有个主意", y=800, height=60)]),
            _layout_row(9.5, [_layout_hit("好", y=885, width=30, height=28, color="yellow")])]
    text, segments, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text.splitlines() == ["你想怎么办", "我有个主意", "好"]
    assert segments[-1]["timestamp_sec"] == segments[-1]["end_sec"] == 9.5


def test_ocr_variants_of_background_text_cannot_create_a_recovered_dialogue_slot():
    from app.services.gold_story.transcript.ocr import merge_ocr_rows
    variants = ["鲜奶味小蛋糕", "鲜奶味小蛋高", "鲜奶味小蛋糕", "鲜奶味小蛋高"]
    dialogue = ["东西带来了吗", "拿过来了", "给我看看吧", "在这里"]
    rows = [_layout_row(i, [_layout_hit(variants[i], y=610), _layout_hit(dialogue[i])])
            for i in range(4)]
    text, _, _ = merge_ocr_rows(_materialize_layout(rows))
    assert text.splitlines() == dialogue


def test_transcribe_uses_real_band_detector_and_full_frame_box_selection(monkeypatch, tmp_path):
    import cv2
    from types import SimpleNamespace
    from app.config import Config
    from app.services.gold_story.transcript import ocr

    frames = []
    dialogue = ["FIRST DIALOGUE", "SECOND SENTENCE", "LAST REPLY"]
    for i, text in enumerate(dialogue):
        image = np.full((1000, 1000, 3), 24, dtype=np.uint8)
        cv2.putText(image, text, (220, 850), cv2.FONT_HERSHEY_SIMPLEX, 1.7,
                    (240, 240, 240), 3)
        cv2.putText(image, "wm", (900, 850), cv2.FONT_HERSHEY_SIMPLEX, 1,
                    (240, 240, 240), 2)
        cv2.putText(image, "package", (330, 610), cv2.FONT_HERSHEY_SIMPLEX, 1,
                    (240, 240, 240), 2)
        path = tmp_path / f"frame_{i}.png"
        assert cv2.imwrite(str(path), image)
        frames.append(ocr.OcrFrame(i * .5, path))

    def recognize(path, **kwargs):
        assert cv2.imread(path).shape == (1000, 1000, 3)
        i = int(path.rsplit("_", 1)[1].split(".")[0])
        # 替身只代替模型识别，实际定带、字框处理、筛选和合并全部执行。
        hits = [_layout_hit(dialogue[i], y=830, width=560, height=50),
                _layout_hit("任意台标", x=930, y=830, width=100, height=40),
                _layout_hit("任意包装", y=590)]
        return SimpleNamespace(txts=[h["text"] for h in hits], scores=[.99, .99, .99],
                               boxes=[h["box"] for h in hits])

    cfg = Config()
    cfg.gold_story_ocr_region_detect = True
    cfg.gold_story_ocr_region_search_ratio = .5
    cfg.gold_story_ocr_frame_workers = 1
    monkeypatch.setattr(ocr, "extract_subtitle_frames", lambda *a, **kw: frames)
    monkeypatch.setattr(ocr, "_init_ocr_worker", lambda *a: None)
    monkeypatch.setattr(ocr, "_worker_engine", recognize)
    result = ocr.transcribe_video_ocr(tmp_path / "video.mp4", config=cfg,
                                    workspace=tmp_path, source_id="synthetic", duration_sec=2)
    assert result["subtitle_region"]["method"].startswith("edge_density")
    assert result["filtered_text"].splitlines() == dialogue
    assert [line for line in result["text"].splitlines() if line != "任意包装"] == dialogue
    # 几何无法证明这行不承担事件含义：诊断可分组，事实来源不能静默删掉。
    assert "任意包装" in result["text"]
    assert len(result["ocr_rows"]) == 3
    assert len(result["ocr_rows"][0]["hits"]) == 3
    assert len(result["ocr_rows"][0]["selected_hits"]) == 1
    assert result["ocr_rows"][0]["ambiguous_hits"][0]["text"] == "任意包装"
    assert result["quality_warn"] == "ocr_ambiguous_candidates"
    assert result["ocr_filter"] == {"ambiguous_hit_count": 3, "completeness_verified": False}


@pytest.mark.parametrize("first,second", [
    ("今天晚上我同意把这本书借给你", "今天晚上我不同意把这本书借给你"),
    ("请给我十五本练习册", "请给我十六本练习册"),
])
def test_two_similar_out_of_band_corrections_remain_explicitly_ambiguous(first, second):
    rows = [_layout_row(ts, [_layout_hit(text, y=650)])
            for ts, text in [(1.5, first), (2, second)]]
    result = _materialize_layout(rows)
    assert [row["text"] for row in result] == ["", ""]
    assert [row["ambiguous_hits"][0]["text"] for row in result] == [first, second]
    assert [row["timestamp_sec"] for row in result] == [1.5, 2]
    assert result[1]["ambiguous_hits"][0]["box"] == rows[1]["hits"][0]["box"]


def test_ambiguous_numeric_and_negative_correction_reaches_transcript_source(monkeypatch, tmp_path):
    import cv2
    from app.config import Config
    from app.services.gold_story.transcript import ocr

    rows = [_layout_row(0, [_layout_hit("今天给你十五本书", y=800)]),
            _layout_row(1, [_layout_hit("先别拿走", y=800),
                            _layout_hit("不是十五本，是十六本", y=650)])]
    frame = tmp_path / "frame.png"
    assert cv2.imwrite(str(frame), np.zeros((1000, 1000, 3), dtype=np.uint8))
    monkeypatch.setattr(ocr, "extract_subtitle_frames", lambda *a, **kw: [ocr.OcrFrame(0, frame)])
    monkeypatch.setattr(ocr, "detect_subtitle_region_from_images", lambda *a, **kw: ocr.SubtitleRegion(.78, .12))
    monkeypatch.setattr(ocr, "ocr_frames_parallel", lambda *a, **kw: rows)
    cfg = Config()
    cfg.gold_story_ocr_region_detect = True
    result = ocr.transcribe_video_ocr(tmp_path / "video.mp4", config=cfg, workspace=tmp_path,
                                    source_id="synthetic-correction", duration_sec=2)
    assert "不是十五本，是十六本" in result["text"]
    assert "不是十五本，是十六本" not in result["filtered_text"]
    assert any(segment["text"] == "不是十五本，是十六本" for segment in result["segments"])
    assert result["quality_warn"] == "ocr_ambiguous_candidates"
