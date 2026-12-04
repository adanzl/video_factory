"""金故事 H4a 机审测试。"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.services.gold_story.collect import review


def test_rule_audit_passes_parent_child_fun():
    """孩子与家长趣味冲突可过，不因缺姐弟互怼词卡掉。"""
    ok, reasons = review.run_rule_audit(
        title="抽签吃饭的机灵鬼",
        story_raw=(
            "妈妈和妹妹灿灿在餐桌前玩抽签游戏，抽到几口就吃几口。"
            "灿灿对抽到的签不满意非要重抽，妈妈笑着纵容。"
            "灿灿逞强吃辣面被辣得大汗，最后把剩食推给妈妈借口胃小，"
            "妈妈看穿心思笑着让她去洗碗。"
        )
        * 2,
        conflict_core="灿灿抽签耍赖猛吃，最后推食被妈妈回敬洗碗",
        transcript="灿灿：重抽！\n妈妈：洗碗去",
        speaker_map_note="灿灿对应灿灿，妈妈对应妈妈",
        dialogue_seed=[
            {"speaker": "灿灿", "intent": "耍赖重抽"},
            {"speaker": "灿灿", "intent": "逞强吃辣"},
            {"speaker": "灿灿", "intent": "推食借口胃小"},
            {"speaker": "妈妈", "intent": "回敬洗碗"},
        ],
        beat=["抽签", "逞强", "推食", "洗碗"],
    )
    assert ok is True
    assert reasons == []


def test_audit_transport_or_invalid_response_is_not_content_rejection(monkeypatch):
    import pytest
    from app.config import Config
    monkeypatch.setattr(review, "run_rule_audit", lambda **k: (True, []))
    def invalid(**k): raise ValueError("LLM returned invalid JSON")
    monkeypatch.setattr(review.llm_steps, "audit_story_fit", invalid)
    with pytest.raises(ValueError, match="invalid JSON"):
        review.audit_story(title="姐弟日常", story_raw="姐弟抢遥控器。" * 20,
                           conflict_core="争抢", config=Config())


def test_disabled_fit_scoring_still_runs_age_audit_on_untrimmed_source(monkeypatch):
    from app.config import Config
    cfg = Config()
    cfg.gold_story_audit_enabled = False
    original = "姐弟日常" * 150 + "成年身份事件在最后"
    monkeypatch.setattr(review.llm_steps, "trim_story_raw", lambda *a, **k: pytest.fail("审核不得悄悄改写摘要"))
    monkeypatch.setattr(review, "run_rule_audit", lambda **_kw: (True, []))
    def check(**kwargs):
        assert kwargs["age_only"] is True
        assert kwargs["story_raw"] == original
        assert kwargs["scene_contract"] == {"note": "真实契约"}
        return {"pass": False, "mapped_roles_age_compatible": False,
                "reject_reasons": ["mapped_roles_age_incompatible"]}
    monkeypatch.setattr(review.llm_steps, "audit_story_fit", check)
    result = review.audit_story(title="家庭日常", story_raw=original, conflict_core="冲突",
                                h3a={"note": "真实契约"}, config=cfg)
    assert result["pass"] is False and result["stage"] == "age"
    assert result["llm"]["mapped_roles_age_compatible"] is False
