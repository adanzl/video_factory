"""金故事 H0c 逐字稿修复测试。"""

from __future__ import annotations

import pytest
import hashlib
import json

from app.services.gold_story.collect import llm as llm_steps
from app.services.gold_story.transcript import format_dialogue_transcript


@pytest.fixture(autouse=True)
def default_transcript_model(monkeypatch):
    monkeypatch.setattr(llm_steps.get_settings(), "gold_story_transcript_repair_model", None)


def _transcript_evidence():
    return [{"source": "ocr", "text": "妈妈问今晚谁洗碗\n弟弟说轮到姐姐\n姐姐拿出值日表说今天轮到你"},
            {"source": "asr", "text": "妈妈闻今晚谁洗晚弟弟说轮到节节节节拿出纸日表说今天轮到你"}]


def _transcript_review(**changes):
    return {"content_complete": True, "key_facts_supported": True, "no_critical_conflict": True,
            "partial_scene_only": False, "material_issues": [],
            "reason": "两路可核实问答与值日表结果", **changes}


def _supported_transcript_issues(issues):
    return {"checks": [{"issue_index": i + 1, "verdict": "supported", "reason": "核对原文确认存在实质问题"}
                       for i, _ in enumerate(issues)]}


def test_reconcile_uses_only_original_source_and_independent_review(monkeypatch):
    prompts = []
    def chat(system, user):
        prompts.append((system, user))
        if len(prompts) == 1:
            return {"source": "ocr", "reason": "首轮独有的选择理由", "text": "模型伪造正文"}
        assert "首轮独有的选择理由" not in user
        assert "模型伪造正文" not in user
        return _transcript_review()
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    evidence = _transcript_evidence()
    result = llm_steps.reconcile_transcripts(evidence)
    assert result["status"] == "resolved"
    assert result["text"] == evidence[0]["text"]
    assert len(prompts) == 2
    result["text"] = "被修改的缓存正文"
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: pytest.fail("相同证据应复用裁决"))
    assert llm_steps.reconcile_transcripts(evidence, previous=result)["text"] == evidence[0]["text"]


