"""金故事 H0/H1 采集测试。"""

from __future__ import annotations

import pytest




def _set_source(monkeypatch, text):
    from app.services.gold_story.collect import source_record
    data = {"version":source_record.VERSION,"record_hash":"fixed","input_video_sha256":"a"*64,"event_window":None,"evidence":{},
            "source":{"has_complete_event":True,"confidence":.9,"source_type":"field","source_story":"unused summary",
                "actors":[],"facts":[{"text":text,"actor_ids":[],"kind":"spoken","required":True,"evidence_time_sec":0}],
                "closing_fact_indices":[1],"critical_uncertainties":[],"reason":"synthetic source"}}
    monkeypatch.setattr(source_record,"get_record",lambda *a,**k:data)
    return data


@pytest.fixture(autouse=True)
def source_model_boundary(monkeypatch):
    from app.services.gold_story.collect import llm, source_media
    _set_source(monkeypatch,"姐姐问弟弟，弟弟答应稍后收书，姐姐同意。")
    def unexpected(*a,**k):pytest.fail("unit test attempted an unmocked external model call")
    monkeypatch.setattr(source_media,"chat_json",unexpected)
    monkeypatch.setattr(llm,"_chat_json",unexpected)
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"qwen-test")


@pytest.fixture(autouse=True)
def native_admission_boundary(monkeypatch):
    # These are collection orchestration tests. Native generation and its state
    # transitions have dedicated tests; never let this suite send real requests.
    from flask import has_app_context
    from app.services.gold_story.collect import admission
    from app.repositories import repo_gold_story as repo
    def admitted(gid, *, config):
        if has_app_context():
            row = repo.get_story(gid)
            repo.update_story_status(gid, status="active", audit=(row.get("payload") or {}).get("audit") or {"pass": True})
        return {"action": "ok", "status": "active", "reason": None,
                "production_admission": {"phase": "passed", "test_native_boundary": True}}
    monkeypatch.setattr(admission, "admit_collected_story", admitted)


def _pending_source(source_id="BV1RETRY0001"):
    from app.repositories import repo_gold_story
    return repo_gold_story.insert_pending(source="bili", source_id=source_id,
                                         url=f"https://www.bilibili.com/video/{source_id}", title="姐弟日常")["id"]


@pytest.mark.parametrize("code,retryable", [(429, True), (503, True), (403, False), (404, False)])
def test_collect_http_errors_are_not_content_rejections(code, retryable):
    import requests
    from app.services.gold_story.collect.pipeline import _execution_failure
    response = requests.Response(); response.status_code = code
    original = requests.HTTPError("HTTP error", response=response)
    wrapped = ValueError("request failed"); wrapped.__cause__ = original
    assert _execution_failure(wrapped, "H0c") == {
        "action": "error", "stage": "H0c", "error": "request failed", "retryable": retryable,
        "failure_kind": "execution",
    }


def test_collect_preview_does_not_write_database_files_or_cursor(app_ctx, tmp_path, monkeypatch):
    from app.config import Config
    from app.repositories import sql_exec as sql
    from app.services.gold_story.collect import pipeline as p, search
    cfg = Config(); cfg.gold_story_candidates_file = tmp_path / "candidates.txt"
    gid = _pending_source()
    before = sql.fetchall("SELECT * FROM gold_story"); sql.commit()
    monkeypatch.setattr(search, "search_bilibili", lambda *a, **k: [])
    monkeypatch.setattr(p, "write_candidate_list", lambda *a: pytest.fail("preview wrote file"))
    assert p.run_collect_pipeline(config=cfg, dry_run=True)["enqueued"] == 0
    report = p.drain_pending_stories(config=cfg, dry_run=True)
    assert report["results"] == [{"id": gid, "source_id": "BV1RETRY0001", "action": "dry_run"}]
    assert report["processed"] == 0
    assert sql.fetchall("SELECT * FROM gold_story") == before
    assert sql.fetchall("SELECT * FROM gold_story_search_cursor") == []
    sql.commit()
    assert not cfg.gold_story_candidates_file.exists()


