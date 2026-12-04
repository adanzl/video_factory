"""垫字判定与清理：review / length 共用。"""

from __future__ import annotations


from app.services.daily_story.prompts import DAILY_STORY_BODY_CHARS_MIN
from app.services.daily_story.review import collect_pad_stack_issues
from app.services.gold_story.gold_chat import convert as gc
from app.services.gold_story.gold_chat.pad_stack import (
    sanitize_pad_stack_line,
)
from app.services.gold_story.gold_chat.repair import (
    evaluate_repair_candidate_acceptance,
)
from app.services.gold_story.gold_chat.repair import (
    collect_candidate_repair_errors,
    prepare_candidate_for_acceptance,
)


def test_pad_sanitize_keeps_ganma_word_intact():
    """「你干嘛呀？」只能收掉句尾「呀」，不能把词内的「嘛」剥成「你干？」。"""
    assert sanitize_pad_stack_line("你干嘛呀？") == "你干嘛？"
    assert sanitize_pad_stack_line("你干吗呀！") == "你干吗！"


def test_after_pad_clean_short_chars_still_block():
    short_line = "救场成功。" * 8
    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "昭昭", "line": short_line},
            {"speaker": "灿灿", "line": "行。"},
        ],
    }
    cleaned, errors = prepare_candidate_for_acceptance(story, mom_lines_max=3)
    assert errors
    assert any(str(DAILY_STORY_BODY_CHARS_MIN) in e for e in errors)
    assert not collect_pad_stack_issues(cleaned)


def test_review_and_length_agree_on_statement_pad():
    line = "救场成功好不好呀。"
    story = {"dialogue": [{"speaker": "昭昭", "line": line}]}
    out, changed = gc.patch_sanitize_pad_suffix(story)
    assert changed
    assert "好不好呀" not in out["dialogue"][0]["line"]
    assert not collect_pad_stack_issues(out)


def test_reject_repair_that_drops_valid_body_below_240():
    baseline = {
        "dialogue": [
            {"speaker": "昭昭", "line": "甲" * 120},
            {"speaker": "灿灿", "line": "乙" * 120},
        ],
        "quality": {"structure_score": 80, "score": 80, "cons": []},
    }
    draft = {
        "dialogue": [
            {"speaker": "昭昭", "line": "甲" * 113},
            {"speaker": "灿灿", "line": "乙" * 113},
        ],
        "quality": {"structure_score": 80, "score": 80, "cons": []},
    }

    accepted, reason = evaluate_repair_candidate_acceptance(
        baseline,
        draft,
        row={"id": 102},
        mom_lines_max=2,
    )

    assert accepted is None
    assert "已达标正文压短" in reason


def test_collect_errors_sanitize_then_validate():
    story = {
        "story_type": "N",
        "dialogue": [{"speaker": "昭昭", "line": "救场成功好不好呀。"}],
    }
    errors = collect_candidate_repair_errors(story, mom_lines_max=3)
    assert errors
    assert any(str(DAILY_STORY_BODY_CHARS_MIN) in e for e in errors)


def _filler_dialogue(count: int) -> list[dict[str, str]]:
    """抽象占位对白：只为凑够正文字数，不含任何单篇词。"""
    return [
        {
            "speaker": "昭昭" if i % 2 == 0 else "灿灿",
            "line": f"占位对白第{i}句内容各不相同仅用于凑足正文字数",
        }
        for i in range(count)
    ]


def test_pad_cleanup_runs_when_body_chars_already_meet_floor():
    """字数已达标（≥240）时机械垫字清理仍须执行。

    原实现把该清理挂在 hard_deficit 门控内，字数达标即整段跳过，句尾垫字一路
    带到终检被当成「必须 LLM 定点改」的硬伤，直接打死整轮实跑。
    """
    from app.services.gold_story.gold_chat.length import (
        _stabilize_local_length_candidate,
        dialogue_total_chars,
    )
    from app.services.daily_story.review import collect_pad_stack_issues

    pad_line = "这球我先拿着好不好"
    story = {
        "story_type": "K",
        "dialogue": [
            {"speaker": "灿灿", "line": pad_line},
            *_filler_dialogue(11),
        ],
    }
    # 前提：正文已达标，硬缺口 ≤0 —— 正是原实现提前 return 的场景
    assert dialogue_total_chars(story) >= DAILY_STORY_BODY_CHARS_MIN
    assert collect_pad_stack_issues(story), "前提：该句确实被判为垫字"

    out, changed = _stabilize_local_length_candidate(
        story,
        structure_type="K",
        mechanism="M12",
    )
    assert changed
    assert all("好不好" not in row["line"] for row in out["dialogue"])
    assert not collect_pad_stack_issues(out), "清理后不应再报垫字硬伤"