@pytest.mark.parametrize("change", [
    {"content_complete": False}, {"key_facts_supported": False},
    {"no_critical_conflict": False}, {"partial_scene_only": True},
])
def test_reconcile_reviewer_can_veto_choice(monkeypatch, change):
    kinds = {"content_complete": "missing_fact", "key_facts_supported": "unsupported_fact",
             "no_critical_conflict": "conflicting_fact", "partial_scene_only": "partial_event"}
    issue = {"kind": kinds[next(iter(change))], "source": "ocr", "quote": "妈妈问今晚谁洗碗",
             "fact": "谁承担洗碗任务尚未核实", "impact": "影响事件起因及责任归属"}
    answers = iter([{"source": "ocr", "reason": "先选择"},
                    _transcript_review(material_issues=[issue], **change), _supported_transcript_issues([issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    result = llm_steps.reconcile_transcripts(_transcript_evidence())
    assert result["status"] == "unresolved"
    assert "text" not in result


@pytest.mark.parametrize("issues", [None, "缺结尾", [], [
    {"kind": "missing_fact", "source": "asr", "quote": "模型自己补写的原文",
     "fact": "缺少结局", "impact": "无法确认最终结果"},
], [
    {"kind": "missing_fact", "source": "title", "quote": "妈妈问今晚谁洗碗",
     "fact": "缺少起因", "impact": "无法确认事件"},
], [
    {"kind": "missing_fact", "source": "ocr", "quote": "妈妈问今晚谁洗碗",
     "fact": "", "impact": "漏了一句话"},
]])
def test_reconcile_failure_requires_traceable_material_fact(monkeypatch, issues):
    answers = iter([{"source": "ocr", "reason": "选择原始来源"},
                    _transcript_review(content_complete=False, material_issues=issues)])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    with pytest.raises(llm_steps.ModelOutputError, match="material"):
        llm_steps.reconcile_transcripts(_transcript_evidence())


def test_reconcile_positive_flags_cannot_hide_material_conflict(monkeypatch):
    issue = {"kind": "conflicting_fact", "source": "ocr", "quote": "今天轮到你",
             "fact": "责任归属有冲突", "impact": "无法确认由谁执行"}
    answers = iter([{"source": "ocr", "reason": "选择原始来源"},
                    _transcript_review(material_issues=[issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    with pytest.raises(llm_steps.ModelOutputError, match="matching material evidence"):
        llm_steps.reconcile_transcripts(_transcript_evidence())


def test_reconcile_missing_ending_stays_unresolved_with_original_evidence(monkeypatch):
    evidence = [{"source": "ocr", "text": "谁负责洗碗？\n今天轮到弟弟。"},
                {"source": "asr", "text": "谁负责洗碗？\n今天轮到弟弟。\n弟弟看完值日表，承认今天确实轮到自己。"}]
    issue = {"kind": "partial_event", "source": "asr", "quote": "弟弟看完值日表，承认今天确实轮到自己。",
             "fact": "弟弟核对值日表后承认责任", "impact": "候选漏掉实际已有的事件收束"}
    answers = iter([{"source": "ocr", "reason": "选较短的一路"}, _transcript_review(
        content_complete=False, partial_scene_only=True, material_issues=[issue]), _supported_transcript_issues([issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    result = llm_steps.reconcile_transcripts(evidence)
    assert result["status"] == "unresolved"
    assert result["review"]["material_issues"] == [issue]
    assert "text" not in result


def test_reconcile_negative_evidence_is_extracted_from_original_source_line(monkeypatch):
    evidence = _transcript_evidence()
    quote = evidence[0]["text"].splitlines()[2]
    issue = {"kind": "unsupported_fact", "source": "ocr", "quote_index": 3,
             "quote": "模型抄错的引文", "fact": "轮值归属无法核实", "impact": "影响谁负责洗碗"}
    answers = iter([{"source": "ocr", "reason": "选择原始来源"},
                    _transcript_review(key_facts_supported=False, material_issues=[issue]), _supported_transcript_issues([issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    result = llm_steps.reconcile_transcripts(evidence)
    assert result["status"] == "unresolved"
    assert result["review"]["material_issues"][0]["quote"] == quote
    assert "text" not in result


def test_one_source_fact_can_explain_multiple_negative_review_flags(monkeypatch):
    issue = {"kind": "partial_event", "source": "ocr", "quote_index": 1,
             "fact": "只有追问，无法确认实际回应与结局", "impact": "不能还原完整事件"}
    answers = iter([{"source": "ocr", "reason": "选择原始来源"}, _transcript_review(
        content_complete=False, key_facts_supported=False, partial_scene_only=True,
        material_issues=[issue]), _supported_transcript_issues([issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    result = llm_steps.reconcile_transcripts(_transcript_evidence())
    assert result["status"] == "unresolved"
    assert result["review"]["material_issues"][0]["quote"] == "妈妈问今晚谁洗碗"
    assert "text" not in result


@pytest.mark.parametrize("index", [0, 4, -1, True, 1.0, "1"])
def test_reconcile_rejects_invalid_original_evidence_line_index(monkeypatch, index):
    issue = {"kind": "unsupported_fact", "source": "ocr", "quote_index": index,
             "fact": "轮值归属无法核实", "impact": "影响事件事实"}
    answers = iter([{"source": "ocr", "reason": "选择原始来源"},
                    _transcript_review(key_facts_supported=False, material_issues=[issue])])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
    with pytest.raises(llm_steps.ModelOutputError, match="invalid evidence index"):
        llm_steps.reconcile_transcripts(_transcript_evidence())


@pytest.mark.parametrize("field", ["content_complete", "key_facts_supported", "no_critical_conflict", "partial_scene_only"])
def test_reconcile_rejects_missing_or_string_review_flags(monkeypatch, field):
    for value in [None, "true", 1]:
        answers = iter([{"source": "asr", "reason": "先选择"}, _transcript_review(**{field: value})])
        monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: next(answers))
        with pytest.raises(llm_steps.ModelOutputError, match="JSON boolean"):
            llm_steps.reconcile_transcripts(_transcript_evidence())


def test_reconcile_invalid_source_unresolved_and_changed_evidence(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: {"source": "merged", "reason": "混编"})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps.reconcile_transcripts(_transcript_evidence())
    calls = []
    def unresolved(*args):
        calls.append(args)
        return {"source": "unresolved", "reason": "两路数字矛盾无法核实"}
    monkeypatch.setattr(llm_steps, "_chat_json", unresolved)
    evidence = _transcript_evidence()
    old = llm_steps.reconcile_transcripts(evidence)
    assert "text" not in old
    evidence[0]["text"] += "新证据"
    new = llm_steps.reconcile_transcripts(evidence, previous=old)
    assert old["evidence_hash"] != new["evidence_hash"]
    assert len(calls) == 2


def test_reconcile_does_not_truncate_or_invent_missing_evidence(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: pytest.fail("证据不足不得调用模型"))
    assert llm_steps.reconcile_transcripts([])["status"] == "unresolved"
    evidence = _transcript_evidence()
    assert llm_steps.reconcile_transcripts(evidence[:1])["status"] == "unresolved"
    evidence[0]["text"] = "字" * 12001
    assert llm_steps.reconcile_transcripts(evidence)["reason"] == "evidence_too_large"


def test_reconcile_compacts_long_evidence_without_losing_facts_or_timing(monkeypatch):
    evidence = _transcript_evidence()
    segments = [{"timestamp_sec": i * 0.8, "end_sec": (i + 1) * 0.8,
                 "speaker": "未知", "text": f"第{i}句：不是十元，是十一元。", "confidence": 0.98765}
                for i in range(500)]
    evidence[0]["segments"] = segments
    evidence[0]["text"] = "\n".join(row["text"] for row in segments)
    original = [{"source": x["source"], "text": x["text"], "segments": x.get("segments", []),
                 "avg_confidence": None, "engine": None} for x in evidence]
    raw = json.dumps(original, ensure_ascii=False, sort_keys=True)
    assert len(raw) > 48000
    old = {"version": "whole_source_v2", "evidence_hash": hashlib.sha256(("whole_source_v2\n" + raw).encode()).hexdigest(),
           "status": "unresolved", "reason": "evidence_too_large"}
    calls = []
    def chat(system, user):
        calls.append(user)
        packed = json.loads(user.split("\n【候选来源】")[0])
        assert packed[0]["text"] == evidence[0]["text"]
        table = packed[0]["segments"]
        assert [dict(zip(table["columns"], row)) for row in table["rows"]] == segments
        assert len(json.dumps(packed, ensure_ascii=False, separators=(",", ":"))) < 48000
        return {"source": "ocr", "reason": "完整原文可核实"} if len(calls) % 2 else _transcript_review()
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.reconcile_transcripts(evidence, previous=old)
    assert result["status"] == "resolved" and result["text"] == evidence[0]["text"]
    assert len(calls) == 2
    assert llm_steps.reconcile_transcripts(evidence, previous=result) == result
    assert len(calls) == 2
    segments[-1]["end_sec"] += 0.2
    changed = llm_steps.reconcile_transcripts(evidence, previous=result)
    assert changed["evidence_hash"] != result["evidence_hash"]
    assert len(calls) == 4


def test_reconcile_keeps_heterogeneous_segment_fields(monkeypatch):
    evidence = _transcript_evidence()
    evidence[0]["segments"] = [{"text": "别拿", "start": 0}, {"text": "拿两个", "start": 1, "speaker": "妈妈"}]
    def chat(system, user):
        assert json.loads(user)[0]["segments"] == evidence[0]["segments"]
        return {"source": "unresolved", "reason": "不能确认否定"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    assert llm_steps.reconcile_transcripts(evidence)["status"] == "unresolved"


def test_reconcile_preserves_semantic_evidence_without_duplicate_visual_and_word_diagnostics(monkeypatch):
    evidence = _transcript_evidence()
    segment = {"text": evidence[0]["text"], "start": 0.0, "end": 8.0, "confidence": 0.93,
               "observations": [{"image_path": "frame.jpg", "box": [[0, 0], [400, 0], [400, 40], [0, 40]]}] * 1000,
               "words": [{"word": "对白", "start": 0.0, "end": 0.4, "probability": 0.93}] * 1000}
    evidence[0]["segments"] = [segment]
    calls = []
    def chat(_system, user):
        calls.append(user)
        data = json.loads(user.split("\n【候选来源】")[0])
        table = data[0]["segments"]
        decoded = [dict(zip(table["columns"], row)) for row in table["rows"]]
        assert data[0]["text"] == evidence[0]["text"]
        assert decoded == [{k: v for k, v in segment.items() if k not in {"observations", "words"}}]
        return {"source": "ocr", "reason": "完整来源"} if len(calls) % 2 else _transcript_review()
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.reconcile_transcripts(evidence)
    assert result["status"] == "resolved"
    assert len(segment["observations"]) == 1000 and len(segment["words"]) == 1000
    segment["observations"].append({"image_path": "changed.jpg"})
    updated = llm_steps.reconcile_transcripts(evidence, previous=result)
    assert updated["evidence_hash"] != result["evidence_hash"]
    assert len(calls) == 4


def test_reconcile_still_rejects_oversized_compact_evidence(monkeypatch):
    evidence = _transcript_evidence()
    evidence[0]["segments"] = [{"text": "不可截断的证据" * 8000, "start": 0}]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: pytest.fail("超预算不得静默截断"))
    assert llm_steps.reconcile_transcripts(evidence)["reason"] == "evidence_too_large"


def test_repair_source_audit_rejects_unfaithful_output(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: {"faithful": False, "event_complete": True, "omitted_event_evidence": [], "reason": "添加原文没有的动作"})
    with pytest.raises(llm_steps.ModelOutputError, match="unfaithful"):
        llm_steps.review_transcript_repair(transcript="妈妈让弟弟洗碗", repaired="弟弟把碗摔了")


def test_format_dialogue_transcript():
    lines = [
        {"speaker": "妈妈", "text": "快睡吧"},
        {"speaker": "宝宝", "text": "不要"},
    ]
    assert format_dialogue_transcript(lines) == "妈妈：快睡吧\n宝宝：不要"


def test_repair_transcript_rejects_low_confidence(monkeypatch):
    def fake_chat(_system: str, _user: str) -> dict:
        return {
            "lines": [
                {"speaker": "妈妈", "text": "睡吧", "source_quote": "睡吧", "status": "ok"},
                {"speaker": "宝宝", "text": "不睡", "source_quote": "不睡", "status": "ok"},
            ],
            "repair_confidence": 0.2,
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    with pytest.raises(ValueError, match="H0c low repair_confidence"):
        llm_steps.repair_transcript(title="测试", transcript="睡吧 不睡")


def test_repair_transcript_ok(monkeypatch):
    def fake_chat(_system: str, _user: str) -> dict:
        return {
            "speakers": ["妈妈", "宝宝"],
            "lines": [
                {"speaker": "妈妈", "text": "十二点了还不睡？", "source_quote": "十二点了还不睡？", "status": "ok"},
                {"speaker": "宝宝", "text": "谁12点不到天亮", "source_quote": "谁12点不到天亮", "status": "ok"},
            ],
            "repair_confidence": 0.82,
            "repair_notes": "标题暗示母子对话",
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.repair_transcript(
        title="深夜对话",
        transcript="十二点了还不睡？\n谁12点不到天亮",
        description="宝宝和妈妈",
    )
    assert out["repair_confidence"] == 0.82
    assert len(out["lines"]) == 2
    assert out["lines"][0]["speaker"] == "未知"


def test_trim_story_raw(monkeypatch):
    long_text = "姐弟抢遥控器，弟弟放狠话要回家，姐姐嘴硬后又追上去问明天还玩吗。" * 20

    def fake_chat(_system: str, _user: str) -> dict:
        if "摘要压缩事实审核员" in _system:
            return {"faithful": True, "complete": True, "reason": "重复内容，关键事件完整"}
        return {
            "story_raw": long_text[:200],
            "trim_notes": "删重复",
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.trim_story_raw(long_text, max_chars=380)
    assert len(out) <= 380
    assert len(out) >= 80


def test_trim_story_raw_skips_when_short():
    text = "短故事" * 20
    assert llm_steps.trim_story_raw(text, max_chars=380) == text


def test_trim_retries_locally_and_never_uses_lossy_summary_as_source(monkeypatch):
    original = "姐姐承诺写完题再收书，弟弟答应等她，没有实际收完。" * 24
    drafts = iter(["长" * 433, "丢失结局" * 30, "姐姐承诺稍后收书，弟弟答应等，没有实际执行。" * 6])
    prompts = []
    audits = []
    def chat(system, user):
        if "摘要压缩事实审核员" in system:
            payload = json.loads(user)
            assert payload["original"] == original
            audits.append(payload["summary"])
            return {"faithful": True, "complete": len(audits) == 2, "reason": "第一版遗漏尚未执行这个关键状态"}
        assert original in user
        prompts.append(user)
        return {"story_raw": next(drafts)}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.trim_story_raw(original)
    assert "没有实际执行" in result
    assert len(prompts) == 3 and len(audits) == 2
    assert "433" in prompts[1] and "遗漏尚未执行" in prompts[2]
    assert "本轮生成目标约304字" in prompts[0]
    assert "长" * 433 in prompts[1] and "丢失结局" * 30 in prompts[2]
    assert "不是事实来源" in prompts[1] and "关键回应和最终收束" in prompts[1]


@pytest.mark.parametrize("failure", ["length", "facts"])
def test_trim_exhaustion_does_not_return_unverified_text(monkeypatch, failure):
    calls = []
    def chat(system, user):
        calls.append(system)
        if "摘要压缩事实审核员" in system:
            return {"faithful": False, "complete": True, "reason": "承诺被改成已经完成"}
        return {"story_raw": "字" * (500 if failure == "length" else 200)}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    error = llm_steps.ModelOutputError if failure == "length" else llm_steps.SourceRejected
    with pytest.raises(error, match="exhausted" if failure == "length" else "faithful_summary_unavailable") as caught:
        llm_steps.trim_story_raw("原" * 700)
    if failure == "length":
        assert caught.value.retryable is False
    assert len(calls) == (3 if failure == "length" else 6)


def test_trim_does_not_truncate_oversized_input(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: pytest.fail("不得截断来源"))
    with pytest.raises(llm_steps.ModelOutputError, match="input_budget"):
        llm_steps.trim_story_raw("原" * 12001)


def test_gold_story_prompts_carry_unintelligible_marker_rule():
    """H0c 打标记，H2/H3b 都不得把 [听不清] 展开成对白。"""
    marker = llm_steps.UNINTELLIGIBLE_MARKER
    assert marker in llm_steps._H0C_SYSTEM
    assert marker in llm_steps._H0C_USER
    assert marker in llm_steps._H2_USER
    assert marker in llm_steps._H3B_SYSTEM
    assert marker in llm_steps._H3B_USER


def test_gold_story_prompts_forbid_speaker_alternation_assumption():
    """#132：说话人须按语义归属，禁按行序交替；孩子不得自称家长身份。"""
    assert "不要假设说话人严格交替" in llm_steps._H0C_SYSTEM
    assert "不能靠行序、剧情、语气猜测" in llm_steps._H0C_USER
    assert "允许同一 speaker 连说多行" in llm_steps._H0C_USER
    assert "本步骤不改名、不做儿童改编、不增加第二个孩子" in llm_steps._H2_USER
    assert "孩子不得自称家长身份" in llm_steps._H3B_SYSTEM
    assert "回声/回旋镖人称转换" in llm_steps._H3B_USER
    assert "归属自洽（硬）" in llm_steps._H3A_USER


def test_repair_transcript_preserves_pronouns_and_does_not_invent_parent_labels(monkeypatch):
    source = "你去关灯\n我是你妈，你得听我的\n你还知道我是你妈呀？"
    rows = [{"speaker": speaker, "text": text, "source_quote": text, "status": "ok"}
            for speaker, text in zip(["妈妈", "宝宝", "宝宝"], source.splitlines())]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {
        "lines": rows, "speakers": ["妈妈", "宝宝"], "repair_confidence": 0.8,
    })
    out = llm_steps.repair_transcript(title="妈妈和宝宝关灯", transcript=source)
    assert [line["speaker"] for line in out["lines"]] == ["未知"] * 3
    assert [line["text"] for line in out["lines"]] == source.splitlines()
    assert out["speakers"] == ["未知"]


@pytest.mark.parametrize("quote", [None, "", "爸爸：关灯", "标题里才有的台词"])
def test_repair_rejects_missing_or_invented_original_quote(monkeypatch, quote):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {
        "repair_confidence": 0.9,
        "lines": [{"speaker": "未知", "text": "关灯", "source_quote": quote, "status": "ok"}] * 2,
    })
    with pytest.raises(ValueError, match="source_quote"):
        llm_steps.repair_transcript(title="标题里才有的台词", transcript="关灯\n知道了")


def test_repair_preserves_explicit_source_labels_but_not_embedded_quotes(monkeypatch):
    source = "姐姐：关灯\n弟弟：你刚才说姐姐：关灯"
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {
        "repair_confidence": 0.9,
        "lines": [
            {"speaker": "姐姐", "text": "关灯", "source_quote": "姐姐：关灯", "status": "ok"},
            {"speaker": "弟弟", "text": "你刚才说姐姐：关灯", "source_quote": "弟弟：你刚才说姐姐：关灯", "status": "ok"},
        ],
    })
    out = llm_steps.repair_transcript(title="关灯", transcript=source)
    assert [line["speaker"] for line in out["lines"]] == ["姐姐", "弟弟"]
    assert out["lines"][1]["text"] == "你刚才说姐姐：关灯"


def test_repair_transcript_replaces_unusable_line_with_marker(monkeypatch):
    """整行 unusable 只留 [听不清]，ASR 乱码不得留在逐字稿里。"""

    def fake_chat(_system: str, _user: str) -> dict:
        return {
            "speakers": ["妈妈", "宝宝"],
            "lines": [
                {"speaker": "妈妈", "text": "赶紧去关灯", "source_quote": "赶紧去关灯", "status": "ok"},
                {
                    "speaker": "宝宝",
                    "text": "嗯嗯嗯呃要你去活动就拿那小活动来打啊",
                    "source_quote": "呃呃呃",
                    "status": "unusable",
                },
            ],
            "repair_confidence": 0.6,
            "repair_notes": "末行整行语义不可恢复",
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.repair_transcript(title="关灯", transcript="赶紧去关灯\n呃呃呃")
    assert out["unusable_lines"] == 1
    assert out["lines"][1]["text"] == llm_steps.UNINTELLIGIBLE_MARKER
    assert out["lines"][1]["status"] == "unusable"
    assert out["lines"][0]["text"] == "赶紧去关灯"


def test_scrub_unintelligible_quotes_rewrites_marked_quote():
    marker = llm_steps.UNINTELLIGIBLE_MARKER
    text = f"昭昭站起来，一边走一边念叨：“说好了 {marker}”，妈妈偷笑。"
    out, count = llm_steps.scrub_unintelligible_quotes(text)
    assert count == 1
    assert marker not in out
    assert "嘟囔了一句听不清的话" in out


def test_scrub_unintelligible_quotes_keeps_clean_or_unquoted():
    assert llm_steps.scrub_unintelligible_quotes("昭昭说你去你去。") == (
        "昭昭说你去你去。",
        0,
    )
    assert llm_steps.scrub_unintelligible_quotes("昭昭说了一句 [听不清]") == (
        "昭昭说了一句 [听不清]",
        0,
    )


def test_drop_unintelligible_seed_rows_keeps_valid_intents():
    seed = [
        {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
        {"speaker": "昭昭", "intent": "要你去活动就拿小活动打啊 [听不清]"},
        {"speaker": "昭昭", "intent": "【听不清】"},
        {"speaker": "妈妈", "intent": "答应明天补烤串"},
    ]
    kept, dropped = llm_steps.drop_unintelligible_seed_rows(seed)
    assert [row["intent"] for row in kept] == ["喊昭昭去关灯", "答应明天补烤串"]
    assert dropped == [
        "要你去活动就拿小活动打啊 [听不清]",
        "【听不清】",
    ]


def _seed_contract() -> dict:
    return {
        "location": "卧室",
        "object": "关灯与烤串补偿",
        "mom_lines_max": 3,
        "story_type": "I",
        "closing_intent": "灯关后，妈妈在被窝里偷笑",
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "懒在被窝里喊昭昭去关灯"},
            {"beat": 2, "speaker": "昭昭", "intent": "正玩玩具头也不抬拒绝"},
            {"beat": 3, "speaker": "妈妈", "intent": "搬出身份压人"},
            {"beat": 4, "speaker": "昭昭", "intent": "抓住把柄要求明天补烤串"},
        ],
    }


def test_build_dialogue_seed_drops_unintelligible_and_falls_back(monkeypatch):
    """听不清碎片被丢弃后 seed 不足下限，用 beat_chain 兜底，不新造剧情。"""

    def fake_chat(_system: str, _user: str) -> dict:
        return {
            "setting": "卧室，妈妈躺被窝里，昭昭在床边玩玩具",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
                {"speaker": "昭昭", "intent": "你去你去，我正玩着呢"},
                {"speaker": "昭昭", "intent": "要你去活动就拿小活动打啊"},
                {"speaker": "昭昭", "intent": "我不认为咋长啊 [听不清]"},
            ],
            "closing_intent": "灯关后，妈妈在被窝里偷笑",
            "speaker_map_note": "妈妈与昭昭按原稿保留",
            "dialogue_confidence": 0.9,
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.build_dialogue_seed(
        story_raw="妈妈喊昭昭关灯，昭昭用偷吃烤串的把柄讨补偿。" * 3,
        h3={"beat": ["a", "b", "c", "d"]},
        scene_contract=_seed_contract(),
    )
    intents = [row["intent"] for row in out["dialogue_seed"]]
    assert not any(llm_steps.UNINTELLIGIBLE_MARKER in text for text in intents)
    assert intents == [row["intent"] for row in _seed_contract()["beat_chain"]]


def test_build_dialogue_seed_keeps_valid_seed_without_fallback(monkeypatch):
    def fake_chat(_system: str, _user: str) -> dict:
        return {
            "setting": "卧室，昭昭在床边玩玩具",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
                {"speaker": "昭昭", "intent": "你去你去，我正玩着呢"},
                {"speaker": "妈妈", "intent": "我是你妈，你得听我的"},
                {"speaker": "昭昭", "intent": "你还知道我是你妈呀？"},
                {"speaker": "昭昭", "intent": "那你明天补给我烤串"},
            ],
            "closing_intent": "灯关后，妈妈在被窝里偷笑",
            "speaker_map_note": "妈妈与昭昭按原稿保留",
            "dialogue_confidence": 0.9,
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.build_dialogue_seed(
        story_raw="妈妈喊昭昭关灯，昭昭用偷吃烤串的把柄讨补偿。" * 3,
        h3={"beat": ["a", "b", "c", "d"]},
        scene_contract=_seed_contract(),
    )
    assert len(out["dialogue_seed"]) == 5
    assert out["dialogue_seed"][-1]["intent"] == "那你明天补给我烤串"


def _fact_contract() -> dict:
    contract = dict(_seed_contract())
    contract["facts"] = [
        {
            "fact_id": "F1",
            "event": "晚上偷吃烤串",
            "secret_holder": "妈妈",
            "discoverer": "昭昭",
            "accuser": "昭昭",
            "denier": "妈妈",
            "claimant": "昭昭",
            "attribution_status": "resolved",
        }
    ]
    return contract


@pytest.mark.parametrize("bad_retry", [None, "over_budget", "lost_close"])
def test_seed_parent_budget_repairs_without_silently_dropping_closing(monkeypatch, bad_retry):
    contract = _seed_contract()
    contract["mom_lines_max"] = 2
    opening = {"speaker": "妈妈", "intent": "现在该关灯了"}
    extra = {"speaker": "妈妈", "intent": "已经到睡觉时间了"}
    child = {"speaker": "昭昭", "intent": "那你明天补给我烤串"}
    response = {"speaker": "灿灿", "intent": "这句话我可是听清楚了"}
    closing = {"speaker": "妈妈", "intent": "那就说好，关灯睡觉吧"}
    original = [opening, extra, child, response, closing]
    revised = [opening, child, response, closing]
    if bad_retry == "over_budget":
        revised = original
    if bad_retry == "lost_close":
        revised = [opening, child, response, {"speaker": "妈妈", "intent": "别再闹了"}]
    calls = []

    def chat(_system, user):
        calls.append(user)
        return {"dialogue_seed": original if len(calls) == 1 else revised, "dialogue_confidence": 0.9}

    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    if bad_retry:
        with pytest.raises(ValueError, match="无法保留完整收束"):
            llm_steps.build_dialogue_seed(story_raw="关灯前商量明天补偿", h3={}, scene_contract=contract)
    else:
        out = llm_steps.build_dialogue_seed(story_raw="关灯前商量明天补偿", h3={}, scene_contract=contract)
        assert out["dialogue_seed"][-1] == closing
        assert len(out["dialogue_seed"]) == 4
    assert len(calls) == 2
    assert "最后一个素材单元必须原样保留" in calls[1]


def test_build_dialogue_seed_retries_on_fact_role_conflict(monkeypatch):
    """#132：孩子顶了妈妈的辩解句 → 带约束重抽一次并采纳合规稿。"""
    calls: list[str] = []

    def fake_chat(_system: str, user: str) -> dict:
        calls.append(user)
        if len(calls) == 1:
            return {
                "setting": "卧室",
                "dialogue_seed": [
                    {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
                    {"speaker": "昭昭", "intent": "你去你去，我正玩着呢"},
                    {"speaker": "妈妈", "intent": "我是你妈，你得听我的"},
                    {
                        "speaker": "昭昭",
                        "intent": "谁告诉你我晚上偷吃烤串儿啦",
                        "fact_ref": "F1",
                        "speech_act": "deny",
                        "claim_role": "secret_holder",
                    },
                    {"speaker": "昭昭", "intent": "那你明天补给我烤串"},
                ],
                "dialogue_confidence": 0.9,
            }
        return {
            "setting": "卧室",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
                {"speaker": "昭昭", "intent": "你去你去，我正玩着呢"},
                {"speaker": "妈妈", "intent": "我是你妈，你得听我的"},
                {
                    "speaker": "妈妈",
                    "intent": "谁告诉你我晚上偷吃烤串儿啦",
                    "fact_ref": "F1",
                    "speech_act": "deny",
                    "claim_role": "secret_holder",
                },
                {
                    "speaker": "昭昭",
                    "intent": "把明天补给我",
                    "fact_ref": "F1",
                    "speech_act": "claim_compensation",
                    "claim_role": "claimant",
                },
            ],
            "dialogue_confidence": 0.9,
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.build_dialogue_seed(
        story_raw="妈妈喊昭昭关灯，昭昭用偷吃烤串的把柄讨补偿。" * 3,
        h3={"beat": ["a", "b", "c", "d"]},
        scene_contract=_fact_contract(),
    )
    assert len(calls) == 2, "冲突后应带约束重抽一次"
    assert "角色绑定硬约束" in calls[1]
    rows = out["dialogue_seed"]
    assert [r["speaker"] for r in rows if "偷吃烤串" in r["intent"]] == ["妈妈"]
    assert rows[-1]["intent"] == "把明天补给我"


def test_build_dialogue_seed_keeps_first_pass_when_retry_still_conflicts(
    monkeypatch,
):
    """重抽仍冲突时，冲突行被剔除；剩余不足下限则由 beat_chain 兜底。"""
    calls: list[str] = []

    def fake_chat(_system: str, user: str) -> dict:
        calls.append(user)
        return {
            "setting": "卧室",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "喊昭昭去关灯"},
                {"speaker": "昭昭", "intent": "你去你去，我正玩着呢"},
                {
                    "speaker": "昭昭",
                    "intent": "谁告诉你我晚上偷吃烤串儿啦",
                    "fact_ref": "F1",
                    "speech_act": "deny",
                    "claim_role": "secret_holder",
                },
            ],
            "dialogue_confidence": 0.9,
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.build_dialogue_seed(
        story_raw="妈妈喊昭昭关灯，昭昭用偷吃烤串的把柄讨补偿。" * 3,
        h3={"beat": ["a", "b", "c", "d"]},
        scene_contract=_fact_contract(),
    )
    assert len(calls) == 2
    intents = [row["intent"] for row in out["dialogue_seed"]]
    assert "谁告诉你我晚上偷吃烤串儿啦" not in intents
    assert intents == [row["intent"] for row in _seed_contract()["beat_chain"]]


def test_build_dialogue_seed_retries_wrong_character_address(monkeypatch):
    calls = []

    def chat(system, user):
        calls.append(user)
        return {
            'dialogue_confidence': 0.9,
            'dialogue_seed': [
                {'speaker': '灿灿', 'intent': '昭昭姐姐，这个是谁做的？' if len(calls) == 1 else '昭昭，这个是谁做的？'},
                {'speaker': '昭昭', 'intent': '我自己做的，你看好不好？'},
                {'speaker': '灿灿', 'intent': '看着挺好，能给我吗？'},
                {'speaker': '昭昭', 'intent': '姐姐，等我做好再给你。'},
            ],
        }

    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    out = llm_steps.build_dialogue_seed(story_raw='姐弟在玩手工', h3={}, scene_contract={})
    assert len(calls) == 2
    assert '称谓绑定返修' in calls[1]
    assert all('昭昭姐姐' not in r['intent'] for r in out['dialogue_seed'])


def test_build_dialogue_seed_rejects_persistent_wrong_address(monkeypatch):
    import pytest
    calls = []

    def chat(*args):
        calls.append(1)
        return {'dialogue_seed': [{'speaker': '灿灿', 'intent': '昭昭姐姐，过来。'}]}

    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    with pytest.raises(ValueError, match='H3b角色关系不合格'):
        llm_steps.build_dialogue_seed(story_raw='姐弟在玩手工', h3={}, scene_contract={})
    assert len(calls) == 2


def test_repair_transcript_rejects_all_unusable_even_with_high_confidence(monkeypatch):
    import pytest
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {
        "lines": [{"speaker": "未知", "text": "garbled", "source_quote": "无法理解的原始内容", "status": "unusable"}] * 2,
        "repair_confidence": 0.9,
    })
    with pytest.raises(ValueError, match="no usable transcript"):
        llm_steps.repair_transcript(title="真实素材", transcript="无法理解的原始内容\n无法理解的原始内容")


@pytest.mark.parametrize("field,value", [
    ("has_complete_scene", False), ("has_complete_scene", None),
    ("start_index", 0), ("start_index", 3), ("start_index", True),
    ("end_index", 1), ("end_index", 5), ("end_index", "3"),
    ("scene_evidence", ""),
])
def test_repair_requires_grounded_single_scene(monkeypatch, field, value):
    scene = {"has_complete_scene": True, "start_index": 1, "end_index": 3,
             "scene_evidence": "妈妈让孩子关灯，孩子答应了"}
    scene[field] = value
    responses = iter([{"repair_confidence": 0.9, "lines": [
        {"speaker": "未知", "text": t, "source_quote": t, "status": "ok"}
        for t in ["关灯睡觉", "今天太晚了", "知道了", "另一段故事"]]}, scene])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: next(responses))
    with pytest.raises(ValueError, match="source_unusable" if value is False else "LLM "):
        llm_steps.repair_transcript(title="测试", transcript="关灯睡觉\n今天太晚了\n知道了\n另一段故事", require_complete_scene=True)


def test_repair_selects_range_without_dropping_valid_middle_rows(monkeypatch):
    calls = []
    def chat(system, user):
        calls.append(user)
        if len(calls) == 1:
            return {"repair_confidence": 0.9, "lines": [
                {"speaker": "未知", "text": t, "source_quote": t, "status": status}
                for t, status in [("关灯睡觉", "ok"), ("乱码", "unusable"),
                                  ("我不困", "ok"), ("明天要上学", "ok"), ("知道了", "ok"), ("其他事件", "ok")]]}
        import json
        rows = json.loads(user)
        assert [row['index'] for row in rows] == list(range(1, 7))
        assert rows[1]['text'] == '[听不清]' and rows[2]['text'] == '我不困'
        return {"has_complete_scene": True, "start_index": 1, "end_index": 5,
                "scene_evidence": "劝睡后答应", "scene_line_indices": [1, 5], "lines": []}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.repair_transcript(title="测试", transcript="关灯睡觉\n乱码\n我不困\n明天要上学\n知道了\n其他事件", require_complete_scene=True)
    assert [row["text"] for row in result["lines"]] == ["关灯睡觉", "我不困", "明天要上学", "知道了"]
    assert result["scene_line_indices"] == [1, 3, 4, 5]


@pytest.mark.parametrize('quotes', [['后说', '先说'], ['先说', '先说']])
def test_repair_rejects_reordered_or_reused_source(monkeypatch, quotes):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: {
        'repair_confidence': .9, 'lines': [
            {'speaker': '未知', 'text': t, 'source_quote': t, 'status': 'ok'} for t in quotes]})
    with pytest.raises(llm_steps.ModelOutputError, match='out of order'):
        llm_steps.repair_transcript(title='', transcript='先说\n后说')


def test_repair_does_not_truncate_evidence(monkeypatch):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: pytest.fail('must not call'))
    with pytest.raises(llm_steps.ModelOutputError, match='evidence budget'):
        llm_steps.repair_transcript(title='', transcript='字' * 12001)


def test_extract_story_does_not_receive_title_or_adaptation_hints(monkeypatch):
    def chat(system, user):
        assert '错误标题' not in user and '简介增加人物' not in user and '热评虚构结局' not in user
        assert '原始对白' in user
        return {'story_raw': '原文的问答及明确结果。' * 10, 'has_complete_arc': True, 'extract_confidence': .9}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    llm_steps.extract_story_raw(title='错误标题', description='简介增加人物', replies=['热评虚构结局'], transcript='原始对白')


@pytest.mark.parametrize("response", [
    {"faithful": False, "unsupported_claims": ["门铃响了"]},
    {"faithful": True, "unsupported_claims": ["门铃响了"]},
    {"faithful": True}, {},
])
def test_source_audit_rejects_invented_events_or_incomplete_review(monkeypatch, response):
    def review(system, user):
        assert "唯一事实依据" in system and "关灯睡觉" in user and "门铃响了" in user
        return {"speaker_attribution_supported": True, "recognition_noise_excluded": True, "noise_review_reason": "无识别噪声",
                "child_adaptation_suitable": True, "child_adaptation_evidence": "妈妈：关灯睡觉",
                "child_adaptation_reason": "儿童日常", **response}
    monkeypatch.setattr(llm_steps, "_chat_json", review)
    with pytest.raises(ValueError, match="source_unfaithful" if "unsupported_claims" in response else "LLM "):
        llm_steps.review_story_source(transcript="妈妈：关灯睡觉", story_raw="门铃响了，孩子跑出去开门。")


def test_source_audit_accepts_faithful_role_mapping(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {
        "faithful": True, "speaker_attribution_supported": True, "recognition_noise_excluded": True, "noise_review_reason": "无无义识别杂字", "unsupported_claims": [], "summary": "仅等价转述和角色改名",
        "child_adaptation_suitable": True, "child_adaptation_evidence": "昭昭答应了妈妈。",
        "child_adaptation_reason": "符合儿童年龄的回应",
    })
    assert llm_steps.review_story_source(transcript="宝宝：知道了", story_raw="昭昭答应了妈妈。")['faithful']


def _audit_response(response, monkeypatch, *, default_age=True, **overrides):
    if default_age:
        response = {"source_age_compatible": True, "mapped_roles_age_compatible": True,
                    "missing_source_facts": [], "unsupported_output_facts": [], "core_event_supported": True, "core_event_reason": "核心事件与来源一致",
                    "source_age_evidence": "姐弟一起整理书桌。", "mapped_age_evidence": "昭昭：擦桌子",
                    "age_reason": "姐弟整理书桌，儿童负责擦桌子符合年龄", **response}
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **kw: response)
    kwargs = dict(video_title="姐弟日常", title="整理书桌", story_raw="姐弟一起整理书桌。",
        conflict_core="分工", mechanism="M6", structure_type="A", speaker_map_note="",
        dialogue_seed=[{"speaker": "昭昭", "intent": "擦桌子"}], beat=[])
    kwargs.update(overrides)
    return llm_steps.audit_story_fit(**kwargs)


@pytest.mark.parametrize("flag", ["false", 1, None])
@pytest.mark.parametrize("stage", ["extract", "audit"])
def test_review_flags_require_json_booleans(monkeypatch, flag, stage):
    if stage == "extract":
        monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {
            "story_raw": "姐弟两人整理书桌，姐姐先收拾书本，弟弟接着把桌子擦干净。" * 4,
            "has_complete_arc": flag, "extract_confidence": 0.9,
        })
        call = lambda: llm_steps.extract_story_raw(title="整理书桌", transcript="真实素材")
    else:
        call = lambda: _audit_response({"family_context_compatible": True, "pass": flag, "sibling_fit": 0.9, "age_fit": 0.9,
            "conflict_usable": 0.9, "mapping_fit": 0.9, "reject_reasons": []}, monkeypatch)
    with pytest.raises(ValueError, match="LLM .*boolean"):
        call()


@pytest.mark.parametrize("score", [float("nan"), float("inf"), -0.1, 1.1, True, None, "bad"])
def test_review_scores_reject_nonfinite_out_of_range_or_invalid_values(monkeypatch, score):
    with pytest.raises(ValueError, match="LLM .*score"):
        _audit_response({"family_context_compatible": True, "pass": True, "sibling_fit": score, "age_fit": 0.9,
            "conflict_usable": 0.9, "mapping_fit": 0.9, "reject_reasons": []}, monkeypatch)


def test_audit_reject_reasons_cannot_coexist_with_pass(monkeypatch):
    result = _audit_response({"family_context_compatible": True, "pass": True, "sibling_fit": 0.9, "age_fit": 0.9,
        "conflict_usable": 0.9, "mapping_fit": 0.9, "reject_reasons": ["来源不完整"]}, monkeypatch)
    assert result["pass"] is False


def test_source_audit_schema_failure_does_not_become_source_rejection(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: {"error": "incomplete response"})
    with pytest.raises(ValueError, match="LLM "):
        llm_steps.review_story_source(transcript="完整来源", story_raw="来源中的完整故事")


def _high_fit_scores(**changes):
    return {"family_context_compatible": True, "pass": True, "sibling_fit": 0.95, "age_fit": 0.95,
            "missing_source_facts": [], "unsupported_output_facts": [], "core_event_supported": True, "core_event_reason": "核心事件与来源一致",
            "conflict_usable": 0.95, "mapping_fit": 0.95, "reject_reasons": [], **changes}


@pytest.mark.parametrize("field", ["source_age_compatible", "mapped_roles_age_compatible"])
@pytest.mark.parametrize("age_only", [False, True])
def test_age_veto_cannot_be_overridden_by_high_scores_or_disabled_scoring(monkeypatch, field, age_only):
    result = _audit_response(_high_fit_scores(**{field: False}), monkeypatch, age_only=age_only)
    assert result["pass"] is False
    assert any("age_incompatible" in reason for reason in result["reject_reasons"])


@pytest.mark.parametrize("field", ["source_age_compatible", "mapped_roles_age_compatible"])
@pytest.mark.parametrize("value", [None, "true", 1])
def test_age_audit_requires_explicit_boolean(monkeypatch, field, value):
    with pytest.raises(llm_steps.ModelOutputError, match="JSON boolean"):
        _audit_response(_high_fit_scores(**{field: value}), monkeypatch)


@pytest.mark.parametrize("changes", [
    {"source_age_evidence": "原文不存在的故事"},
    {"mapped_age_evidence": "妈妈：擦桌子"},
    {"mapped_age_evidence": "擦桌子"},
    {"age_reason": ""},
])
def test_age_audit_requires_traceable_source_and_role_action(monkeypatch, changes):
    with pytest.raises(llm_steps.ModelOutputError):
        _audit_response(_high_fit_scores(**changes), monkeypatch)


def test_age_evidence_accepts_whitespace_and_punctuation_variants(monkeypatch):
    result = _audit_response(_high_fit_scores(mapped_age_evidence="昭昭: 擦桌子。"), monkeypatch)
    assert result["pass"] is True


@pytest.mark.parametrize("faithful", [True, False])
def test_source_age_hint_defers_to_mapping_without_bypassing_fidelity(monkeypatch, faithful):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: {
        "faithful": faithful, "speaker_attribution_supported": True,
        "recognition_noise_excluded": True, "noise_review_reason": "未保留识别噪声",
        "unsupported_claims": [] if faithful else ["添写动作"],
        "child_adaptation_suitable": False, "child_adaptation_evidence": "孩子质疑爸爸的教养方式",
        "child_adaptation_reason": "需核对父母身份由实际哪个角色承担",
    })
    source = "孩子质疑爸爸的教养方式。"
    if faithful:
        result = llm_steps.review_story_source(transcript=source, story_raw=source)
        assert result["child_adaptation_suitable"] is False
        assert result["age_requires_mapping_review"] is True
        assert result["age_audit_scope"] == "source_hint_before_mapping"
    else:
        with pytest.raises(llm_steps.ModelOutputError, match="source_unfaithful"):
            llm_steps.review_story_source(transcript=source, story_raw=source)


@pytest.mark.parametrize("value", [None, "true", 1])
def test_source_age_missing_or_invalid_verdict_is_execution_failure(monkeypatch, value):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: {
        "faithful": True, "speaker_attribution_supported": True, "recognition_noise_excluded": True, "noise_review_reason": "无无义识别杂字", "unsupported_claims": [], "child_adaptation_suitable": value,
        "child_adaptation_evidence": "孩子提问", "child_adaptation_reason": "符合年龄",
    })
    with pytest.raises(llm_steps.ModelOutputError, match="JSON boolean"):
        llm_steps.review_story_source(transcript="孩子提问", story_raw="孩子提问")


def test_age_audit_receives_full_seed_contract_and_original_source(monkeypatch):
    marker = "灿灿：妈，我好像要生了"
    seen = []
    def chat(_system, user):
        seen.append(user)
        assert marker in user and "尾部原始事实" in user and "尾部契约事实" in user
        return _high_fit_scores(source_age_compatible=False, mapped_roles_age_compatible=False,
            source_age_evidence="尾部原始事实", mapped_age_evidence=marker, age_reason="儿童承担成人生育行为")
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.audit_story_fit(video_title="家庭趣事", title="趣事", story_raw="叙事" * 2100 + "尾部原始事实",
        conflict_core="亲子", mechanism="M6", structure_type="N", speaker_map_note="能迁成亲子冲突",
        dialogue_seed=[{"speaker": "昭昭", "intent": "旁观" * 2100}, {"speaker": "灿灿", "intent": "妈，我好像要生了"}],
        beat=[], scene_contract={"description": "背景" * 2100 + "尾部契约事实"})
    assert not result["pass"] and len(seen) == 1


def test_oversize_age_audit_fails_before_model_call(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: pytest.fail("不能截断后放行"))
    with pytest.raises(llm_steps.ModelOutputError, match="input_budget_exceeded"):
        llm_steps.audit_story_fit(video_title="日常", title="日常", story_raw="字" * 48001,
            conflict_core="争抢", mechanism="M6", structure_type="N", speaker_map_note="",
            dialogue_seed=[{"speaker": "昭昭", "intent": "我先来"}], beat=[])


@pytest.mark.parametrize('proposal', [
    {'start_index': True, 'end_index': 2, 'reason': 'x'},
    {'start_index': 0, 'end_index': 2, 'reason': 'x'},
    {'start_index': 2, 'end_index': 1, 'reason': 'x'},
    {'start_index': 1, 'end_index': 3, 'reason': 'x'},
    {'start_index': 1, 'end_index': 2, 'reason': ''},
])
def test_collection_rejects_fabricated_indices(monkeypatch, proposal):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"qwen-test")
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **_route_options: {'clips': [proposal]})
    with pytest.raises(ValueError, match='collection invalid'):
        llm_steps.select_collection_clips([
            {'start': 10, 'end': 12, 'text': '起因'}, {'start': 13, 'end': 15, 'text': '结果'},
        ], duration_sec=800)


def test_collection_index_proposes_all_bounded_candidates_without_content_veto(monkeypatch):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"qwen-test")
    calls = []
    def chat(system, user, **_route_options):
        calls.append(user)
        return {'clips': [{'start_index': i, 'end_index': i, 'reason': '候选事件'} for i in range(1, 7)]}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps.select_collection_clips([
        {'start': i * 20, 'end': i * 20 + 10, 'text': '粗转写可能有错'} for i in range(6)
    ], duration_sec=800)
    assert len(calls) == 1 and len(result) == 6
    assert all('eligible' not in clip for clip in result)
    assert result[0]['start_sec'] == 0 and result[-1]['end_sec'] == 111


@pytest.mark.parametrize('segments,clips', [
    ([{'start': 0, 'end': 10, 'text': 'a'}, {'start': 120, 'end': 130, 'text': 'b'}],
     [{'start_index': 1, 'end_index': 2, 'reason': 'too long'}]),
    ([{'start': 0, 'end': 10, 'text': 'a'}, {'start': 11, 'end': 20, 'text': 'b'}],
     [{'start_index': 1, 'end_index': 2, 'reason': 'a'}, {'start_index': 2, 'end_index': 2, 'reason': 'b'}]),
])
def test_collection_rejects_oversized_or_overlapping_clips(monkeypatch, segments, clips):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"qwen-test")
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **_route_options: {'clips': clips, 'single_complete_event': True, 'reason': '完整'})
    with pytest.raises(ValueError, match='overlapping or oversized'):
        llm_steps.select_collection_clips(segments, duration_sec=800)


@pytest.mark.parametrize('index', [True, 0, -1, 3, '1'])
def test_source_age_evidence_index_rejects_invalid_ids(monkeypatch, index):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: {
        'faithful': True, 'speaker_attribution_supported': True, 'recognition_noise_excluded': True, 'noise_review_reason': '无无义识别杂字', 'unsupported_claims': [], 'child_adaptation_suitable': True,
        'child_adaptation_evidence_index': index, 'child_adaptation_reason': '儿童日常',
    })
    with pytest.raises(ValueError, match='invalid evidence index'):
        llm_steps.review_story_source(transcript='你借我点呗', story_raw='有人借钱')


def test_source_age_evidence_index_preserves_exact_original(monkeypatch):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: {
        'faithful': True, 'speaker_attribution_supported': True, 'recognition_noise_excluded': True, 'noise_review_reason': '无无义识别杂字', 'unsupported_claims': [], 'child_adaptation_suitable': True,
        'child_adaptation_evidence_index': 1, 'child_adaptation_reason': '同龄人借钱',
    })
    result = llm_steps.review_story_source(transcript='未知：你借我点呗', story_raw='有人借钱')
    assert result['child_adaptation_evidence'] == '未知：你借我点呗'


def test_collection_sample_padding_stops_at_next_segment(monkeypatch):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"qwen-test")
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **_route_options: {'clips': [{'start_index': 1, 'end_index': 2, 'reason': '完成'}], 'single_complete_event': True, 'reason': '同一个事件'})
    result = llm_steps.select_collection_clips([
        {'timestamp_sec': 10, 'end_sec': 10, 'text': '起因'},
        {'timestamp_sec': 12, 'end_sec': 12, 'text': '结果'},
        {'timestamp_sec': 12.5, 'end_sec': 13, 'text': '另一个场景'},
    ], duration_sec=800)
    assert result[0]['end_sec'] == 12.5


@pytest.mark.parametrize('field,index', [
    ('source_age_evidence_index', True), ('source_age_evidence_index', 99),
    ('mapped_age_evidence_index', 0), ('mapped_age_evidence_index', '1'),
])
def test_role_age_audit_rejects_invalid_evidence_indices(monkeypatch, field, index):
    with pytest.raises(ValueError, match='invalid evidence index'):
        _audit_response(_high_fit_scores(**{field: index}), monkeypatch)


def test_role_age_audit_selects_original_evidence_without_rewriting(monkeypatch):
    result = _audit_response(_high_fit_scores(source_age_evidence_index=1, mapped_age_evidence_index=1), monkeypatch)
    assert result['source_age_evidence'] == '姐弟一起整理书桌。'
    assert result['mapped_age_evidence'] == '昭昭：擦桌子'


@pytest.mark.parametrize('changes', [
    {'event_complete': False}, {'event_complete': None}, {'event_complete': 'true'},
    {'omitted_event_evidence': ['后续仍在追问同一承诺']}, {'omitted_event_evidence': None},
])
def test_repair_audit_requires_complete_event_even_when_words_are_faithful(monkeypatch, changes):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: {
        'faithful': True, 'event_complete': True, 'omitted_event_evidence': [],
        'reason': '遗漏了同一事件后续结果', **changes})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps.review_transcript_repair(transcript='承诺。追问。改口。', repaired='承诺。')


def test_repair_retry_feedback_reaches_scene_selector(monkeypatch):
    calls = []
    def chat(system, user):
        calls.append(user)
        if len(calls) == 1:
            return {'repair_confidence': .9, 'lines': [
                {'speaker': '未知', 'text': t, 'source_quote': t, 'status': 'ok'} for t in ['问句', '回答']]}
        assert '上轮遗漏了后续结果' in user
        assert '"index": 1' in user and '"index": 2' in user
        return {'has_complete_scene': True, 'start_index': 1, 'end_index': 2, 'scene_evidence': '问答完整'}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    llm_steps.repair_transcript(title='', transcript='问句\n回答', require_complete_scene=True, feedback='上轮遗漏了后续结果')


@pytest.mark.parametrize('text', ['来源叠字待确认', '关键半句[听不清]'])
def test_complete_scene_cannot_admit_vague_without_marker(monkeypatch, text):
    answers = iter([
        {'repair_confidence': .8, 'lines': [
            {'speaker': '未知', 'text': '提问', 'source_quote': '提问', 'status': 'ok'},
            {'speaker': '未知', 'text': text, 'source_quote': text, 'status': 'vague'},
            {'speaker': '未知', 'text': '回答', 'source_quote': '回答', 'status': 'ok'}]},
        {'has_complete_scene': True, 'start_index': 1, 'end_index': 3, 'scene_evidence': '声称完整但夹有不确定行'},
    ])
    def chat(system, user, **kwargs):
        if '独立的事实不确定性审核员' in system:
            return {'reviews': [{'index': 2, 'meaning_supported': False, 'uncertain_facts': ['关键事实不明'],
                                 'reason': '内容仍不能确定', 'evidence_quote': text}]}
        return next(answers)
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    with pytest.raises(llm_steps.SourceRejected, match='uncertain lines') as exc:
        llm_steps.repair_transcript(title='', transcript='提问\n'+text+'\n回答', require_complete_scene=True)
    assert text in str(exc.value)


@pytest.mark.parametrize("old_version", ["whole_source_v1", "whole_source_v2", "whole_source_v3", "whole_source_v4", "whole_source_v5", "whole_source_v6"])
def test_reconcile_does_not_reuse_old_semantic_policy(monkeypatch, old_version):
    import hashlib
    import json
    evidence = _transcript_evidence()
    raw = json.dumps([{'source': x['source'], 'text': x['text'], 'segments': [],
                      'avg_confidence': None, 'engine': None} for x in evidence], ensure_ascii=False, sort_keys=True)
    old = {'version': old_version, 'evidence_hash': hashlib.sha256((old_version+'\n'+raw).encode()).hexdigest(),
           'selection': {'source': 'unresolved', 'reason': '旧规则按错字判断冲突'}}
    calls = []
    def chat(*a):
        calls.append(a)
        return {'source': 'ocr', 'reason': '语义可核实'} if len(calls) == 1 else _transcript_review()
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps.reconcile_transcripts(evidence, previous=old)
    assert len(calls) == 2 and result['status'] == 'resolved'
    assert result['version'] == 'whole_source_v7' and result['text'] == evidence[0]['text']


@pytest.mark.parametrize('end,next_start,duration,expected', [(20,20.4,800,20.4),(20,25,800,21),(20,19,800,20),(120,125,800,120),(20,None,20.2,20.2)])
def test_collection_tail_margin_is_bounded_by_gap_duration_and_budget(monkeypatch, end, next_start, duration, expected):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"qwen-test")
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **_route_options: {'clips': [{'start_index': 1, 'end_index': 2 if next_start is None else 1, 'reason': '完整事件'}]})
    segments=[{'start':0,'end':end,'text':'事件'}]
    if next_start is not None:segments.append({'start':next_start,'end':next_start+1,'text':'下一段'})
    else:segments=[{'start':0,'end':1,'text':'开头'},{'start':2,'end':end,'text':'结尾'}]
    clips=llm_steps.select_collection_clips(segments,duration_sec=duration)
    assert clips[0]['index_end_sec']==end and clips[0]['end_sec']==expected