@pytest.mark.parametrize("outcome", ["reject", "error"])
@pytest.mark.parametrize("edit", ["archived", "payload"])
def test_collect_failure_cannot_overwrite_concurrent_changes(app_ctx, monkeypatch, outcome, edit):
    from app.repositories import repo_gold_story as repo
    from app.services.gold_story.collect import pipeline as p
    gid = _pending_source()
    monkeypatch.setattr(p, "_build_candidate_from_bvid", lambda *a, **k: object())
    saved = []
    def process(*a, **k):
        if edit == "archived":
            repo.set_story_status(gid, status="archived")
        else:
            repo.patch_story_payload(gid, {"user_note": "keep concurrent edit"})
        saved.append(repo.get_story(gid))
        return {"action": outcome, "stage": "H0b", "reason": "unusable", "error": "offline", "retryable": True}
    monkeypatch.setattr(p, "process_candidate", process)
    monkeypatch.setattr(p.time, "sleep", lambda *a: pytest.fail("superseded attempt must not retry"))
    result = p.drain_pending_stories()
    assert len(saved) == 1
    fresh = repo.get_story(gid)
    if edit == "archived":
        assert fresh == saved[0]
    else:
        assert fresh["status"] == "failed"
        assert fresh["payload"]["user_note"] == "keep concurrent edit"
        assert fresh["payload"]["collect_attempts"] == 1
        assert result["failed"] == 1
    assert result["results"][0]["reason"] == "source_changed"


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("export_fails", [False, True])
def test_collection_export_failure_keeps_committed_story_and_reports_failure(app_ctx, tmp_path, monkeypatch, queued, export_fails):
    from app.config import Config
    from app.repositories import repo_gold_story as repo
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    sid = "BV1EXPORT001"
    cfg = Config(); cfg.gold_story_transcript_dir = tmp_path; cfg.gold_story_transcript_repair = False
    (tmp_path / (sid + ".txt")).write_text("妈妈：谁收拾桌上的书本？\n姐姐：我来收拾。\n弟弟：那我擦桌子。")
    candidate = VideoCandidate(source="bili", source_id=sid, url="", title="姐弟日常", description="", view_count=500000, reply_count=500, keyword="", funny_metrics={"funny_signal": 0.8})
    monkeypatch.setattr(p, "_build_candidate_from_bvid", lambda *a, **k: candidate)
    monkeypatch.setattr(p.llm_steps, "extract_story_raw", lambda **k: {"story_raw": "姐弟一起收拾书本并擦干净桌子。" * 15, "extract_confidence": 0.9})
    monkeypatch.setattr(p.llm_steps, "review_story_source", lambda **k: {"faithful": True})
    monkeypatch.setattr(p.llm_steps, "structurize_story", lambda **k: {"mechanism": "M6", "structure_type": "A", "structure_confidence": 0.9})
    monkeypatch.setattr(p.llm_steps, "build_scene_contract", lambda **k: {})
    monkeypatch.setattr(p, "sync_h3_from_scene_contract", lambda h3, *a, **k: (h3, []))
    monkeypatch.setattr(p.llm_steps, "build_dialogue_seed", lambda **k: {"dialogue_confidence": 0.9})
    monkeypatch.setattr(p.gs_review, "audit_story", lambda **k: {"pass": True})
    monkeypatch.setattr(p, "passes_funny_gate_from_payload", lambda *a, **k: (True, "ok"))
    calls = []
    def export(**kwargs):
        calls.append(kwargs["row"]["id"])
        if export_fails:
            raise OSError("export disk full")
        return {"json": "export.json", "markdown": "export.md"}
    monkeypatch.setattr(p, "export_story_files", export)
    if queued:
        _pending_source(sid)
        report = p.drain_pending_stories(config=cfg)
    else:
        report = p.reimport_stories(source_ids=[sid], config=cfg, force_transcript=False)
    stored = repo.get_by_source_id(source_id=sid)
    assert stored["status"] == "active"
    assert len(calls) == 1
    assert report["failed"] == int(export_fails)
    outcome = report["results"][0]
    if export_fails:
        assert outcome["stage"] == "export" and outcome["persisted"] is True
        assert outcome["error"] == "export disk full"
        assert outcome["id"] == stored["id"]
    else:
        assert outcome["export"]["json"] == "export.json"


def test_invalid_model_response_is_execution_failure_not_rejected_source(app_ctx, tmp_path, monkeypatch):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    cfg = Config(); cfg.gold_story_transcript_dir = tmp_path; cfg.gold_story_transcript_repair = True
    sid = "BV1SCHEMA001"; (tmp_path / (sid + '.txt')).write_text("妈妈：关灯睡觉\n孩子：知道了")
    candidate = VideoCandidate(source="bili", source_id=sid, url="", title="姐弟日常", description="", view_count=1, reply_count=1, keyword="")
    monkeypatch.setattr(p.llm_steps, "_chat_json", lambda *a, **k: {})
    result = p.process_candidate(candidate, config=cfg)
    assert result["action"] == "error" and result["stage"] == "H3"
    assert "invalid mechanism" in result["error"]


