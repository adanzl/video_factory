"""日常故事角色入画（发言 ∪ 台词在场）校验。"""

from __future__ import annotations

from app.services.daily_story.speaker import (
    allowed_cast_from_dialogue,
    annotate_sticky_stage_speakers,
    collect_speaker_leak_issues,
    leaked_speaker_names_in_text,
    mom_should_stay_offscreen,
    scrub_offscreen_doorway_cues,
    speakers_from_dialogue,
)


def test_speakers_and_leak_detection():
    allowed = speakers_from_dialogue(
        [{"speaker": "昭昭", "text": "a"}, {"speaker": "灿灿", "text": "b"}]
    )
    assert allowed == {"昭昭", "灿灿"}
    assert leaked_speaker_names_in_text("妈妈站在中间，昭昭举手。", allowed) == [
        "妈妈",
    ]
    assert leaked_speaker_names_in_text("昭昭与灿灿对峙。", allowed) == []


def test_sticky_stage_keeps_mom_after_she_appears():
    from app.services.daily_story.speaker import annotate_sticky_stage_speakers

    segments = [
        {
            "segment_index": 1,
            "dialogue": [
                {"speaker": "妈妈", "text": "青菜不能挑食"},
                {"speaker": "昭昭", "text": "那你碗边呢"},
            ],
        },
        {
            "segment_index": 2,
            "dialogue": [
                {"speaker": "灿灿", "text": "那是放凉"},
                {"speaker": "昭昭", "text": "堆那么高？"},
            ],
        },
    ]
    annotate_sticky_stage_speakers(
        segments,
        setting="客厅餐桌前，妈妈正夹青菜给昭昭，自己碗边堆了一小堆菜叶。",
    )
    assert segments[0]["speakers"] == ["昭昭", "灿灿", "妈妈"]
    assert segments[1]["speakers"] == ["昭昭", "灿灿", "妈妈"]


def test_scrub_offscreen_doorway_cues_when_mom_absent():
    """妈妈未入画时，「瞟/盯门口」须去掉，避免暗示第三人。"""
    raw = (
        "灿灿蹲在沙发边，右手举拖鞋，眼睛瞟向厨房门口，身体僵住。"
        "昭昭捂嘴指向拖鞋。"
    )
    out = scrub_offscreen_doorway_cues(raw, allowed={"昭昭", "灿灿"})
    assert "瞟向" not in out
    assert "空无无人" not in out
    assert "身体僵住" in out
    # 妈妈已入画则保留盯门口（可画妈妈站门口）
    keep = scrub_offscreen_doorway_cues(raw, allowed={"昭昭", "灿灿", "妈妈"})
    assert "眼睛瞟向厨房门口" in keep


def test_mom_return_arrived_keeps_onstage():
    """「妈妈回来了」（已到场）与「爸妈回来了」仍是入画。"""
    dialogue = [{"speaker": "灿灿", "text": "门开了，爸妈回来了！"}]
    assert "妈妈" in allowed_cast_from_dialogue(dialogue)
    assert mom_should_stay_offscreen(dialogue) is False


def test_collect_issues_ignores_wrap_prefix_speaker_names():
    segments = [
        {
            "segment_index": 1,
            "dialogue": [{"speaker": "妈妈", "text": "行了"}],
            "image_prompt": (
                "基于参考图调整人物动作，保留昭昭：7岁男孩；灿灿：10岁女孩的基本外貌特征。"
                "儿童情绪涂鸦风格，彩铅和蜡笔混合笔触，用力不均的线条，"
                "主观夸张变形，高饱和色彩，涂色出界，"
                "橡皮擦拭痕迹，手工感，孩子气的构图。"
                "客厅里妈妈双手前伸示意停止，面色严肃。"
            ),
        }
    ]
    issues = collect_speaker_leak_issues(segments, check_visual_brief=False)
    assert issues == []


import pytest


@pytest.mark.parametrize("line", [
    "姐姐，帮我拿一下。", "灿灿姐姐，来看看。", "邻居家的姐姐来了。",
    "昭昭的姐姐在门外。", "她说过‘姐姐’，我记住了。",
    "他刚叫你“昭昭姐姐”，我都笑了。",
])
def test_character_address_errors_preserve_valid_and_third_party(line):
    from app.services.daily_story.speaker import collect_character_address_errors
    assert collect_character_address_errors([{"speaker": "昭昭", "line": line}]) == []
