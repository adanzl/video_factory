"""G 类嘴硬心软 validate 与注册。"""

from __future__ import annotations

from app.services.daily_story.story_types.g.validate import (
    RE_F_STALE,
    append_g_body_errors,
)


def test_g_validate_rejects_c_boomerang_tail():
    story = {
        "punchline_explain": "G类嘴硬心软",
        "dialogue": [{"speaker": "昭昭", "line": f"句{i}"} for i in range(11)]
        + [
            {"speaker": "灿灿", "line": "你刚才说不能抢"},
            {"speaker": "昭昭", "line": "护姐！"},
            {"speaker": "灿灿", "line": "你说啥？"},
            {"speaker": "昭昭", "line": "认真的"},
            {"speaker": "灿灿", "line": "你自己说的你先选"},
        ],
    }
    # pad middle with pivot keywords
    for i, item in enumerate(story["dialogue"][5:8], start=5):
        item["line"] = "谁敢动你我拼命"
    errors: list[str] = []
    append_g_body_errors(story, errors)
    assert any("回旋镖" in e for e in errors)


def test_g_f_stale_who_ye_bu_not_bare():
    """裸「谁也不」不判 F；双方僵持结构才判。"""
    assert not RE_F_STALE.search("谁也没真走成")
    assert RE_F_STALE.search("谁也不理谁")


def test_g_validate_f_stale_softened_by_warm_tail():
    """末段有暖收时，残余僵持词不硬拦。"""
    story = {
        "punchline_explain": "G类嘴硬心软",
        "dialogue": [
            {"speaker": "灿灿", "line": f"数落升级第{i}句丢人怂"} for i in range(10)
        ]
        + [
            {"speaker": "昭昭", "line": "谁敢动你我拼命！"},
            {"speaker": "灿灿", "line": "你说啥？"},
            {"speaker": "昭昭", "line": "谁也不让谁也行，一起走吧。"},
        ],
    }
    errors: list[str] = []
    append_g_body_errors(story, errors)
    assert not any("威胁僵持" in e for e in errors)