@pytest.mark.parametrize('supported', [False, None, 'true'])
def test_source_audit_cannot_pass_unsupported_speaker_attribution(monkeypatch, supported):
    monkeypatch.setattr(llm_steps,'_chat_json',lambda *a:{
        'faithful':True,'speaker_attribution_supported':supported,'unsupported_claims':[],
        'summary':'未知被分配给对方','child_adaptation_suitable':True,
        'child_adaptation_evidence_index':1,'child_adaptation_reason':'普通问答'})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps.review_story_source(transcript='未知：你先说',story_raw='对方说你先说')


def test_structure_input_does_not_leak_collection_title(monkeypatch):
    story = '弟弟问姐姐借课本。姐姐问上一本还没还，随后答应找一本给弟弟。'
    def chat(system, user, **kwargs):
        assert kwargs.get("thinking_enabled") is True
        assert story in user
        assert '标题独有的滑板比赛' not in system + user
        return {'title': '借课本', 'mechanism': 'M4', 'structure_type': 'G',
                'beat': ['借课本', '追问旧书', '回应追问', '答应找书'], 'structure_confidence': .9}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps.structurize_story(title='标题独有的滑板比赛', story_raw=story)
    assert result['title'] == '借课本'


def test_core_event_veto_cannot_be_overridden_by_high_scores(monkeypatch):
    result = _audit_response(_high_fit_scores(core_event_supported=False,
        core_event_reason='承诺被写成已经完成'), monkeypatch)
    assert result['pass'] is False
    assert any('core_event_unfaithful' in reason for reason in result['reject_reasons'])


