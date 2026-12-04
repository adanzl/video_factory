"""Abort / 后台锁：防止中止后立刻重入。"""

from __future__ import annotations

import importlib
import threading

import pytest

from app.services.job.job_mgr import JobBusyError, JobMgr
from app.utils.job_cancel import job_cancel

_job_mgr_mod = importlib.import_module("app.services.job.job_mgr")
_db_mod = importlib.import_module("app.repositories.database")


def test_abort_with_active_worker_resets_pending_but_keeps_cancel(monkeypatch, noop_atomic):
    mgr = JobMgr()
    job_id = 77
    logged: list[str] = []
    updates: list[dict] = []

    monkeypatch.setattr(
        mgr,
        "get_job",
        lambda jid: {"id": jid, "status": "running", "stage": "tts"},
    )

    monkeypatch.setattr(
        _job_mgr_mod.repo_job_log,
        "append_log",
        lambda _jid, _stage, msg, **_k: logged.append(msg),
    )
    monkeypatch.setattr(
        _job_mgr_mod.repo_job,
        "get_job",
        lambda jid: {"id": jid, "status": "pending", "stage": "tts"},
    )

    def _update(jid, **fields):
        updates.append(fields)
        return {"id": jid, "status": fields.get("status", "pending"), **fields}

    monkeypatch.setattr(_job_mgr_mod.repo_job, "update_job", _update)

    # 模拟 worker 持锁
    lock = mgr._job_lock(job_id)
    assert lock.acquire(blocking=False)

    try:
        job_cancel.clear(job_id)
        result = mgr.abort_job(job_id)
        assert result["status"] == "pending"
        assert job_cancel.is_cancelled(job_id)
        assert updates and updates[0].get("status") == "pending"
        assert logged and "reset to pending" in logged[0]
    finally:
        lock.release()
        job_cancel.clear(job_id)


def test_abort_while_worker_busy_but_pending_keeps_cancel(monkeypatch, noop_atomic):
    """DB 已 pending 但 worker 仍持锁时，中止须挂 cancel，禁止误清导致继续跑。"""
    mgr = JobMgr()
    job_id = 79
    logged: list[str] = []
    updates: list[dict] = []

    monkeypatch.setattr(
        mgr,
        "get_job",
        lambda jid: {"id": jid, "status": "pending", "stage": "segment"},
    )
    monkeypatch.setattr(
        _job_mgr_mod.repo_job_log,
        "append_log",
        lambda _jid, _stage, msg, **_k: logged.append(msg),
    )
    monkeypatch.setattr(
        _job_mgr_mod.repo_job,
        "get_job",
        lambda jid: {"id": jid, "status": "pending", "stage": "segment"},
    )

    def _update(jid, **fields):
        updates.append(fields)
        return {"id": jid, "status": fields.get("status", "pending"), **fields}

    monkeypatch.setattr(_job_mgr_mod.repo_job, "update_job", _update)

    lock = mgr._job_lock(job_id)
    assert lock.acquire(blocking=False)

    try:
        job_cancel.clear(job_id)
        result = mgr.abort_job(job_id)
        assert result["status"] == "pending"
        assert job_cancel.is_cancelled(job_id)
        assert any("waiting for worker to stop" in msg for msg in logged)
    finally:
        lock.release()
        job_cancel.clear(job_id)


