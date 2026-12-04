"""OCR 合并：原样保留，仅相邻去重。"""

from app.services.gold_story.transcript.ocr import merge_ocr_rows


def test_merge_keeps_all_lines_and_only_dedupes_adjacent():
    rows = [
        {
            "timestamp_sec": 0.0,
            "text": "我爱学习你爱吗",
            "confidence": 0.9,
            "lines": ["我爱学习你爱吗"],
        },
        {
            "timestamp_sec": 1.0,
            "text": "我爱学习你爱吗",
            "confidence": 0.9,
            "lines": ["我爱学习你爱吗"],
        },
        {
            "timestamp_sec": 2.0,
            "text": "舌头授直了再给我翻译一遍",
            "confidence": 0.9,
            "lines": ["舌头授直了再给我翻译一遍"],
        },
        {
            "timestamp_sec": 3.0,
            "text": "C",
            "confidence": 0.7,
            "lines": ["C"],
        },
    ]
    plain, merged, _ = merge_ocr_rows(rows)
    lines = plain.splitlines()
    assert lines == [
        "我爱学习你爱吗",
        "舌头授直了再给我翻译一遍",
        "C",
    ]
    assert len(merged) == 3


def test_identical_subtitle_confidence_matches_selected_observation():
    _, segments, confidence = merge_ocr_rows([
        {"timestamp_sec": 0, "text": "原样对白", "confidence": .6},
        {"timestamp_sec": 1, "text": "原样对白", "confidence": .9},
    ])
    assert segments[0]["end_sec"] == 1
    assert segments[0]["confidence"] == confidence == .9


def test_two_identical_blocks_in_one_frame_are_not_collapsed():
    _, segments, _ = merge_ocr_rows([
        {"timestamp_sec": 0, "text": "好\n好", "confidence": .9},
        {"timestamp_sec": 1, "text": "好\n好", "confidence": .9},
        {"timestamp_sec": 2, "text": "", "confidence": 0},
        {"timestamp_sec": 3, "text": "好", "confidence": .9},
    ])
    assert [(s["timestamp_sec"], s["end_sec"]) for s in segments] == [(0, 1), (0, 1), (3, 3)]
