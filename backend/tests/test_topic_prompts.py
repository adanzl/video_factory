"""选题 prompt 拼装测试。"""

from app.services.topic.catalog import CATEGORY_SCIENCE
from app.services.topic.prompts.builder import (
    build_topic_optimize_user_prompt,
)
from app.services.topic.prompts.common import FORBIDDEN_FAQ_TITLE_RULE
from app.services.topic.text import conversational_rewrite_example


def test_optimize_user_prompt_incomplete_conversational_requires_rebuttal():
    title = "日本地震预警靠钱堆？"
    user = build_topic_optimize_user_prompt(
        title=title,
        category=CATEGORY_SCIENCE,
        template="误区反问式",
    )
    assert "认知+反转" in user
    example = conversational_rewrite_example(title)
    assert example in user
    assert "够你跑路" not in example
    assert "地震波" in example or "砸钱" in example


def test_hook_curiosity_adjustment_penalizes_preachy_hook():
    from app.services.topic.scorers.base import hook_curiosity_adjustment

    bland = hook_curiosity_adjustment("委内瑞拉地震时别小看它，足够你冲出楼外")
    curious = hook_curiosity_adjustment("委内瑞拉 7 级强震前，告警响起时震波还在半路")
    assert bland < curious


def test_conversational_rewrite_example_money_vs_duration():
    money = conversational_rewrite_example("日本地震预警靠钱堆？")
    duration = conversational_rewrite_example("地震预警只有几十秒")
    assert "够你跑路" not in money
    assert "地震波" in money or "砸钱" in money
    assert "够你跑路" in duration or "够躲" in duration