def test_submit_action_respects_abort_during_prepare(monkeypatch, noop_atomic):
    """prepare 期间用户点中止，submit 不得 clear cancel 后 mark_running。"""
    mgr = JobMgr()
    job_id = 80
    status = {"v": "pending"}
    mark_running_calls: list[int] = []
    workers: list = []

    monkeypatch.setattr(
        mgr,
        "get_job",
        lambda jid: {"id": jid, "status": status["v"], "stage": "segment", "info": {}},
    )
    monkeypatch.setattr(
        _job_mgr_mod,
        "run_in_background",
        lambda fn, **_k: workers.append(fn),
    )

    def _mark_running(jid: int) -> dict:
        mark_running_calls.append(jid)
        status["v"] = "running"
        return {"id": jid, "status": "running"}

    monkeypatch.setattr(mgr, "mark_running", _mark_running)

    prepare_started = threading.Event()
    release_prepare = threading.Event()

    def slow_prepare(*_a, **_k) -> None:
        prepare_started.set()
        assert release_prepare.wait(timeout=5)
        job_cancel.request(job_id)

    monkeypatch.setattr(_job_mgr_mod, "prepare_rerun_artifacts", slow_prepare)

    job_cancel.clear(job_id)
    thread = threading.Thread(
        target=lambda: mgr.submit_action(
            job_id,
            "segment/images",
            lambda: None,
            prepare=True,
            sync=False,
        )
    )
    thread.start()
    assert prepare_started.wait(timeout=2)

    release_prepare.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert mark_running_calls == []
    assert workers == []
    assert status["v"] == "pending"
    assert job_cancel.is_cancelled(job_id)
    job_cancel.clear(job_id)


def test_mark_done_while_cancelled_becomes_aborted(monkeypatch, noop_atomic):
    mgr = JobMgr()
    job_id = 88
    updates: list[dict] = []

    monkeypatch.setattr(
        mgr,
        "get_job",
        lambda jid: {"id": jid, "status": "running", "stage": "tts"},
    )
    monkeypatch.setattr(
        _job_mgr_mod.repo_job_log,
        "append_log",
        lambda *_a, **_k: None,
    )

    def _update(jid, **fields):
        updates.append(fields)
        return {"id": jid, "status": fields.get("status"), **fields}

    monkeypatch.setattr(_job_mgr_mod.repo_job, "update_job", _update)

    job_cancel.request(job_id)
    result = mgr.mark_done(job_id)
    assert result["status"] == "pending"
    assert updates and updates[0].get("status") == "pending"
    assert not job_cancel.is_cancelled(job_id)


def test_update_job_publish_true_marks_done(app_ctx) -> None:
    """标记已发布时，未在跑的任务自动切到 done。"""
    from app.repositories import repo_job
    from app.services.job.job_mgr import job_mgr

    job = repo_job.create_job(
        "publish marks done",
        skip_publish=False,
        stage="publish",
        status="pending",
        pipeline="chat",
    )
    job_id = int(job["id"])
    updated = job_mgr.update_job(job_id, publish=True)
    assert updated["publish"] is True
    assert updated["stage"] == "done"
    assert updated["status"] == "done"


def test_update_job_publish_true_keeps_running(app_ctx) -> None:
    """运行中标记已发布，不打断 worker。"""
    from app.repositories import repo_job
    from app.services.job.job_mgr import job_mgr

    job = repo_job.create_job(
        "publish while running",
        stage="merge",
        status="running",
    )
    job_id = int(job["id"])
    updated = job_mgr.update_job(job_id, publish=True)
    assert updated["publish"] is True
    assert updated["stage"] == "merge"
    assert updated["status"] == "running"


def test_advance_after_merge_enters_publish(app_ctx) -> None:
    """merge 完成后进入 publish/pending，可单独执行发布。"""
    from app.repositories import repo_job
    from worker.loop import _advance_after_stage, _reload_job
    from worker.stages.standard.merge import MergeStage

    job = repo_job.create_job(
        "merge then publish",
        stage="merge",
        status="pending",
        pipeline="chat",
    )
    repo_job.update_job(
        int(job["id"]),
        script_json={
            "title": "merge then publish",
            "narration": "测试旁白用于投稿元数据",
            "dialogue": [{"speaker": "昭昭", "line": "你好"}],
        },
    )
    result = _advance_after_stage(int(job["id"]), MergeStage, status="pending")
    assert result is None
    updated = _reload_job(int(job["id"]))
    assert updated["stage"] == "publish"
    assert updated["status"] == "pending"


