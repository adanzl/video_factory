"""K 类家长看戏 validate 与质检注册。"""

from __future__ import annotations

from app.services.daily_story.story_types.k.validate import append_k_body_errors


def _k_stalemate_story() -> dict:
    return {
        "story_type": "K",
        "k_close_mode": "K_A_PARENT_FAIL_STALEMATE",
        "theme": "越劝越哭",
        "setting": "客厅，姐弟扭在一起，妈妈站在门口",
        "conflict_core": "姐弟互骂升级，妈妈越劝越凶",
        "punchline_explain": (
            "K类家长看戏，姐弟互骂升级，妈妈叹气劝失败，"
            "最后僵持不和好。"
        ),
        "discovery_opening": [
            {"speaker": "灿灿", "line": "你干嘛抢我遥控器！"},
            {"speaker": "昭昭", "line": "你才抢！你滚！"},
        ],
        "dialogue": [
            {"speaker": "灿灿", "line": "你干嘛抢我遥控器！"},
            {"speaker": "昭昭", "line": "你才抢！你滚！"},
            {"speaker": "灿灿", "line": "你骂谁呢！我打你了！"},
            {"speaker": "昭昭", "line": "来啊！谁怕谁！"},
            {"speaker": "灿灿", "line": "讨厌！你推我！"},
            {"speaker": "昭昭", "line": "你还推！呜呜呜！"},
            {"speaker": "妈妈", "line": "别打了！你们别吵了！"},
            {"speaker": "昭昭", "line": "疼！快松手啊！"},
            {"speaker": "灿灿", "line": "你管不着！"},
            {"speaker": "妈妈", "line": "唉，我管不了你们了。"},
            {"speaker": "灿灿", "line": "就不理你！"},
            {"speaker": "昭昭", "line": "我也不和好！"},
            {"speaker": "灿灿", "line": "僵持就僵持，谁怕谁！"},
            {"speaker": "昭昭", "line": "哼，别理你！"},
        ],
    }


def test_k_validate_passes_stalemate_shape():
    story = _k_stalemate_story()
    errors: list[str] = []
    append_k_body_errors(story, errors)
    assert errors == []


def test_k_explicit_unknown_is_rejected_but_legacy_empty_passes():
    """显式 K_UNKNOWN（解析器跑过没定轨）须硬拒；历史字段缺失仍走旧兜底。"""
    from app.services.daily_story.story_types.k.close_mode import (
        k_close_mode_is_explicit_unknown,
    )
    from app.services.daily_story.story_types.k.validate import append_k_body_errors

    # 1) 历史稿：字段从未落盘（legacy_empty / absent）→ 不因"缺失"阻断
    legacy = _k_stalemate_story()
    legacy["k_close_mode"] = ""
    errors: list[str] = []
    append_k_body_errors(legacy, errors)
    assert not [e for e in errors if "K_UNKNOWN" in e]
    assert k_close_mode_is_explicit_unknown(legacy) is False

    absent = _k_stalemate_story()
    absent.pop("k_close_mode")
    assert k_close_mode_is_explicit_unknown(absent) is False
    errors_absent: list[str] = []
    append_k_body_errors(absent, errors_absent)
    assert not [e for e in errors_absent if "K_UNKNOWN" in e]

    # 2) 新稿：显式 K_UNKNOWN = 未定轨非法状态 → 必须拒
    explicit = _k_stalemate_story()
    explicit["k_close_mode"] = "K_UNKNOWN"
    assert k_close_mode_is_explicit_unknown(explicit) is True
    errors2: list[str] = []
    append_k_body_errors(explicit, errors2)
    assert any("K_UNKNOWN" in e for e in errors2)

    # 3) 嵌套在 scene_contract 里的显式 K_UNKNOWN 同样拒
    nested = _k_stalemate_story()
    nested["k_close_mode"] = ""
    nested["scene_contract"] = {"k_close_mode": "K_UNKNOWN"}
    assert k_close_mode_is_explicit_unknown(nested) is True
    errors3: list[str] = []
    append_k_body_errors(nested, errors3)
    assert any("K_UNKNOWN" in e for e in errors3)
    # 但嵌套只是缺失（空串）时仍算历史稿
    nested_empty = _k_stalemate_story()
    nested_empty["k_close_mode"] = ""
    nested_empty["scene_contract"] = {"k_close_mode": ""}
    assert k_close_mode_is_explicit_unknown(nested_empty) is False


def test_k_quality_scores_stalemate_story():
    from app.services.daily_story.quality import score_daily_story

    story = _k_stalemate_story()
    q = score_daily_story(story, theme="越劝越哭")
    assert q["structure_score"] >= 70, q
    assert "C开场说话人" not in "".join(q["reasons"])
    assert "C规则轮次升级" not in "".join(q["reasons"])
    assert "收束形态未落位" not in "".join(q["reasons"])
    assert "笑点解析缺类型" not in q["reasons"]


def _k_b_beat_chain() -> list[dict[str, str]]:
    return [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：挡回告状不评理"},
        {"beat": 2, "speaker": "灿灿", "intent": "互打：和昭昭扭打升级"},
        {"beat": 3, "speaker": "昭昭", "intent": "告状：喊妈妈评理被规矩挡回"},
        {"beat": 4, "speaker": "灿灿", "intent": "旁观：妈妈继续吃饭不介入"},
        {"beat": 5, "speaker": "昭昭", "intent": "自行收场：隔一会儿邀约一起玩"},
        {"beat": 6, "speaker": "妈妈", "intent": "旁观总结：对第三方说不掺和就对了"},
    ]


