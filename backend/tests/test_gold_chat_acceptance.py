"""gold_chat 终验：称谓、本地重复、展示标签。"""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _legacy_repairs_by_default(monkeypatch):
    """既有修稿用例验证整篇补丁；逐拍用例显式启用或删除变量。"""
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")

from app.services.daily_story.quality import (
    find_story_duplicate_matches,
    stamp_story_review_binding,
    story_production_eligibility,
)
from app.services.daily_story.review import (
    ExportSemanticReviewResult,
    collect_export_blocking_local_issues,
    filter_llm_export_blocking_issues,
    parse_review_issues,
    run_export_semantic_review,
)
from app.services.daily_story.prompts import (
    DAILY_STORY_BODY_CHARS_MIN,
    dialogue_total_chars,
)
from app.services.gold_story.gold_chat.finalize import (
    GoldChatAcceptanceBlocked,
    GoldChatAcceptanceIncomplete,
    GoldChatSemanticBlocked,
    GoldChatValidationRepairableError,
    _is_export_repairable,
    run_gold_chat_final_acceptance,
    run_gold_chat_final_acceptance_with_semantic_repair,
)


def _story(dialogue: list[dict[str, str]]) -> dict:
    return {"dialogue": dialogue, "quality": {"structure_score": 76, "score": 76}}