def test_run_one_stage_merge_lands_on_publish(app_ctx, monkeypatch) -> None:
    """单步 merge 只执行合成，然后停在发布阶段。"""
    from app.repositories import repo_job
    from worker import loop
    from worker.stages.standard.merge import MergeStage

    executed: list[str] = []

    def fake_execute(job_id: int, stage_cls, ctx) -> None:
        executed.append(stage_cls.name)

    monkeypatch.setattr(loop, "_execute_stage", fake_execute)
    job = repo_job.create_job(
        "one stage merge",
        stage="merge",
        status="pending",
        pipeline="chat",
    )
    result = loop._run_one_stage(int(job["id"]), MergeStage, hold=True)
    assert executed == ["merge", "publish"]
    assert result["stage"] == "publish"
    assert result["status"] == "pending"


def test_run_one_stage_publish_holds_without_upload(app_ctx, monkeypatch) -> None:
    """发布阶段只补元数据，未手动投稿时停在 publish/pending。"""
    from app.repositories import repo_job
    from worker import loop
    from worker.stages.common.publish import PublishStage

    executed: list[str] = []

    def fake_execute(job_id: int, stage_cls, ctx) -> None:
        executed.append(stage_cls.name)

    monkeypatch.setattr(loop, "_execute_stage", fake_execute)
    job = repo_job.create_job(
        "one stage publish",
        stage="publish",
        status="pending",
        pipeline="chat",
    )
    result = loop._run_one_stage(int(job["id"]), PublishStage, hold=True)
    assert executed == ["publish"]
    assert result["stage"] == "publish"
    assert result["status"] == "pending"


def test_run_from_merge_stops_before_publish(app_ctx, monkeypatch) -> None:
    """连续跑时 merge 之后进入 publish/pending，不自动执行发布。"""
    from app.repositories import repo_job
    from worker import loop
    from worker.stages.standard.merge import MergeStage

    executed: list[str] = []

    def fake_execute(job_id: int, stage_cls, ctx) -> None:
        executed.append(stage_cls.name)

    monkeypatch.setattr(loop, "_execute_stage", fake_execute)
    job = repo_job.create_job(
        "run from merge",
        stage="merge",
        status="pending",
        pipeline="chat",
    )
    result = loop._run_from(int(job["id"]), MergeStage)
    assert executed == ["merge", "publish"]
    assert result["stage"] == "publish"
    assert result["status"] == "pending"


def test_create_job_rechecks_quality_semantic_and_content_hash(app_ctx, monkeypatch) -> None:
    from app.repositories import repo_daily_story
    from app.services.daily_story import daily_story_mgr as daily_story_mgr_module
    from app.services.daily_story.daily_story_mgr import daily_story_mgr
    from app.services.daily_story.quality import stamp_story_review_binding

    monkeypatch.setattr(
        daily_story_mgr_module,
        "_validate_story_hard",
        lambda *_args, **_kwargs: None,
    )

    cases = []
    for label in ("low_structure", "semantic_pending", "content_changed"):
        story = {
            "scene_title": label,
            "story_type": "A",
            "dialogue": [{"speaker": "昭昭", "line": "原稿已经终验。"}],
            "quality": {
                "structure_score": 80,
                "score": 91,
                "humor": {"funny_score": 11},
            },
        }
        stamp_story_review_binding(story, semantic_pass=True)
        if label == "low_structure":
            story["quality"]["structure_score"] = 74
        elif label == "semantic_pending":
            story["quality"]["semantic_pass"] = False
            story["quality"]["semantic_pending"] = True
        else:
            story["dialogue"][0]["line"] = "正文后来被改过。"
        cases.append((label, story))

    for label, story in cases:
        story_id = repo_daily_story.insert_story(
            theme=label,
            story=story,
            story_type="A",
            status="active",
        )
        with pytest.raises(ValueError, match="未通过制作终验"):
            daily_story_mgr.create_job(story_id)
        saved = repo_daily_story.get_story(story_id)
        assert saved["status"] == "review_pending"