@pytest.mark.parametrize('supported', [None, 'true', 1])
def test_core_event_audit_requires_boolean(monkeypatch, supported):
    with pytest.raises(llm_steps.ModelOutputError, match='boolean'):
        _audit_response(_high_fit_scores(core_event_supported=supported), monkeypatch)


def test_uncertainty_review_changes_only_supported_status_and_keeps_original(monkeypatch):
    lines = [dict(speaker='未知', text='书在那哩', source_quote='书在那哩', status='vague'),
             dict(speaker='未知', text='拿了几本不明', source_quote='拿了几本不明', status='vague')]
    def chat(system, user, **kwargs):
        assert 'vague' not in user and 'repair_notes' not in user
        return {'reviews': [
            dict(index=1, meaning_supported=True, uncertain_facts=[], reason='指的是前文已指出的书包位置', evidence_quote='书在那哩'),
            dict(index=2, meaning_supported=False, uncertain_facts=['数量未知'], reason='原文不能确认本数', evidence_quote='拿了几本不明')]}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    note = llm_steps._review_uncertain_lines('指着书包\n书在那哩\n拿了几本不明', lines)
    assert lines[0] == dict(speaker='未知', text='书在那哩', source_quote='书在那哩', status='ok')
    assert lines[1]['status'] == 'vague' and '数量未知' in note


@pytest.mark.parametrize('change', [
    {'index': True}, {'index': 2}, {'meaning_supported': 'true'}, {'evidence_quote': '编造的证据'},
    {'uncertain_facts': None}, {'reason': ''},
])
def test_uncertainty_review_invalid_result_cannot_change_status(monkeypatch, change):
    lines = [dict(speaker='未知', text='原文', source_quote='原文', status='vague')]
    answer = dict(index=1, meaning_supported=True, uncertain_facts=[], reason='有证据', evidence_quote='原文')
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **kw: {'reviews': [{**answer, **change}]})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps._review_uncertain_lines('原文', lines)
    assert lines[0]['status'] == 'vague'


def test_uncertainty_review_cannot_override_explicit_missing_content(monkeypatch):
    lines = [dict(speaker='未知', text='拿了[听不清]本', source_quote='拿了[听不清]本', status='vague')]
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **kw: pytest.fail('明确缺失不得复核放行'))
    assert llm_steps._review_uncertain_lines('拿了[听不清]本', lines) == ''
    assert lines[0]['status'] == 'vague'


def test_uncertainty_review_true_with_unknown_fact_cannot_pass(monkeypatch):
    lines = [dict(speaker='未知', text='拿了几本', source_quote='拿了几本', status='vague')]
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **kw: {'reviews': [dict(index=1, meaning_supported=True,
        uncertain_facts=['数量不确定'], reason='无法核实数量', evidence_quote='拿了几本')]})
    llm_steps._review_uncertain_lines('拿了几本', lines)
    assert lines[0]['status'] == 'vague'


def test_independent_core_review_overrides_combined_approval(monkeypatch):
    calls = []
    def chat(system, user, **kwargs):
        calls.append(system)
        if len(calls) == 1:
            return {**_high_fit_scores(), 'source_age_compatible': True, 'mapped_roles_age_compatible': True,
                    'source_age_evidence_index': 1, 'mapped_age_evidence_index': 1, 'age_reason': '儿童日常'}
        assert '独立的改编事实审核员' in system
        assert kwargs.get('thinking_enabled') is False
        assert '四维' not in user and '原视频标题' not in user
        return {'missing_source_facts': [], 'unsupported_output_facts': [], 'core_event_supported': False, 'core_event_reason': '原文只答应，契约却说已完成'}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps.audit_story_fit(video_title='合集标题', title='收书', story_raw='姐姐答应稍后收书。',
        conflict_core='收书', mechanism='M4', structure_type='G', speaker_map_note='',
        dialogue_seed=[{'speaker': '灿灿', 'intent': '我待会收书'}], beat=[],
        scene_contract={'closing_intent': '已经收完书'})
    assert len(calls) == 2 and not result['pass']
    assert result['core_event_reason'] == '原文只答应，契约却说已完成'


def _evidence_review_arguments():
    return {"story_raw": "姐姐问弟弟为什么不回家。", "title": "回家",
            "dialogue_seed": [{"speaker": "灿灿", "intent": "你为什么不回家"}], "beat": []}












def test_core_review_receives_original_identity_evidence_and_correction(monkeypatch):
    calls = []
    source = '父亲：我是家长，这件事由我决定。\n孩子：知道了。'
    def chat(system, user, **kwargs):
        calls.append(user)
        if len(calls) == 2:
            data = json.loads(user)
            assert data['transcript'] == source
            assert data['evidence_review_feedback'] == '按原身份核对'
            return {'missing_source_facts': [], 'unsupported_output_facts': [], 'core_event_supported': False, 'core_event_reason': '摘要漏了父亲身份，契约不能把家长决定转给姐姐'}
        return dict(**{'pass': True}, source_age_compatible=True, mapped_roles_age_compatible=True,
            sibling_fit=.9, age_fit=.9, conflict_usable=.9, mapping_fit=.9,
            source_age_evidence_index=1, mapped_age_evidence_index=1, age_reason='儿童日常', reject_reasons=[])
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps._audit_story_fit_once(video_title='', title='决定', story_raw='一人决定，另一人答应。',
        conflict_core='谁决定', mechanism='M1', structure_type='A', speaker_map_note='',
        dialogue_seed=[{'speaker': '灿灿', 'intent': '由我决定'}], beat=[], transcript=source,
        evidence_feedback='按原身份核对')
    assert not result['pass'] and not result['core_event_supported']
    assert len(calls) == 2


