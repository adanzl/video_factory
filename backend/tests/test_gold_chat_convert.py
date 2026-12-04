"""gold_chat 转换测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.gold_story.gold_chat import convert as gc
from app.services.gold_story.gold_chat import expand as gex
from app.services.gold_story.gold_chat import finalize as gcf
from app.services.gold_story.gold_chat import refine as grf
from app.services.gold_story.gold_chat import export as gce


@pytest.fixture(autouse=True)
def _legacy_expand_by_default(monkeypatch):
    """本文件多数用例验证整篇扩写路径；逐拍用例自己 setenv 覆盖。"""
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")


def _sample_row() -> dict:
    return {
        "id": 1,
        "source_id": "BV1TEST0001",
        "url": "https://www.bilibili.com/video/BV1TEST0001",
        "title": "测试标题",
        "mechanism": "M6",
        "structure_type": "A",
        "status": "active",
        "conflict_core": "弟弟幻想报复姐姐，开门秒怂",
        "payload": {
            "setting": "卧室门口",
            "beat": ["被欺负", "关门幻想", "开门怂", "姐姐得意"],
            "dialogue_seed": [
                {"speaker": "昭昭", "intent": "抱怨被欺负"},
                {"speaker": "灿灿", "intent": "得意威胁"},
            ],
            "closing_intent": "昭昭缩回角落",
            "banned_literals": ["小姨", "萌娃"],
            "funny_why": "幻想与怂的反差",
        },
    }


def _source_plan_fixture():
    owners = ["妈妈", "昭昭", "灿灿", "昭昭", "灿灿", "昭昭", "妈妈"]
    beats = [{"beat": i, "speaker": sp, "intent": f"剧情单元{i}的具体内容"}
             for i, sp in enumerate(owners, 1)]
    seed = [{"speaker": sp, "intent": f"素材单元{i}的独立内容"}
            for i, sp in enumerate(["妈妈", "昭昭", "灿灿", "昭昭", "昭昭", "灿灿", "昭昭", "昭昭", "妈妈"], 1)]
    contract = {"story_type": "N", "characters": ["妈妈", "昭昭", "灿灿"],
                "mom_lines_max": 2, "parent_lines_max": 2, "beat_chain": beats}
    lines = gex._source_plan_skeleton(contract, beats, seed)
    reactions = iter(["接住前文的具体问题", "对已知事实表示疑惑", "对上一句答案作出反应"])
    for line in lines:
        if line["role"] == "reaction":
            line["intent"] = next(reactions)
    mapping = {str(b): [s for r in lines if r["beat"] == b for s in r["source_seed_ids"]]
               for b in range(1, 8)}
    return contract, seed, {"beat_sources": mapping, "lines": lines}


def test_source_plan_keeps_both_answers_as_content_and_preserves_seed_ownership():
    contract, seed, data = _source_plan_fixture()
    plan, errors = gex._validate_source_line_plan(
        data, scene_contract=contract, beat_chain=contract["beat_chain"], seed=seed)
    assert errors == []
    slots = gex._line_plan_slots(plan, contract["beat_chain"])
    answers = [s for s in slots if s["beat_id"] == 4 and s["speaker"] == "昭昭"]
    assert len(answers) == 2
    assert all(not s["is_filler"] for s in answers)
    assert [s["source_seed_ids"] for s in answers] == [[4], [5]]


def test_timeout_preserves_previous_fill_failure_and_clears_deadline(monkeypatch):
    from app.services.gold_story.gold_chat.repair import GoldChatFillError
    from app.services.llm.llm_mgr import llm_deadline, LLMTimeBudgetExceeded

    row = _sample_row()
    row["id"] = 0
    monkeypatch.setattr(gc, "_rebuild_h3a_h3b_on_convert", lambda r: r)
    monkeypatch.setattr(gc, "_persist_structure_correction", lambda r, _n: r)
    monkeypatch.setattr(gc, "_resolve_structure_row", lambda r: (r, []))
    monkeypatch.setattr(gc, "_persist_m5_h_contract_if_needed", lambda r: r)
    monkeypatch.setattr(gc, "_retry_structure_pair", lambda *_a, **_k: pytest.fail("措辞错误不得改判型"))
    clock = [1000.0]
    monkeypatch.setattr(gc.time, "monotonic", lambda: clock[0])
    monkeypatch.setenv("GOLD_CHAT_TIME_BUDGET_S", "180")
    calls = []

    def fail(_row, **_kw):
        calls.append(1)
        clock[0] += 65
        raise GoldChatFillError("第4句前提缺失", {"dialogue": [{"speaker": "昭昭", "line": "候选"}]})

    monkeypatch.setattr(gc, "gold_story_to_gold_chat", fail)
    token = llm_deadline.set(0)
    try:
        with pytest.raises(LLMTimeBudgetExceeded, match="上一轮失败：第4句前提缺失") as info:
            gc.convert_gold_chat(row)
        assert len(calls) == 2
        assert "剩余50.0s" in str(info.value)
        assert "超出时间预算" not in str(info.value)
        assert info.value.candidate["dialogue"][0]["line"] == "候选"
        assert len(info.value.gold_chat_timing["attempts"]) == 2
        assert llm_deadline.get() == 0
    finally:
        llm_deadline.reset(token)


def _sample_chat() -> dict:
    lines = [
        {"speaker": "昭昭", "line": "你刚才又抢我遥控器，我还不敢说。"},
        {"speaker": "灿灿", "line": "谁让你手慢，我先用就是我的。"},
        {"speaker": "昭昭", "line": "那我关上门，我在里面练功夫，等会儿打回来。"},
        {"speaker": "灿灿", "line": "你练啊，开门我看你还敢不敢。"},
        {"speaker": "昭昭", "line": "我……我先看看你在不在门口。"},
        {"speaker": "灿灿", "line": "在啊，你出来试试。"},
        {"speaker": "昭昭", "line": "算了算了，我先不跟你计较。"},
        {"speaker": "灿灿", "line": "刚才不是说要打回来吗？"},
        {"speaker": "昭昭", "line": "我就是先歇一会儿，又不是怕你。"},
        {"speaker": "灿灿", "line": "那你把门打开，别躲里面。"},
        {"speaker": "昭昭", "line": "不开，我要再练两招。"},
        {"speaker": "灿灿", "line": "行，你练，我等着。"},
        {"speaker": "昭昭", "line": "好了好了，遥控器还你一半行吧。"},
        {"speaker": "灿灿", "line": "这还差不多，明天继续。"},
    ]
    while gc.dialogue_total_chars({"dialogue": lines}) < 240:
        lines.append(
            {
                "speaker": "昭昭",
                "line": "我就是先歇一会儿，又不是怕你。",
            }
        )
    return {
        "scene_title": "关门练功",
        "setting": "卧室门口",
        "key": "关门练功",
        "conflict_core": "弟弟幻想报复姐姐，开门秒怂",
        "dialogue": lines,
        "punchline_explain": "A类嘴硬加码：幻想英勇开门就怂",
    }


def _bypass_structure_gate(monkeypatch):
    monkeypatch.setattr(
        gc,
        "_attach_gold_chat_structure_score",
        lambda chat, _row: {
            **chat,
            "quality": {"structure_score": 80, "score": 80, "summary": "结构80"},
        },
    )
    monkeypatch.setattr(gc, "_gate_gold_chat_structure_score", lambda _chat: 80)
    # 测试夹具对白过不了 A–L 契约机审；跳过精修对齐
    monkeypatch.setattr(gc, "refine_gold_chat_align", lambda story, **_kw: story)
    monkeypatch.setattr(grf, "refine_gold_chat_align", lambda story, **_kw: story)


def test_convert_failure_preserves_existing_export(tmp_path, monkeypatch):
    from app.services.gold_story.gold_chat.finalize import GoldChatAcceptanceBlocked

    sid = "BV1KEEPEXPORT"
    export_dir = tmp_path / "gold_chat"
    export_dir.mkdir(parents=True)
    json_path = export_dir / f"{sid}.json"
    original = '{"keep": true}'
    json_path.write_text(original, encoding="utf-8")

    row = _sample_row()
    row["source_id"] = sid
    row["id"] = 96

    monkeypatch.setattr(gc, "gold_chat_export_dir", lambda _cfg=None: export_dir)
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: export_dir)
    _bypass_structure_gate(monkeypatch)
    monkeypatch.setattr(
        gc,
        "gold_story_to_gold_chat",
        lambda _r, **kw: _sample_chat(),
    )
    monkeypatch.setattr(
        gc,
        "apply_gold_chat_normalizations",
        lambda chat, **_kw: (chat, []),
    )
    monkeypatch.setattr(
        gc,
        "_refine_after_normalize",
        lambda chat, _row, **_kw: chat,
    )
    monkeypatch.setattr(gc, "_rebuild_h3a_h3b_on_convert", lambda r: r)
    monkeypatch.setattr(gc, "_persist_structure_correction", lambda r, _n: r)
    monkeypatch.setattr(gc, "_resolve_structure_row", lambda r: (r, []))
    monkeypatch.setattr(gc, "_persist_m5_h_contract_if_needed", lambda r: r)

    def _fail_finalize(*_args, **_kwargs):
        raise GoldChatAcceptanceBlocked("终检语义硬伤：第[2]句·错位：测试")

    monkeypatch.setattr(gcf, "run_gold_chat_finalize", _fail_finalize)
    monkeypatch.setattr(gc, "_chat_json", lambda *args, **kwargs: {"lines": []})

    with pytest.raises(GoldChatAcceptanceBlocked) as exc_info:
        gc.convert_gold_chat(row)

    assert json_path.read_text(encoding="utf-8") == original
    timing = getattr(exc_info.value, "gold_chat_timing", None)
    assert isinstance(timing, dict)
    assert timing["status"] == "failed"
    assert timing["stage"] == "finalize"
    assert set(timing["stages_ms"]) == {"contract", "draft", "normalize_refine", "finalize"}
    assert "export_backfill" not in timing["stages_ms"]


def test_export_gold_chat_files(tmp_path, monkeypatch):
    monkeypatch.setattr(gc, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    row = _sample_row()
    chat = _sample_chat()
    paths = gc.export_gold_chat_files(
        source_id=row["source_id"],
        row=row,
        chat=chat,
    )
    assert Path(paths["json"]).is_file()
    assert Path(paths["markdown"]).is_file()
    payload = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    assert payload["daily_story"]["scene_title"] == "关门练功"


def test_real_final_acceptance_export_import_stays_active(
    app_ctx, tmp_path, monkeypatch,
):
    """真实终验、版本发布、导入和建制作任务共用门槛；全程只模拟外部审读。"""
    from app.repositories import repo_daily_story, repo_gold_story
    from app.services.daily_story.review import ExportSemanticReviewResult

    with app_ctx.app_context():
        inserted = repo_gold_story.insert_or_skip(
            source="bilibili",
            source_id="BV1TESTIMPORT03",
            url="https://www.bilibili.com/video/BV1TESTIMPORT03",
            mechanism="M6",
            structure_type="A",
            story_raw="真实终验导入链路" * 20,
            payload={
                "setting": "卧室门口",
                "dialogue_seed": [
                    {"speaker": "昭昭", "intent": "抱怨被欺负"},
                    {"speaker": "灿灿", "intent": "得意威胁"},
                ],
                "closing_intent": "昭昭嘴硬收场",
                "scene_contract": {"mom_lines_max": 1},
            },
            title="真实终验导入链路",
            conflict_core="弟弟幻想报复姐姐，开门秒怂",
            extract_confidence=0.8,
            structure_confidence=0.8,
            dialogue_confidence=0.8,
            auto_score=0.9,
            status="active",
        )
        row = repo_gold_story.get_story(int(inserted["id"]))

    chat = _sample_chat()
    chat["dialogue"][-4:] = [
        {"speaker": "昭昭", "line": "我先把门开一条缝看看，你别突然冲进来呀。"},
        {"speaker": "灿灿", "line": "你开呀，我就在门口站着，看看你练成什么了。"},
        {"speaker": "昭昭", "line": "等等，我鞋带还没系好，高手出门也得先系鞋带。"},
        {"speaker": "灿灿", "line": "你刚才练的不会就是系鞋带功夫吧，笑死我了。"},
    ]
    chat["story_type"] = "A"
    chat["quality"] = {
        "structure_score": 80,
        "score": 80,
        "grade": "好",
        "summary": "结构80",
        "reasons": [],
    }
    semantic_result = ExportSemanticReviewResult(
        completed=True,
        issues=[],
        humor={
            "funny_score": 11,
            "best_moment": "开门秒怂",
            "humor_type": "situational",
        },
        error=None,
    )
    monkeypatch.setattr(
        "app.services.daily_story.review.run_export_semantic_review",
        lambda *_args, **_kwargs: semantic_result,
    )

    accepted = gcf.run_gold_chat_final_acceptance(
        chat,
        row,
        sid=str(row["source_id"]),
    )
    assert accepted["quality"]["semantic_pass"] is True
    assert accepted["quality"]["reviewed_content_hash"]
    assert accepted["quality"]["humor"]["funny_score"] == 11

    monkeypatch.setattr(gc, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    paths = gc.export_gold_chat_files(
        source_id=str(row["source_id"]),
        row=row,
        chat=accepted,
        publish=False,
    )

    with app_ctx.app_context():
        from app.config import Config
        from app.services.daily_story.daily_story_mgr import daily_story_mgr

        monkeypatch.setattr(gce, "export_story_files", lambda **_kw: None)
        gce._backfill_gold_story_after_export(row, chat=accepted, paths=paths, config=Config())
        row = repo_gold_story.get_story(int(row["id"]))
        out = gc.import_gold_chat_daily_story(row, review=True)
        saved = repo_daily_story.get_story(int(out["daily_story_id"]))
        job = daily_story_mgr.create_job(int(saved["id"]))
        assert job["pipeline"] == "chat"
        assert job["stage"] == "script"
        assert job["status"] == "pending"

        from copy import deepcopy
        from app.services.llm.llm_deepseek import DeepSeekClient

        client = object.__new__(DeepSeekClient)
        storyboard_response = {"scenes": [
            {"shot_type": "中景", "dialogue": [
                {"speaker": item["speaker"], "text": item["line"]}
                for item in accepted["dialogue"][index:index + 2]
            ]}
            for index in range(0, len(accepted["dialogue"]), 2)
        ]}
        monkeypatch.setattr(client, "_chat_json", lambda *_a, **_kw: (deepcopy(storyboard_response), "stop"))
        script_input = deepcopy(saved["story"])
        storyboard = client.generate_daily_script(script_input, chars_per_sec=4.5)
        assert [
            (item["speaker"], item["text"])
            for scene in storyboard["scenes"] for item in scene["dialogue"]
        ] == [(item["speaker"], item["line"]) for item in accepted["dialogue"]]
        assert script_input == saved["story"]

        # 重发布/重导排除自身，并保留终验摘要；不再调用语义模型。
        monkeypatch.setattr(
            "app.services.daily_story.review.run_export_semantic_review",
            lambda *_a, **_kw: pytest.fail("合格稿导入和建任务不应重复审读"),
        )
        row = repo_gold_story.get_story(int(row["id"]))
        gce._backfill_gold_story_after_export(row, chat=accepted, paths=paths, config=Config())
        again = gc.import_gold_chat_daily_story(repo_gold_story.get_story(int(row["id"])), force=True)
        assert again["status"] == "active"
        assert again["daily_story_id"] == saved["id"]
        assert daily_story_mgr.create_job(int(saved["id"]))["status"] == "pending"

    assert out["status"] == "active"
    assert out["production_reasons"] == []
    assert saved["status"] == "active"
    assert saved["story"]["dialogue"] == accepted["dialogue"]
    assert (
        saved["story"]["quality"]["reviewed_content_hash"]
        == accepted["quality"]["reviewed_content_hash"]
    )


def test_resolve_row_75_to_m15_q_allows_convert_gate():
    row = {
        "id": 75,
        "mechanism": "M14",
        "structure_type": "P",
        "conflict_core": "灿灿抽签耍赖，借口胃小推食，妈妈看穿让洗碗",
        "payload": {
            "story_raw": (
                "妈妈和灿灿玩抽签吃饭，灿灿耍赖重抽、逞强吃辣，"
                "最后借口胃小把剩食推给妈妈，妈妈看穿心思让她洗碗。"
            ),
            "beat": ["抽签", "逞强", "推食", "洗碗"],
            "closing_intent": "妈妈笑着让灿灿洗碗，看穿她的小心思",
            "dialogue_seed": [
                {"speaker": "灿灿", "intent": "耍赖重抽"},
                {"speaker": "灿灿", "intent": "推食借口胃小"},
                {"speaker": "妈妈", "intent": "看穿心思让洗碗"},
            ],
            "structure_mapping_note": "M2→M14+P",
        },
    }
    out, notes = gc._resolve_structure_row(row)
    assert out["mechanism"] == "M15"
    assert out["structure_type"] == "Q"
    assert any("cheat-expose" in n or "M15" in n for n in notes)
    gc._gate_forced_m14_p_or_raise(out)  # 已是 Q，不应抛


class _SemanticBlocked(gcf.GoldChatAcceptanceBlocked):
    """带结构化 issues 的终检语义硬伤（测试替身）。"""

    def __init__(self, message: str, issues: list) -> None:
        self.issues = issues
        super().__init__(message)


def test_convert_persists_pair_remap_note_after_reroll(monkeypatch):
    """LS: 重掷换判型成功落盘时，出来源判型与原因（可追溯，不改判型逻辑）。"""
    from app.services.gold_story.gold_chat.repair import GoldChatRepairExhausted
    from app.repositories import repo_gold_story

    row = _sample_row()
    row["source_id"] = "BV1PAIRREMAP"
    row["id"] = 32
    row["mechanism"] = "M12"
    row["structure_type"] = "K"
    row["payload"]["scene_contract"] = {"story_type": "K", "beat_chain": []}
    _bypass_structure_gate(monkeypatch)
    monkeypatch.setattr(gc, "_rebuild_h3a_h3b_on_convert", lambda r: r)
    monkeypatch.setattr(gc, "_persist_structure_correction", lambda r, _n: r)
    monkeypatch.setattr(gc, "_resolve_structure_row", lambda r: (r, []))
    monkeypatch.setattr(gc, "_persist_m5_h_contract_if_needed", lambda r: r)
    monkeypatch.setattr(
        gc, "apply_gold_chat_normalizations", lambda chat, **_kw: (chat, [])
    )
    monkeypatch.setattr(gc, "_refine_after_normalize", lambda chat, _row, **_kw: chat)
    monkeypatch.setattr(gc, "_ensure_gold_chat_min_chars", lambda chat, **_kw: (chat, []))
    monkeypatch.setattr(gc, "_attach_retry_missing_events", lambda r, _f: r)

    def _reroll(r, attempt=0):
        out = dict(r)
        out["mechanism"] = "M8"
        out["structure_type"] = "J"
        return out, "M8+J"

    monkeypatch.setattr(gc, "_retry_structure_pair", _reroll)
    monkeypatch.setattr(gc, "gold_story_to_gold_chat", lambda _row, **_kw: _sample_chat())

    finalize_calls: list[int] = []

    def _finalize(chat, _row, **_kw):
        finalize_calls.append(1)
        if len(finalize_calls) == 1:
            raise GoldChatRepairExhausted(
                stage="final_acceptance",
                reason="K_B_DISQUALIFIED：beat 4 孩子对家长的攻击目标：攻击解说员",
                candidate=_sample_chat(),
            )
        return chat, 80

    monkeypatch.setattr(gcf, "run_gold_chat_finalize", _finalize)
    monkeypatch.setattr(gc, "export_gold_chat_files", lambda **_kw: {"json": "x"})
    monkeypatch.setattr(gc, "_backfill_gold_story_after_export", lambda *_a, **_kw: None)

    persisted: dict = {}
    monkeypatch.setattr(
        repo_gold_story,
        "update_mechanism_and_structure",
        lambda gid, **_kw: persisted.setdefault("structure", (gid, _kw)),
    )
    # patch_story_payload 会被多次调用（转换中标记/清标记/判型重掷），逐次记录后再挑
    payload_patches: list[tuple[int, dict]] = []
    monkeypatch.setattr(
        repo_gold_story,
        "patch_story_payload",
        lambda gid, patch: payload_patches.append((gid, patch)),
    )

    result = gc.convert_gold_chat(row)

    assert result["ok"] is True
    assert len(finalize_calls) == 2
    assert persisted["structure"][0] == 32
    assert persisted["structure"][1]["structure_type"] == "J"
    remap_patches = [
        (gid, patch)
        for gid, patch in payload_patches
        if gc._GOLD_CHAT_PAIR_REMAP_KEY in patch
    ]
    assert len(remap_patches) == 1
    gid, patch = remap_patches[0]
    assert gid == 32
    remap = patch[gc._GOLD_CHAT_PAIR_REMAP_KEY]
    assert remap["from"] == {"mechanism": "M12", "structure_type": "K"}
    assert remap["to"] == {"mechanism": "M8", "structure_type": "J"}
    assert "K_B_DISQUALIFIED" in remap["reason"]
    assert patch["scene_contract"]["remap_note"] == "判型重掷 M12+K→M8+J"


class _RetryExc(Exception):
    """模拟终检失败异常：带结构化 issues，供回灌编译测试。"""

    def __init__(self, issues: list[dict]) -> None:
        super().__init__("gold_chat修稿预算耗尽 stage=final_acceptance；终检语义硬伤")
        self.issues = issues


def test_perbeat_stage_direction_is_rejected_and_cleaned_from_intent():
    from app.services.gold_story.gold_chat.prompts import _perbeat_clean_intent

    assert not gex._perbeat_line_ok(
        "我不是讨好处，一本正经说妈妈像只暴躁老虎。", "昭昭"
    )
    assert not gex._perbeat_line_ok(
        "不慌不忙回老虎一吼公主也得现出原形。", "昭昭"
    )
    assert gex._perbeat_strip_stage_direction(
        "我不是想讨好处，我一本正经说妈妈像暴躁老虎。"
    ) == "我不是想讨好处，妈妈像暴躁老虎。"
    filled = {1: "我不是想讨好处，我一本正经说妈妈像暴躁老虎。"}
    gex._perbeat_validate_fill(
        [_perbeat_test_slot("昭昭", intent="说妈妈像暴躁老虎")], filled
    )
    assert filled[1] == "我不是想讨好处，妈妈像暴躁老虎。"
    cleaned = _perbeat_clean_intent(
        "说自己不是想讨好处，再一本正经说妈妈像一个暴躁的老虎"
    )
    assert "一本正经说" not in cleaned
    assert cleaned.startswith("说自己不是想讨好处")

    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "我筷子停在半空，看着妈妈，这盘饺子没人动了。",
        [],
    )
    assert "不得自述动作/旁白或转述别人的话" in reasons
    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "这盘饺子我夹着，可我真接不上昭昭这句话。",
        [],
    )
    assert "不得自述动作/旁白或转述别人的话" in reasons
    assert "插话须有具体内容（不许抽象词）" in reasons
    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "你这一吼，我筷子都停在半空，实在接不上话了。",
        [("昭昭", "真的，老虎发威的时候可吓人了。")],
    )
    assert "不得自述动作/旁白或转述别人的话" in reasons
    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "你说妈妈眉清目秀，我同意，她今天脸色确实白净。",
        [("昭昭", "这黑面饺子芯子难吃无比，不过妈妈眉清目秀。")],
    )
    assert "插话不得另起上一句没提的新物件细节" in reasons
    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "你说妈妈眉清目秀，我同意，她今早还梳了头。",
        [("昭昭", "这黑面饺子芯子难吃无比，不过妈妈眉清目秀。")],
    )
    assert "插话不得另起上一句没提的新物件细节" in reasons
    reasons = gex._perbeat_check(
        _perbeat_test_slot("灿灿", filler=True, intent="接一句"),
        "你说妈妈像老虎，可这盘饺子皮捏得挺老实。",
        [("昭昭", "我不是想讨好处，妈妈像一个暴躁的老虎。")],
    )
    assert "插话不得另起上一句没提的新物件细节" in reasons


def _stub_perbeat_generation(monkeypatch, slots, candidate_batches):
    """只替换模型和最终整稿校验，保留逐拍候选的真实筛选。"""
    users = []
    responses = iter(candidate_batches)
    monkeypatch.delenv("GOLD_CHAT_DEBUG_DUMP", raising=False)
    monkeypatch.setattr(gex, "_perbeat_slots", lambda *_a, **_k: slots)
    monkeypatch.setattr(gex, "_validate_expand_chat", lambda chat, **_k: chat)

    def generate(_system, user, **_kwargs):
        users.append(user)
        lines = next(responses)
        return {
            "lines": [
                {"i": i, "line": line}
                for i, line in enumerate(lines[: len(slots)], 1)
            ]
        }

    monkeypatch.setattr(gex, "_chat_json", generate)
    return users


def _perbeat_test_slot(speaker="昭昭", *, filler=False, intent="陈述"):
    return {
        "beat_id": 1, "speaker": speaker, "intent": intent,
        "function": "推进", "is_filler": filler,
    }


@pytest.mark.parametrize("filler", [False, True])
def test_perbeat_invalid_candidates_are_never_kept_as_fallback(monkeypatch, filler):
    slot = _perbeat_test_slot(filler=filler)
    users = _stub_perbeat_generation(
        monkeypatch, [slot], [["太苦了。"]] * 3,
    )

    if filler:
        result = gex._generate_perbeat_candidate(scene_contract={}, beat_chain=[])
        assert result["dialogue"] == []
    else:
        with pytest.raises(ValueError, match="line\\(s\\) invalid"):
            gex._generate_perbeat_candidate(scene_contract={}, beat_chain=[])
    assert len(users) == 3


@pytest.mark.parametrize("suffix", ["json", "md"])
def test_export_staging_failure_preserves_complete_previous_version(tmp_path, monkeypatch, suffix):
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    row = _sample_row()
    old = _sample_chat()
    paths = gce.export_gold_chat_files(source_id=row["source_id"], row=row, chat=old)
    old_json = Path(paths["json"]).read_bytes()
    old_md = Path(paths["markdown"]).read_bytes()
    original = Path.write_text
    def fail(path, *args, **kwargs):
        if path.suffix == "." + suffix:
            raise OSError("injected write failure")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "write_text", fail)
    changed = {**old, "scene_title": "new version"}
    with pytest.raises(OSError):
        gce.export_gold_chat_files(source_id=row["source_id"], row=row, chat=changed)
    assert (tmp_path / (row["source_id"] + ".json")).read_bytes() == old_json
    assert (tmp_path / (row["source_id"] + ".md")).read_bytes() == old_md
    assert len(list((tmp_path / ".versions" / row["source_id"]).iterdir())) == 1


def test_db_version_remains_authoritative_when_cache_is_newer(tmp_path, monkeypatch):
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    row = _sample_row()
    old = _sample_chat()
    paths = gce.export_gold_chat_files(source_id=row["source_id"], row=row, chat=old)
    row["payload"] = {"gold_chat_json": paths["json"], "gold_chat_md": paths["markdown"]}
    gce.export_gold_chat_files(source_id=row["source_id"], row=row, chat={**old, "scene_title": "uncommitted"})
    assert gce.load_gold_chat_for_row(row)["daily_story"] == old
    assert gce.gold_chat_summary(row["source_id"], row=row)["scene_title"] == old["scene_title"]


def test_authorized_adaptation_rebuilds_old_contract_from_effective_source(monkeypatch):
    import hashlib
    from app.services.gold_story.collect import llm
    contract, seed, _ = _source_plan_fixture()
    original = "这是未重构前的原始素材，保留以供授权核验。" * 3
    adapted = "用户授权后的新情节，必须据此重新建立契约，不能沿用旧素材。" * 3
    row = {"id": 0, "source_id": "BVadapt", "title": "原视频标题", "structure_type": "N",
           "mechanism": "M6", "story_raw": original, "payload": {
               "bili_title": "原视频角色说明", "story_raw": original,
               "scene_contract": contract, "dialogue_seed": seed,
               "gold_chat_adaptation": {"mode": "authorized_reconstruction", "approved": True,
                   "source_id": "BVadapt", "approved_at": "2026-10-23", "approval_note": "用户允许重构",
                   "original_sha256": hashlib.sha256(original.encode()).hexdigest(),
                   "story_raw": adapted, "title": "重构后的新情节"}}}
    called = []
    def build(**kwargs):
        called.append(kwargs)
        assert kwargs["story_raw"] == adapted
        assert kwargs["video_title"] == "重构后的新情节"
        assert kwargs["h3"]["beat"] == []
        raise ValueError("重构失败必须阻止沿用旧契约")
    monkeypatch.setattr(llm, "build_scene_contract", build)
    with pytest.raises(ValueError, match="阻止沿用旧契约"):
        gc._rebuild_h3a_h3b_on_convert(row)
    assert len(called) == 1
    assert row["payload"]["scene_contract"] == contract


@pytest.mark.parametrize("failure", [None, "daily_write", "converting", "concurrent_edit"])
def test_reimport_invalidates_old_export_and_daily_atomically(app_ctx, tmp_path, monkeypatch, failure):
    import time
    from copy import deepcopy
    from app.config import Config
    from app.repositories import repo_daily_story, repo_gold_story
    from app.services.daily_story.quality import gold_story_review_contract, stamp_story_review_binding
    from app.services.gold_story.gold_chat.import_story import gold_chat_production_eligibility

    sample = _sample_row()
    created = repo_gold_story.insert_or_skip(
        source="bili", source_id=sample["source_id"], url=sample["url"],
        mechanism=sample["mechanism"], structure_type=sample["structure_type"],
        story_raw="重导事务测试的来源原文" * 20, payload=sample["payload"],
        title=sample["title"], conflict_core=sample["conflict_core"], auto_score=0.9,
    )
    gid = created["id"]
    row = repo_gold_story.get_story(gid)
    chat = _sample_chat(); chat["story_type"] = "A"
    chat["quality"] = {"structure_score": 80, "humor": {"funny_score": 11}}
    stamp_story_review_binding(chat, semantic_pass=True, review_contract=gold_story_review_contract(row, chat))
    monkeypatch.setattr(gce, "gold_chat_export_dir", lambda _cfg=None: tmp_path)
    paths = gce.export_gold_chat_files(source_id=row["source_id"], row=row, chat=chat)
    gce._backfill_gold_story_after_export(row, chat=chat, paths=paths, config=Config())
    imported = gc.import_gold_chat_daily_story(repo_gold_story.get_story(gid))
    did = imported["daily_story_id"]
    assert imported["status"] == "active"
    expected = repo_gold_story.get_story(gid, include_payload_snapshot=True)
    before_daily = repo_daily_story.get_story(did)
    old_bytes = {key: Path(path).read_bytes() for key, path in paths.items()}
    update_payload = deepcopy(expected["payload"])
    if failure == "converting":
        assert repo_gold_story.claim_chat_task(gid, {"task_id": "inflight", "status": "running",
                                                   "started_at": time.time(), "expires_at": time.time()+60})
    elif failure == "concurrent_edit":
        repo_gold_story.patch_story_payload(gid, {"user_note": "keep this edit"})
    elif failure == "daily_write":
        def broken(*a, **k): raise RuntimeError("daily write failed")
        monkeypatch.setattr(repo_daily_story, "update_story", broken)
    before_gold = repo_gold_story.get_story(gid)
    def reimport():
        return repo_gold_story.update_story_from_pipeline(
            gid, mechanism=row["mechanism"], structure_type=row["structure_type"], title=row["title"],
            conflict_core=row["conflict_core"], story_raw="新转写提炼出的来源" * 25, payload=update_payload,
            expected_row=expected,
        )
    if failure:
        with pytest.raises(RuntimeError): reimport()
        assert repo_gold_story.get_story(gid) == before_gold
        assert repo_daily_story.get_story(did) == before_daily
    else:
        reimport()
        fresh = repo_gold_story.get_story(gid)
        daily = repo_daily_story.get_story(did)
        assert fresh["payload"]["gold_chat_stale"]
        assert fresh["payload"]["gold_chat_json"] == paths["json"]
        assert gce.load_gold_chat_for_row(fresh) is None
        assert gce.gold_chat_summary(row["source_id"], row=fresh) == {"has_gold_chat": False, "gold_chat_stale": True}
        assert daily["status"] == "review_pending"
        assert daily["story"]["dialogue"] == before_daily["story"]["dialogue"]
        assert daily["story"]["quality"]["source_stale"] is True
        assert daily["job_id"] == before_daily["job_id"]
        # A request holding the pre-reimport snapshot must not erase source_stale.
        with pytest.raises(ValueError, match="素材已重新导入"):
            gc.import_gold_chat_daily_story(expected, force=True)
        assert repo_daily_story.get_story(did) == daily
        assert not gold_chat_production_eligibility(daily["story"], fresh, candidates=[], exclude_story_id=did)["ok"]
        with pytest.raises(ValueError, match="重新转换"):
            gc.import_gold_chat_daily_story(fresh, force=True)
        assert not gold_chat_production_eligibility(chat, fresh, candidates=[], for_export=True)["ok"]
        with pytest.raises(ValueError, match="旧终验结果已失效"):
            gce._backfill_gold_story_after_export(fresh, chat=chat, paths=paths, config=Config())
        # 即使摘要和契约相同，旧日常稿也必须显式换成新发布稿才能恢复。
        new_chat = deepcopy(chat)
        stamp_story_review_binding(new_chat, semantic_pass=True, review_contract=gold_story_review_contract(fresh, new_chat))
        new_paths = gce.export_gold_chat_files(source_id=row["source_id"], row=fresh, chat=new_chat, publish=False)
        gce._backfill_gold_story_after_export(fresh, chat=new_chat, paths=new_paths, config=Config())
        published = repo_gold_story.get_story(gid)
        assert not published["payload"].get("gold_chat_stale")
        assert not gold_chat_production_eligibility(daily["story"], published, candidates=[], exclude_story_id=did)["ok"]
        restored = gc.import_gold_chat_daily_story(published, force=True)
        assert restored["daily_story_id"] == did and restored["status"] == "active"
        assert not restored["daily_story"]["quality"].get("source_stale")
    for key, path in paths.items():
        assert Path(path).read_bytes() == old_bytes[key]


def _source_g_structure_fixture():
    from app.services.daily_story.story_types.g.validate import source_g_binding, G_SOURCE_ASPECTS
    lines = ['你每次弄不明白就让我来收拾。', '这回我真的不知道该从哪儿开始。',
             '先让我看看你到底卡在哪一步。', '就是中间这块，我怎么也拼不上。',
             '这块交给我，你在旁边慢慢看。']
    story = {'story_type': 'G', 'source_link_review': True, 'source_raw': ''.join(lines),
             'source_role_mapping': '姐弟', 'punchline_explain': 'G嘴硬心软',
             'dialogue': [{'speaker': '灿灿' if i % 2 == 0 else '昭昭', 'line': line}
                          for i, line in enumerate(lines)]}
    items = [{'aspect': aspect, 'line': no, 'pass': True, 'quote': lines[no - 1],
              'source_quote': lines[no - 1], 'reason': '数落者态度改变并主动帮助，来源与成稿一致'}
             for aspect, no in zip(G_SOURCE_ASPECTS, [1, 3, 5])]
    story['gold_g_source_structure'] = {'binding': source_g_binding(story), 'items': items}
    return story


@pytest.mark.parametrize('mutation,delegated', [('', True), ('reaction', False), ('same_id', False), ('different_intent', False), ('speaker', False), ('missing_source', False)])
def test_only_distinct_repeated_source_content_defers_to_semantic_review(mutation, delegated):
    from app.services.daily_story.review import _source_repeat_needs_semantic_review
    line = '我那盒彩色铅笔现在不够用了。'
    story = {'source_raw': '原文重复：' + line + line,
             'dialogue': [{'speaker': '昭昭', 'line': line}, {'speaker': '昭昭', 'line': line}],
             'gold_source_line_plan': [{'line': i, 'role': 'content', 'speaker': '昭昭',
                                       'intent': line, 'source_seed_ids': [i]} for i in [1, 2]]}
    if mutation == 'reaction': story['gold_source_line_plan'][1]['role'] = 'reaction'
    if mutation == 'same_id': story['gold_source_line_plan'][1]['source_seed_ids'] = [1]
    if mutation == 'different_intent': story['gold_source_line_plan'][1]['intent'] = '询问学校运动会的时间'
    if mutation == 'speaker': story['dialogue'][1]['speaker'] = '灿灿'
    if mutation == 'missing_source': story['source_raw'] = ''
    assert _source_repeat_needs_semantic_review(story, {'lines': [1, 2]}) is delegated


def test_source_repetition_requires_explicit_pair_review(monkeypatch):
    from app.services.daily_story import review
    story = {'dialogue': [{'speaker': '昭昭', 'line': '还得再确认一下。'}, {'speaker': '昭昭', 'line': '还得再确认一下。'}],
             'gold_source_line_plan': [{'line': i, 'speaker': '昭昭', 'role': 'content', 'source_seed_ids': [i]} for i in [1, 2]]}
    raw = {'source_audit': [{**p, 'pass': True, 'quote': '还得再确认一下', 'reason': '依据来源'} for p in story['gold_source_line_plan']]}
    monkeypatch.setattr(review, '_source_repeat_pairs', lambda _: [[1, 2]])
    assert 'source_repeat_audit' in review._validate_source_audit(raw, story)
    raw['source_repeat_audit'] = [{'lines': [1, 2], 'pass': False,
                                  'quotes': ['还得再确认一下', '还得再确认一下'], 'reason': '没有新回应，属于空转'}]
    assert review._validate_source_audit(raw, story) == ''
    assert review._source_audit_failures(raw)[0]['kind'] == '重复'
    raw['source_repeat_audit'][0]['quotes'][1] = '不存在的证据'
    assert review._validate_source_audit(raw, story)


def test_legacy_source_g_exports_keep_existing_review_contract():
    from app.services.daily_story.review import _validate_source_audit, build_review_prompts
    from app.services.daily_story.story_types.g.quality import score_punchline
    story = _source_g_structure_fixture()
    story.pop('gold_g_source_structure')
    assert _validate_source_audit({'issues': []}, story) == ''
    _, user = build_review_prompts('旧稿', story)
    assert 'G来源结构独立终审' not in user
    assert score_punchline(['心疼', '护短'], [], '你先说', '说好了我给你擦药', story=story)[0] > 0


def test_source_plan_parent_budget_never_deletes_evidence_to_pass():
    story = {'story_type': 'D', 'dialogue': [
        {'speaker': '爸爸', 'line': '学校让我们录一段小视频。'},
        {'speaker': '灿灿', 'line': '我已经把手机准备好了。'},
        {'speaker': '爸爸', 'line': '请把水果一粒一粒递过来。'}],
        'gold_source_line_plan': [{'line': i, 'role': 'content', 'source_seed_ids': [i]} for i in range(1, 4)]}
    from copy import deepcopy
    before = deepcopy(story)
    fixed, changed = gex._trim_gold_chat_mom_lines(story, mom_lines_max=0, dad_lines_max=1, parent_lines_max=1)
    assert fixed == before and story == before and not changed
    with pytest.raises(ValueError, match='爸爸台词须≤1句'):
        gc.validate_gold_chat(fixed, mom_lines_max=0, dad_lines_max=1, parent_lines_max=1)


def test_saved_complete_short_source_uses_local_length_repair_without_lowering_floor(monkeypatch):
    from app.services.gold_story.gold_chat import status
    from copy import deepcopy
    dialogue=[{"speaker":"灿灿" if i%2 else "昭昭", "line":"这是原文中已有问答的完整内容呀。"} for i in range(1,13)]
    plan=[{"line":i,"speaker":r["speaker"],"role":"content","source_seed_ids":[i]} for i,r in enumerate(dialogue,1)]
    candidate={"gold_source_grounded":True,"source_raw":"固定原文", "gold_source_line_plan":plan,
               "dialogue":dialogue,"fill_failures":[[0,"全文","正文总字数须≥216"]]}
    before=deepcopy(candidate);calls=[]
    monkeypatch.setattr(status,"gold_chat_recovery",lambda r:{"revision":"same","candidate":candidate})
    def revise(chat,exc,**kw):
        calls.append(str(exc));out=deepcopy(chat)
        for i in [1,2,3]:out["dialogue"][i-1]["line"]="原"*23+"。"
        return out,[1,2,3]
    monkeypatch.setattr(gc,"_try_revise_draft",revise)
    out=gc._recover_source_shape_candidate({})
    assert out is not None and gc.dialogue_total_chars(out)>=216
    assert out["dialogue"][3:]==before["dialogue"][3:]
    assert candidate==before and len(calls)==1
    assert "总字数须≥216" in calls[0]


def test_source_candidate_already_valid_under_fixed_rules_needs_no_regeneration(monkeypatch):
    from app.services.gold_story.gold_chat import status
    rows=[{"speaker":"灿灿" if i%2 else "昭昭","line":"继续核对原文里已有的问答内容与人物称呼。"} for i in range(1,13)]
    candidate={"gold_source_grounded":True,"source_raw":"固定原文", "dialogue":rows,
               "gold_source_line_plan":[{"line":i,"speaker":r["speaker"],"role":"content","source_seed_ids":[i]} for i,r in enumerate(rows,1)]}
    monkeypatch.setattr(status,"gold_chat_recovery",lambda r:{"revision":"unchanged","candidate":candidate})
    monkeypatch.setattr(gc,"_try_revise_draft",lambda *a,**k:pytest.fail("valid candidate must continue to final audit without rewrite"))
    out=gc._recover_source_shape_candidate({})
    assert out==candidate and out is not candidate


@pytest.mark.parametrize("same_source",[True,False])
def test_source_recovery_keeps_latest_revised_candidate_before_failed_regeneration(monkeypatch,same_source):
    from copy import deepcopy
    from app.services.gold_story.gold_chat import status
    rows=[{"speaker":"灿灿" if i%2 else "昭昭","line":"继续核对原文里已有的问答内容与人物称呼。"} for i in range(1,13)]
    plan=[{"line":i,"role":"content","speaker":r["speaker"],"source_seed_ids":[i]} for i,r in enumerate(rows,1)]
    revised={"gold_source_grounded":True,"source_raw":"固定原文" if same_source else "另一原文","gold_beat_chain":[{"speaker":"灿灿","intent":"问原事"}],"dialogue":rows,"gold_source_line_plan":plan}
    failed=deepcopy(revised);failed["source_raw"]="固定原文";failed["dialogue"][0]["line"]="原"*26+"。";failed["fill_failures"]=[[1,"坏句","缺少关键来源事实"]]
    row={"payload":{"gold_chat_last_timing":{"attempts":[{"stage":"revise","status":"candidate","candidate":revised}]}}}
    monkeypatch.setattr(status,"gold_chat_recovery",lambda r:{"revision":"bound","candidate":failed})
    monkeypatch.setattr(gc,"_try_revise_draft",lambda *a,**k:pytest.fail("no full regeneration"))
    out=gc._recover_source_shape_candidate(row)
    if same_source:
        assert out["dialogue"]==revised["dialogue"] and out is not revised
    else:
        assert out is None


def _verified_source_ledger_row():
    row=_sample_row();row["id"]=0
    row["payload"]["story_raw"]="姐姐问弟弟彩笔应该怎么分，弟弟说一人六支，姐姐拿走六支彩色的，弟弟提出一起画，两人决定合用。"*2
    rows=[{"speaker":speaker,"intent":text,"source_refs":[i]} for i,(speaker,text) in enumerate([
        ("灿灿","你说彩笔怎么分"),("昭昭","一人六支"),("昭昭","不如一起画"),("灿灿","好，一起画")],1)]
    ledger={"roles":{"S1":{"kind":"child"},"S2":{"kind":"child"}},
            "turns":[{"id":i,"source_line":i,"quote":row["intent"],"role":"S1" if row["speaker"]=="灿灿" else "S2","kind":"speech","literal_only":False} for i,row in enumerate(rows,1)],
            "closing_turn_ids":[4],"required_source_lines":[1,2,3,4]}
    row["payload"]["scene_contract"]={"story_type":"N","source_grounded":True,"characters":["昭昭","灿灿"],
        "mom_lines_max":0,"location":"客厅","object":"彩笔","conflict":"如何分彩笔","closing_intent":"一起画",
        "beat_chain":[{**item,"min_turns":3} for item in rows],"source_role_ledger":ledger,"source_role_cast":{"S1":"灿灿","S2":"昭昭"}}
    row["payload"]["dialogue_seed"]=rows
    return row


def test_source_mapping_repairs_order_once_without_rebuilding_source_or_cast(monkeypatch):
    from copy import deepcopy
    contract,seed,_=_source_plan_fixture();seed.insert(4,{"speaker":"灿灿","intent":"同一事件中的独立追问内容"})
    original=deepcopy(seed);ids=[1,2,3,4,4,4,5,6,6,7];calls=[];mapping_calls=[]
    def chat(system,user,**kwargs):
        calls.append(system)
        if "一条 seed 是不可拆分的素材单元" in system:
            mapping_calls.append(user);mapping=list(ids)
            if len(mapping_calls)==1:mapping[2]=1
            return {"assignments":[{"seed_id":i,"beat":no} for i,no in enumerate(mapping,1)]}
        skeleton=gex._source_plan_skeleton(contract,contract["beat_chain"],seed,source_beats=ids)
        reactions=iter(["听完刚才的话再确认那个问题","对已经说出的理由提出具体疑问","用前一句提到的东西来作比较","接着刚说到的结果问个明白"])
        return {"lines":[{"i":i,"line":next(reactions)} for i,row in enumerate(skeleton,1) if row["role"]=="reaction"]}
    monkeypatch.setattr(gex,"_chat_json",chat)
    plan=gex._build_source_line_plan(scene_contract=contract,beat_chain=contract["beat_chain"],seed=seed,story_raw="完整源故事",temperature=.4)
    assert len(mapping_calls)==2 and "上一版索引协议错误" in mapping_calls[1]
    assert seed==original and [r["intent"] for r in plan if r["role"]=="content"]==[r["intent"] for r in seed]


def test_source_parent_short_units_compact_without_losing_ownership_or_source_ids():
    from copy import deepcopy
    contract,seed,_=_source_plan_fixture();seed.insert(1,{"speaker":"妈妈","intent":"补充同一事实短句"})
    before=deepcopy(seed)
    plan=gex._source_plan_skeleton(contract,contract["beat_chain"],seed)
    merged=[row for row in plan if len(row["source_seed_ids"])>1]
    assert len(merged)==1 and merged[0]["speaker"]=="妈妈" and merged[0]["source_seed_ids"]==[1,2]
    assert sum(row["speaker"]=="妈妈" for row in plan)==2
    assert [ref for row in plan for ref in row["source_seed_ids"]]==list(range(1,len(seed)+1))
    assert seed==before and len(plan)>=12
    declared={str(b):[ref for row in plan if row["beat"]==b for ref in row["source_seed_ids"]] for b in range(1,8)}
    _,errors=gex._validate_source_line_plan({"lines":plan,"beat_sources":declared},scene_contract=contract,beat_chain=contract["beat_chain"],seed=seed,validate_intents=False)
    assert not errors


@pytest.mark.parametrize("story_type,mechanism", [("K","M1"),("C","M2"),("I","M1"),("H","M5"),("J","M1")])
def test_locked_source_finalize_keeps_rows_and_runs_real_acceptance_loop(monkeypatch,story_type,mechanism):
    from copy import deepcopy
    from app.services.gold_story.gold_chat import convert as convert
    chat=_sample_chat();chat["story_type"]=story_type
    chat["gold_source_line_plan"]=[{"line":i,"speaker":row["speaker"],"role":"content","source_seed_ids":[i]}
                                   for i,row in enumerate(chat["dialogue"],1)]
    original=deepcopy(chat);seen=[]
    def validate(candidate,**kwargs):
        seen.append("validate")
        assert candidate["dialogue"]==original["dialogue"]
    def score(candidate,row):seen.append("score");return candidate
    def gate(candidate):seen.append("gate");return 80
    def accept(candidate,row,**kwargs):
        seen.append("accept")
        assert candidate["dialogue"]==original["dialogue"]
        assert candidate["gold_source_line_plan"]==original["gold_source_line_plan"]
        return candidate
    monkeypatch.setattr(convert,"validate_gold_chat",validate)
    monkeypatch.setattr(convert,"_attach_gold_chat_structure_score",score)
    monkeypatch.setattr(convert,"_gate_gold_chat_structure_score",gate)
    monkeypatch.setattr(gcf,"run_gold_chat_final_acceptance",accept)
    monkeypatch.setattr(gcf,"_finalize_k_pre_validate",lambda *a,**k:pytest.fail("locked source cannot receive K template"))
    monkeypatch.setattr(gcf,"_ensure_gold_chat_min_chars",lambda *a,**k:pytest.fail("locked source cannot receive padding"))
    row={"structure_type":story_type,"mechanism":mechanism,"payload":{"scene_contract":{"characters":["昭昭","灿灿"],"mom_lines_max":0}}}
    result,points=gcf.run_gold_chat_finalize(chat,row,sid="fixed-source",norm_notes=[],payload0={},st0=story_type,mech0=mechanism)
    assert points==80 and result["dialogue"]==original["dialogue"]
    assert seen==["validate","score","gate","accept"]


def _canonical_rebuild_audit_fixture():
    from copy import deepcopy
    from app.services.gold_story.collect import source_record
    row=_verified_source_ledger_row()
    facts=[{"actor_ids":["S1" if item["speaker"]=="灿灿" else "S2"],
            "text":item["intent"],"kind":"spoken","required":True,"evidence_time_sec":i}
           for i,item in enumerate(row["payload"]["dialogue_seed"],1)]
    record={"version":source_record.VERSION,"model":"test","input_video_sha256":"video","event_window":None,
        "source":{"has_complete_event":True,"confidence":.9,"source_type":"field",
                  "source_story":row["payload"]["story_raw"],"actors":[{"id":"S1","kind":"child","label":"姐姐"},
                  {"id":"S2","kind":"child","label":"弟弟"}],"facts":facts,"closing_fact_indices":[4],
                  "critical_uncertainties":[],"reason":"完整已有来源"}}
    record["record_hash"]=source_record._content_hash(record)
    row["payload"]["source_fact_record"]=record
    row["payload"]["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    contract=deepcopy(row["payload"]["scene_contract"]);contract["conflict"]="保留原有彩笔分配事实，明确两人共用"
    return row,contract,deepcopy(row["payload"]["dialogue_seed"])


def test_failed_rebuilt_source_audit_keeps_original_contract_and_never_persists(monkeypatch):
    from copy import deepcopy
    from app.services.gold_story.collect import review,llm
    row,contract,seed=_canonical_rebuild_audit_fixture();row["id"]=77;row["_gold_chat_rebuild_contract"]="已核实旧分工错误"
    before=deepcopy(row);writes=[]
    monkeypatch.setattr(gc,"_failed_contract_source_conflicts",lambda *args:[])
    monkeypatch.setattr(llm,"build_scene_contract",lambda **kwargs:deepcopy(contract))
    monkeypatch.setattr(llm,"build_dialogue_seed",lambda **kwargs:{"dialogue_seed":deepcopy(seed),"speaker_map_note":"新分工"})
    monkeypatch.setattr(review,"audit_story",lambda **kwargs:{"pass":False,"reject_reasons":["mapped_roles_age_incompatible"],"stage":"age"})
    monkeypatch.setattr(gc.repo_gold_story,"patch_story_payload",lambda *args:writes.append(args))
    monkeypatch.setattr(gc.repo_gold_story,"update_conflict_core",lambda *args:writes.append(args))
    with pytest.raises(llm.SourceRejected,match="重建来源计划未通过H4") as raised:
        gc._rebuild_h3a_h3b_on_convert(row)
    assert raised.value.diagnostics["stage"]=="H4a" and not writes and row==before



def test_approved_rebuilt_source_mapping_is_persisted_with_exact_audit_hashes(monkeypatch):
    from copy import deepcopy
    from app.services.gold_story.collect import review,llm,source_record
    row,contract,seed=_canonical_rebuild_audit_fixture();row["id"]=78;row["_gold_chat_rebuild_contract"]="修复已核实旧分工"
    before=deepcopy(row);writes=[]
    monkeypatch.setattr(gc,"_failed_contract_source_conflicts",lambda *args:[])
    monkeypatch.setattr(llm,"build_scene_contract",lambda **kwargs:deepcopy(contract))
    monkeypatch.setattr(llm,"build_dialogue_seed",lambda **kwargs:{"dialogue_seed":deepcopy(seed),"speaker_map_note":"新分工"})
    monkeypatch.setattr(review,"audit_story",lambda **kwargs:{"pass":True,"reject_reasons":[],"stage":"age"})
    monkeypatch.setattr(gc.repo_gold_story,"patch_story_payload",lambda gid,patch:writes.append(deepcopy(patch)))
    monkeypatch.setattr(gc.repo_gold_story,"update_conflict_core",lambda *args:None)
    value=gc._rebuild_h3a_h3b_on_convert(row);assert len(writes)==1 and row==before
    saved=writes[0];proof=saved["gold_chat_rebuilt_source_audit"]
    assert proof["audit"]["pass"] is True
    assert proof["contract_hash"]==source_record._hash(saved["scene_contract"])
    assert proof["seed_hash"]==source_record._hash(saved["dialogue_seed"])
    assert proof==value["payload"]["gold_chat_rebuilt_source_audit"]


def test_rebuilt_source_audit_execution_failure_does_not_become_content_approval(monkeypatch):
    from app.services.gold_story.collect import review,llm
    row,contract,seed=_canonical_rebuild_audit_fixture()
    def fail(**kwargs):raise llm.ModelOutputError("provider response incomplete")
    monkeypatch.setattr(review,"audit_story",fail)
    with pytest.raises(llm.ModelOutputError,match="provider response incomplete"):
        gc._audit_rebuilt_source_mapping(row,h3={},contract=contract,seed=seed,seed_metadata={},source_title="",conflict_core="")



def _compact_source_review_fixture():
    story={"dialogue":[{"speaker":"昭昭","line":"我选的就是这个小汽车。"}],
           "gold_source_line_plan":[{"line":1,"speaker":"昭昭","role":"content","source_seed_ids":[7]}]}
    raw={"issues":[],"source_audit":[{"line":1,"pass":True,"quote":"我选的就是这个小汽车","reason":"现有选择对象和发言人一致"}],
         "humor":{"funny_score":12,"best_moment":"我选的就是这个小汽车","humor_type":"natural"}}
    return story,raw


@pytest.mark.parametrize("outer_seconds",[0,5,120])
@pytest.mark.parametrize("provider_fails",[False,True])
def test_export_review_call_caps_existing_deadline_and_always_restores_context(monkeypatch,outer_seconds,provider_fails):
    from copy import deepcopy
    from time import monotonic
    from types import SimpleNamespace
    from app.services.daily_story.review import run_export_semantic_review
    from app.services.llm import llm_mgr
    from app.services.llm.llm_mgr import llm_deadline
    story,raw=_compact_source_review_fixture();deadline=monotonic()+outer_seconds if outer_seconds else 0.0
    token=llm_deadline.set(deadline);calls=[]
    def respond(*args,**kwargs):
        remaining=llm_deadline.get()-monotonic();calls.append(remaining)
        assert 0<remaining<=min(outer_seconds or 60,60)
        if provider_fails:raise RuntimeError("temporary provider connection failure")
        return deepcopy(raw),None
    monkeypatch.setattr(llm_mgr,"_get_client",lambda:SimpleNamespace(_chat_json=respond))
    try:
        result=run_export_semantic_review("选择玩具",story)
        assert result.completed is (not provider_fails) and len(calls)==1
        assert llm_deadline.get()==deadline
    finally:llm_deadline.reset(token)


@pytest.mark.parametrize('stage', ['contract', 'seed'])
def test_canonical_planning_errors_do_not_fall_back_to_unaudited_old_plan(monkeypatch, stage):
    from copy import deepcopy
    from app.services.gold_story.collect import llm
    row, contract, seed = _canonical_rebuild_audit_fixture()
    # A partial migration must fail explicitly, even without a ledger in the old contract.
    row['payload']['scene_contract'] = {}
    before = deepcopy(row)
    def fail(**kwargs): raise llm.ModelOutputError('provider planning failure')
    monkeypatch.setattr(llm, 'build_scene_contract', fail if stage == 'contract' else lambda **k: {'story_type': 'N'})
    monkeypatch.setattr(llm, 'build_dialogue_seed', fail)
    writes = []
    monkeypatch.setattr(gc.repo_gold_story, 'patch_story_payload', lambda *a: writes.append(a))
    with pytest.raises(llm.ModelOutputError, match='provider planning failure'):
        gc._rebuild_h3a_h3b_on_convert(row)
    assert writes == [] and row == before


def _single_source_mainline_fixture():
    speakers = ['爸爸', '昭昭', '灿灿', '昭昭', '昭昭', '昭昭', '爸爸', '爸爸', '爸爸', '爸爸', '爸爸', '昭昭']
    seed = [{'speaker': who, 'intent': f'第{i}项既有不同对白。', 'material_kind': 'speech',
             'source_refs': [i], 'addressee': '昭昭' if who == '爸爸' else '爸爸'}
            for i, who in enumerate(speakers, 1)]
    sc = {'story_type': 'J', 'source_grounded': True, 'characters': ['爸爸', '昭昭', '灿灿'],
          'mom_lines_max': 0, 'dad_lines_max': 6, 'parent_lines_max': 6,
          'source_role_cast': {'S1': '昭昭', 'S2': '爸爸'},
          'source_role_ledger': {'source_actor_registry': True, 'roles': {
              'S1': {'kind': 'child'}, 'S2': {'kind': 'parent'}}},
          'beat_chain': [{'beat': i, 'min_turns': 1, **unit} for i, unit in enumerate(seed, 1)]}
    return sc, seed


@pytest.mark.parametrize('mutation', ['extra_reaction', 'main_reaction', 'missing_content_reference'])
def test_single_source_mainline_is_rechecked_on_actual_final_plan(mutation):
    sc, seed = _single_source_mainline_fixture()
    plan, _ = gex._source_material_skeleton(sc, sc['beat_chain'], seed)
    if mutation == 'extra_reaction':
        plan.insert(7, {'beat': 7, 'speaker': '灿灿', 'role': 'reaction', 'intent': '新增辅助行',
                        'source_plan': True, 'source_seed_ids': []})
        assert not gex._source_single_child_mainline(sc, plan)
    elif mutation == 'main_reaction':
        plan[4].update(role='reaction', source_seed_ids=[])
    else:
        plan[4]['source_seed_ids'] = []
    assert any('同一说话人' in error for error in gex._validate_line_plan(plan,
        scene_contract=sc, beat_chain=sc['beat_chain'], target_lines=len(plan), validate_intents=False))


def _natural_source_short_story():
    lines = [('灿灿', '妈妈，外卖是谁的？'), ('妈妈', '邻居阿姨暂放的。'),
             ('昭昭', '那鱼有营养，你怎么不吃？'), ('妈妈', '你们先吃，我再吃。')]
    return {'story_type': 'J', 'gold_source_grounded': True,
        'source_raw': '孩子问外卖归属，母亲说邻居暂放；孩子问鱼有营养母亲为何不吃，母亲让他们先吃。',
        'dialogue': [{'speaker': who, 'line': line} for who, line in lines],
        'gold_source_line_plan': [{'line': i, 'role': 'content', 'speaker': who, 'source_seed_ids': [i]}
                                 for i, (who, _) in enumerate(lines, 1)],
        '_gold_chat_mom_lines_max': 2, '_gold_chat_dad_lines_max': 0, '_gold_chat_parent_lines_max': 2}


def test_source_evidence_does_not_exempt_original_body_floors_or_hard_errors():
    from copy import deepcopy
    from app.services.gold_story.gold_chat.validate import validate_chat_hard, gold_chat_effective_min_chars
    story = _natural_source_short_story()
    assert gold_chat_effective_min_chars(story['dialogue'], story=story) == 240
    assert any('正文总字数须≥' in reason for reason in validate_chat_hard(story))
    assert any('对白句数须≥' in reason for reason in validate_chat_hard(story))
    creative = deepcopy(story);creative.pop('gold_source_grounded')
    assert any('正文总字数须≥' in reason for reason in validate_chat_hard(creative))
    assert any('对白句数须≥' in reason for reason in validate_chat_hard(creative))
    overlong = deepcopy(story);overlong['dialogue'][0]['line'] = '外' * 25
    assert any('单句过长' in reason for reason in validate_chat_hard(overlong))
    empty = deepcopy(story);empty['dialogue'][0]['line'] = ''
    assert any('line 为空' in reason for reason in validate_chat_hard(empty))


def test_source_short_answer_is_not_padded_but_still_rejects_empty_or_overlong():
    slot = {'source_plan': True, 'speaker': '昭昭', 'intent': '明确拒绝出售'}
    assert not gex._perbeat_check(slot, '不卖。', [])
    assert gex._perbeat_check(slot, '', [])
    assert gex._perbeat_check(slot, '不' * 25 + '。', [])
