"""I 类问倒收束 validate 与质检注册。"""

from __future__ import annotations


from app.services.daily_story.story_types import (
    append_type_body_validation_errors,
    parse_story_type_code,
    type_body_validation_enabled,
)


def test_i_ground_quote_frames_removes_unsupported_parent_quote():
    from app.services.daily_story.story_types.i.patch import (
        patch_i_ground_quote_frames,
    )

    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "吃个早餐都把衣服弄脏，傻不傻啊！"},
            {
                "speaker": "昭昭",
                "line": "你说我是不小心的，那不小心就是傻吗？",
            },
            {"speaker": "昭昭", "line": "你上次也这么说我，光骂我傻。"},
        ]
    }
    notes = patch_i_ground_quote_frames(story)
    assert notes
    assert story["dialogue"][1]["line"].startswith("我是不小心的")
    assert story["dialogue"][2]["line"].startswith("你刚才也这么说我")


def test_i_body_validate_gated_when_not_quality_ready():
    story = {
        "story_type": "I",
        "punchline_explain": "I类问倒收束",
        "dialogue": [{"speaker": "灿灿", "line": f"我爱学习你爱吗{i}"} for i in range(10)],
    }
    assert not type_body_validation_enabled("I")
    errors: list[str] = []
    append_type_body_validation_errors(story, errors)
    assert not any("I类" in e for e in errors)


def test_parse_i_from_story_type():
    assert parse_story_type_code(story_type="I", punchline="C类：旧稿") == "I"


def test_collect_narration_meta_flags_yizhaozhidi():
    from app.services.gold_story.gold_chat.convert import (
        collect_gold_chat_polish_issues,
    )
    from app.services.daily_story.review import collect_wording_issues

    story = {
        "story_type": "I",
        "dialogue": [
            {"speaker": "灿灿", "line": "我爱学习，你爱吗？"},
            {"speaker": "昭昭", "line": "我……我也爱吧。"},
            {"speaker": "灿灿", "line": "哼，一招制敌！你服不服？"},
        ],
    }
    wording = collect_wording_issues(story, type_code="I")
    polish = collect_gold_chat_polish_issues(story)
    assert any(it["kind"] == "旁白腔" for it in wording)
    assert any(it["kind"] == "旁白腔" for it in polish)
    assert wording[0]["lines"] == [3]
    assert "一招制敌" in wording[0]["desc"]


def test_i_patch_preserves_speechless_after_soul_vs_dedupe():
    """去重不得把拷问后语塞短句改回嘴硬争锋。"""
    from app.services.daily_story.story_types.i.patch import patch_i_body

    story = {
        "story_type": "I",
        "conflict_core": "昭昭到处宣扬灿灿数学58分，妈妈责备昭昭戳灿灿痛处",
        "punchline_explain": "I类问倒收束",
        "dialogue": [
            {"speaker": "昭昭", "line": "灿灿数学考了58分，我见人就说！"},
            {"speaker": "灿灿", "line": "你到处说我58分，同学都笑我！"},
            {"speaker": "昭昭", "line": "我……我一时接不上，反正我没错！"},
            {"speaker": "灿灿", "line": "你拿我分数当笑话讲，也太过分！"},
            {"speaker": "昭昭", "line": "跟我有啥关系，又不是我考的！"},
            {"speaker": "灿灿", "line": "你到处说还有理了？别再嚷！"},
            {"speaker": "昭昭", "line": "高分就该谢我，低分就怪分数！"},
            {"speaker": "灿灿", "line": "你再宣传一次，我跟妈妈告状！"},
            {"speaker": "妈妈", "line": "换你被到处说低分，你乐意吗？"},
            {"speaker": "昭昭", "line": "事实摆那儿，我宣传怎么了！"},
            {"speaker": "妈妈", "line": "不乐意就别乱说别人！"},
        ],
    }
    notes = patch_i_body(story)
    assert notes
    dlg = story["dialogue"]
    lines = [(d["speaker"], d["line"]) for d in dlg]
    soul = next(i for i, (s, l) in enumerate(lines) if s == "妈妈" and "乐意吗" in l)
    assert soul >= 0
    assert soul + 1 < len(lines)
    assert lines[soul + 1][0] == "昭昭"
    assert "我……" in lines[soul + 1][1]
    assert "事实摆" not in lines[soul + 1][1]
    assert lines[-1][0] == "妈妈"
    assert "嘴硬" in lines[-1][1]
    # 拷问前不应再留伪语塞
    for sp, ln in lines[:soul]:
        if sp == "昭昭":
            assert "接不上" not in ln
            assert not (ln.startswith("我……") and "反正" in ln)


def test_ground_opening_quote_assertion_turns_rhetorical_repeat_into_claim():
    from app.services.daily_story.story_types.i.patch import (
        patch_i_ground_opening_quote_assertion,
    )

    story = {
        "gold_beat_chain": [
            {
                "beat": 1,
                "speaker": "妈妈",
                "intent": "大声骂昭昭弄脏衣服，并说“傻”",
            },
            {"beat": 2, "speaker": "昭昭", "intent": "反问为什么骂自己"},
        ],
        "dialogue": [
            {"speaker": "妈妈", "line": "你看你，衣服弄成这样，傻不傻啊！"},
            {"speaker": "昭昭", "line": "你为什么要骂我？"},
        ],
    }
    notes = patch_i_ground_opening_quote_assertion(story)
    assert notes
    assert "你可真傻" in story["dialogue"][0]["line"]
    assert "傻不傻" not in story["dialogue"][0]["line"]
    assert patch_i_ground_opening_quote_assertion(story) == []