@pytest.mark.parametrize("title", [
    "姐姐的英语作业被弟弟写成了菜单", "弟弟问妈妈为什么要生孩子",
    "姐姐说我的世界里没有弟弟", "姐弟争论谁才是家里的王者",
])
def test_title_gate_keeps_ambiguous_family_topics(title):
    from app.services.gold_story.collect.search import title_reject_reason
    assert title_reject_reason(title) is None


@pytest.mark.parametrize("title", ["独自产检后的零食大采购", "妈妈怀孕了，姐弟争着给宝宝起名字", "备孕日常", "孕检", "产房实录", "待产包清单", "生娃全过程", "孕期记录", "英语启蒙教程", "游戏实况"])
def test_title_gate_still_rejects_explicit_excluded_genres(title):
    from app.services.gold_story.collect.search import title_reject_reason
    assert title_reject_reason(title) is not None


@pytest.mark.parametrize("repair_scope,recover,age_ok,core_ok,mapped_ok", [
    ("structure", True, True, False, True),
    ("structure", False, False, False, True),
    ("contract", True, True, True, False),
    ("contract", False, False, False, False),
    ("seed", True, True, False, True),
    ("seed", False, True, False, True),
    ("seed", True, False, True, False),  # Actor mismatch promotes seed repair to contract repair.
])
def test_core_fact_failure_rebuilds_once_without_changing_source(app_ctx, tmp_path, monkeypatch, repair_scope, recover, age_ok, core_ok, mapped_ok):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    source = '姐姐让弟弟收书。弟弟说等写完最后一题就收。姐姐答应等一会。' * 4
    path = tmp_path / 'source.txt'; path.write_text(source)
    cfg = Config(); cfg.gold_story_transcript_repair = False; cfg.gold_story_transcript_dir = tmp_path
    candidate = VideoCandidate(source='bili', source_id='BV1CORE00001', url='', title='收书',
                               description='', view_count=1, reply_count=1, keyword='')
    monkeypatch.setattr(p.llm_steps, 'extract_story_raw', lambda **k: {'story_raw': source})
    monkeypatch.setattr(p.llm_steps, 'review_story_source', lambda **k: {'faithful': True})
    monkeypatch.setattr(p.repo_gold_story, 'find_near_duplicate', lambda *a, **k: None)
    feedback = []
    def structure(**kwargs):
        assert kwargs['story_raw'] == source
        assert source in kwargs.get('source_transcript', kwargs.get('transcript'))
        feedback.append(kwargs['source_feedback'])
        return {'mechanism': 'M4', 'structure_type': 'G', 'title': '收书', 'conflict_core': '答应稍后收书'}
    monkeypatch.setattr(p.llm_steps, 'structurize_story', structure)
    contract_feedback, seed_feedback = [], []
    def contract(**kwargs):
        assert source in kwargs['source_transcript']
        contract_feedback.append(kwargs['source_feedback'])
        return {}
    def seed(**kwargs):
        assert source in kwargs['source_transcript']
        seed_feedback.append(kwargs['source_feedback'])
        return {}
    monkeypatch.setattr(p.llm_steps, 'build_scene_contract', contract)
    monkeypatch.setattr(p.llm_steps, 'build_dialogue_seed', seed)
    monkeypatch.setattr(p, 'sync_h3_from_scene_contract', lambda h3, *a, **k: (h3, []))
    audits = []
    def audit(**kwargs):
        assert kwargs['story_raw'] == source
        assert source in kwargs.get('source_transcript', kwargs.get('transcript'))
        audits.append(kwargs)
        passed = len(audits) == 2 and recover
        return {'pass': passed, 'llm': {'core_event_supported': passed or core_ok,
            'repair_scope': repair_scope, 'core_event_reason': '把承诺收书写成已经收完' + '长事实说明' * 600, 'source_age_compatible': passed or age_ok,
            'mapped_roles_age_compatible': passed or mapped_ok,
            'age_reason': '父母训导不应转给孩子', 'source_age_evidence': '爸爸：先写完题',
            'mapped_age_evidence': '灿灿：先写完题'}}
    monkeypatch.setattr(p.gs_review, 'audit_story', audit)
    monkeypatch.setattr(p, 'passes_funny_gate_from_payload', lambda *a, **k: (True, 'ok'))
    saved = []
    def update(*args, **kwargs):
        saved.append(kwargs)
        return {'auto_score': .8}
    monkeypatch.setattr(p.repo_gold_story, 'update_story_from_pipeline', update)
    monkeypatch.setattr(p.repo_gold_story, 'get_story', lambda *a: {'id': 123, 'source_id': candidate.source_id})
    monkeypatch.setattr(p, 'export_story_files', lambda **k: {})
    _set_source(monkeypatch, source)
    result = p.process_candidate(candidate, config=cfg, skip_transcript=True, overwrite_existing=True,
        existing_row={'id': 123, 'payload': {}}, clip_transcript={'transcript_path': str(path), 'source_clip': {}})
    assert len(audits) == 2
    effective_scope = 'contract' if not mapped_ok and repair_scope == 'seed' else repair_scope
    assert len(feedback) == (2 if effective_scope == 'structure' else 1)
    assert feedback[0] == ''
    assert len(contract_feedback) == (2 if effective_scope != 'seed' else 1)
    assert len(seed_feedback) == 2
    assert '把承诺收书写成已经收完' in seed_feedback[1]
    if not mapped_ok:
        assert '爸爸：先写完题' in seed_feedback[1][:2000] and '灿灿：先写完题' in seed_feedback[1][:2000]
    assert result['action'] == ('ok' if recover else 'reject')
    assert len(saved) == int(recover)