@pytest.mark.parametrize('stage', ['contract', 'seed'])
@pytest.mark.parametrize('constraints', [None, 'invalid legacy value'])
def test_collection_feedback_enables_existing_rebuild_constraints_without_generation_plan(monkeypatch, stage, constraints):
    class PromptCaptured(RuntimeError):
        pass
    def chat(system, user):
        assert '把问答双方合进一个拍' in user
        if stage == 'contract':
            assert '不同角色的对白不能塞进同一拍拍主的intent' in user
        else:
            assert '每行只归属实际说话人' in user
            assert '允许直接取原文对白' in user
        raise PromptCaptured()
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    function = llm_steps.build_scene_contract if stage == 'contract' else llm_steps.build_dialogue_seed
    with pytest.raises(PromptCaptured):
        function(story_raw='姐姐问借多久，弟弟答等做完作业就还。',
                 h3={'structure_type': 'C', 'generation_constraints': constraints},
                 source_feedback='把问答双方合进一个拍')




@pytest.mark.parametrize('thinking', [False, True])
def test_chat_json_truncation_is_failure_even_with_parseable_json(monkeypatch, thinking):
    class Client:
        def _chat_json(self, system, user, **kwargs):
            assert kwargs['thinking_enabled'] is thinking
            assert kwargs['max_tokens'] == (10000 if thinking else None)
            return {'pass': True}, 'length'
    monkeypatch.setattr(llm_steps, '_client', lambda: Client())
    with pytest.raises(llm_steps.ModelOutputError, match='truncated'):
        llm_steps._chat_json('system', 'user', thinking_enabled=thinking)


@pytest.mark.parametrize('excluded', [False, None, 'true', 1])
def test_source_noise_gate_cannot_be_overridden_by_fidelity(monkeypatch, excluded):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **k: {
        'faithful': True, 'speaker_attribution_supported': True, 'unsupported_claims': [],
        'recognition_noise_excluded': excluded, 'noise_review_reason': '可念对白中混入无义杂字',
        'child_adaptation_suitable': True, 'child_adaptation_evidence_index': 1,
        'child_adaptation_reason': '日常对话'})
    with pytest.raises(llm_steps.ModelOutputError, match='recognition noise|boolean'):
        llm_steps.review_story_source(transcript='未知：借我本书', story_raw='随后一句是“借我本书杂字”。')


def test_source_noise_gate_requires_review_reason(monkeypatch):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **k: {
        'faithful': True, 'speaker_attribution_supported': True, 'unsupported_claims': [],
        'recognition_noise_excluded': True, 'noise_review_reason': '',
        'child_adaptation_suitable': True, 'child_adaptation_evidence_index': 1,
        'child_adaptation_reason': '日常对话'})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps.review_story_source(transcript='未知：借我本书', story_raw='随后有人借书。')


def _grounded_contract():
    return {
        'story_type': 'N', 'characters': ['妈妈', '昭昭', '灿灿'], 'location': '客厅',
        'object': '学校分享的东西', 'conflict': '被问为什么没有分享',
        'mechanism': '最后揭示东西根本不能分享', 'facts': [], 'mom_lines_max': 2,
        'contract_confidence': 0.9, 'closing_intent': '昭昭说没有那么多鼻屎',
        'beat_chain': [
            {'speaker': '妈妈', 'intent': '你在学校吃东西被老师看见了吗', 'min_turns': 2},
            {'speaker': '昭昭', 'intent': '看见了，老师让我拿出来分享', 'min_turns': 2},
            {'speaker': '灿灿', 'intent': '拿出来分享', 'min_turns': 2},
            {'speaker': '妈妈', 'intent': '那你拿出来了吗', 'min_turns': 2},
            {'speaker': '昭昭', 'intent': '我没有拿出来', 'min_turns': 2},
            {'speaker': '昭昭', 'intent': '我没有那么多鼻屎', 'min_turns': 2},
        ],
    }


def test_source_contract_does_not_insert_reactions_or_change_final_speaker(monkeypatch):
    from copy import deepcopy
    contract = _grounded_contract()
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **k: deepcopy(contract))
    result = llm_steps.build_scene_contract(story_raw='妈妈问，昭昭答，灿灿复述，最后昭昭说没有那么多鼻屎。',
        h3={'structure_type': 'N'}, source_grounded=True)
    assert result['source_grounded'] is True
    assert [(r['speaker'], r['intent']) for r in result['beat_chain']] == [
        (r['speaker'], r['intent']) for r in contract['beat_chain']]
    assert result['closing_intent'] == contract['closing_intent']


@pytest.mark.parametrize('issue', ['missing_child', 'turn_budget', 'source_actor'])
@pytest.mark.parametrize('recovers', [False, True])
def test_source_contract_rebuilds_invalid_cast_or_budget_locally_without_fabrication(monkeypatch, issue, recovers):
    from copy import deepcopy
    good = _grounded_contract()
    bad = deepcopy(good)
    if issue == 'missing_child':
        bad['beat_chain'] = [r for r in bad['beat_chain'] if r['speaker'] != '灿灿']
        bad['characters'].remove('灿灿')
    elif issue == 'source_actor':
        bad['characters'] = [x.replace('妈妈', '爷爷') for x in bad['characters']]
        for row in bad['beat_chain']:
            row['speaker'] = row['speaker'].replace('妈妈', '爷爷')
    else:
        bad['beat_chain'] = [deepcopy(good['beat_chain'][i % 6]) for i in range(34)]
        for row in bad['beat_chain']: row['min_turns'] = 1
    calls = []
    def chat(system, user):
        assert '拍摄角色仅允许昭昭、灿灿、妈妈、爸爸' in system
        calls.append(user)
        return deepcopy(good if len(calls) == 2 and recovers else bad)
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    if recovers:
        result = llm_steps.build_scene_contract(story_raw='老师发现吃东西，问是否分享，最后回答没有那么多鼻屎。',
            h3={'structure_type': 'N'}, source_grounded=True)
        assert len(result['beat_chain']) == len(good['beat_chain'])
        assert result['beat_chain'][-1]['intent'] == good['beat_chain'][-1]['intent']
    else:
        with pytest.raises(llm_steps.SourceRejected, match='source_mapping_unavailable.*(source_contract_two_kids_missing|beat_chain_turns_exceed|scene_contract_illegal_character)'):
            llm_steps.build_scene_contract(story_raw='老师发现吃东西，问是否分享，最后回答没有那么多鼻屎。',
                h3={'structure_type': 'N'}, source_grounded=True)
    assert len(calls) == 2 and '【契约局部返修】' in calls[1]
    assert '不删不同事实/否定/因果/收束' in calls[1]


@pytest.mark.parametrize("supported", [True, False])
def test_source_grounded_fidelity_remains_required_without_fit_scoring(monkeypatch, supported):
    calls = []
    def chat(system, user, **kwargs):
        calls.append(system)
        if len(calls) == 1:
            return {"family_context_compatible": True, "pass": True, "sibling_fit": .1, "age_fit": .1,
                    "conflict_usable": .1, "mapping_fit": .1, "reject_reasons": [],
                    "source_age_compatible": True, "mapped_roles_age_compatible": True,
                    "source_age_evidence": "姐弟一起整理书桌。", "mapped_age_evidence": "昭昭：擦桌子",
                    "age_reason": "儿童整理书桌符合年龄"}
        return {"missing_source_facts": [], "unsupported_output_facts": [], "core_event_supported": supported,
                "core_event_reason": "原文与输出事件一致" if supported else "输出新增了原文未发生的行动"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps._audit_story_fit_once(
        video_title="姐弟日常", title="整理书桌", story_raw="姐弟一起整理书桌。",
        conflict_core="分工", mechanism="M6", structure_type="A", speaker_map_note="",
        dialogue_seed=[{"speaker": "昭昭", "intent": "擦桌子"}], beat=[],
        scene_contract={"source_grounded": True}, age_only=True)
    assert len(calls) == 2
    assert result["core_event_supported"] is supported
    assert result["pass"] is supported
    assert bool(result["reject_reasons"]) is not supported


def test_source_contract_receives_complete_original_context(monkeypatch):
    from copy import deepcopy
    original = "妈妈问，弟弟答，姐姐复述。" * 400 + "结尾来源只说等会，并未执行。"
    def chat(system, user, **kwargs):
        assert original in user
        assert "强制 remap" not in system
        assert llm_steps.GOLD_H3A_SCENE_SNIPPET not in user
        assert "明确剧情说明也不是现场角色原话" in system
        return deepcopy(_grounded_contract())
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    llm_steps.build_scene_contract(story_raw="妈妈问、孩子答。", h3={"structure_type": "N"},
        source_grounded=True, source_transcript=original)


def test_source_context_budget_does_not_silently_cut_off_ending():
    with pytest.raises(llm_steps.ModelOutputError, match="input_budget_exceeded"):
        llm_steps._source_transcript_context("字" * 12001)


def test_source_contract_does_not_inherit_unverified_parent_from_h3(monkeypatch):
    from copy import deepcopy
    contract = _grounded_contract()
    contract['characters'] = ['灿灿', '昭昭']
    contract['mom_lines_max'] = 0
    for beat in contract['beat_chain']:
        if beat['speaker'] == '妈妈':
            beat['speaker'] = '灿灿'
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **k: deepcopy(contract))
    result = llm_steps.build_scene_contract(story_raw='姐弟讨论学校分享的事情。', source_grounded=True,
        h3={'structure_type': 'N', 'beat': ['妈妈追问孩子']})
    assert result['characters'] == ['灿灿', '昭昭']
    assert result['mom_lines_max'] == 0
    assert '戏核家长须保留出场' not in result.get('remap_note', '')


def test_repair_indexed_source_keeps_original_noise_and_blank_lines(monkeypatch):
    source = '先说一句\n\n2\n再说一句\n最后一句'
    captured = {}
    def chat(_system, user):
        captured['user'] = user
        return {'repair_confidence': 0.9, 'lines': [
            {'start_line': 1, 'end_line': 4, 'speaker': '未知', 'text': '先说一句再说一句', 'status': 'ok'},
            {'start_line': 5, 'end_line': 5, 'speaker': '未知', 'text': '最后一句', 'status': 'ok'},
        ]}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    result = llm_steps.repair_transcript(title='测试', transcript=source)
    assert result['lines'][0]['source_quote'] == '先说一句\n\n2\n再说一句\n'
    assert result['lines'][1]['source_quote'] == '最后一句'
    assert '"line": 3, "text": "2\\n"' in captured['user']


@pytest.mark.parametrize('start,end', [(0, 1), (1, 4), (2, 1), (True, 2), (1, '2'), (None, 2)])
def test_repair_bad_source_indices_never_fall_back_to_valid_quote(monkeypatch, start, end):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a, **k: {
        'repair_confidence': 0.9, 'lines': [
            {'start_line': start, 'end_line': end, 'source_quote': '甲', 'text': '甲', 'status': 'ok'},
            {'source_quote': '乙', 'text': '乙', 'status': 'ok'},
        ]})
    with pytest.raises(llm_steps.ModelOutputError, match='source line range'):
        llm_steps.repair_transcript(title='', transcript='甲\n乙\n丙')


def test_repair_indexed_ranges_restore_source_order_without_rewriting(monkeypatch):
    calls = []
    def chat(*args, **kwargs):
        calls.append(args)
        return {"repair_confidence": .9, "lines": [
            {"start_line": 3, "end_line": 3, "text": "原答", "status": "ok"},
            {"start_line": 1, "end_line": 1, "text": "原问", "status": "ok"},
            {"start_line": 1, "end_line": 2, "text": "同处补充", "status": "ok"},
        ]}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.repair_transcript(title="", transcript="原问\n同处补充\n原答")
    assert len(calls) == 1
    assert [r["text"] for r in result["lines"]] == ["原问", "同处补充", "原答"]
    assert [r["source_quote"] for r in result["lines"]] == ["原问\n", "原问\n同处补充\n", "原答"]
    assert "原始范围顺序" in result["repair_notes"]


def test_extract_story_uses_audit_minimum_in_both_prompts(monkeypatch):
    captured = {}
    def chat(system, user):
        captured.update(system=system, user=user)
        return {'story_raw': '已确认的原始事件。' * 20, 'has_complete_arc': True, 'extract_confidence': 0.9}
    monkeypatch.setattr(llm_steps, '_chat_json', chat)
    llm_steps.extract_story_raw(title='', transcript='来源', min_story_raw_chars=145)
    assert '145–400' in captured['system']
    assert '145–400' in captured['user']
    assert '不补场景、动作或心理凑字' in captured['user']


@pytest.mark.parametrize("lines", [[], [{"speaker": "未知", "text": "比赛", "source_quote": "比赛", "status": "ok"}]])
def test_h0c_insufficient_source_is_not_retryable_format_error(monkeypatch, lines):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {
        "lines": lines, "repair_confidence": .5, "repair_notes": "原文只有比赛，未有完整问答"})
    with pytest.raises(llm_steps.SourceRejected, match="source_unusable"):
        llm_steps.repair_transcript(title="", transcript="比赛", require_complete_scene=True)


@pytest.mark.parametrize("recovered", [False, True])
def test_h2_short_draft_gets_feedback_without_restarting_upstream(monkeypatch, recovered):
    from app.services.gold_story.collect.pipeline import _execution_failure
    calls = []
    def chat(system, user, **kwargs):
        calls.append(user)
        body = "已确认的原始问答与结果。" * 10 if recovered and len(calls) == 2 else "短稿" * 39
        return {"story_raw": body, "has_complete_arc": True, "extract_confidence": .9}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    if recovered:
        assert len(llm_steps.extract_story_raw(title="", transcript="完整原文事实")["story_raw"]) >= 80
    else:
        with pytest.raises(llm_steps.SourceRejected, match="source_too_short"):
            llm_steps.extract_story_raw(title="", transcript="完整原文事实")
    assert len(calls) == 2
    assert "完整原文事实" in calls[1]
    assert "实际字符数=78" in calls[1]
    assert "不补场景、动作或心理凑字" in calls[1]


@pytest.mark.parametrize("recovers", [True, False])
def test_h0c_range_correction_stays_local_and_bounded(monkeypatch, recovers):
    calls = []
    def chat(system, user):
        calls.append(user)
        valid = recovers and len(calls) == 2
        return {"repair_confidence": .9, "lines": [
            {"start_line": 1 if valid else 0, "end_line": 1, "text": "原问", "status": "ok"},
            {"start_line": 2, "end_line": 2, "text": "原答", "status": "ok"},
        ]}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    if recovers:
        result = llm_steps.repair_transcript(title="", transcript="原问\n原答")
        assert [row["source_quote"].strip() for row in result["lines"]] == ["原问", "原答"]
    else:
        with pytest.raises(llm_steps.ModelOutputError) as caught:
            llm_steps.repair_transcript(title="", transcript="原问\n原答")
        assert caught.value.retryable is False
    assert len(calls) == 2
    assert "行号协议错误" in calls[1]
    assert "原问" in calls[1] and "原答" in calls[1]