_MOM_ZHAO_MOM_OPENING_BEAT = [
    {"beat": 1, "speaker": "妈妈", "intent": "责备：作业还没写"},
    {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    {"beat": 3, "speaker": "妈妈", "intent": "愣住：接不住离谱话"},
]


def test_export_repairable_includes_opening_causality_validation_error():
    exc = GoldChatValidationRepairableError(
        "opening_causality:缺 beat=1 责备：作业还没写；对白以 beat=2 起跳",
    )
    assert _is_export_repairable(exc)


def test_near_duplicate_blocks_export():
    a = "你先把作业写完再说。"
    dlg = [
        {"speaker": "昭昭", "line": a},
        {"speaker": "灿灿", "line": "哼，我才不要。"},
        {"speaker": "昭昭", "line": a.replace("。", "！")},
    ]
    block = collect_export_blocking_local_issues(_story(dlg))
    assert any(it["kind"] == "重复" for it in block)


@patch("app.services.daily_story.review.run_export_semantic_review")
def test_final_acceptance_invalid_evidence_incomplete_not_pass(mock_review):
    mock_review.return_value = ExportSemanticReviewResult(
        completed=True,
        issues=[
            {
                "lines": [1],
                "kind": "语病",
                "desc": "读不通",
                "fix": "改",
                "evidence": [{"line": 1, "quote": "伪造片段"}],
            },
        ],
    )
    chat = _story(
        [{"speaker": "昭昭", "line": "姐姐，我把你的发卡藏进饼干了。"}],
    )
    row = {"title": "藏发卡"}
    with pytest.raises(GoldChatAcceptanceIncomplete) as exc:
        run_gold_chat_final_acceptance(chat, row, sid="BV_TEST")
    assert "审核证据无效" in str(exc.value)
    assert chat.get("quality", {}).get("semantic_pass") is not True


def test_export_parse_keeps_three_written_issues():
    raw = {
        "issues": [
            {
                "lines": [1],
                "kind": "书面",
                "desc": "措辞偏书面甲",
                "fix": "改",
            },
            {
                "lines": [2],
                "kind": "书面",
                "desc": "措辞偏书面乙",
                "fix": "改",
            },
            {
                "lines": [3],
                "kind": "书面",
                "desc": "措辞偏书面丙",
                "fix": "改",
            },
        ],
    }
    story = _story(
        [
            {"speaker": "昭昭", "line": "a"},
            {"speaker": "灿灿", "line": "b"},
            {"speaker": "昭昭", "line": "c"},
        ],
    )
    normal = parse_review_issues(raw, line_count=3, for_export=False)
    export = parse_review_issues(raw, line_count=3, for_export=True)
    assert len(normal) == 2
    assert len(export) == 3


def test_export_review_bad_issue_entry_incomplete(monkeypatch):
    from app.services.llm import llm_mgr as llm_mgr_mod

    class _FakeClient:
        def __init__(self, payload):
            self._payload = payload

        def _chat_json(self, *_a, **_k):
            return self._payload, None

    story = _story([{"speaker": "昭昭", "line": "姐姐好。"}])
    monkeypatch.setattr(
        llm_mgr_mod,
        "_get_client",
        lambda: _FakeClient(
            {
                "issues": [
                    {
                        "lines": [99],
                        "kind": "矛盾",
                        "desc": "越界",
                    },
                ],
            },
        ),
    )
    assert run_export_semantic_review("主题", story).completed is False


def test_export_review_invalid_shape_incomplete(monkeypatch):
    from app.services.llm import llm_mgr as llm_mgr_mod

    class _FakeClient:
        def _chat_json(self, *_a, **_k):
            return {"issues": "invalid"}, None

    monkeypatch.setattr(llm_mgr_mod, "_get_client", lambda: _FakeClient())
    res = run_export_semantic_review("主题", _story([]))
    assert res.completed is False


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_semantic_repair_passes_after_one_revision(mock_acceptance):
    calls = {"n": 0}

    def acceptance_side_effect(chat, _row, *, sid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise GoldChatAcceptanceBlocked(
                "终检语义硬伤：第[3, 4]句·错位：指代不一致",
            )
        return chat

    mock_acceptance.side_effect = acceptance_side_effect
    prompts: list[str] = []
    chat = _story(
        [
            {"speaker": "昭昭", "line": "姐姐，我来啦。"},
            {"speaker": "灿灿", "line": "别闹。"},
        ],
    )
    row = {"title": "测试", "structure_type": "N"}

    def fake_fix(_chat, fb, **_kw):
        prompts.append(fb)
        return dict(_chat)

    out, struct = run_gold_chat_final_acceptance_with_semantic_repair(
        chat,
        row,
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=1,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=lambda _c: None,
        max_repairs=2,
    )
    assert out is chat or isinstance(out, dict)
    assert struct == 80
    assert calls["n"] == 2
    assert len(prompts) == 1
    assert "错位" in prompts[0]
    assert "不得换 speaker" in prompts[0]
    assert "未点名行只作只读上下文" in prompts[0]


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_semantic_repair_freezes_non_targets_and_speakers(mock_acceptance):
    issue = {
        "lines": [2],
        "kind": "接不上",
        "desc": "第2句没有接住第1句问题",
        "fix": "只改第2句，让它直接回应上一句",
    }
    calls = {"n": 0}
    seen: list[dict] = []

    def acceptance_side_effect(candidate, _row, *, sid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise GoldChatSemanticBlocked(
                "终检语义硬伤：第[2]句·接不上：测试",
                issues=[issue],
            )
        seen.append(candidate)
        return candidate

    mock_acceptance.side_effect = acceptance_side_effect
    original_dialogue = [
        {"speaker": "灿灿", "line": "你今天带伞了吗？"},
        {"speaker": "昭昭", "line": "我早餐吃了鸡蛋。"},
        {"speaker": "灿灿", "line": "那我们快走吧。"},
    ]
    chat = _story(original_dialogue)
    prompts: list[str] = []

    def fake_fix(_chat, feedback, **_kw):
        prompts.append(feedback)
        return {
            **_chat,
            "dialogue": [
                {"speaker": "妈妈", "line": "第一句被模型顺手改坏了。"},
                {"speaker": "昭昭", "line": "带了，我放在书包侧袋里。"},
                {"speaker": "昭昭", "line": "第三句也被模型顺手改坏了。"},
            ],
        }

    result, score = run_gold_chat_final_acceptance_with_semantic_repair(
        chat,
        {"title": "测试", "structure_type": "N"},
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=1,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=lambda _c: None,
        max_repairs=2,
    )

    assert score == 80
    assert seen
    assert result["dialogue"] == [
        original_dialogue[0],
        {"speaker": "昭昭", "line": "带了，我放在书包侧袋里。"},
        original_dialogue[2],
    ]
    assert "只允许改第2句" in prompts[0]
    assert "只读邻句" in prompts[0]
    assert "第1句 灿灿：你今天带伞了吗？" in prompts[0]
    assert "第3句 灿灿：那我们快走吧。" in prompts[0]


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_semantic_incomplete_does_not_trigger_repair(mock_acceptance):
    mock_acceptance.side_effect = GoldChatAcceptanceIncomplete("timeout")
    fix_calls: list[int] = []

    def fake_fix(chat, _fb, **_kw):
        fix_calls.append(1)
        return dict(chat)

    chat = _story([{"speaker": "昭昭", "line": "姐姐，我来啦。"}])
    row = {"title": "测试"}
    with pytest.raises(GoldChatAcceptanceIncomplete):
        run_gold_chat_final_acceptance_with_semantic_repair(
            chat,
            row,
            sid="BV_TEST",
            st_final="N",
            banned=[],
            mom_max=1,
            source_type="field",
            attach_score=lambda c, _r: c,
            gate_score=lambda _c: 80,
            normalize_chat=lambda c: c,
            fix_llm=fake_fix,
            validate_chat=lambda _c: None,
        )
    assert fix_calls == []


@pytest.mark.parametrize("recovered", [True, False])
def test_export_review_corrects_invalid_evidence_bounded(monkeypatch, recovered):
    from app.services.llm import llm_mgr

    invalid = {"issues": [{"kind": "语病", "lines": [1], "desc": "语句不通",
                           "evidence": [{"line": 1.9, "quote": "姐姐"}]}]}
    corrected = {"issues": [{"kind": "语病", "lines": [1], "desc": "语句不通",
                             "evidence": [{"line": 1, "quote": "姐姐"}]}]}
    calls = []

    class Client:
        def _chat_json(self, system, user, **kwargs):
            calls.append(user)
            return (corrected if recovered and len(calls) == 2 else invalid), None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    story = _story([{"speaker": "昭昭", "line": "姐姐好。"}])
    result = run_export_semantic_review("测试", story)
    # 证据通道只给一次定向修复（不占 JSON 格式纠正预算）：改好即停；仍不合规即降级。
    assert len(calls) == 2
    assert "issues[0].evidence" in calls[1]
    assert "姐姐好。" in calls[0] and "姐姐好。" in calls[1]
    # 专家裁决：evidence 不可核验不阻断整稿——剔除该条后继续导出
    assert result.completed, "证据不合规应剔除该条并继续，不再整稿失败"
    if recovered:
        assert len(filter_llm_export_blocking_issues(result.issues, story)) == 1
        assert result.downgraded == []
    else:
        assert result.issues == [], "不可核验的条目须被剔除"
        assert [it["kind"] for it in result.downgraded] == ["语病"]


def test_export_review_drops_only_unverifiable_issue(monkeypatch):
    """部分条目证据不可核验时，只剔除该条，其余照常生效。"""
    from app.services.llm import llm_mgr

    payload = {
        "issues": [
            {"kind": "语病", "lines": [1], "desc": "语句不通",
             "evidence": [{"line": 1, "quote": "姐姐好"}]},
            {"kind": "重复", "lines": [2], "desc": "重复",
             "evidence": [{"line": 2.5, "quote": "再说"}]},
        ]
    }

    class Client:
        def _chat_json(self, system, user, **kwargs):
            return payload, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    story = _story([
        {"speaker": "昭昭", "line": "姐姐好。"},
        {"speaker": "灿灿", "line": "你再说。"},
    ])
    result = run_export_semantic_review("测试", story)
    assert result.completed
    assert [it["kind"] for it in result.issues] == ["语病"]
    # 剔除不是静默放过：降级条目须随稿留档供人工抽检
    assert [it["kind"] for it in result.downgraded] == ["重复"]
    assert result.downgraded[0]["downgrade_reason"] == "invalid_evidence"
    assert result.downgraded[0]["weak_verified"] is True


def test_export_review_keeps_high_risk_issue_with_mismatched_quote(monkeypatch):
    """高风险类（事实/称谓）引文对不上：不许降级，仍判审读未完成。"""
    from app.services.llm import llm_mgr

    payload = {
        "issues": [
            {"kind": "矛盾", "lines": [1], "desc": "前后矛盾：孩子先说去过又说没去过",
             "evidence": [{"line": 1, "quote": "原文里没有的句子"}]},
        ]
    }

    class Client:
        def _chat_json(self, system, user, **kwargs):
            return payload, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    story = _story([{"speaker": "昭昭", "line": "姐姐好。"}])
    result = run_export_semantic_review("测试", story)
    assert not result.completed
    assert result.downgraded == []


def test_export_review_reports_actual_keys_for_unknown_shape(monkeypatch):
    """真无法识别时必须判未完成，并在错误里给出实际键名便于定位。"""
    from app.services.llm import llm_mgr

    class Client:
        def _chat_json(self, system, user, **kwargs):
            return {"verdict": "pass", "notes": []}, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    story = _story([{"speaker": "昭昭", "line": "姐姐好。"}])
    result = run_export_semantic_review("测试", story)
    assert not result.completed
    assert "issues" in result.error and "verdict" in result.error


def _run_mock_reviewer(monkeypatch, story, payload):
    """独立 reviewer mock：测试专家/Qwen 给相同事实证据时，程序硬拦口径一致。"""
    from app.services.llm import llm_mgr

    class Client:
        def _chat_json(self, *_args, **_kwargs):
            return payload, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    return run_export_semantic_review("测试", story)


def test_export_review_three_party_relation_consensus(monkeypatch):
    cases = [
        (
            _story([{"speaker": "昭昭", "line": "我轻轻推门，客厅门缝还开着。"}]),
            {
                "kind": "旁白",
                "lines": [1],
                "desc": "角色在念动作和场景说明，不是在对现场的人说话",
                "fix": "改成对现场角色可直接说的话",
                "evidence": [{"line": 1, "quote": "我轻轻推门"}],
            },
        ),
        (
            _story([
                {"speaker": "昭昭", "line": "红杯子先放你那边。"},
                {"speaker": "灿灿", "line": "那我把蓝杯子拿走啦。"},
            ]),
            {
                "kind": "缺前提",
                "lines": [2],
                "desc": "蓝杯子突然成为可拿走的对象，前文没有建立",
                "fix": "先自然建立蓝杯子的存在或归属",
                "missing_relation": "前文未建立蓝杯子的存在/归属 → 第2句直接拿走",
                "evidence": [{"line": 2, "quote": "蓝杯子拿走"}],
            },
        ),
        (
            _story([{"speaker": "昭昭", "line": "我赢了，所以蛋糕归我。"}]),
            {
                "kind": "缺前提",
                "lines": [1],
                "desc": "蛋糕奖励依赖未建立的输赢规则",
                "fix": "前文先建立赢家获得蛋糕的规则",
                "missing_relation": "前文未建立赢家获得蛋糕 → 第1句直接据此领奖",
                "evidence": [{"line": 1, "quote": "蛋糕归我"}],
            },
        ),
    ]
    for story, issue in cases:
        expert = _run_mock_reviewer(
            monkeypatch,
            story,
            {"issues": [issue], "humor": {"funny_score": 10}},
        )
        qwen = _run_mock_reviewer(
            monkeypatch,
            story,
            {"issues": [dict(issue)], "humor": {"funny_score": 10}},
        )
        assert expert.completed and qwen.completed
        # “我”：程序自己的证据校验/阻断判定，与两家 mock 的结论必须一致。
        assert len(filter_llm_export_blocking_issues(expert.issues, story)) == 1
        assert len(filter_llm_export_blocking_issues(qwen.issues, story)) == 1


def test_export_review_ignores_malformed_missing_beat_on_non_gap_issue(monkeypatch):
    from app.services.llm import llm_mgr

    calls = []
    payload = {
        "issues": [
            {
                "kind": "书面",
                "lines": [1],
                "desc": "措辞偏书面",
                "missing_beat": 2,
                "evidence": [{"line": 1, "quote": "姐姐"}],
            }
        ]
    }

    class Client:
        def _chat_json(self, system, user, **kwargs):
            calls.append(user)
            return payload, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    result = run_export_semantic_review(
        "测试",
        _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
    )
    assert result.completed is True
    assert len(calls) == 1
    assert len(result.issues) == 1
    assert "missing_beat" not in result.issues[0]


def test_export_review_corrects_invalid_missing_beat_once(monkeypatch):
    from app.services.llm import llm_mgr

    intent = "因作业未做批评灿灿"
    invalid = {
        "issues": [{"kind": "缺前提", "lines": [1], "desc": "缺少批评前提",
                    "missing_beat": {"beat": 1.9, "intent": intent},
                    "evidence": [{"line": 1, "quote": "姐姐"}]}]
    }
    corrected = {
        "issues": [{"kind": "缺前提", "lines": [1], "desc": "缺少批评前提",
                    "missing_beat": {"beat": 1, "intent": intent},
                    "evidence": [{"line": 1, "quote": "姐姐"}]}]
    }
    calls = []

    class Client:
        def _chat_json(self, system, user, **kwargs):
            calls.append(user)
            return (corrected if len(calls) == 2 else invalid), None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    result = run_export_semantic_review(
        "测试",
        _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
        beat_chain=[{"speaker": "妈妈", "intent": intent}],
    )
    assert result.completed is True
    assert len(calls) == 2
    assert "其他 kind 不要输出 missing_beat" in calls[1]
    assert '"beat":1' in calls[1]
    assert result.issues[0]["missing_beat"] == {"beat": 1, "intent": intent}


def test_export_review_retries_invalid_json_after_client_exhausts_internal_retry(monkeypatch):
    from app.services.llm import llm_mgr

    calls = []

    class Client:
        def _chat_json(self, system, user, **kwargs):
            calls.append(user)
            if len(calls) == 1:
                raise ValueError("LLM returned invalid JSON: Expecting ',' delimiter")
            return {"issues": []}, None

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    result = run_export_semantic_review(
        "测试",
        _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
    )

    assert result.completed is True
    assert len(calls) == 2
    assert "审核格式纠正" in calls[1]
    assert "上一份审核未通过格式校验" in calls[1]


def test_export_review_timeout_does_not_retry(monkeypatch):
    from app.services.llm import llm_mgr
    calls = []

    class Client:
        def _chat_json(self, *args, **kwargs):
            calls.append(1)
            raise TimeoutError("timeout")

    monkeypatch.setattr(llm_mgr, "_get_client", lambda: Client())
    result = run_export_semantic_review("测试", _story([]))
    assert not result.completed
    assert len(calls) == 1


def test_production_eligibility_binds_review_to_current_dialogue():
    # type 字段稍后由 manager 补写时，只要与终验时可解析类型一致，不应误判正文变化。
    story = _story([
        {"speaker": "昭昭", "line": "你先说规则。"},
        {"speaker": "灿灿", "line": "谁先完成谁先用。"},
    ])
    story["quality"]["humor"] = {"funny_score": 10}
    stamp_story_review_binding(story, semantic_pass=True)

    ready = story_production_eligibility(story)
    assert ready["ok"] is True
    reviewed_hash = story["quality"]["reviewed_content_hash"]

    story["dialogue"][1]["line"] = "谁先完成就归谁。"
    stale = story_production_eligibility(story)
    assert stale["ok"] is False
    assert stale["reviewed_content_hash"] == reviewed_hash
    assert any("旧终验结果已失效" in reason for reason in stale["reasons"])


def test_old_reviewed_quality_cannot_publish_a_short_source_script():
    story = _story([
        {"speaker": "昭昭", "line": "你先说规则。"},
        {"speaker": "灿灿", "line": "谁先完成谁先用。"},
    ])
    story.update(gold_source_grounded=True, source_raw="原有事件")
    story["quality"]["humor"] = {"funny_score": 13}
    stamp_story_review_binding(story, semantic_pass=True)

    result = story_production_eligibility(story)
    assert not result["ok"]
    assert any("对白句数" in reason for reason in result["reasons"])
    assert any("正文总字数" in reason for reason in result["reasons"])


@pytest.mark.parametrize("field,value", [
    ("source_audit", {"pass": True}),
    ("n_structure_audit", ["none"]),
    ("f_structure_audit", "none"),
    ("g_structure_audit", [{"pass": True}, "none"]),
    ("source_repeat_audit", ["none"]),
])
def test_malformed_source_audit_fields_are_protocol_errors(field, value):
    from app.services.daily_story.review import _validate_source_audit

    assert field in _validate_source_audit({field: value}, {})


def test_full_library_dedupe_blocks_exact_cross_type_but_not_topic_only():
    candidate = {
        "story_type": "A",
        "conflict_core": "争先后顺序",
        "dialogue": [
            {"speaker": "昭昭", "line": "我先来的。"},
            {"speaker": "灿灿", "line": "明明是我先拿到。"},
            {"speaker": "昭昭", "line": "那就猜拳。"},
        ],
    }
    rows = [
        {"id": 7, "story": {**candidate, "story_type": "H"}},
        {
            "id": 8,
            "story": {
                "story_type": "A",
                "conflict_core": "同题材但冲突不同",
                "dialogue": [
                    {"speaker": "昭昭", "line": "今天轮到你收玩具。"},
                    {"speaker": "灿灿", "line": "我收蓝色的，你收红色的。"},
                    {"speaker": "昭昭", "line": "行，分开收更快。"},
                ],
            },
        },
    ]
    matches = find_story_duplicate_matches(candidate, rows)
    assert matches[0]["story_id"] == 7
    assert matches[0]["severity"] == "block"
    assert any(part["part"] == "dialogue" for part in matches[0]["matched_parts"])
    dialogue_part = next(
        part for part in matches[0]["matched_parts"] if part["part"] == "dialogue"
    )
    assert dialogue_part["candidate"] == dialogue_part["matched"]
    assert "我先来的" in dialogue_part["candidate"]
    assert all(item["story_id"] != 8 for item in matches)


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_export_repair_chars_239_then_passes(mock_acceptance):
    mock_acceptance.return_value = _story([{"speaker": "昭昭", "line": "姐姐好。"}])
    validate_calls = {"n": 0}
    prompts: list[str] = []

    def validate(_chat):
        validate_calls["n"] += 1
        if validate_calls["n"] == 1:
            raise ValueError(
                f"正文总字数须≥{DAILY_STORY_BODY_CHARS_MIN}，当前239",
            )

    def fake_fix(_chat, fb, **_kw):
        prompts.append(fb)
        return dict(_chat)

    run_gold_chat_final_acceptance_with_semantic_repair(
        _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
        {"title": "测试"},
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=3,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=validate,
        max_repairs=2,
    )
    assert validate_calls["n"] == 2
    assert len(prompts) == 1
    assert "239" in prompts[0]
    assert "240" in prompts[0] or str(DAILY_STORY_BODY_CHARS_MIN) in prompts[0]


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_export_actual_239_within_joint_floor_passes_without_local_close(mock_acceptance):
    """12 句达标时字数下限放宽一行：239 字不再触发本地补字，也不烧 LLM。"""
    from app.services.gold_story.gold_chat.length import gold_chat_effective_min_chars

    dialogue = [
        {
            "speaker": "昭昭" if i % 2 == 0 else "灿灿",
            "line": "甲" * (19 if i == 11 else 20),
        }
        for i in range(12)
    ]
    chat = _story(dialogue)
    assert dialogue_total_chars(chat) == DAILY_STORY_BODY_CHARS_MIN - 1

    validate_totals: list[int] = []
    fix_calls: list[str] = []

    def validate(candidate):
        total = dialogue_total_chars(candidate)
        validate_totals.append(total)
        rows = [
            x for x in candidate.get("dialogue") or []
            if isinstance(x, dict) and str(x.get("line") or "").strip()
        ]
        floor = gold_chat_effective_min_chars(rows)
        if total < floor:
            raise ValueError(f"正文总字数须≥{floor}，当前{total}")

    def fake_fix(candidate, feedback, **_kw):
        fix_calls.append(feedback)
        return dict(candidate)

    mock_acceptance.side_effect = lambda candidate, _row, *, sid: candidate
    result, score = run_gold_chat_final_acceptance_with_semantic_repair(
        chat,
        {"title": "测试"},
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=3,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=validate,
        max_repairs=2,
    )

    assert score == 80
    assert validate_totals == [239]
    assert not fix_calls
    assert dialogue_total_chars(result) == DAILY_STORY_BODY_CHARS_MIN - 1


def test_export_actual_239_with_other_hard_error_still_uses_llm_repair():
    dialogue = [
        {
            "speaker": "昭昭" if i % 2 == 0 else "灿灿",
            "line": "甲" * (19 if i == 11 else 20),
        }
        for i in range(12)
    ]
    chat = _story(dialogue)
    assert dialogue_total_chars(chat) == DAILY_STORY_BODY_CHARS_MIN - 1
    fix_calls: list[str] = []

    def validate(candidate):
        total = dialogue_total_chars(candidate)
        raise ValueError(
            f"正文总字数须≥{DAILY_STORY_BODY_CHARS_MIN}，当前{total};"
            "妈妈台词须≤3句，当前4",
        )

    def fake_fix(candidate, feedback, **_kw):
        fix_calls.append(feedback)
        return dict(candidate)

    with pytest.raises(GoldChatValidationRepairableError):
        run_gold_chat_final_acceptance_with_semantic_repair(
            chat,
            {"title": "测试"},
            sid="BV_TEST",
            st_final="N",
            banned=[],
            mom_max=3,
            source_type="field",
            attach_score=lambda c, _r: c,
            gate_score=lambda _c: 80,
            normalize_chat=lambda c: c,
            fix_llm=fake_fix,
            validate_chat=validate,
            max_repairs=1,
        )

    assert len(fix_calls) == 1
    assert dialogue_total_chars(chat) == DAILY_STORY_BODY_CHARS_MIN - 1


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_export_repair_mom_four_to_three(mock_acceptance):
    mock_acceptance.return_value = _story([{"speaker": "妈妈", "line": "行。"}])
    state = {"mom_ok": False}
    prompts: list[str] = []

    def validate(chat):
        mom = sum(
            1
            for x in chat.get("dialogue") or []
            if isinstance(x, dict) and x.get("speaker") == "妈妈"
        )
        if mom > 3:
            raise ValueError(f"妈妈台词须≤3句，当前{mom}")
        state["mom_ok"] = True

    def fake_fix(chat, fb, **_kw):
        prompts.append(fb)
        dlg = [dict(x) for x in chat.get("dialogue") or []]
        dlg = [x for x in dlg if x.get("speaker") != "妈妈"] + [
            {"speaker": "妈妈", "line": "行。"},
        ] * 3
        return {**chat, "dialogue": dlg[:14]}

    run_gold_chat_final_acceptance_with_semantic_repair(
        _story([{"speaker": "妈妈", "line": f"句{i}"} for i in range(4)]),
        {"title": "测试"},
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=3,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=validate,
        max_repairs=2,
    )
    assert state["mom_ok"]
    assert any("妈妈" in p and "3" in p for p in prompts)


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_export_repair_semantic_then_chars_short_second_round(mock_acceptance):
    acc_calls = {"n": 0}
    validate_calls = {"n": 0}
    fix_calls = {"n": 0}

    def acceptance_side(chat, _row, *, sid):
        acc_calls["n"] += 1
        if acc_calls["n"] == 1:
            raise GoldChatAcceptanceBlocked("终检语义硬伤：第[2]句·错位：测试")
        return chat

    mock_acceptance.side_effect = acceptance_side

    def validate(_chat):
        validate_calls["n"] += 1
        if validate_calls["n"] == 2:
            raise ValueError(
                f"正文总字数须≥{DAILY_STORY_BODY_CHARS_MIN}，当前200",
            )

    def fake_fix(chat, _fb, **_kw):
        fix_calls["n"] += 1
        return dict(chat)

    run_gold_chat_final_acceptance_with_semantic_repair(
        _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
        {"title": "测试"},
        sid="BV_TEST",
        st_final="N",
        banned=[],
        mom_max=3,
        source_type="field",
        attach_score=lambda c, _r: c,
        gate_score=lambda _c: 80,
        normalize_chat=lambda c: c,
        fix_llm=fake_fix,
        validate_chat=validate,
        max_repairs=2,
    )
    assert acc_calls["n"] == 2
    assert fix_calls["n"] == 2
    assert validate_calls["n"] == 3


@patch("app.services.gold_story.gold_chat.finalize.run_gold_chat_final_acceptance")
def test_export_repair_exhausted_does_not_export(mock_acceptance):
    mock_acceptance.side_effect = GoldChatAcceptanceBlocked(
        "终检语义硬伤：第[2]句·语病：读不通",
    )
    fix_calls: list[int] = []

    def fake_fix(chat, _fb, **_kw):
        fix_calls.append(1)
        return dict(chat)

    with pytest.raises(GoldChatAcceptanceBlocked):
        run_gold_chat_final_acceptance_with_semantic_repair(
            _story([{"speaker": "昭昭", "line": "姐姐好。"}]),
            {"title": "测试"},
            sid="BV_TEST",
            st_final="N",
            banned=[],
            mom_max=3,
            source_type="field",
            attach_score=lambda c, _r: c,
            gate_score=lambda _c: 80,
            normalize_chat=lambda c: c,
            fix_llm=fake_fix,
            validate_chat=lambda _c: None,
            max_repairs=2,
        )
    assert len(fix_calls) == 2
    assert mock_acceptance.call_count == 3


def test_perbeat_final_acceptance_reviews_original_dialogue_and_keeps_semantic_gate(monkeypatch):
    import copy

    from app.services.daily_story import review

    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "1")
    chat = _story([
        {"speaker": "灿灿", "line": "你今天带伞了吗？"},
        {"speaker": "昭昭", "line": "我早餐吃了鸡蛋。"},
    ])
    chat["story_type"] = "N"
    original = copy.deepcopy(chat["dialogue"])
    issue = {
        "lines": [1, 2], "kind": "接不上",
        "desc": "上一句问带伞，下一句却回答早餐",
        "fix": "让第2句直接回应是否带伞",
        "evidence": [{"line": 1, "quote": "带伞"}, {"line": 2, "quote": "早餐"}],
    }
    monkeypatch.setattr(review, "collect_export_blocking_local_issues", lambda _c: [])
    with (
        patch("app.services.gold_story.gold_chat.patch.apply_n_contract_local_patches") as contract,
        patch.object(review, "run_export_semantic_review", return_value=ExportSemanticReviewResult(
            completed=True, issues=[issue],
        )) as semantic,
        pytest.raises(GoldChatSemanticBlocked) as caught,
    ):
        run_gold_chat_final_acceptance(chat, {"title": "测试"}, sid="TEST")
    contract.assert_not_called()
    assert semantic.call_args.args[1]["dialogue"] == original
    assert caught.value.issues == [issue]
    assert chat["dialogue"] == original


# ---------------------------------------------------------------------------
# 逐句线路计划（line plan）：#138「黑面饺子」同型契约
# ---------------------------------------------------------------------------

_LP_CONTRACT = {
    "location": "餐桌",
    "object": "黑面饺子",
    "characters": ["妈妈", "昭昭", "灿灿"],
    "conflict": "昭昭当面嫌饺子难吃，转头夸妈妈，转头说妈妈像老虎",
    "closing_intent": "妈妈举着筷子半天没落下，认栽让昭昭以后说话先打草稿",
    "mom_lines_max": 4,
    "beat_chain": [
        {"beat": 1, "speaker": "妈妈", "intent": "端来黑面饺子问昭昭好不好吃"},
        {"beat": 2, "speaker": "昭昭", "intent": "嫌黑面芯子难吃，又补一句妈妈眉清目秀"},
        {"beat": 3, "speaker": "妈妈", "intent": "狐疑追问今天怎么舍得夸妈妈"},
        {"beat": 4, "speaker": "昭昭", "intent": "一本正经说妈妈像一只暴躁老虎"},
        {"beat": 5, "speaker": "妈妈", "intent": "气笑要求改口夸妈妈像公主"},
        {"beat": 6, "speaker": "昭昭", "intent": "不慌不忙回老虎一吼公主也得现出原形"},
        {"beat": 7, "speaker": "灿灿", "intent": "接不上话，愣住看妈妈"},
        {"beat": 8, "speaker": "妈妈", "intent": "举着筷子半天没落下，认栽让昭昭以后说话先打草稿"},
    ],
}

_LP_VALID_PLAN = [
    {"beat": 1, "speaker": "妈妈", "intent": "问昭昭黑面饺子好不好吃", "addressee": "昭昭"},
    {"beat": 2, "speaker": "昭昭", "intent": "说黑面芯子又苦又涩", "addressee": "妈妈"},
    {"beat": 2, "speaker": "灿灿", "intent": "追问昭昭那还夸妈妈干什么", "addressee": "昭昭"},
    {"beat": 2, "speaker": "昭昭", "intent": "说因为妈妈眉清目秀", "addressee": "灿灿"},
    {"beat": 3, "speaker": "妈妈", "intent": "狐疑问她今天怎么舍得夸人", "addressee": "昭昭"},
    {"beat": 4, "speaker": "昭昭", "intent": "说妈妈像只暴躁老虎", "addressee": "妈妈"},
    {"beat": 5, "speaker": "灿灿", "intent": "替妈妈不平说昭昭当面夸背后损", "addressee": "昭昭"},
    {"beat": 5, "speaker": "妈妈", "intent": "让昭昭改口夸妈妈像公主", "addressee": "昭昭"},
    {"beat": 6, "speaker": "昭昭", "intent": "说老虎一吼公主也得现原形", "addressee": "妈妈"},
    {"beat": 7, "speaker": "灿灿", "intent": "说这嘴没人管得住", "addressee": "妈妈"},
    {"beat": 7, "speaker": "昭昭", "intent": "说自己讲的是实话", "addressee": "灿灿"},
    {"beat": 8, "speaker": "妈妈", "intent": "让昭昭以后说话先打草稿", "addressee": "昭昭"},
]


def test_demonstration_and_misheard_reply_require_explicit_pair_review():
    from app.services.daily_story.review import collect_export_blocking_local_issues, _source_repeat_pairs
    story = {"source_raw": "爸爸示范：晚风轻拂澎湖湾，白浪逐沙滩。孩子跟唱：晚风轻拂澎湖湾，白浪逐沙僧。",
        "gold_source_grounded": True,
        "dialogue": [{"speaker": "爸爸", "line": "晚风轻拂澎湖湾，白浪逐沙滩。"},
                     {"speaker": "灿灿", "line": "晚风轻拂澎湖湾，白浪逐沙僧。"}],
        "gold_source_line_plan": [
            {"line": 1, "role": "content", "speaker": "爸爸", "source_seed_ids": [1], "intent": "示范原歌词"},
            {"line": 2, "role": "content", "speaker": "灿灿", "source_seed_ids": [2], "intent": "跟唱时误唱成沙僧"}]}
    assert _source_repeat_pairs(story) == [[1, 2]]
    assert not collect_export_blocking_local_issues(story)
    # Reusing one source fact or assigning speech to an unbound actor must not
    # become an exemption from either the local block or semantic pair review.
    story["gold_source_line_plan"][1]["source_seed_ids"] = [1]
    assert not _source_repeat_pairs(story)
    assert collect_export_blocking_local_issues(story)
