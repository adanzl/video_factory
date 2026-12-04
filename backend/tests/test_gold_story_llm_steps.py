"""金故事 H0c 逐字稿修复测试。"""

from __future__ import annotations

import pytest
import json

from app.services.gold_story.collect import llm as llm_steps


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


def test_trim_does_not_truncate_oversized_input(monkeypatch):
    monkeypatch.setattr(llm_steps, "_chat_json", lambda *a: pytest.fail("不得截断来源"))
    with pytest.raises(llm_steps.ModelOutputError, match="input_budget"):
        llm_steps.trim_story_raw("原" * 12001)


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


def _high_fit_scores(**changes):
    return {"family_context_compatible": True, "pass": True, "sibling_fit": 0.95, "age_fit": 0.95,
            "missing_source_facts": [], "unsupported_output_facts": [], "core_event_supported": True, "core_event_reason": "核心事件与来源一致",
            "conflict_usable": 0.95, "mapping_fit": 0.95, "reject_reasons": [], **changes}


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


def test_source_age_evidence_index_preserves_exact_original(monkeypatch):
    monkeypatch.setattr(llm_steps, '_chat_json', lambda *a: {
        'faithful': True, 'speaker_attribution_supported': True, 'recognition_noise_excluded': True, 'noise_review_reason': '无无义识别杂字', 'unsupported_claims': [], 'child_adaptation_suitable': True,
        'child_adaptation_evidence_index': 1, 'child_adaptation_reason': '同龄人借钱',
    })
    result = llm_steps.review_story_source(transcript='未知：你借我点呗', story_raw='有人借钱')
    assert result['child_adaptation_evidence'] == '未知：你借我点呗'


def test_role_age_audit_selects_original_evidence_without_rewriting(monkeypatch):
    result = _audit_response(_high_fit_scores(source_age_evidence_index=1, mapped_age_evidence_index=1), monkeypatch)
    assert result['source_age_evidence'] == '姐弟一起整理书桌。'
    assert result['mapped_age_evidence'] == '昭昭：擦桌子'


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


def test_h0c_does_not_retry_content_rejection(monkeypatch):
    calls = []
    def chat(*args):
        calls.append(args)
        return {"lines": [], "repair_confidence": .2, "repair_notes": "只有无关碎片"}
    monkeypatch.setattr(llm_steps, "_chat_json", chat)
    with pytest.raises(llm_steps.SourceRejected):
        llm_steps.repair_transcript(title="", transcript="无关碎片")
    assert len(calls) == 1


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