def test_collect_scoped_claim_empty_never_claims_unrelated_queue(app_ctx):
    from app.repositories import repo_gold_story as repo
    first = _pending_source('BV1SCOPED001')
    second = _pending_source('BV1SCOPED002')
    assert repo.claim_next_pending(story_ids=[]) is None
    assert repo.claim_next_pending(story_ids=[second])['id'] == second
    assert repo.claim_next_pending(story_ids=[second]) is None
    assert repo.get_story(first)['status'] == 'pending'


def test_collect_only_refills_shortfall_and_preserves_pending_on_execution_failure(app_ctx, monkeypatch):
    from app.repositories import repo_gold_story as repo
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    searches = []; processed = []
    def search(**kwargs):
        count = kwargs['max_candidates']; searches.append(count)
        return [VideoCandidate(source='bili', source_id=f'BV1PART{len(searches)}{i:04d}', url='', title='title',
                description='', view_count=1, reply_count=1, keyword='') for i in range(count)]
    monkeypatch.setattr(p, 'collect_candidates', search)
    monkeypatch.setattr(p, '_build_candidate_from_bvid', lambda sid, **k: sid)
    def process(sid, **kwargs):
        processed.append(sid)
        row = kwargs['existing_row']
        if sid == 'BV1PART10000':
            repo.update_story_status(row['id'], status='active')
            return {'action': 'ok', 'status': 'active'}
        if sid.startswith('BV1PART1'): return {'action': 'reject', 'reason': 'source_not_suitable'}
        return {'action': 'error', 'error': 'program failure', 'retryable': False}
    monkeypatch.setattr(p, 'process_candidate', process)
    result = p.run_collect_pipeline(max_candidates=3, write_list=False)
    assert searches == [3, 2]
    assert result['inserted'] == 1 and result['shortfall'] == 2
    assert result['processed'] == 4 and result['stop_reason'] == 'execution_error'
    untouched = repo.get_by_source_id(source='bili', source_id='BV1PART20001')
    assert untouched['status'] == 'pending' and 'BV1PART20001' not in processed


