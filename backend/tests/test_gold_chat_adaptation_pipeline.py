from copy import deepcopy
import hashlib
import pytest

from app.services.gold_story.gold_chat import adaptation as target
from app.services.gold_story.collect import source_record


@pytest.fixture(autouse=True)
def normal_classification_available(monkeypatch):
    from app.services.gold_story.collect import llm
    monkeypatch.setattr(llm, "structurize_story", lambda **kw: {
        "mechanism": "M6", "structure_type": "N", "structure_confidence": .9,
        "beat": ["起因", "推进", "反差", "收束"], "conflict_core": "已有核心",
        "structure_mapping_note": "按当前实际素材分类", "funny_why": "原有包袱"})


def row():
    original = "原片为幼儿园孩子做编绳、串珠和折纸，视频展示网友写的下班不谈工作段子。" * 3
    record = {"version": source_record.VERSION, "model": "original_av", "input_video_sha256": "a" * 64,
              "event_window": None, "source": {"has_complete_event": True, "confidence": .9,
              "source_type": "mixed", "source_story": original,
              "actors": [{"id": "S1", "kind": "child", "label": "做手工儿童"}],
              "facts": [{"actor_ids": ["S1"], "text": original, "kind": "observed",
                         "required": True, "evidence_time_sec": None}],
              "closing_fact_indices": [1], "critical_uncertainties": [], "reason": original}}
    record["record_hash"] = source_record._content_hash(record)
    return {"id": 0, "source_id": "original-video", "title": "下班不谈工作", "mechanism": "M6",
            "structure_type": "N", "payload": {"story_raw": original, "source_fact_record": record,
            "scene_contract": {"source_grounded": True, "beat_chain": [1, 2, 3]},
            "dialogue_seed": [{"speaker": "昭昭", "intent": "旧的三句稿"}],
            "gold_chat_adaptation": {"mode": "authorized_reconstruction", "approved": True,
            "edit_type": "comment_joke_dramatization",
            "source_id": "original-video", "original_sha256": hashlib.sha256(original.encode()).hexdigest(),
            "approved_at": "2026-12-03", "approval_note": "用户允许画面和评论改编完整故事",
            "story_raw": "之前手工压缩的三句素材。" * 5}}}


def approved():
    return dict(pass_=True, scope_supported=True, setup_complete=True, progression_complete=True,
                punchline_preserved=True, issues=[])


