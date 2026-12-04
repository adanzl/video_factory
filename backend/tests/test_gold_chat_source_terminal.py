"""Stopped sources cannot spend model budget, even with existing exports or force."""
from copy import deepcopy
import pytest
from app.services.gold_story.gold_chat.source_guard import require_convertible_source, GoldChatSourceNotEligible
from app.services.gold_story.gold_chat import convert

@pytest.mark.parametrize("row", [
    {"status": "rejected", "payload": {}},
    {"status": "archived", "payload": {}},
    {"status": "active", "payload": {"audit": {"pass": False, "reject_reasons": ["月龄决定戏核"]}}},
    {"status": "rejected", "payload": {"audit": {"pass": True}}},
])
def test_rejected_source_stops_before_conversion_side_effects(monkeypatch, row):
    def forbidden(*a, **k):
        pytest.fail("rejected source reached conversion work")
    monkeypatch.setattr(convert, "_persist_m5_h_contract_if_needed", forbidden)
    import importlib
    llm_mgr = importlib.import_module("app.services.llm.llm_mgr")
    monkeypatch.setattr(llm_mgr, "start_llm_deadline_timer", forbidden)
    before = deepcopy(row)
    with pytest.raises(GoldChatSourceNotEligible) as caught:
        convert.convert_gold_chat(row)
    assert caught.value.retryable is False
    assert caught.value.reason_code == "source_not_eligible"
    assert row == before

@pytest.mark.parametrize("row", [{}, {"status":"active","payload":{"audit":{"pass":True}}}])
def test_legacy_or_approved_source_is_not_terminal(row):
    require_convertible_source(row)


@pytest.mark.parametrize("title,extra_payload,reason", [
    ("独自产检后的零食大采购", {}, "孕产主题"),
    ("免提表白", {"source_context_disposition": {
        "accepted": False, "reason": "固定已成家父母不能演初恋表白",
    }}, "初恋表白"),
])
def test_current_source_exclusion_takes_precedence_over_old_approval(title, extra_payload, reason):
    row = {"title": title, "status": "active", "payload": {"audit": {"pass": True}, **extra_payload}}
    with pytest.raises(GoldChatSourceNotEligible, match=reason):
        require_convertible_source(row)


@pytest.mark.parametrize("force", [True, False])
def test_manager_checks_before_cached_export_or_force(monkeypatch, force):
    from app.services.gold_story import gold_story_mgr as manager
    row={"id":1,"source_id":"stopped","status":"rejected","payload":{}}
    monkeypatch.setattr(manager, "_ensure_schema", lambda: None)
    monkeypatch.setattr(manager.repo_gold_story,"get_story",lambda gid: row)
    def forbidden(*a, **k):
        pytest.fail("stopped source reached export lookup or conversion")
    monkeypatch.setattr(manager,"load_gold_chat_for_row",forbidden)
    monkeypatch.setattr(manager,"convert_gold_chat",forbidden)
    # The unlocked operation requires no shared worker or external service.
    with pytest.raises(GoldChatSourceNotEligible):
        manager.GoldStoryMgr.__new__(manager.GoldStoryMgr)._convert_one_unlocked(gold_story_id=1,force=force)