def test_edit_save_invalidates_old_review_and_humor(app_ctx, monkeypatch) -> None:
    from app.repositories import repo_daily_story
    from app.services.daily_story import daily_story_mgr as daily_story_mgr_module
    from app.services.daily_story import prompts as daily_story_prompts
    from app.services.daily_story.daily_story_mgr import daily_story_mgr
    from app.services.daily_story.quality import stamp_story_review_binding

    monkeypatch.setattr(
        daily_story_mgr_module,
        "_validate_story_hard",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        daily_story_prompts,
        "sync_discovery_opening_from_dialogue",
        lambda _story: None,
    )
    monkeypatch.setattr(
        daily_story_prompts,
        "try_local_patch_daily_story_body",
        lambda story: (story, False),
    )

    story = {
        "scene_title": "编辑失效",
        "story_type": "A",
        "dialogue": [{"speaker": "昭昭", "line": "原稿已经终验。"}],
        "quality": {
            "structure_score": 80,
            "score": 91,
            "humor": {"funny_score": 11},
        },
    }
    stamp_story_review_binding(story, semantic_pass=True)
    reviewed_hash = story["quality"]["reviewed_content_hash"]
    story_id = repo_daily_story.insert_story(
        theme="编辑失效",
        story=story,
        story_type="A",
        status="active",
    )

    edited = {**story, "dialogue": [{"speaker": "昭昭", "line": "正文已经改过了。"}]}
    saved = daily_story_mgr.update_story(story_id, story=edited)
    quality = saved["story"]["quality"]
    assert saved["status"] == "review_pending"
    assert quality["stale_reviewed_content_hash"] == reviewed_hash
    assert quality["semantic_pending"] is True
    assert "humor" not in quality