def test_h0c_does_not_retry_content_rejection(monkeypatch):
    calls = []
    def chat(*args):
        calls.append(args)
        return {"lines": [], "repair_confidence": .2, "repair_notes": "只有无关碎片"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    with pytest.raises(llm_steps.SourceRejected):
        llm_steps.repair_transcript(title="", transcript="无关碎片")
    assert len(calls) == 1


@pytest.mark.parametrize("ranges", [[(1, 1), (1, 1)], [(1, 2), (2, 2)]])
def test_h0c_shared_context_is_not_a_source_order_error(monkeypatch, ranges):
    calls = []
    def chat(system, user):
        calls.append(user)
        return {"repair_confidence": .9, "lines": [
            {"start_line": a, "end_line": b, "text": text, "status": "ok"}
            for (a, b), text in zip(ranges, ["谁弄的？", "杯子自己跳下来。"])]}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    source = "谁弄的？杯子自己跳下来。\n杯子自己跳下来。"
    out = llm_steps.repair_transcript(title="", transcript=source)
    assert len(calls) == 1
    assert [r["text"] for r in out["lines"]] == ["谁弄的？", "杯子自己跳下来。"]
    raw_lines = source.splitlines(keepends=True)
    assert [r["source_quote"] for r in out["lines"]] == ["".join(raw_lines[a-1:b]) for a,b in ranges]


@pytest.mark.parametrize("minimum,chars,passes", [(100, 87, False), (120, 110, False), (100, 105, True)])
def test_h2_enforces_actual_admission_minimum_before_downstream(monkeypatch, minimum, chars, passes):
    calls = []
    def chat(system, user):
        calls.append(user)
        return {"story_raw": "字" * chars, "has_complete_arc": True, "extract_confidence": .9}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    if passes:
        assert len(llm_steps.extract_story_raw(title="", transcript="来源", min_story_raw_chars=minimum)["story_raw"]) == chars
        assert len(calls) == 1
    else:
        with pytest.raises(llm_steps.SourceRejected, match=f"{chars}<{minimum}"):
            llm_steps.extract_story_raw(title="", transcript="来源", min_story_raw_chars=minimum)
        assert len(calls) == 2
        assert f"低于{minimum}字入库门槛" in calls[1]


@pytest.mark.parametrize("index", [2, 0, True, 4])
def test_uncertainty_evidence_is_taken_from_original_index(monkeypatch, index):
    rows = [{"status": "vague", "source_quote": "书在那哩", "text": "书在那哩"}]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {"reviews": [
        {"index": 1, "meaning_supported": True, "uncertain_facts": [], "reason": "指向已明确的书包",
         "evidence_quote_index": index, "evidence_quote": "模型抄错的内容"}]})
    if index == 2 and type(index) is int:
        note = llm_steps._review_uncertain_lines("书包在这里\n书在那哩", rows)
        assert rows[0]["status"] == "ok"
        assert "模型抄错的内容" not in note
        assert "书在那哩" in note
    else:
        with pytest.raises(llm_steps.ModelOutputError, match="invalid evidence index"):
            llm_steps._review_uncertain_lines("书包在这里\n书在那哩", rows)
        assert rows[0]["status"] == "vague"


@pytest.mark.parametrize("confidence",[0.0,0.34,0.49,"invalid"])
def test_structure_low_confidence_is_rejection_but_invalid_score_is_model_error(monkeypatch,confidence):
    response={"title":"借书","mechanism":"M4","structure_type":"G","beat":["借书","追问旧书","回应追问","答应找书"],"structure_confidence":confidence}
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *a,**kw:response)
    error=llm_steps.ModelOutputError if confidence=="invalid" else llm_steps.SourceRejected
    with pytest.raises(error):
        llm_steps.structurize_story(title="借书",story_raw="弟弟问姐姐借书，姐姐问旧书还没还，后来答应找一本。")


def test_source_witness_reactions_are_programmatically_marked_as_adaptation(monkeypatch):
    from copy import deepcopy
    contract=_grounded_contract()
    contract["source_grounded"]=True
    contract["beat_chain"][2]["witness_only"]=True
    contract["beat_chain"][2]["intent"]="你说的分享，是把吃的拿出来吗？"
    seed=[{"speaker":row["speaker"],"intent":row["intent"]}for row in contract["beat_chain"]]
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *a,**kw:{"dialogue_seed":deepcopy(seed),"dialogue_confidence":.9,"closing_intent":contract["closing_intent"]})
    result=llm_steps.build_dialogue_seed(story_raw="妈妈问昭昭，昭昭回答，最后说没有那么多。",h3={"structure_type":"N"},scene_contract=contract)
    actual=result["dialogue_seed"]
    witness=[r for r in actual if r["speaker"]=="灿灿"]
    assert witness and all(r.get("source_origin")=="synthetic"for r in witness)
    assert [(r["speaker"],r["intent"])for r in actual]==[(r["speaker"],r["intent"])for r in seed]


@pytest.mark.parametrize("supported", [True, False])
def test_uncertainty_review_attaches_existing_target_source_without_extra_quote(monkeypatch, supported):
    rows = [{"status": "vague", "source_quote": "书在那哩", "text": "书在那哩"}]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {"reviews": [
        {"index": 1, "meaning_supported": supported, "uncertain_facts": [] if supported else ["位置仍不确定"],
         "reason": "结合上文书包位置核实"}]})
    note = llm_steps._review_uncertain_lines("书包在这里\n书在那哩", rows)
    assert rows[0]["status"] == ("ok" if supported else "vague")
    assert '"evidence_quote": "书在那哩"' in note
    assert rows[0]["source_quote"] == "书在那哩"


def test_uncertainty_review_cannot_attach_source_not_in_original(monkeypatch):
    rows = [{"status": "vague", "source_quote": "新增对白", "text": "新增对白"}]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {"reviews": [
        {"index": 1, "meaning_supported": True, "uncertain_facts": [], "reason": "有依据"}]})
    with pytest.raises(llm_steps.ModelOutputError, match="invalid evidence"):
        llm_steps._review_uncertain_lines("实际原文", rows)
    assert rows[0]["status"] == "vague"


@pytest.mark.parametrize("failure", ["timeout", "protocol"])
def test_trim_service_and_protocol_faults_remain_execution_errors(monkeypatch, failure):
    def chat(system, user):
        if "摘要压缩事实审核员" not in system:
            return {"story_raw": "字" * 200}
        if failure == "timeout":
            raise TimeoutError("upstream unavailable")
        return {"faithful": "false", "complete": True, "reason": "wrong JSON type"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    with pytest.raises(TimeoutError if failure == "timeout" else llm_steps.ModelOutputError):
        llm_steps.trim_story_raw("原" * 700)



def test_trim_adapts_length_target_and_keeps_all_prior_fact_feedback(monkeypatch):
    original = "完整原摘要" * 150
    drafts = iter(["缺少结尾" * 40, "字" * 672, "保留全部事实" * 30])
    prompts = []
    audits = []
    def chat(system, user):
        if "摘要压缩事实审核员" in system:
            audits.append(json.loads(user))
            return {"faithful": True, "complete": len(audits) == 2, "reason": "必须保留最后尚未兑现的承诺"}
        assert original in user
        prompts.append(user)
        return {"story_raw": next(drafts)}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    assert llm_steps.trim_story_raw(original) == "保留全部事实" * 30
    assert len(prompts) == 3 and len(audits) == 2
    assert "尚未兑现的承诺" in prompts[2] and "672" in prompts[2]
    assert "本轮生成目标约182字" in prompts[2]
    assert "硬上限仍是420字" in prompts[2]
    assert all(row["original"] == original for row in audits)



def test_h2_trim_keeps_the_configured_admission_minimum(monkeypatch):
    drafts = iter(["字" * 95, "字" * 110])
    prompts = []
    def dispatch(system, user, **kwargs):
        if "摘要压缩事实审核员" in system:
            return {"faithful": True, "complete": True, "reason": "来源事实完整"}
        if "原" * 500 in user:
            prompts.append(user)
            return {"story_raw": next(drafts)}
        return {"story_raw": "原" * 500, "has_complete_arc": True, "extract_confidence": .9}
    monkeypatch.setattr(llm_steps, "_chat_json", dispatch)
    result = llm_steps.extract_story_raw(title="", transcript="完整来源", min_story_raw_chars=100)
    assert len(result["story_raw"]) == 110
    assert len(prompts) == 2 and "要求100–380" in prompts[1]


@pytest.mark.parametrize("unclear", [False, True])
def test_scene_rejection_retains_recognition_uncertainty(monkeypatch, unclear):
    source = "礼物一百\n六上衣600给我\n赚了吗"
    rows = [{"speaker": "未知", "text": text, "source_quote": text,
             "status": "vague" if unclear and i == 1 else "ok"}
            for i, text in enumerate(source.splitlines())]
    replies = [{"repair_confidence": .9, "lines": rows}]
    if unclear:
        replies.append({"reviews": [{"index": 2, "meaning_supported": False, "uncertain_facts": ["金额未知"], "reason": "数字无法确认"}]})
    replies.append({"has_complete_scene": False, "start_index": 1, "end_index": 3, "scene_evidence": "缺少可确认的金额与结局"})
    answers = iter(replies)
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: next(answers))
    with pytest.raises(llm_steps.SourceRejected) as caught:
        llm_steps.repair_transcript(title="", transcript=source, require_complete_scene=True)
    assert caught.value.recognition_uncertain is unclear


@pytest.mark.parametrize("last_length_valid", [False, True])
def test_trim_exhaustion_uses_final_validated_phase(monkeypatch, last_length_valid):
    drafts = iter([500 if last_length_valid else 200, 200, 200 if last_length_valid else 500])
    def chat(system, user):
        if "摘要压缩事实审核员" in system:
            return {"faithful": True, "complete": False, "reason": "遗漏原文关键结果"}
        return {"story_raw": "字" * next(drafts)}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    expected = llm_steps.SourceRejected if last_length_valid else llm_steps.ModelOutputError
    with pytest.raises(expected):
        llm_steps.trim_story_raw("原" * 700)


@pytest.mark.parametrize("corrected_pass", [False, True])
def test_false_transcript_omission_is_rechecked_once_never_auto_approved(monkeypatch, corrected_pass):
    evidence = [{"source": "ocr", "text": "妹妹：开不开心\n哥哥：开心开心\n妹妹给哥哥红包700元"},
                {"source": "asr", "text": "你你开不开心心心\n快点"}]
    issues = [{"kind": "partial_event", "source": "asr", "quote_index": 1,
               "fact": "候选遗漏哥哥开心的回应", "impact": "缺少结局"},
              {"kind": "missing_fact", "source": "asr", "quote_index": 2,
               "fact": "候选遗漏哥哥让妹妹还钱", "impact": "缺少还钱动作"}]
    failed = _transcript_review(content_complete=False, partial_scene_only=True, material_issues=issues)
    corrected = _transcript_review() if corrected_pass else _transcript_review(
        key_facts_supported=False, material_issues=[{"kind": "unsupported_fact", "source": "ocr", "quote_index": 3,
        "fact": "金额归属仍无法确认", "impact": "不能确认资金所有者"}])
    answers = iter([{"source": "ocr", "reason": "首轮独有选择理由"}, failed,
        {"checks": [{"issue_index": 1, "verdict": "contradicted", "reason": "候选第二行已明确哥哥开心开心，重复音没有新增结局"},
                    {"issue_index": 2, "verdict": "contradicted", "reason": "泛催促未说明谁向谁还钱，原拒收理由补造了行为"}]}, corrected])
    prompts = []
    def chat(system, user):
        prompts.append((system, user))
        if len(prompts) in {2, 4}:
            assert "首轮独有选择理由" not in user
        return next(answers)
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.reconcile_transcripts(evidence)
    assert len(prompts) == 4
    assert "拒收理由证据核对员" in prompts[2][0]
    assert "泛催促未说明谁向谁还钱" in prompts[3][1]
    assert result["status"] == ("resolved" if corrected_pass else "unresolved")
    if corrected_pass:
        assert result["text"] == evidence[0]["text"]
    else:
        assert "text" not in result
    assert result["review_correction"]["original_review"]["content_complete"] is False
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: pytest.fail("同一证据纠错预算用完后不得继续抽问"))
    assert llm_steps.reconcile_transcripts(evidence, previous=result) == result


@pytest.mark.parametrize("verdict", ["supported", "unresolved"])
def test_supported_or_uncertain_transcript_rejection_is_not_overridden(monkeypatch, verdict):
    issue = {"kind": "missing_fact", "source": "ocr", "quote_index": 1,
             "fact": "缺少可确认结果", "impact": "事件无法还原"}
    answers = iter([{"source": "ocr", "reason": "候选"}, _transcript_review(content_complete=False, material_issues=[issue]),
                    {"checks": [{"issue_index": 1, "verdict": verdict, "reason": "未获得唯一明确的完整结果"}]}])
    calls = []
    def chat(*args):
        calls.append(args);return next(answers)
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.reconcile_transcripts(_transcript_evidence())
    assert result["status"] == "unresolved" and "text" not in result
    assert len(calls) == 3
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: pytest.fail("相同来源和理由的核对结果应复用"))
    assert llm_steps.reconcile_transcripts(_transcript_evidence(), previous=result) == result


@pytest.mark.parametrize("change", [{"issue_index": True}, {"issue_index": 2}, {"verdict": "true"}, {"verdict": []}, {"reason": ""}])
def test_transcript_material_check_requires_complete_protocol(monkeypatch, change):
    review = _transcript_review(content_complete=False, material_issues=[{"fact": "缺少结果"}])
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: {"checks": [
        {"issue_index": 1, "verdict": "supported", "reason": "有依据", **change}]})
    with pytest.raises(llm_steps.ModelOutputError):
        llm_steps._check_transcript_material_issues({"ocr": "原文", "asr": "原文"}, "ocr", review)


@pytest.mark.parametrize("unclear", [False, True])
def test_incomplete_scene_retains_uncertain_followup_outside_proposed_range(monkeypatch, unclear):
    source = "能便宜吗\n给你拿走吧\n这个水也卖给"
    rows = [{"speaker": "未知", "text": text, "source_quote": text,
             "status": "vague" if unclear and i == 2 else "ok"}
            for i, text in enumerate(source.splitlines())]
    answers = [{"repair_confidence": .9, "lines": rows}]
    if unclear:
        answers.append({"reviews": [{"index": 3, "meaning_supported": False,
            "uncertain_facts": ["后续回应不明"], "reason": "关键后续仍不清"}]})
    answers.append({"has_complete_scene": False, "start_index": 1, "end_index": 2,
                    "scene_evidence": "范围外第三行仍可能是本次买卖的关键后续，无法确认完整结局"})
    stream = iter(answers)
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: next(stream))
    with pytest.raises(llm_steps.SourceRejected) as caught:
        llm_steps.repair_transcript(title="", transcript=source, require_complete_scene=True)
    assert caught.value.recognition_uncertain is unclear


@pytest.mark.parametrize("model", [None, "qwen3.8-max"])
def test_h0c_model_override_does_not_leak_to_story_extraction(monkeypatch, model):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps, "get_settings", lambda: SimpleNamespace(gold_story_transcript_repair_model=model))
    calls = []
    def chat(system, user, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return {"repair_confidence": .9, "lines": [
                {"start_line": 1, "end_line": 1, "text": "先收书", "status": "ok"},
                {"start_line": 2, "end_line": 2, "text": "收好了", "status": "ok"},
            ]}, "stop"
        if len(calls) == 2:
            return {"has_complete_scene": True, "start_index": 1, "end_index": 2,
                    "scene_evidence": "要求收书并确认收好，形成问答收束"}, "stop"
        return {"story_raw": "有人要求收书，随后得到已经收好的回应。" * 10,
                "has_complete_arc": True, "extract_confidence": .9}, "stop"
    monkeypatch.setattr(llm_steps, "_client", lambda: SimpleNamespace(_chat_json=chat))
    result = llm_steps.repair_transcript(title="", transcript="先收书\n收好了", require_complete_scene=True)
    assert len(result["lines"]) == 2
    llm_steps.extract_story_raw(title="", transcript="先收书，回答已经收好。")
    assert len(calls) == 3
    assert [item.get("model") for item in calls] == [model, model, None]
    if model is None:
        assert all("model" not in item for item in calls)


@pytest.mark.parametrize("changes", [{"event_complete": None}, {"omitted_event_evidence": None}, {"reason": ""}])
def test_malformed_negative_repair_audit_is_not_semantic_rejection(monkeypatch, changes):
    response = {"faithful": False, "event_complete": False, "omitted_event_evidence": [], "reason": "疑似遗漏", **changes}
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **k: response)
    with pytest.raises(llm_steps.ModelOutputError) as caught:
        llm_steps.review_transcript_repair(transcript="完整来源", repaired="候选")
    assert not isinstance(caught.value, llm_steps.TranscriptRepairRejected)


