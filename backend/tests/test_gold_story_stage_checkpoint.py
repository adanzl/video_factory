import pytest

from app.services.gold_story.collect.pipeline import _checkpoint_call
from app.services.gold_story.collect.source_roles import RoleBindingError


def test_later_failure_keeps_previous_result_and_original_exception():
    records = []
    result = {"title": "真实初稿", "beat": ["先前已完成"]}
    assert _checkpoint_call(records, "H3", lambda: result) == result
    result["beat"].append("后续不应污染快照")
    error = RuntimeError("下游模型截断")
    def fail():
        raise error
    with pytest.raises(RuntimeError) as caught:
        _checkpoint_call(records, "H3a", fail)
    assert caught.value is error
    assert records[0]["result"]["beat"] == ["先前已完成"]
    assert records[0]["state"] == "done"
    assert records[1]["state"] == "error"
    assert records[1]["error"] == "下游模型截断"
    assert all(row["elapsed_sec"] >= 0 for row in records)


def test_binding_failure_retains_actual_rejected_seed_for_diagnosis():
    records = []; seed = [{"speaker": "妈妈", "text": "有问题的旧稿"}]
    error = RoleBindingError(["发言归属不符"], seed)
    def fail():
        raise error
    with pytest.raises(RoleBindingError):
        _checkpoint_call(records, "H3b", fail)
    seed[0]["text"] = "后续修改"
    assert records[0]["rejected_dialogue_seed"][0]["text"] == "有问题的旧稿"