def test_sync_to_job_rechecks_eligibility_before_task_reset(app_ctx, monkeypatch) -> None:
    from app.repositories import repo_daily_story, repo_job
    from app.services.daily_story import daily_story_mgr as daily_story_mgr_module
    from app.services.daily_story.daily_story_mgr import daily_story_mgr
    from app.services.job.job_mgr import job_mgr

    story_id = repo_daily_story.insert_story(
        theme="同步双检",
        story={
            "scene_title": "同步双检",
            "dialogue": [{"speaker": "昭昭", "line": "原稿。"}],
        },
        story_type="A",
        status="active",
    )
    job = repo_job.create_job(
        "同步双检",
        pipeline="chat",
        material_id=story_id,
        status="pending",
    )
    repo_daily_story.set_job_id(story_id, int(job["id"]))

    calls = {"n": 0}

    def eligibility(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": True, "reasons": []}
        return {"ok": False, "reasons": ["正文或审核契约已改动，旧终验结果已失效"]}

    reset_calls: list[int] = []
    monkeypatch.setattr(daily_story_mgr_module, "_story_production_eligibility", eligibility)
    monkeypatch.setattr(job_mgr, "prepare_rerun", lambda jid, _stage: reset_calls.append(jid))

    with pytest.raises(ValueError, match="旧终验结果已失效"):
        daily_story_mgr.sync_to_job(story_id)

    assert calls["n"] == 2
    assert reset_calls == []
    assert repo_daily_story.get_story(story_id)["status"] == "review_pending"


def test_update_job_publish_true_writes_chat_success_info(app_ctx) -> None:
    """标记已发布时，chat 任务信息栏同步 SUCCESS。"""
    from app.repositories import repo_daily_story, repo_job
    from app.services.job.job_mgr import job_mgr

    story_id = repo_daily_story.insert_story(
        theme="抢酸奶",
        story={
            "scene_title": "测试",
            "dialogue": [{"speaker": "昭昭", "line": "给我"}],
        },
        story_type="A",
        status="active",
    )
    job = repo_job.create_job(
        "测试",
        pipeline="chat",
        stage="publish",
        status="pending",
        material_id=story_id,
        info={"daily_story_id": story_id},
        error_message="[A权威翻车]",
    )
    updated = job_mgr.update_job(int(job["id"]), publish=True)
    assert updated["status"] == "done"
    assert updated["error_message"] == "[A权威翻车] SUCCESS"


@pytest.fixture
def pipeline_queue(app_ctx, monkeypatch):
    """真实 DB/调度/任务锁；只替换执行入口，禁止调用生成服务。"""
    from app.repositories import repo_job
    import worker.loop as loop

    mgr = JobMgr()
    consumers = []
    prepared = []
    monkeypatch.setattr(_job_mgr_mod, 'run_in_background', consumers.append)

    def prepare(job_id, action, **kwargs):
        prepared.append((job_id, action))
        repo_job.update_job(job_id, status='pending', stage=action.split('/')[0])

    monkeypatch.setattr(_job_mgr_mod, 'prepare_rerun_artifacts', prepare)
    return mgr, consumers, prepared, repo_job, loop


def test_pipeline_queue_ten_jobs_fifo_failure_and_frozen_parameters(pipeline_queue, monkeypatch):
    import gevent

    mgr, consumers, prepared, repo, loop = pipeline_queue
    ids = [repo.create_job(f'queue {i}', pipeline='chat')['id'] for i in range(10)]
    order = list(reversed(ids))
    events = []
    active = set()
    peak = 0
    configs = {'昭昭': {'voice': 'original'}}

    def run(job_id, **kwargs):
        nonlocal peak
        active.add(job_id)
        peak = max(peak, len(active))
        events.append(job_id)
        assert len(active) <= _job_mgr_mod.PIPELINE_QUEUE_SLOTS
        assert repo.get_job(job_id)['status'] == 'running'
        assert kwargs['to_end'] is True
        assert kwargs['speaker_configs']['昭昭']['voice'] == 'original'
        assert sum(repo.get_job(j)['status'] == 'running' for j in ids) <= _job_mgr_mod.PIPELINE_QUEUE_SLOTS
        try:
            gevent.sleep(0.05)
            if job_id == order[3]:
                raise ValueError('test stage failure')
            repo.update_job(job_id, status='pending', stage='publish')
        finally:
            active.remove(job_id)

    monkeypatch.setattr(loop, 'run_tts', run)
    for job_id in order:
        assert mgr.run_tts(job_id, to_end=True, speaker_configs=configs)['status'] == 'queued'
    configs['昭昭']['voice'] = 'changed'
    assert not prepared
    assert not events
    assert len(consumers) == 1
    consumers.pop()()
    assert peak == _job_mgr_mod.PIPELINE_QUEUE_SLOTS
    assert events == order
    assert [j for j, _ in prepared] == order
    assert repo.get_job(order[3])['status'] == 'failed'
    assert all(not (repo.get_job(j)['info'] or {}).get('pipeline_queue') for j in ids)
    assert all(not mgr.is_worker_active(j) for j in ids)
    assert not mgr._queue_draining


def test_pipeline_queue_cancel_duplicate_and_delete_waiting(pipeline_queue, monkeypatch):
    mgr, consumers, prepared, repo, loop = pipeline_queue
    ids = [repo.create_job(f'queue {i}', pipeline='chat')['id'] for i in range(3)]
    ran = []

    def run(job_id, **kwargs):
        ran.append(job_id)
        repo.update_job(job_id, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    for job_id in ids:
        mgr.run_tts(job_id, to_end=True)
    with pytest.raises(JobBusyError):
        mgr.run_tts(ids[0], to_end=True)
    with pytest.raises(JobBusyError):
        mgr.run_tts(ids[0], to_end=False)
    mgr.abort_job(ids[0])
    assert repo.get_job(ids[0])['status'] == 'pending'
    assert not repo.get_job(ids[0])['info'].get('pipeline_queue')
    mgr.delete_job(ids[1])
    consumers.pop()()
    assert ran == [ids[2]]
    assert prepared == [(ids[2], 'tts')]
    assert repo.get_job(ids[0])['stage'] == 'script'


def test_pipeline_queue_restart_preserves_waiting_parameters(pipeline_queue, monkeypatch):
    mgr, consumers, prepared, repo, loop = pipeline_queue
    job_id = repo.create_job('waiting restart', pipeline='chat')['id']
    mgr.run_tts(job_id, to_end=True, speech_rate=1.2, voice_id='test-voice')
    consumers.clear()  # 模拟旧进程退出，队列仅存在数据库中。
    restarted = JobMgr()
    restarted.recover_pipeline_queue()
    received = []

    def run(jid, **kwargs):
        received.append(kwargs)
        repo.update_job(jid, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    consumers.pop()()
    assert len(received) == 1
    assert received[0]['speech_rate'] == 1.2
    assert received[0]['voice_id'] == 'test-voice'
    assert prepared == [(job_id, 'tts')]


@pytest.mark.parametrize('stage', ['tts', 'segment'])
def test_pipeline_queue_restart_resumes_current_stage_without_reset(pipeline_queue, monkeypatch, stage):
    mgr, consumers, prepared, repo, loop = pipeline_queue
    job_id = repo.create_job('running restart', pipeline='chat')['id']
    mgr.run_tts(job_id, to_end=True, speech_rate=1.2)
    info = repo.get_job(job_id)['info']
    info['pipeline_queue']['started'] = True
    repo.update_job(job_id, status='running', stage=stage, info=info)
    consumers.clear()
    restarted = JobMgr()
    received = []

    def run(jid, **kwargs):
        received.append((repo.get_job(jid)['stage'], kwargs))
        repo.update_job(jid, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    monkeypatch.setattr(loop, 'run_job', run)
    restarted.recover_pipeline_queue()
    consumers.pop()()
    assert not prepared
    assert received[0][0] == stage
    if stage == 'tts':
        assert received[0][1]['speech_rate'] == 1.2
    assert repo.get_job(job_id)['stage'] == 'publish'


def test_pipeline_queue_restart_does_not_repeat_completed_or_aborted(pipeline_queue):
    mgr, consumers, prepared, repo, _loop = pipeline_queue
    completed = repo.create_job('completed', pipeline='chat')['id']
    aborted = repo.create_job('aborted', pipeline='chat')['id']
    for job_id in [completed, aborted]:
        mgr.run_tts(job_id, to_end=True)
        info = repo.get_job(job_id)['info']
        info['pipeline_queue']['started'] = True
        if job_id == aborted:
            info['abort_hold'] = True
        repo.update_job(job_id, status='pending', stage='publish' if job_id == completed else 'tts', info=info)
    consumers.clear()
    restarted = JobMgr()
    restarted.recover_pipeline_queue()
    consumers.pop()()
    assert not prepared
    assert repo.get_job(completed)['stage'] == 'publish'
    assert repo.get_job(aborted)['status'] == 'pending'
    assert all(not repo.get_job(j)['info'].get('pipeline_queue') for j in [completed, aborted])


def test_pipeline_queue_abort_running_advances_next(pipeline_queue, monkeypatch):
    from app.utils.job_cancel import JobCancelledError

    mgr, consumers, _prepared, repo, loop = pipeline_queue
    first = repo.create_job('abort running', pipeline='chat')['id']
    second = repo.create_job('next', pipeline='chat')['id']
    ran = []

    def run(job_id, **kwargs):
        ran.append(job_id)
        if job_id == first:
            with pytest.raises(JobBusyError):
                mgr.delete_job(job_id)
            mgr.abort_job(job_id)
            raise JobCancelledError('test abort')
        repo.update_job(job_id, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    mgr.run_tts(first, to_end=True)
    mgr.run_tts(second, to_end=True)
    consumers.pop()()
    assert ran == [first, second]
    assert repo.get_job(first)['info']['abort_hold'] is True
    assert repo.get_job(first)['status'] == 'pending'
    assert repo.get_job(second)['stage'] == 'publish'


def test_pipeline_queue_fill_keeps_existing_artifacts(pipeline_queue, monkeypatch):
    mgr, consumers, prepared, repo, loop = pipeline_queue
    job_id = repo.create_job('fill queue', pipeline='standard')['id']
    received = []

    def run(jid, **options):
        received.append(options)
        repo.update_job(jid, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    mgr.run_tts(job_id, fill=True, speech_rate=1.1)
    assert not received
    assert not prepared
    consumers.pop()()
    assert received == [{'to_end': False, 'speech_rate': 1.1, 'voice_id': None, 'speaker_configs': None, 'fill': True}]
    assert prepared == []


def test_pipeline_queue_api_accept_conflict_cancel(pipeline_queue, app_ctx, monkeypatch):
    import app.api.api_jobs as api

    mgr, consumers, prepared, repo, _loop = pipeline_queue
    monkeypatch.setattr(api, 'job_mgr', mgr)
    job_id = repo.create_job('API queue', pipeline='chat')['id']
    client = app_ctx.test_client()
    url = '/v_factory/api/jobs'
    payload = {'id': job_id, 'to_end': True, 'speech_rate': 1.1}
    response = client.post(url + '/tts', json=payload)
    assert response.status_code == 202
    assert response.get_json()['status'] == 'queued'
    assert client.post(url + '/tts', json=payload).status_code == 409
    assert client.post(url + '/update', json={'id': job_id, 'status': 'done'}).status_code == 409
    response = client.get(url + '/list?status=queued')
    assert [row['id'] for row in response.get_json()['items']] == [job_id]
    response = client.post(url + '/abort', json={'id': job_id})
    assert response.status_code == 200
    assert response.get_json()['status'] == 'pending'
    consumers.pop()()
    assert not prepared


def test_pipeline_queue_preserves_artifacts_until_dequeued(pipeline_queue, monkeypatch, tmp_path):
    from app.config import config
    from app.services.job.job_reset import prepare_rerun

    mgr, consumers, _prepared, repo, loop = pipeline_queue
    monkeypatch.setattr(config, 'video_data_dir', tmp_path / 'media')
    monkeypatch.setattr(_job_mgr_mod, 'prepare_rerun_artifacts', prepare_rerun)
    job_id = repo.create_job('preserve audio', pipeline='chat')['id']
    audio = config.video_data_dir / str(job_id) / 'audio' / 'narration.mp3'
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b'existing audio')
    repo.update_job(job_id, audio_path=str(audio))

    def run(jid, **kwargs):
        assert not audio.exists()
        assert repo.get_job(jid)['info']['pipeline_queue']['started'] is True
        repo.update_job(jid, status='pending', stage='publish')

    monkeypatch.setattr(loop, 'run_tts', run)
    mgr.run_tts(job_id, to_end=True)
    assert audio.read_bytes() == b'existing audio'
    mgr.abort_job(job_id)
    assert audio.read_bytes() == b'existing audio'
    mgr.run_tts(job_id, to_end=True)
    assert audio.exists()
    consumers.pop()()
    assert not audio.exists()
    assert repo.get_job(job_id)['stage'] == 'publish'


def test_pipeline_queue_preserves_explicit_publish_resume(pipeline_queue, monkeypatch):
    mgr, consumers, prepared, repo, loop = pipeline_queue
    job_id = repo.create_job('publish resume', pipeline='chat', stage='publish')['id']
    ran = []

    def run(jid, **kwargs):
        ran.append(repo.get_job(jid)['stage'])
        repo.update_job(jid, status='done', stage='done')

    monkeypatch.setattr(loop, 'run_job', run)
    mgr.resume_job(job_id)
    consumers.pop()()
    assert ran == ['publish']
    assert not prepared