@pytest.mark.parametrize("malformed", [False, True])
def test_source_semantic_rejection_requires_complete_protocol(monkeypatch, malformed):
    response = {"faithful": False, "unsupported_claims": ["无依据的说话人"],
        "speaker_attribution_supported": False, "recognition_noise_excluded": True,
        "noise_review_reason": "无识别噪声", "child_adaptation_suitable": True,
        "child_adaptation_evidence_index": 1, "child_adaptation_reason": "普通对话"}
    if malformed:
        response["recognition_noise_excluded"] = "true"
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *_a: response)
    with pytest.raises(llm_steps.ModelOutputError) as caught:
        llm_steps.review_story_source(transcript="未知：你先说", story_raw="妈妈让孩子先说")
    assert isinstance(caught.value, llm_steps.StorySourceRejected) is (not malformed)


@pytest.mark.parametrize("complete", [False, True])
def test_grounded_short_summary_uses_event_integrity_not_character_count(monkeypatch, complete):
    seen = []
    def chat(system, user):
        seen.append((system, user))
        assert "事实不足以达到长度时 has_complete_arc=false" not in user
        assert "100–400 字第三方叙述" not in system
        assert "冲突、升级和收束必须原本存在" not in system
        return {"story_raw": "孩子问谁洗碗，妈妈说轮到你。", "has_complete_arc": complete, "extract_confidence": .9}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    if complete:
        assert len(llm_steps.extract_story_raw(title="", transcript="原问答", source_grounded=True,
            min_story_raw_chars=100)["story_raw"]) < 100
    else:
        with pytest.raises(llm_steps.SourceRejected, match="arc=False"):
            llm_steps.extract_story_raw(title="", transcript="只有提问", source_grounded=True)
    assert len(seen) == 1


def test_reselection_feedback_invalidates_old_choice_but_not_independent_review(monkeypatch):
    evidence = _transcript_evidence()
    answers = iter([{"source": "asr", "reason": "原选择"}, _transcript_review(),
                    {"source": "ocr", "reason": "重新比较完整问答"}, _transcript_review()])
    prompts = []
    def chat(system, user):
        prompts.append(user)
        return next(answers)
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    old = llm_steps.reconcile_transcripts(evidence)
    new = llm_steps.reconcile_transcripts(evidence, previous=old, selection_feedback="下游仍有歧义")
    assert old["source"] == "asr" and new["source"] == "ocr"
    assert new["text"] == evidence[0]["text"]
    assert "下游仍有歧义" in prompts[2] and "下游仍有歧义" not in prompts[3]
    assert len(prompts) == 4


@pytest.mark.parametrize("grounded", [False, True])
def test_short_rule_audit_matches_grounded_summary_policy(grounded):
    from app.services.gold_story.collect.review import run_rule_audit
    contract = _grounded_contract()
    contract["source_grounded"] = grounded
    _, reasons = run_rule_audit(title="昭昭问答", story_raw="妈妈问是否分享，昭昭揭示是鼻屎。", conflict_core="分享反转",
        transcript="来源", speaker_map_note="", dialogue_seed=[{"speaker": "昭昭", "text": "答"}] * 4,
        beat=contract["beat_chain"], scene_contract=contract, min_story_raw_chars=100)
    assert any(x.startswith("story_raw_too_short") for x in reasons) is (not grounded)
    _, empty_reasons = run_rule_audit(title="昭昭", story_raw="", conflict_core="", transcript="", speaker_map_note="",
        dialogue_seed=[], beat=[], scene_contract=contract)
    assert any(x.startswith("story_raw_too_short") for x in empty_reasons)


def test_source_reconciliation_is_evidence_coverage_not_dramatic_story_scoring(monkeypatch):
    calls=[]
    def chat(system,user):
        assert "不判断是否有足够戏剧冲突" in system
        assert "询问需求、质疑真假、追问原因" in system
        assert "本来没有的起因铺垫或戏剧收束" in system
        calls.append(user)
        return {"source":"ocr","reason":"覆盖全部实际问答"} if len(calls)==1 else _transcript_review()
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    evidence=[{"source":"ocr","text":"孩子问是否要等，妈妈回答等我收好书就走。"},
              {"source":"asr","text":"孩子问等吗妈妈说等收好书"}]
    result=llm_steps.reconcile_transcripts(evidence)
    assert result["text"]==evidence[0]["text"] and result["status"]=="resolved"
    assert len(calls)==2


@pytest.mark.parametrize("model", [None, "qwen3.8-max"])
def test_source_selection_uses_transcript_model_but_independent_review_does_not(monkeypatch, model):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps,"get_settings",lambda:SimpleNamespace(gold_story_transcript_repair_model=model))
    calls=[]
    def chat(system,user,**kwargs):
        calls.append(kwargs)
        return ({"source":"ocr","reason":"完整来源"} if len(calls)==1 else _transcript_review()),"stop"
    monkeypatch.setattr(llm_steps,"_client",lambda:SimpleNamespace(_chat_json=chat))
    assert llm_steps.reconcile_transcripts(_transcript_evidence())["source"]=="ocr"
    assert [x.get("model") for x in calls]==[model,None]


def test_repeated_frame_evidence_prioritizes_ocr_but_still_requires_independent_review(monkeypatch):
    evidence=_transcript_evidence()
    evidence[0]["segments"]=[{"text":"妈妈问今晚谁洗碗","observations":[
        {"text":"妈妈问今晚谁洗碗","image_path":"frame1.jpg"},
        {"text":"妈妈问今晚谁洗碗","image_path":"frame2.jpg"}]}]
    calls=[]
    def chat(system,user):
        calls.append(system)
        assert "独立转写来源审核员" in system
        return _transcript_review()
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    result=llm_steps.reconcile_transcripts(evidence)
    assert result["source"]=="ocr" and result["text"]==evidence[0]["text"]
    assert len(calls)==1
    assert not llm_steps._repeated_ocr_evidence({"segments":[{"text":"问","observations":[
        {"text":"问","image_path":"same.jpg"},{"text":"问","image_path":"same.jpg"}]}]})


def test_frame_priority_does_not_bypass_negative_evidence_review(monkeypatch):
    evidence=_transcript_evidence()
    evidence[0]["segments"]=[{"text":"妈妈问今晚谁洗碗","observations":[
        {"text":"妈妈问今晚谁洗碗","image_path":"a.jpg"},{"text":"妈妈问今晚谁洗碗","image_path":"b.jpg"}]}]
    issue={"kind":"missing_fact","source":"asr","quote_index":1,"fact":"OCR缺少关键回答","impact":"不能确认结果"}
    answers=iter([_transcript_review(content_complete=False,material_issues=[issue]),
                  _supported_transcript_issues([issue]),_transcript_review()])
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *_a:next(answers))
    result=llm_steps.reconcile_transcripts(evidence)
    assert result["source"]=="asr" and result["text"]==evidence[1]["text"]
    assert len(result["source_attempts"])==2


@pytest.mark.parametrize("field", ["missing_source_facts", "unsupported_output_facts"])
def test_core_issues_override_inconsistent_green_flag(monkeypatch, field):
    result = _audit_response(_high_fit_scores(**{
        "core_event_supported": True, "core_event_reason": "已指出实际缺陷但误报true",
        field: ["原文的独立承诺未落实到实际种子"]}), monkeypatch)
    assert not result["pass"]
    assert result["core_event_supported"] is False
    assert field in result["core_event_issues"][0]


def test_core_issue_lists_are_required_not_assumed_empty(monkeypatch):
    response = {**_high_fit_scores(core_event_supported=True, core_event_reason="未列核对结果"),
        "source_age_compatible": True, "mapped_roles_age_compatible": True,
        "source_age_evidence": "姐弟一起整理书桌。", "mapped_age_evidence": "昭昭：擦桌子",
        "age_reason": "儿童整理书桌"}
    response.pop("missing_source_facts", None)
    response.pop("unsupported_output_facts", None)
    with pytest.raises(llm_steps.ModelOutputError, match="core event invalid"):
        _audit_response(response, monkeypatch, default_age=False,
            scene_contract={"source_grounded": True})




@pytest.mark.parametrize("outcome", ["valid", "low", "truncated"])
def test_h3_truncation_has_one_configured_model_fallback_with_same_source(monkeypatch,outcome):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps,"get_settings",lambda:SimpleNamespace(gold_story_transcript_repair_model="qwen-fallback"))
    calls=[]
    def chat(system,user,**kwargs):
        calls.append((system,user,kwargs))
        if len(calls)==1 or outcome=="truncated":raise llm_steps.ModelOutputTruncated("truncated")
        return {"title":"借书","mechanism":"M4","structure_type":"G",
                "beat":["借课本","追问旧书","回应追问","答应找书"],
                "structure_confidence":.3 if outcome=="low" else .9}
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    def run():return llm_steps.structurize_story(title="借书",story_raw="弟弟问姐姐借书，姐姐问旧书还没还，后来答应找一本。",source_feedback="仅修原文事实，不预设通过")
    if outcome=="valid":assert run()["structure_confidence"]==.9
    else:
        expected=llm_steps.SourceRejected if outcome=="low" else llm_steps.ModelOutputTruncated
        with pytest.raises(expected):run()
    assert len(calls)==2 and calls[0][:2]==calls[1][:2]
    assert calls[0][2]["thinking_enabled"] is True
    assert calls[1][2]=={"thinking_enabled":False,"model":"qwen-fallback"}


@pytest.mark.parametrize("configured", [None, "qwen-fallback"])
def test_h3_other_failures_do_not_switch_models(monkeypatch,configured):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps,"get_settings",lambda:SimpleNamespace(gold_story_transcript_repair_model=configured))
    calls=[]
    def chat(*args,**kwargs):
        calls.append(1)
        if configured is None:raise llm_steps.ModelOutputTruncated("truncated")
        raise llm_steps.ModelOutputError("invalid response")
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    with pytest.raises(llm_steps.ModelOutputError):llm_steps.structurize_story(title="借书",story_raw="弟弟借书，姐姐答应。")
    assert len(calls)==1


@pytest.mark.parametrize("outcome", ["valid", "low", "truncated", "protocol_error"])
def test_grounded_h3_uses_existing_source_route_once_without_long_reasoning(monkeypatch, outcome):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps, "get_settings", lambda: SimpleNamespace(gold_story_transcript_repair_model="configured-qwen"))
    calls = []
    def chat(system, user, **kwargs):
        calls.append((system, user, kwargs))
        if outcome == "truncated": raise llm_steps.ModelOutputTruncated("truncated")
        if outcome == "protocol_error": raise llm_steps.ModelOutputError("bad JSON")
        return {"title": "借书", "mechanism": "M4", "structure_type": "G",
                "beat": ["借课本", "追问旧书", "回应追问", "答应找书"],
                "structure_confidence": .3 if outcome == "low" else .9}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    def run():
        return llm_steps.structurize_story(title="借书", story_raw="弟弟问姐姐借书，姐姐问旧书还没还，后来答应找一本。",
                                           source_transcript="原始来源全文", source_feedback="事实反馈照旧")
    if outcome == "valid": assert run()["structure_confidence"] == .9
    else:
        error = llm_steps.SourceRejected if outcome == "low" else llm_steps.ModelOutputError
        with pytest.raises(error): run()
    assert len(calls) == 1
    assert calls[0][2] == {"thinking_enabled": False, "model": "configured-qwen"}
    assert "原始来源全文" in calls[0][1] and "事实反馈照旧" in calls[0][1]


def test_negative_semantic_audit_remains_rejection_without_meta_review(monkeypatch):
    calls=[]
    expected={"pass":False,"core_event_supported":False,"reject_reasons":["虚构已付款"],
              "unsupported_output_facts":["已付款"]}
    def audit(**kwargs): calls.append(kwargs);return expected
    monkeypatch.setattr(llm_steps,"_audit_story_fit_once",audit)
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *a,**k:pytest.fail("no meta-review"))
    assert llm_steps.audit_story_fit(**_evidence_review_arguments()) == expected
    assert len(calls)==1


@pytest.mark.parametrize("outer_seconds", [None, 20.0])
def test_gold_text_call_caps_budget_and_restores_outer_deadline(monkeypatch, outer_seconds):
    from time import monotonic
    from types import SimpleNamespace
    from app.services.llm.llm_mgr import llm_deadline, llm_request_timeout, LLMTimeBudgetExceeded
    from app.services.gold_story.collect import llm
    outer = None if outer_seconds is None else monotonic() + outer_seconds
    token = llm_deadline.set(outer)
    calls = []
    def chat(*a, **k):
        timeout = llm_request_timeout()
        assert isinstance(timeout, tuple)
        assert 0 < sum(timeout) <= (60 if outer_seconds is None else outer_seconds)
        calls.append(timeout)
        return {"ok": True}, "stop"
    monkeypatch.setattr(llm, "_client", lambda: SimpleNamespace(_chat_json=chat))
    try:
        assert llm._chat_json("rules", "source", model="qwen-test") == {"ok": True}
        assert len(calls) == 1 and llm_deadline.get() == outer
    finally: llm_deadline.reset(token)


def test_gold_text_budget_expiry_is_timeout_not_protocol_retry(monkeypatch):
    from types import SimpleNamespace
    from app.services.llm.llm_mgr import llm_deadline, llm_request_timeout, LLMTimeBudgetExceeded
    from app.services.gold_story.collect import llm
    previous = llm_deadline.get()
    calls = []
    def chat(*a, **k):
        calls.append(1)
        raise LLMTimeBudgetExceeded("budget exhausted")
    monkeypatch.setattr(llm, "_client", lambda: SimpleNamespace(_chat_json=chat))
    with pytest.raises(TimeoutError, match="60秒"):
        llm._chat_json("rules", "source", model="qwen-test")
    assert len(calls) == 1 and llm_deadline.get() == previous


@pytest.mark.parametrize("kind,cast,rejected", [
    ("child", {"S1": "昭昭", "S2": "昭昭"}, True),
    ("parent", {"S1": "昭昭", "S2": "灿灿"}, True),
    ("child", {"S1": "妈妈", "S2": "灿灿"}, True),
    ("child", {"S1": "昭昭"}, False),
])
def test_cast_correction_is_owned_once_and_semantic_failure_is_content_rejection(monkeypatch, kind, cast, rejected):
    from app.services.gold_story.collect import llm
    from app.services.gold_story.collect.pipeline import _checkpoint_call
    ledger = {"source_actor_registry": True, "required_source_actor_ids": ["S1", "S2"],
              "roles": {"S1": {"kind": kind}, "S2": {"kind": "child"}},
              "required_source_lines": [1, 2], "closing_turn_ids": [2], "turns": [
                  {"role": "S1", "kind": "narration", "source_line": 1, "id": 1},
                  {"role": "S2", "kind": "narration", "source_line": 2, "id": 2}]}
    calls = []
    def chat(*a, **k): calls.append(1); return {"source_role_cast": dict(cast)}
    monkeypatch.setattr(llm, "_chat_json", chat)
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "qwen-test")
    records = []
    expected = llm.SourceRejected if rejected else llm.ModelOutputError
    with pytest.raises(expected) as caught:
        _checkpoint_call(records, "H3a", llm.build_scene_contract, story_raw="同一份原片事实", h3={},
                         source_grounded=True, source_role_ledger=ledger)
    assert len(calls) == 2 and len(records) == 1
    if rejected:
        assert "source_mapping_unavailable" in str(caught.value)
        assert caught.value.diagnostics["source_role_cast"] == cast
    else: assert caught.value.retryable is False


@pytest.mark.parametrize("primary", ["deepseek-v4.1-flash", "deepseek-v4-flash"])
def test_formal_collection_uses_primary_deepseek_not_transcript_repair_override(monkeypatch, primary):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps, "get_settings", lambda: SimpleNamespace(
        deepseek_model=primary, gold_story_transcript_repair_model="qwen3.8-max"))
    calls = []
    def chat(_system, _user, **options):
        calls.append(options)
        return {"clips": [{"start_index": 1, "end_index": 2, "reason": "完整事件"}]}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    llm_steps.select_collection_clips([
        {"start": 0, "end": 5, "text": "起因"},
        {"start": 6, "end": 10, "text": "结果"},
    ], duration_sec=800)
    assert len(calls) == 1 and calls[0]["model"] == primary


