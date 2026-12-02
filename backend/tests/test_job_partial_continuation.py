"""Resume keeps current errors and the running status consistent across partial stages."""
from contextlib import nullcontext
import importlib
import pytest
from app.services.job.job_mgr import JobMgr
from app.utils.job_cancel import job_cancel

jm = importlib.import_module("app.services.job.job_mgr")
loop = importlib.import_module("worker.loop")


@pytest.mark.parametrize("continue_after_images", [False, True])
def test_image_then_clip_failure_is_not_left_pending_with_old_error(monkeypatch, continue_after_images):
    mgr = JobMgr()
    state = {"id": 991, "status": "failed", "stage": "segment", "fail_stage": "visual",
             "error_message": "old mouth review unavailable"}
    phases = []
    monkeypatch.setattr(mgr, "get_job", lambda _: dict(state))
    monkeypatch.setattr(jm, "_pending_chat_info", lambda _: "[J权威压住]")
    def update(_jid, **values):
        state.update(values)
        return dict(state)
    monkeypatch.setattr(jm.repo_job, "update_job", update)
    monkeypatch.setattr(jm.repo_job_log, "append_log", lambda *a, **k: None)
    monkeypatch.setattr(jm, "atomic", nullcontext)
    db = importlib.import_module("app.repositories.database")
    monkeypatch.setattr(db, "get_app", lambda: type("App", (), {"app_context": staticmethod(nullcontext)})())
    monkeypatch.setattr(loop, "job_mgr", mgr)
    monkeypatch.setattr(loop, "_reload_job", lambda _: dict(state))
    monkeypatch.setattr(loop, "is_material_job", lambda _: False)
    monkeypatch.setattr(loop, "stage_class_for", lambda *a: object())
    def stage(_jid, _cls, **kwargs):
        phases.append(kwargs["segment_scope"])
        assert state["status"] == "running"
        assert state["error_message"] == "[J权威压住]" and state["fail_stage"] is None
        if kwargs["segment_scope"] == "images":
            state["status"] = "pending"  # native completion of this sub-stage
        else:
            raise RuntimeError("new clip failure")
    monkeypatch.setattr(loop, "_run_one_stage", stage)
    job_cancel.clear(991)
    try:
        result = mgr.submit_action(991, "segment/images",
            lambda: loop.run_segment_images(991, to_end=continue_after_images), prepare=False, sync=True)
        if continue_after_images:
            assert phases == ["images", "clips"]
            assert result["status"] == "failed" and result["error_message"] == "new clip failure"
        else:
            assert phases == ["images"]
            assert result["status"] == "pending" and result["error_message"] == "[J权威压住]"
    finally:
        job_cancel.clear(991)


def test_cancelled_job_is_not_restarted_or_cleared(monkeypatch):
    mgr = JobMgr()
    state = {"id": 992, "status": "pending", "error_message": "kept abort record"}
    monkeypatch.setattr(mgr, "get_job", lambda _: state)
    monkeypatch.setattr(jm.repo_job, "update_job", lambda *a, **k: pytest.fail("cancelled job updated"))
    job_cancel.request(992)
    try:
        assert mgr.mark_running(992) is state
    finally:
        job_cancel.clear(992)