def test_pipeline_does_not_count_score_rejection_as_success(monkeypatch):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    from app.services.gold_story.collect.funny import next_status_after_funny_rescore
    cfg = Config(); cfg.gold_story_transcript_repair = False
    row = {"id": 1, "source_id": "BV1AUDIT0001", "payload": {}}
    candidate = VideoCandidate(source="bili", source_id=row["source_id"], url="", title="姐弟日常",
                               description="", view_count=1, reply_count=1, keyword="")
    monkeypatch.setattr(p.llm_steps, "extract_story_raw", lambda **k: {"story_raw": "姐弟争遥控器" * 20})
    monkeypatch.setattr(p.llm_steps, "review_story_source", lambda **k: {"faithful": True})
    monkeypatch.setattr(p.repo_gold_story, "find_near_duplicate", lambda *a, **k: None)
    monkeypatch.setattr(p.llm_steps, "structurize_story", lambda **k: {"mechanism": "M6", "structure_type": "N"})
    monkeypatch.setattr(p.llm_steps, "build_scene_contract", lambda **k: {})
    monkeypatch.setattr(p, "sync_h3_from_scene_contract", lambda h3, *a, **k: (h3, []))
    monkeypatch.setattr(p.llm_steps, "build_dialogue_seed", lambda **k: {})
    audit = {"pass": True, "rule_pass": True, "stage": "llm", "reject_reasons": []}
    monkeypatch.setattr(p.gs_review, "audit_story", lambda **k: audit)
    monkeypatch.setattr(p, "passes_funny_gate_from_payload", lambda *a, **k: (True, "ok"))
    saved = []
    def save(*a, **k):
        saved.append(k["payload"]["audit"])
        row["payload"]["audit"] = {"pass": False, "reject_reasons": ["auto_score_below_threshold"]}
        return {"auto_score": 0.4672, "status": "rejected", "reason": "auto_score_below_threshold"}
    monkeypatch.setattr(p.repo_gold_story, "update_story_from_pipeline", save)
    monkeypatch.setattr(p.repo_gold_story, "get_story", lambda *a: row)
    monkeypatch.setattr(p, "_export_collection_result", lambda *a, **k: {})
    result = p.process_candidate(candidate, config=cfg, existing_row=row, overwrite_existing=True, force_transcript=True)
    assert result["status"] == "rejected"
    assert result["action"] == "reject"
    assert result["reason"] == "auto_score_below_threshold"
    assert result["audit_pass"] is False
    assert not p._stops_collection(result)


@pytest.mark.parametrize("signals,expected", [
    ({"source_kind": "compilation"}, "metadata_source_kind:compilation"),
    ({"child_dialogue": "no"}, "metadata_no_child_dialogue"),
    ({"single_event": "no"}, "metadata_multiple_events"),
    ({"source_kind": "unknown", "child_dialogue": "unknown"}, ""),
])
def test_automatic_metadata_gate_runs_before_transcription(monkeypatch, signals, expected):
    from app.services.gold_story.collect import pipeline as p, search
    from dataclasses import replace
    c = search.VideoCandidate(source="bili", source_id="BVmeta", url="", title="萌娃日常",
        description="", view_count=1, reply_count=1, keyword="", selection_signals=signals)
    assert search.automatic_candidate_reject_reason(c) == expected
    if expected:
        monkeypatch.setattr(p, "_existing_source", lambda *a: False)
        assert p.process_candidate(c)["reason"] == expected
        assert search.automatic_candidate_reject_reason(replace(c, selection_signals={})) == ""


def test_repeated_restarts_do_not_consume_failure_budget(app_ctx):
    from app.repositories import repo_gold_story as repo
    gid = _pending_source()
    for _ in range(5):
        claim = repo.claim_next_pending()
        assert repo.begin_collect_attempt(gid, max_attempts=3, claim_id=claim["payload"]["collect_claim_id"])
        assert repo.reset_processing_to_pending() == 1
        assert repo.reset_processing_to_pending() == 0
    row = repo.get_story(gid)
    assert row["payload"]["collect_attempts"] == 0
    assert row["payload"]["collect_interruptions"] == 5