@pytest.mark.parametrize("primary", [None, "", "qwen3.8-max"])
def test_fact_text_route_does_not_silently_fall_back_to_qwen(monkeypatch, primary):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps, "get_settings", lambda: SimpleNamespace(
        deepseek_model=primary, gold_story_transcript_repair_model="qwen3.8-max"))
    with pytest.raises(llm_steps.ModelOutputError, match="configured DeepSeek") as caught:
        llm_steps._fact_text_model()
    assert caught.value.retryable is False


def test_fixed_fact_structure_uses_primary_ds_visible_json_budget(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(llm_steps, "get_settings", lambda: SimpleNamespace(
        deepseek_model="deepseek-v4.1-flash", gold_story_transcript_repair_model="qwen3.8-max"))
    calls = []
    def chat(_system, _user, **options):
        calls.append(options)
        return {"title": "借书", "mechanism": "M4", "structure_type": "G",
                "beat": ["借课本", "追问旧书", "回应追问", "答应找书"],
                "structure_confidence": .9}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    llm_steps.structurize_story(title="借书", story_raw="弟弟借课本，姐姐追问后答应找书。",
        source_transcript="固定原片事实", source_role_ledger={"source_actor_registry": True})
    assert calls == [{"model": "deepseek-v4.1-flash", "thinking_enabled": False, "max_tokens": 4096}]


def test_fact_semantic_classification_is_not_demoted_by_keyword_resolver(monkeypatch):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"deepseek-test")
    monkeypatch.setattr(llm_steps,"resolve_h3_structure",lambda *a,**k:pytest.fail("事实模式不能由关键词覆盖语义分类"))
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *a,**k:{"title":"互相整蛊","mechanism":"M14","structure_type":"P",
        "beat":["甲先整乙","乙回敬甲","双方继续加码","家长打断后调侃"],"structure_confidence":.82})
    result=llm_steps.structurize_story(title="互相整蛊",story_raw="对方故意误报时刻，随后被缝住衣领回敬。",
        source_transcript="固定来源",source_role_ledger={"source_actor_registry":True})
    assert result["structure_confidence"]==.82 and result["structure_type"]=="P"


def test_single_source_child_plan_is_allowed_before_two_child_seed(monkeypatch):
    import copy
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"deepseek-test")
    ledger={"source_actor_registry":True,"roles":{"S1":{"kind":"child"},"S2":{"kind":"parent"}},
        "required_source_actor_ids":["S1","S2"],"required_source_lines":[1,2],"closing_turn_ids":[2],
        "turns":[{"id":1,"source_line":1,"role":"unknown","kind":"narration"},
                 {"id":2,"source_line":2,"role":"unknown","kind":"narration"}]}
    contract={"source_role_cast":{"S1":"昭昭","S2":"妈妈"},"story_type":"G","source_type":"field",
        "location":"沙发","characters":["妈妈","昭昭"],"object":"课本","conflict":"借书后归还",
        "mechanism":"先拒绝后示好","facts":[],"mom_lines_max":3,"contract_confidence":.9,
        "closing_intent":"妈妈把课本还给孩子","beat_chain":[
            {"speaker":"妈妈","intent":"拿走课本","addressee":"昭昭","min_turns":3},
            {"speaker":"昭昭","intent":"询问什么时候还","addressee":"妈妈","min_turns":3},
            {"speaker":"妈妈","intent":"答应看完就还","addressee":"昭昭","min_turns":3},
            {"speaker":"妈妈","intent":"把课本还回去","addressee":"昭昭","min_turns":3}]}
    calls=[]
    def chat(*a,**k):calls.append(1);return copy.deepcopy(contract)
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    result=llm_steps.build_scene_contract(story_raw="妈妈拿走课本，孩子问何时还，妈妈答应后归还。",
        h3={"structure_type":"G"},source_grounded=True,source_transcript="固定事实",source_role_ledger=ledger,material_plan=True)
    assert len(calls)==1 and result["source_child_dialogue_split"]=={"昭昭":"S1","灿灿":"S1"}
    assert {r["speaker"] for r in result["beat_chain"]}=={"妈妈","昭昭"}
    assert result["material_plan"] is True and all(r["min_turns"]==1 for r in result["beat_chain"])



def test_material_plan_does_not_apply_final_turn_budget_but_keeps_actor_validation():
    from app.services.gold_story.scene import validate_scene
    contract={"material_plan":True,"source_role_ledger":{"source_actor_registry":True},
        "characters":["昭昭","妈妈"],"beat_chain":[{"speaker":"昭昭","intent":"询问","min_turns":1} for _ in range(25)]}
    assert validate_scene(contract)==[]
    contract["material_plan"]=False
    assert any("turns_exceed" in e for e in validate_scene(contract))
    contract["material_plan"]=True;contract["beat_chain"][0]["speaker"]="老板"
    assert any("speaker_illegal" in e for e in validate_scene(contract))
    contract["beat_chain"][0]["speaker"]="昭昭";contract["source_role_ledger"]={}
    assert any("turns_exceed" in e for e in validate_scene(contract))


@pytest.mark.parametrize("confidence,expected",[(.2,None),(None,llm_steps.ModelOutputError)])
def test_low_confidence_material_plan_reaches_review_but_missing_score_is_model_error(monkeypatch,confidence,expected):
    import copy
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"deepseek-test")
    ledger={"source_actor_registry":True,"roles":{"S1":{"kind":"child"},"S2":{"kind":"parent"}},
        "required_source_actor_ids":["S1","S2"],"required_source_lines":[1,2],"closing_turn_ids":[2],
        "turns":[{"id":1,"source_line":1,"role":"unknown","kind":"narration"},
                 {"id":2,"source_line":2,"role":"unknown","kind":"narration"}]}
    contract={"source_role_cast":{"S1":"昭昭","S2":"妈妈"},"story_type":"G","source_type":"field",
        "location":"沙发","characters":["妈妈","昭昭"],"object":"课本","conflict":"借书后归还",
        "mechanism":"先拒绝后示好","facts":[],"mom_lines_max":3,"contract_confidence":.9,
        "closing_intent":"妈妈把课本还给孩子","beat_chain":[
            {"speaker":"妈妈","intent":"拿走课本","addressee":"昭昭","min_turns":3},
            {"speaker":"昭昭","intent":"询问什么时候还","addressee":"妈妈","min_turns":3},
            {"speaker":"妈妈","intent":"答应看完就还","addressee":"昭昭","min_turns":3},
            {"speaker":"妈妈","intent":"把课本还回去","addressee":"昭昭","min_turns":3}]}
    calls=[]
    def chat(*a,**k):calls.append(1);return copy.deepcopy(contract)
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    contract["contract_confidence"]=confidence
    args=dict(story_raw="妈妈拿走课本，孩子问何时还，妈妈答应后归还。",
        h3={"structure_type":"G"},source_grounded=True,source_transcript="固定事实",source_role_ledger=ledger,material_plan=True)
    if expected:
        with pytest.raises(expected):llm_steps.build_scene_contract(**args)
    else:
        result=llm_steps.build_scene_contract(**args)
        assert result["contract_confidence"]==confidence and result["contract_review_required"] is True
    assert len(calls)==1


def test_material_plan_three_units_reach_semantic_audit_without_film_padding():
    from app.services.gold_story.collect.review import run_rule_audit
    units=[{"speaker":"昭昭","intent":"为什么让我先睡"},
           {"speaker":"妈妈","intent":"因为你明天上学"},{"speaker":"妈妈","intent":"我明天休息"}]
    contract={"material_plan":True,"source_grounded":True,"source_role_ledger":{"source_actor_registry":True},
        "characters":["昭昭","妈妈"],"beat_chain":[{**r,"min_turns":1} for r in units]}
    kwargs=dict(title="明天休息",story_raw="妈妈让孩子先睡，孩子问原因，妈妈说明孩子上学而自己休息。",
        conflict_core="孩子追问",transcript="原片事实",speaker_map_note="保留妈妈与昭昭",dialogue_seed=units,
        beat=["催睡","追问","明日安排"],scene_contract=contract)
    assert run_rule_audit(**kwargs)==(True,[])
    contract["material_plan"]=False
    passed,reasons=run_rule_audit(**kwargs)
    assert not passed and "dialogue_seed_too_short:3<4" in reasons and "beat_too_short:3<4" in reasons
    contract["material_plan"]=True;units[0]["speaker"]="老板"
    assert run_rule_audit(**kwargs)[0] is False


def test_low_classification_confidence_reaches_full_content_audit_in_fact_mode(monkeypatch):
    monkeypatch.setattr(llm_steps,"_fact_text_model",lambda:"deepseek-test")
    monkeypatch.setattr(llm_steps,"_chat_json",lambda *a,**k:{"mechanism":"M8","structure_type":"J",
        "beat":["拿衣架靠近姐姐","自己害怕跑开","向妈妈求助"],"structure_confidence":.35})
    result=llm_steps.structurize_story(title="挑战失败",story_raw="男孩想挑战姐姐，自己害怕跑向妈妈求助。",
        source_role_ledger={"source_actor_registry":True})
    assert result["structure_review_required"] is True and result["structure_confidence"]==.35


def test_fit_redundant_false_follows_all_positive_dimensions_without_recalling_model(monkeypatch):
    calls=[]
    def chat(*a,**k):
        calls.append(1)
        return {"family_context_compatible": True, "pass":False,"source_age_compatible":True,"mapped_roles_age_compatible":True,
            "sibling_fit":.8,"age_fit":.8,"conflict_usable":.8,"mapping_fit":.8,"reject_reasons":[]}
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    options={k:.55 for k in ["sibling_fit","age_fit","conflict_usable","mapping_fit"]}
    result=llm_steps._fact_fit_chat_json("同一来源",thresholds=options,age_only=False)
    assert result["pass"] is True and result["model_reported_pass"] is False
    assert result["pass_basis"]=="age_flags_and_all_score_thresholds" and len(calls)==1


def test_source_without_usable_conflict_is_not_rescued_by_classification_change(monkeypatch):
    calls=[]
    def chat(*a,**k):
        calls.append(1)
        return {"family_context_compatible": True, "pass":False,"source_age_compatible":True,"mapped_roles_age_compatible":True,
            "sibling_fit":.8,"age_fit":.8,"conflict_usable":.2,"mapping_fit":.8,"reject_reasons":["仅为展示无冲突"]}
    monkeypatch.setattr(llm_steps,"_chat_json",chat)
    result=llm_steps._fact_fit_chat_json("真实展示",thresholds={k:.55 for k in ["sibling_fit","age_fit","conflict_usable","mapping_fit"]},age_only=False)
    assert result["pass"] is False and len(calls)==1


@pytest.mark.parametrize('mutation', ['none', 'bad_hash', 'changed_seed', 'illegal_actor'])
def test_projected_source_plan_reaches_semantic_audit_without_inventing_fourth_fact(mutation):
    from copy import deepcopy
    from app.services.gold_story.collect.review import run_rule_audit
    from app.services.gold_story.collect.source_record import align_execution_plan
    units = [{'speaker': '妈妈', 'intent': '两人要有一点互动', 'material_kind': 'speech', 'source_refs': [1]},
             {'speaker': '灿灿', 'intent': '扯着衣服假装要揍，昭昭装害怕', 'material_kind': 'speech', 'source_refs': [2]},
             {'speaker': '昭昭', 'intent': '两人摆好姿势完成拍照', 'material_kind': 'action', 'source_refs': [3]}]
    contract = {'source_grounded': True, 'material_plan': False,
        'source_role_ledger': {'source_actor_registry': True},
        'characters': ['妈妈', '灿灿', '昭昭'], 'mom_lines_max': 1}
    contract, _ = align_execution_plan(contract, units)
    original = deepcopy((contract, units))
    if mutation == 'bad_hash': contract['source_execution_seed_hash'] = 'wrong'
    elif mutation == 'changed_seed': units[1]['intent'] = '新增一个未审核的条件'
    elif mutation == 'illegal_actor':
        units[1]['speaker'] = '陌生人'
        contract, _ = align_execution_plan(contract, units)
    passed, reasons = run_rule_audit(title='一起拍照', story_raw='原片要求互动，两人提出方案并完成拍照。',
        conflict_core='灿灿与昭昭摆姿势', transcript='原片三项事实', speaker_map_note='原发话人保留',
        dialogue_seed=units, beat=['要求互动', '提出方案', '摆姿势拍照'], scene_contract=contract)
    if mutation == 'none':
        assert passed and reasons == []
        assert (contract, units) == original
    elif mutation in {'bad_hash', 'changed_seed'}:
        assert not passed and any('source execution plan differs' in reason for reason in reasons)
    else:
        assert not passed and any('speaker' in reason for reason in reasons)


def test_reviewed_adaptation_preserves_location_literal_and_actual_last_speaker(monkeypatch):
    from copy import deepcopy
    contract = _grounded_contract(); contract["location"] = "车内及饮品店外"
    contract["object"] = "护士阿姨与沪上阿姨"
    calls = []
    def chat(system, user):
        calls.append(user); return deepcopy(contract)
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.build_scene_contract(story_raw="车内及饮品店外，妈妈问，两个孩子回答，以孩子揭晓收束。",
        h3={"structure_type": "N", "reviewed_material": True})
    assert result["location"] == contract["location"]
    assert result["beat_chain"][-1]["speaker"] == contract["beat_chain"][-1]["speaker"]
    assert len(result["beat_chain"]) == len(contract["beat_chain"])
    assert result["closing_intent"] == contract["closing_intent"]
    assert result["object"] == contract["object"] and result["facts"] == []
    assert result["reviewed_material"] is True and result.get("source_grounded") is not True
    assert "不套家长服软" in calls[0]


def test_reviewed_adaptation_still_rejects_turns_over_existing_cap(monkeypatch):
    from copy import deepcopy
    contract = _grounded_contract(); contract["beat_chain"] *= 5
    calls = []
    def chat(*args, **kw):
        calls.append(1); return deepcopy(contract)
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    with pytest.raises(llm_steps.SourceRejected, match="source_mapping_unavailable"):
        llm_steps.build_scene_contract(story_raw="妈妈问，两个孩子回答。",
            h3={"structure_type": "N", "reviewed_material": True})
    assert len(calls) == 2


def test_reviewed_adaptation_seed_keeps_child_question_and_last_response(monkeypatch):
    from copy import deepcopy
    contract = _grounded_contract(); contract["reviewed_material"] = True
    seed = [{"speaker": r["speaker"], "intent": r["intent"]} for r in contract["beat_chain"]]
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a, **kw: {
        "dialogue_seed": deepcopy(seed), "dialogue_confidence": .9, "closing_intent": contract["closing_intent"]})
    result = llm_steps.build_dialogue_seed(story_raw="\n".join(r["speaker"] + "：" + r["intent"] for r in seed),
        h3={"structure_type": "N"}, scene_contract=contract)
    assert [(r["speaker"], r["intent"]) for r in result["dialogue_seed"]] == [(r["speaker"], r["intent"]) for r in seed]


def test_reviewed_material_h3_uses_existing_text_route_without_hidden_reasoning(monkeypatch):
    calls = []
    monkeypatch.setattr(llm_steps, "_fact_text_model", lambda: "deepseek-test")
    def chat(system, user, **kw):
        calls.append(kw)
        return {"mechanism": "M1", "structure_type": "A", "beat": ["起因", "争抢", "受阻", "收束"],
                "structure_confidence": .9, "structure_mapping_note": "根据当前素材"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    result = llm_steps.structurize_story(title="测试", story_raw="姐弟争抢同一个玩具，最后各退一步。", reviewed_material=True)
    assert calls[0]["model"] == "deepseek-test" and calls[0]["thinking_enabled"] is False
    assert result["structure_confidence"] == .9