def responses(monkeypatch, review=None):
    from app.services.gold_story.collect import llm
    calls = []
    candidate = {"setting": "完整故事有具体情境、逐步变化的问答和原有包袱，不能只有开头和一句段子。" * 5,
                 "original_actor_cast": {"S1": "昭昭"},
                 "beat": ["具体情境", "不同信息推进", "下班不谈工作收束"],
                 "dialogue_material": [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    result = approved() if review is None else review
    result["pass"] = result.pop("pass_", result.get("pass", False))
    def chat(system, user):
        calls.append((system, user))
        return deepcopy(candidate if len(calls) % 2 == 1 else result)
    monkeypatch.setattr(llm, "_chat_json", chat)
    return calls


def test_no_authorization_keeps_regular_pipeline(monkeypatch):
    sample = row(); sample["payload"].pop("gold_chat_adaptation")
    calls = responses(monkeypatch)
    assert target.prepare_authorized_adaptation(sample) is sample
    assert not calls


def test_original_visible_ending_survives_reviewed_material_projection(monkeypatch):
    import json
    from app.services.gold_story.collect import llm
    sample = row()
    sample["payload"]["gold_chat_adaptation"]["edit_type"] = "source_dialogue_expansion"
    record = sample["payload"]["source_fact_record"]
    record["source"]["facts"][0]["text"] = "孩子S1拉过被子蒙住头部。"
    record["source"]["facts"][0]["performer_ids"] = ["S1"]
    record["record_hash"] = source_record._content_hash(record)
    before = deepcopy(record)
    calls = []
    def chat(system, user):
        calls.append(json.loads(user))
        if system == target.REVIEW_SYSTEM:
            assert "孩子S1拉过被子蒙住头部。" in calls[-1]["candidate"]["story_raw"]
            return {"pass": True, **{k: True for k in ("scope_supported", "setup_complete", "progression_complete", "punchline_preserved")}, "issues": []}
        return {"setting": "孩子躺在床上和姐姐说话。", "beat": ["追问", "收束"],
                "original_actor_cast": {"S1": "昭昭"},
                "dialogue_material": [{"speaker": "灿灿" if i % 2 == 0 else "昭昭",
                    "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    monkeypatch.setattr(llm, "_chat_json", chat)
    result = target.prepare_authorized_adaptation(sample)
    prepared = result["payload"]["gold_chat_adaptation"]["pipeline_preparation"]
    ending = prepared["execution_source_record"]["source"]["facts"][-1]
    assert ending["kind"] == "observed" and ending["text"] == "孩子S2拉过被子蒙住头部。"
    assert ending["actor_ids"] == ending["performer_ids"] == ["S2"]
    assert ending["original_text"] == "孩子S1拉过被子蒙住头部。"
    assert ending["original_record_hash"] == before["record_hash"]
    assert prepared["execution_source_record"]["source"]["closing_fact_indices"] == [15]
    assert sample["payload"]["source_fact_record"] == before
    assert target.prepare_authorized_adaptation(result) is result


def test_comment_dramatization_does_not_inherit_background_video_action():
    sample = row()
    assert target._observed_closing(sample["payload"]["source_fact_record"], sample["payload"]["gold_chat_adaptation"]) == []


def test_explicitly_omitted_observation_is_not_reintroduced():
    sample = row()
    assert target._observed_closing(sample["payload"]["source_fact_record"],
        {"edit_type": "source_condensation", "excluded_original_fact_indices": [1]}) == []


def test_invalid_authorization_stops_before_model(monkeypatch):
    sample = row(); sample["payload"]["gold_chat_adaptation"]["original_sha256"] = "changed"
    calls = responses(monkeypatch)
    with pytest.raises(ValueError, match="授权失效"):
        target.prepare_authorized_adaptation(sample)
    assert not calls


def test_pipeline_generates_and_reviews_before_clearing_handwritten_plan(monkeypatch):
    sample = row(); before = deepcopy(sample); calls = responses(monkeypatch)
    result = target.prepare_authorized_adaptation(sample)
    assert sample == before and len(calls) == 2
    assert target.GENERATE_SYSTEM in calls[0] and target.REVIEW_SYSTEM in calls[1]
    assert result["payload"]["source_fact_record"] == before["payload"]["source_fact_record"]
    assert result["payload"]["scene_contract"] is None and result["payload"]["dialogue_seed"] == []
    assert result["payload"]["gold_chat_adaptation"]["pipeline_preparation"]["review"]["pass"]
    assert target.prepare_authorized_adaptation(result) is result
    assert len(calls) == 2


def test_pipeline_recovers_original_instead_of_auditing_editorial_facts_as_av(monkeypatch):
    sample = row(); original = deepcopy(sample["payload"]["source_fact_record"])
    sample["payload"]["source_fact_record_original"] = original
    sample["payload"]["source_fact_record"] = {**deepcopy(original), "model": "user_authorized_editorial_adaptation"}
    responses(monkeypatch)
    result = target.prepare_authorized_adaptation(sample)
    assert result["payload"]["source_fact_record"] == original
    assert sample["payload"]["source_fact_record"]["model"] == "user_authorized_editorial_adaptation"


@pytest.mark.parametrize("problem", ["scope_supported", "setup_complete", "progression_complete", "punchline_preserved"])
def test_incomplete_or_out_of_scope_plan_never_replaces_input(monkeypatch, problem):
    sample = row(); before = deepcopy(sample); review = approved(); review[problem] = False
    responses(monkeypatch, review)
    from app.services.gold_story.collect.llm import ModelOutputError
    with pytest.raises(ModelOutputError, match="规划复核未通过"):
        target.prepare_authorized_adaptation(sample)
    assert sample == before


def test_modified_prepared_content_invalidates_cached_review(monkeypatch):
    calls = responses(monkeypatch); prepared = target.prepare_authorized_adaptation(row())
    prepared["payload"]["gold_chat_adaptation"]["story_raw"] += "手工改动"
    calls = responses(monkeypatch)
    target.prepare_authorized_adaptation(prepared)
    assert len(calls) == 2


def test_authorized_plan_still_requires_h4_and_exact_content_binding(monkeypatch):
    from app.services.gold_story.gold_chat.convert import _audit_rebuilt_source_mapping
    from app.services.gold_story.collect import review, llm
    sample = row(); args = dict(h3={}, contract={"source_grounded": False}, seed=[], seed_metadata={},
                               source_title="授权改编", conflict_core="保留包袱")
    calls = []
    def audit(**kw):
        calls.append(kw)
        return {"pass": True}
    monkeypatch.setattr(review, "audit_story", audit)
    proof = _audit_rebuilt_source_mapping(sample, **args)
    assert proof and calls[0]["story_raw"] == sample["payload"]["gold_chat_adaptation"]["story_raw"]
    sample["payload"]["gold_chat_rebuilt_source_audit"] = proof
    assert _audit_rebuilt_source_mapping(sample, **args) is None
    sample["payload"]["gold_chat_adaptation"]["story_raw"] += "新增内容"
    monkeypatch.setattr(review, "audit_story", lambda **kw: {"pass": False, "reject_reasons": ["来源不符"]})
    with pytest.raises(llm.SourceRejected, match="未通过H4"):
        _audit_rebuilt_source_mapping(sample, **args)


def test_rejected_plan_is_repaired_from_real_feedback_then_independently_reviewed(monkeypatch):
    from app.services.gold_story.collect import llm
    candidate = {"setting": "完整情境与逐步问答，最后保留原有包袱，不只摘一问一答。" * 5,
                 "beat": ["情境", "逐步推进", "包袱"],
                 "dialogue_material": [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    rejected = approved(); rejected["pass"] = rejected.pop("pass_"); rejected["scope_supported"] = False
    rejected["issues"] = ["混入授权排除的另一条评论"]
    accepted = approved(); accepted["pass"] = accepted.pop("pass_")
    answers = iter([candidate, rejected, candidate, accepted]); calls = []
    def chat(system, user):
        calls.append((system, user))
        return deepcopy(next(answers))
    monkeypatch.setattr(llm, "_chat_json", chat)
    result = target.prepare_authorized_adaptation(row())
    assert len(calls) == 4 and "required_corrections" in calls[2][1]
    assert "混入授权排除的另一条评论" in calls[2][1]
    proof = result["payload"]["gold_chat_adaptation"]["pipeline_preparation"]
    assert proof["attempts"][0]["review"]["scope_supported"] is False
    assert proof["review"]["scope_supported"] is True


def test_one_punchline_with_long_description_cannot_replace_complete_material(monkeypatch):
    from app.services.gold_story.collect import llm
    candidate = {"setting": "仅画面描述加一问一答，不能代替完整稿件素材。" * 20,
                 "beat": ["铺垫", "段子"],
                 "dialogue_material": [{"speaker": "妈妈", "line": "今天怎么样？"},
                                       {"speaker": "昭昭", "line": "下班不谈工作。"}]}
    monkeypatch.setattr(llm, "_chat_json", lambda *args: candidate)
    sample = row(); original = deepcopy(sample)
    with pytest.raises(llm.ModelOutputError, match="完整问答素材"):
        target.prepare_authorized_adaptation(sample)
    assert sample == original


def test_overlong_material_is_replanned_without_disabling_shape_or_scope_review(monkeypatch):
    from app.services.gold_story.collect import llm
    material = [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]
    valid = {"setting": "有情境、问答推进与收束的完整故事。" * 6, "beat": ["情境", "推进", "收束"],
             "dialogue_material": material}
    invalid = deepcopy(valid); invalid["dialogue_material"][2]["line"] = "长" * 25
    final = approved(); final["pass"] = final.pop("pass_")
    answers = iter([invalid, {"fixes": [{"no": 3, "line": material[2]["line"]}]}, final]); calls = []
    def chat(system, user):
        calls.append((system, user)); return deepcopy(next(answers))
    monkeypatch.setattr(llm, "_chat_json", chat)
    result = target.prepare_authorized_adaptation(row())
    assert len(calls) == 3 and "当前25" in calls[1][1]
    assert calls[2][0] == target.REVIEW_SYSTEM
    assert len(result["payload"]["gold_chat_adaptation"]["pipeline_preparation"]["attempts"]) == 2


def test_scope_review_receives_pipeline_owned_dramatization_provenance(monkeypatch):
    import json
    calls = responses(monkeypatch)
    target.prepare_authorized_adaptation(row())
    context = json.loads(calls[1][1])
    assert context["provenance"] == {"kind": "fictional_dramatization",
        "claims_original_recording": False, "export_labels_authorized_adaptation": True}
    assert "正是授权用途" in calls[1][0]


def test_short_scene_with_complete_dialogue_material_is_not_rejected_by_scene_length(monkeypatch):
    from app.services.gold_story.collect import llm
    candidate = {"setting": "孩子放学回家交流当天手工。", "beat": ["情境", "不同任务推进", "包袱"],
        "dialogue_material": [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    final = approved(); final["pass"] = final.pop("pass_")
    answers = iter([candidate, final])
    monkeypatch.setattr(llm, "_chat_json", lambda *args: deepcopy(next(answers)))
    result = target.prepare_authorized_adaptation(row())
    assert result["payload"]["gold_chat_adaptation"]["story_raw"].startswith(candidate["setting"])
    assert len(result["payload"]["gold_chat_adaptation"]["story_raw"]) > 40


def test_deleted_dialogue_cannot_survive_in_an_unbounded_story_summary(monkeypatch):
    from app.services.gold_story.collect import llm
    candidate = {"setting": "车内，随后到饮品店外。",
        "story_raw": "这段过长的旧问答不属于精简后的实际对白，不得再次灌给后续规划。",
        "beat": ["提出需求", "误会", "揭晓"],
        "dialogue_material": [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    final = approved(); final["pass"] = final.pop("pass_")
    answers = iter([candidate, final])
    monkeypatch.setattr(llm, "_chat_json", lambda *args: deepcopy(next(answers)))
    result = target.prepare_authorized_adaptation(row())
    source = result["payload"]["gold_chat_adaptation"]["story_raw"]
    assert source.startswith(candidate["setting"])
    assert candidate["story_raw"] not in source


def test_authorized_budget_overflow_replans_with_actual_error_not_a_waiver(monkeypatch):
    from app.services.gold_story.collect import llm
    from app.services.gold_story.gold_chat.convert import _rebuild_h3a_h3b_on_convert
    calls = []
    def build(**kw):
        calls.append(kw)
        if len(calls) == 1:
            raise llm.ModelOutputError("H3a scene_contract invalid: beat_chain_turns_exceed:27>24")
        assert "27>24" in kw["source_feedback"]
        assert "不得删核心误会" in kw["source_feedback"]
        raise ValueError("stop_after_normal_replan")
    monkeypatch.setattr(llm, "build_scene_contract", build)
    with pytest.raises(ValueError, match="stop_after_normal_replan"):
        _rebuild_h3a_h3b_on_convert(row())
    assert len(calls) == 2


def test_actual_material_is_reclassified_instead_of_forcing_legacy_type(monkeypatch):
    from app.services.gold_story.collect import llm
    calls = responses(monkeypatch); classifications = []
    def classify(**kw):
        classifications.append(kw)
        return {"mechanism": "M1", "structure_type": "A", "structure_confidence": .9,
                "beat": ["起因", "推进", "揭晓", "收束"], "conflict_core": "实际素材的新分析"}
    monkeypatch.setattr(llm, "structurize_story", classify)
    sample = row(); result = target.prepare_authorized_adaptation(sample)
    assert sample["structure_type"] == "N" and result["structure_type"] == "A"
    assert len(classifications) == 2 and classifications[-1]["reviewed_material"] is True
    assert classifications[-1]["story_raw"] == result["payload"]["gold_chat_adaptation"]["story_raw"]
    assert len(calls) == 2


def test_failed_classification_cannot_publish_or_replace_input(monkeypatch):
    from app.services.gold_story.collect import llm
    responses(monkeypatch); sample = row(); original = deepcopy(sample)
    def fail(**kw): raise llm.ModelOutputError("分类置信度不够")
    monkeypatch.setattr(llm, "structurize_story", fail)
    with pytest.raises(llm.ModelOutputError, match="分类置信度不够"):
        target.prepare_authorized_adaptation(sample)
    assert sample == original


def test_format_correction_does_not_consume_the_one_content_repair(monkeypatch):
    from app.services.gold_story.collect import llm
    good = {"setting": "放学回家。", "beat": ["起因", "推进", "核心揭晓"],
        "dialogue_material": [{"speaker": "灿灿" if i % 2 else "昭昭", "line": f"这个小积木先放我手里，再看第{i}块怎么拼。"} for i in range(14)]}
    invalid = deepcopy(good); invalid["dialogue_material"][0]["line"] = "长" * 25
    rejected = approved(); rejected["pass"] = rejected.pop("pass_")
    rejected["punchline_preserved"] = False; rejected["issues"] = ["漏掉核心揭晓"]
    accepted = approved(); accepted["pass"] = accepted.pop("pass_")
    answers = iter([invalid, good, rejected, good, accepted]); calls = []
    def chat(system, user):
        calls.append((system, user)); return deepcopy(next(answers))
    monkeypatch.setattr(llm, "_chat_json", chat)
    result = target.prepare_authorized_adaptation(row())
    assert len(calls) == 5 and "漏掉核心揭晓" in calls[3][1]
    assert len(result["payload"]["gold_chat_adaptation"]["pipeline_preparation"]["attempts"]) == 3


def test_condensation_omission_scope_is_separate_from_excluding_other_joke_versions(monkeypatch):
    import json
    sample = row(); sample["payload"]["gold_chat_adaptation"].update(
        edit_type="source_condensation", excluded_original_fact_indices=[1])
    calls = responses(monkeypatch)
    target.prepare_authorized_adaptation(sample)
    scope = json.loads(calls[1][1])["source_scope"]
    assert scope["optional_to_omit_fact_indices"] == [1]
    assert scope["excluded_version_fact_indices"] == []


def test_reviewed_execution_source_is_separate_and_bound_to_original_and_actual_lines(monkeypatch):
    responses(monkeypatch); original = row(); result = target.prepare_authorized_adaptation(original)
    record = source_record.execution_source_record(result)
    assert record and record["model"] == source_record.EXECUTION_MATERIAL_MODEL
    assert result["payload"]["source_fact_record"] == original["payload"]["source_fact_record"]
    assert record["evidence"]["original_record_hash"] == original["payload"]["source_fact_record"]["record_hash"]
    assert record["evidence"]["claims_original_recording"] is False
    assert len(record["source"]["facts"]) == 14
    assert all(fact["kind"] == "spoken" and fact["evidence_time_sec"] is None for fact in record["source"]["facts"])


@pytest.mark.parametrize("tamper", ["body", "original", "review", "execution"] )
def test_execution_source_cannot_survive_changed_body_original_or_failed_review(monkeypatch, tamper):
    from app.services.gold_story.collect.llm import ModelOutputError
    responses(monkeypatch); result = target.prepare_authorized_adaptation(row())
    adaptation = result["payload"]["gold_chat_adaptation"]
    prepared = adaptation["pipeline_preparation"]
    if tamper == "body": adaptation["story_raw"] += "新增正文"
    elif tamper == "original": result["payload"]["source_fact_record"]["source"]["reason"] += "改动"
    elif tamper == "review": prepared["review"]["scope_supported"] = False
    else: prepared["execution_source_record"]["source"]["facts"][0]["text"] += "改写事实"
    with pytest.raises(ModelOutputError, match="未绑定"):
        source_record.execution_source_record(result)


def test_generation_uses_automatic_event_outline_and_scope_projection_but_review_keeps_full_original(monkeypatch):
    import json
    sample = row(); source = sample["payload"]["source_fact_record"]
    source["source"]["facts"].append({"actor_ids": ["S1"], "text": "原片中的可删重复追问", "kind": "spoken",
        "required": True, "evidence_time_sec": None})
    source["record_hash"] = source_record._content_hash(source)
    sample["payload"]["gold_chat_adaptation"].update(edit_type="source_condensation", excluded_original_fact_indices=[2])
    calls = responses(monkeypatch)
    target.prepare_authorized_adaptation(sample)
    generation = json.loads(calls[0][1]); review = json.loads(calls[1][1])
    assert generation["event_outline"]["beat"]
    assert "原片中的可删重复追问" not in generation["original_source"]
    assert "原片中的可删重复追问" in review["original_source"]
    assert sample["payload"]["source_fact_record"]["source"]["facts"][1]["text"] == "原片中的可删重复追问"


def test_material_format_repair_is_llm_only_and_keeps_other_lines(monkeypatch):
    from app.services.gold_story.collect import llm
    material=[{"speaker":"灿灿","line":"长"*25},{"speaker":"昭昭","line":"未指定的原有回应不能更改。"}]
    before=deepcopy(material)
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:{"fixes":[{"no":1,"line":"缩短后的自然现场对白仍保留原意。"}]})
    fixed=target._repair_material_lines(material,["第1条line须1至24字"],"固定原始事实")
    assert material==before and fixed[1]==before[1] and fixed[0]["speaker"]==before[0]["speaker"]
    assert 1<=len(fixed[0]["line"])<=24


def test_material_format_repair_cannot_edit_unrequested_or_omit_invalid_lines(monkeypatch):
    from app.services.gold_story.collect import llm
    material=[{"speaker":"灿灿","line":"长"*25},{"speaker":"昭昭","line":"正常原句。"}]
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:{"fixes":[{"no":2,"line":"修改正常原句不允许。"}]})
    assert target._repair_material_lines(material,["第1条line须1至24字"],"固定事实") is None