@pytest.mark.parametrize("failure", ["source", "protocol", "timeout"])
def test_mapping_rebuild_preserves_source_rejection_vs_execution_errors(tmp_path, monkeypatch, failure):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    source = "姐姐请弟弟稍后收书，弟弟答应，姐姐等着。" * 8
    path = tmp_path/'source.txt';path.write_text(source)
    cfg = Config();cfg.gold_story_transcript_repair = False;cfg.gold_story_transcript_dir = tmp_path
    candidate = VideoCandidate(source='bili', source_id='BV1CORE00001', url='', title='收书', description='', view_count=200000, reply_count=100, keyword='')
    monkeypatch.setattr(p, 'automatic_candidate_reject_reason', lambda *a: None)
    monkeypatch.setattr(p.llm_steps, 'extract_story_raw', lambda **k: {'story_raw': source})
    monkeypatch.setattr(p.llm_steps, 'review_story_source', lambda **k: {'faithful': True})
    monkeypatch.setattr(p.repo_gold_story, 'find_near_duplicate', lambda *a, **k: None)
    monkeypatch.setattr(p.llm_steps, 'structurize_story', lambda **k: {'mechanism': 'M4', 'structure_type': 'G'})
    contracts = []
    def contract(**kwargs):
        contracts.append(kwargs)
        if len(contracts) >= 2:
            if failure == 'source':
                raise p.llm_steps.SourceRejected('H3a source_mapping_unavailable: 无忠实双孩结构')
            if failure == 'protocol':
                raise p.llm_steps.ModelOutputError('invalid schema')
            raise TimeoutError('upstream unavailable')
        return {}
    monkeypatch.setattr(p.llm_steps, 'build_scene_contract', contract)
    monkeypatch.setattr(p.llm_steps, 'build_dialogue_seed', lambda **k: {})
    monkeypatch.setattr(p, 'sync_h3_from_scene_contract', lambda h3, *a, **k: (h3, []))
    monkeypatch.setattr(p.gs_review, 'audit_story', lambda **k: {'pass': False, 'llm': {
        'source_age_compatible': True, 'core_event_supported': False, 'core_event_reason': '错误改变了行为结果'}})
    _set_source(monkeypatch, source)
    result = p.process_candidate(candidate, config=cfg, skip_transcript=True, overwrite_existing=True,
        existing_row={'id': 123, 'payload': {}}, clip_transcript={'transcript_path': str(path), 'source_clip': {}})
    assert len(contracts) == (3 if failure == "protocol" else 2)
    assert result['action'] == ('reject' if failure == 'source' else 'error')
    assert result['stage'] == 'H3a'
    if failure == 'source':
        assert 'source_mapping_unavailable' in result['reason']
        assert result['source_clip'] == {}
    else:
        assert result['retryable'] is True
        assert result['failure_kind'] == ('model_output' if failure == 'protocol' else 'execution')


def test_automatic_queue_checkpoints_are_scoped_to_one_claim(app_ctx, monkeypatch):
    from app.config import Config
    from app.services.gold_story.collect import pipeline as p
    from app.services.gold_story.collect.search import VideoCandidate
    sids = ["BV1CACHE0001", "BV1CACHE0002"]
    ids = [_pending_source(sid) for sid in sids]
    candidates = {sid: VideoCandidate(source="bili", source_id=sid, url="", title="收书", description="", view_count=1, reply_count=1, keyword="") for sid in sids}
    monkeypatch.setattr(p, "_build_candidate_from_bvid", lambda sid, **k: candidates[sid])
    monkeypatch.setattr(p.time, "sleep", lambda *a: None)
    seen = {}
    def process(candidate, **kwargs):
        cache = kwargs["verified_stage_cache"]
        calls = seen.setdefault(candidate.source_id, [])
        if not calls:
            assert cache == {}
            cache["source"] = candidate.source_id
        else:
            assert cache["source"] == candidate.source_id
        calls.append(cache)
        if len(calls) == 1:
            return {"action": "error", "stage": "LLM", "error": "invalid mapping", "retryable": True, "failure_kind": "model_output"}
        return {"action": "reject", "stage": "LLM", "reason": "unsuitable"}
    monkeypatch.setattr(p, "process_candidate", process)
    result = p.drain_pending_stories(config=Config(), story_ids=ids)
    assert result["failed"] == 2 and result["processed"] == 2
    assert all(len(calls) == 1 for calls in seen.values())
    assert seen[sids[0]][0] is not seen[sids[1]][0]


@pytest.mark.parametrize("score", [0.1, 0.4894, 0.5])
def test_complete_native_admission_defers_composite_score_until_real_script_gate(app_ctx, score):
    from app.repositories import repo_gold_story as repo
    from app.services.gold_story.collect.admission import admission_pending
    record={"record_hash":"a"*64,"input_video_sha256":"b"*64,"event_window":None}
    payload={"audit":{"pass":True},"source_fact_record":record,
             "collection_production_admission":admission_pending(record)}
    inserted=repo.insert_or_skip(source="bili",source_id="BV1RANK0001",url="",mechanism="M6",structure_type="A",
        story_raw="完整故事，等待实际成稿终验",payload=payload,auto_score=score,status="processing")
    assert inserted["action"]=="insert"
    gid=inserted["id"];assert repo.get_story(gid)["status"]=="processing"
    repo.update_story_from_pipeline(gid,mechanism="M6",structure_type="A",title="完整故事",conflict_core="原有反差",
        story_raw="完整故事，等待实际成稿终验",payload=payload,auto_score=score,status="processing")
    row=repo.get_story(gid);assert row["status"]=="processing" and row["auto_score"]==score
