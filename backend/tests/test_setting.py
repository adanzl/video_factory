"""gold_chat setting 地点映射与限制。"""

from __future__ import annotations

import pytest

from app.services.gold_story.gold_chat.setting import (
    ALLOWED_SETTING_PLACES,
    classify_setting_place,
    format_place_catalog_for_prompt,
    resolve_target_location,
    set_place_classify_hook,
    setting_location_violations,
)


@pytest.fixture(autouse=True)
def _reset_place_hook():
    set_place_classify_hook(None)
    classify_setting_place.cache_clear()
    yield
    set_place_classify_hook(None)
    classify_setting_place.cache_clear()


def test_place_catalog_covers_allowed_set():
    catalog = format_place_catalog_for_prompt()
    assert "客厅" in catalog
    assert ALLOWED_SETTING_PLACES == frozenset(
        line.split("：", 1)[0].removeprefix("- ").strip()
        for line in catalog.splitlines()
        if line.startswith("- ")
    )


def test_resolve_keeps_allowed_place_in_text():
    assert resolve_target_location("卧室里吵架") == "卧室"
    assert resolve_target_location("地板上的垫子") == "地板"


def test_setting_violations_reject_car():
    assert setting_location_violations("车内，妈妈开车")