def _k_b_dialogue_ok() -> list[dict[str, str]]:
    lines = [
        ("灿灿", "你干嘛抢我枕头！"),
        ("昭昭", "你才抢！推你！"),
        ("灿灿", "讨厌！来啊！"),
        ("昭昭", "妈！他先动手，你评评理！"),
        ("妈妈", "不评理，规矩写墙上呢。"),
        ("灿灿", "哼，那我自己打！"),
        ("昭昭", "来就来，谁怕谁！"),
        ("灿灿", "你还推！枕头飞一地！"),
        ("昭昭", "你还抓我！"),
        ("灿灿", "妈妈也不管！"),
        ("昭昭", "……灿灿，还玩不玩？"),
        ("灿灿", "玩！等我换鞋！"),
        ("昭昭", "行，一起走。"),
        ("妈妈", "不掺和就对了……嗯，让他们自己弄去吧。"),
    ]
    return [{"speaker": sp, "line": ln} for sp, ln in lines]


def test_k_close_mode_persists_through_export(tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.gold_chat.export import export_gold_chat_files

    monkeypatch.setattr(
        "app.services.gold_story.gold_chat.export.gold_chat_export_dir",
        lambda _cfg=None: tmp_path,
    )
    row = {
        "id": 0,
        "source_id": "BV_TEST_K_MODE",
        "title": "测试",
        "mechanism": "M12",
        "structure_type": "K",
        "payload": {
            "k_close_mode": "K_B_CHILD_SELF_RESOLVE",
            "scene_contract": {
                "k_close_mode": "K_B_CHILD_SELF_RESOLVE",
                "beat_chain": _k_b_beat_chain(),
            },
        },
    }
    chat = {
        "scene_title": "测试",
        "story_type": "K",
        "k_close_mode": "K_B_CHILD_SELF_RESOLVE",
        "dialogue": _k_b_dialogue_ok(),
    }
    paths = export_gold_chat_files(
        source_id="BV_TEST_K_MODE",
        row=row,
        chat=chat,
        config=Config(),
    )
    import json

    data = json.loads((tmp_path / "BV_TEST_K_MODE.json").read_text(encoding="utf-8"))
    assert data.get("k_close_mode") == "K_B_CHILD_SELF_RESOLVE"
    assert data["daily_story"]["k_close_mode"] == "K_B_CHILD_SELF_RESOLVE"
    assert paths["json"]


def test_finalize_pre_export_kb_preserves_tail():
    """P1：导出前 _k_pin_close 不得把 K-B 尾改成劝失败/僵持。"""
    from app.services.gold_story.gold_chat.finalize import _finalize_k_pre_export

    chat = {
        "story_type": "K",
        "k_close_mode": "K_B_CHILD_SELF_RESOLVE",
        "scene_title": "测试",
        "dialogue": _k_b_dialogue_ok(),
    }
    row = {"title": "测试", "mechanism": "M12", "structure_type": "K"}

    def attach(ch, _row):
        return ch

    def gate(_ch):
        return 75

    out, _ = _finalize_k_pre_export(
        chat,
        row,
        mechanism="M12",
        attach_score=attach,
        gate_score=gate,
    )
    tail = "".join(d["line"] for d in out["dialogue"][-4:])
    assert "一起走" in tail or "还玩" in tail
    assert "不掺和" in tail
    assert "快分开" not in tail
    assert "管不了" not in tail
    assert "不理就不理" not in tail


def test_structure_hint_kb_no_stalemate_contradiction():
    from app.services.gold_story.gold_chat.type_bridge import structure_type_hint

    hint = structure_type_hint(
        structure_type="K",
        mechanism="M12",
        k_close_mode="K_B_CHILD_SELF_RESOLVE",
    )
    assert "孩子自行恢复互动" in hint
    assert "收束须僵持不和好" not in hint
    assert "大人躲/叹/劝失败" not in hint or "禁止" in hint


# K-B 家长立场回归集（专家裁决：词表只做高精度预筛，抽象行为立场才是判据）。
# 正/负例只断言不变量，不绑定任何单篇剧情字面。
_KB_PARENT_STANCE_PASS_CASES = [
    "我不喊了，你们自己玩",
    "我当没看见",
    "我不裁判，谁对谁错你们自己说",
    "我吃瓜，别问我",
    "我退出，别找我",
    "别推了，我拉架",
    "你们俩自己看着办",
]

_KB_PARENT_STANCE_FAIL_CASES = [
    "灿灿你不对，道歉",
    "昭昭你赢了",
    "我也来推",
    "看我不收拾你",
]


def _k_b_dialogue_with_parent_line(parent_line: str) -> list[dict[str, str]]:
    dialogue = [
        dict(item)
        for item in _k_b_dialogue_ok()
        if item["speaker"] not in ("妈妈", "爸爸")
    ]
    dialogue.insert(4, {"speaker": "妈妈", "line": parent_line})
    return dialogue


def _k_b_parent_body_errors(parent_line: str) -> list[str]:
    story = {
        "story_type": "K",
        "k_close_mode": "K_B_CHILD_SELF_RESOLVE",
        "punchline_explain": "K类：孩子自行恢复互动",
        "dialogue": _k_b_dialogue_with_parent_line(parent_line),
    }
    errors: list[str] = []
    append_k_body_errors(story, errors)
    return errors


def test_k_b_parent_adjudication_stance_still_rejected():
    for parent_line in _KB_PARENT_STANCE_FAIL_CASES:
        errors = _k_b_parent_body_errors(parent_line)
        assert any("正文须有家长挡回" in e for e in errors), parent_line
