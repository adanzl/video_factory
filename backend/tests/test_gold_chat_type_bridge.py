"""gold_chat 类型流水线桥接测试。"""

from __future__ import annotations


from app.services.gold_story.gold_chat.type_bridge import (
    apply_type_body_pipeline,
)


def test_apply_gold_chat_body_pipeline_via_story_types():
    from app.services.daily_story.story_types import (
        apply_gold_chat_body_pipeline,
        apply_gold_chat_type_patch,
        gold_chat_type_revision_hint,
    )

    chat = {
        "dialogue": [
            {"speaker": "昭昭", "line": "我先说一句。"},
            {"speaker": "灿灿", "line": "我说了算呀。"},
        ],
        "setting": "家里客厅",
    }
    patched, notes = apply_gold_chat_body_pipeline(
        chat, structure_type="C"
    )
    assert patched.get("story_type") == "C"
    assert isinstance(notes, list)
    typed, _ = apply_gold_chat_type_patch(chat, structure_type="J")
    assert typed.get("story_type") == "J"
    hint = gold_chat_type_revision_hint("J")
    assert "冲突升级" in hint or "收束修订" in hint or hint == ""

    a_brush = gold_chat_type_revision_hint("A", theme="姐姐嫌弟弟刷牙太快")
    assert "先溅脸" not in a_brush
    assert "再丢检查不算吃" not in a_brush
    assert "依据本场留下的可见证据" in a_brush
    a_fruit = gold_chat_type_revision_hint(
        "A", theme="姐姐教弟弟洗水果，自己却没洗干净"
    )
    assert "先溅脸" not in a_fruit
    assert "再丢检查不算吃" not in a_fruit
    a_phone = gold_chat_type_revision_hint(
        "A", theme="姐姐不许弟弟偷拿手机，自己却偷偷拿来玩"
    )
    assert "先溅脸" not in a_phone
    assert "再丢检查不算吃" not in a_phone
    assert "依据本场留下的可见证据" in a_phone
    a_steal = gold_chat_type_revision_hint("A", theme="不许饭前偷吃自己却先捏")
    assert "先溅脸" not in a_steal
    assert "再丢检查不算吃" not in a_steal
    assert "依据本场留下的可见证据" in a_steal

    d_water = gold_chat_type_revision_hint("D", theme="浇花别浇太多水")
    assert "上手来解了" not in d_water
    assert "赶紧解开" not in d_water
    d_knot = gold_chat_type_revision_hint("D", theme="姐姐让弟弟把鞋带系紧")
    assert "上手来解了" in d_knot


def test_apply_type_body_pipeline_sets_story_type():
    chat = {
        "story_type": "C",
        "dialogue": [
            {"speaker": "灿灿", "line": "这是我的肉，我先拿到的。"},
            {"speaker": "昭昭", "line": "我也想吃一块嘛。"},
        ],
    }
    patched, notes = apply_type_body_pipeline(chat, structure_type="C")
    assert patched.get("story_type") == "C"
    assert isinstance(notes, list)


def test_validate_gold_chat_rejects_narration_line():
    from app.services.gold_story.gold_chat.convert import validate_gold_chat

    story = {
        "scene_title": "公平的陷阱",
        "setting": "客厅",
        "key": "公平陷阱",
        "conflict_core": "牛奶公平反转",
        "punchline_explain": "C类：退让揭穿偏心",
        "dialogue": [
            {"speaker": "灿灿" if i % 2 == 0 else "昭昭", "line": f"对白测试句{i}，够长。"}
            for i in range(12)
        ],
    }
    story["dialogue"][2] = {
        "speaker": "灿灿",
        "line": "松手，把牛奶推向灿灿。",
    }
    try:
        validate_gold_chat(story)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "narration_not_speech" in str(exc)
