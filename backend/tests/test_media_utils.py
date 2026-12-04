from app.utils.media import (
    estimate_segment_duration_sec,
    material_final_min_duration_sec,
    material_min_audio_duration_sec,
    narration_accept_min_chars,
)


def test_narration_accept_min_chars():
    assert narration_accept_min_chars(1485) == 1262
    assert narration_accept_min_chars(404) == 343


def test_material_duration_bounds_for_short_base():
    assert material_min_audio_duration_sec(30) == 21.0
    assert material_final_min_duration_sec(30) == 25.5
    assert material_final_min_duration_sec(30, intro_duration_sec=3) == 28.05


def test_estimate_segment_duration_sec():
    assert estimate_segment_duration_sec("一二三四五") == 1.22
