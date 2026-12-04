from __future__ import annotations

from datetime import date, datetime
from importlib import import_module

from app.config import config
from app.repositories import repo_daily_story, repo_job
from app.services.publish.bilibili.schedule import (
    PUBLISH_TZ,
    parse_publish_schedule,
    preview_publish_plan,
    resolve_next_publish_dtime,
)
from app.services.publish.bilibili.tags import (
    build_publish_tags,
)
from app.services.publish.bilibili.uploader import BiliUploader
from app.services.publish.publish_mgr import PublishMgr
from app.utils.job_info import merge_job_info


def test_build_publish_tags_uses_job_title_for_chat(app_ctx, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config, "mock_mode", False)
    monkeypatch.setattr(config, "bili_activity_tag", "闪闪发光的家庭日")
    monkeypatch.setattr(config, "bili_human_type2_chat", 1025)
    story_id = repo_daily_story.insert_story(
        theme="test",
        story={"scene_title": "鞋带系成死疙瘩", "key": "鞋带系一起", "dialogue": [{"speaker": "a", "line": "b"}]},
    )
    video = tmp_path / "final.mp4"
    video.write_bytes(b"mp4")
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"jpg")
    captured: dict = {}

    def fake_publish(**kwargs):
        captured.update(kwargs)
        return {
            "platform": "bilibili",
            "status": "success",
            "bvid": "BV1test",
            "tid": kwargs["tid"],
            "message": "upload ok",
        }

    def fake_topic(http, keywords, **kwargs):
        assert keywords == "闪闪发光的家庭日"
        return {"topic_id": 1299875, "mission_id": 4067655, "topic_name": keywords}

    monkeypatch.setattr(BiliUploader, "publish", lambda self, **kwargs: fake_publish(**kwargs))
    monkeypatch.setattr(
        import_module("app.services.publish.publish_mgr"),
        "resolve_activity_topic",
        fake_topic,
    )
    mgr = PublishMgr()
    monkeypatch.setattr(mgr, "require_session", lambda: {"ok": True})
    result = mgr.publish_for_job(
        {
            "skip_publish": False,
            "pipeline": "chat",
            "title": "job 原标题",
            "final_path": {"path": str(video)},
            "cover_path": str(cover),
            "info": merge_job_info(None, daily_story_id=story_id),
            "script_json": {
                "title": "脚本标题",
                "video_description": "简介",
            },
        }
    )
    assert result["bvid"] == "BV1test"
    assert captured["title"] == "job 原标题"
    assert "闪闪发光的家庭日" not in captured["tags"]
    assert "鞋带系一起" in captured["tags"]
    assert captured["human_type2"] == 1025
    assert captured["copyright"] == 3
    assert captured["creation_statement"] == {
        "id": 2,
        "content": "含虚构演绎内容",
    }
    assert captured["topic_id"] == 1299875
    assert captured["mission_id"] == 4067655
    assert "又整活了" in captured["dynamic"]


def test_publish_for_job_skip_publish(monkeypatch) -> None:
    monkeypatch.setattr(config, "mock_mode", False)
    result = PublishMgr().publish_for_job({"skip_publish": True, "title": "t"})
    assert result["status"] == "skipped"
    assert "skip_publish" in result["message"]


def test_publish_for_job_mock_mode(monkeypatch) -> None:
    monkeypatch.setattr(config, "mock_mode", True)
    result = PublishMgr().publish_for_job({"skip_publish": False, "title": "t"})
    assert result["status"] == "skipped"
    assert "MOCK_MODE" in result["message"]


def test_publish_for_job_already_published(monkeypatch) -> None:
    monkeypatch.setattr(config, "mock_mode", False)
    job = {
        "skip_publish": False,
        "info": {
            "publish_result": {
                "status": "success",
                "bvid": "BV1xx",
                "url": "https://www.bilibili.com/video/BV1xx",
            }
        },
    }
    result = PublishMgr().publish_for_job(job)
    assert result["bvid"] == "BV1xx"
    assert result["message"] == "already published"


def test_run_publish_upload_failed_holds_on_publish(app_ctx, monkeypatch) -> None:
    from app.repositories import repo_job
    from worker import loop

    job = repo_job.create_job(
        "manual publish fail",
        stage="publish",
        status="pending",
        pipeline="chat",
    )
    job_id = int(job["id"])

    def fake_upload(job_id: int, *, manual: bool = False) -> None:
        from worker.stages.common.publish import _persist_publish_result

        current = repo_job.get_job(job_id)
        _persist_publish_result(
            current,
            {
                "platform": "bilibili",
                "status": "failed",
                "message": "upload rejected",
            },
            level="warning",
        )

    monkeypatch.setattr(
        "worker.stages.common.publish.upload_bili_publish",
        fake_upload,
    )
    result = loop.run_publish_upload(job_id)
    assert result["stage"] == "publish"
    assert result["status"] == "pending"
    assert result["publish"] is False


def test_resolve_next_publish_dtime_friday_night_to_monday() -> None:
    # 周五 20:00 已过 09:00 -> 次日周六 -> 顺延到下周一 09:00
    now = datetime(2026, 8, 21, 20, 0, tzinfo=PUBLISH_TZ)
    dtime, planned = resolve_next_publish_dtime("09:00", now=now)
    assert planned.date() == date(2026, 8, 24)
    assert planned.weekday() == 0
    assert planned.hour == 9
    assert dtime == int(planned.timestamp())


def test_parse_publish_schedule_disabled() -> None:
    assert parse_publish_schedule({"enabled": False, "time": "09:00"}) == {
        "enabled": False,
        "time": "09:00",
    }


def test_preview_publish_plan_invalid_time_does_not_raise() -> None:
    bad = {"info": {"publish_schedule": {"enabled": True, "time": "9:0"}}}
    assert preview_publish_plan(bad) is None


def test_published_at_only_for_successful_publish(app_ctx) -> None:
    plain = repo_job.create_job("未投稿")
    failed = repo_job.create_job(
        "投稿失败",
        info={"publish_result": {"status": "failed", "at": "2026-10-24T00:00:00+00:00"}},
    )
    skipped = repo_job.create_job(
        "跳过投稿",
        info={"publish_result": {"status": "skipped", "at": "2026-10-24T00:30:00+00:00"}},
    )
    ok = repo_job.create_job(
        "已投稿",
        info={
            "publish_result": {
                "status": "success",
                "at": "2026-10-24T01:00:00+00:00",
                "scheduled_at": "2026-10-26T07:00:00+08:00",
            }
        },
    )
    rows = {row["id"]: row for row in repo_job.list_jobs(limit=20)}
    assert rows[plain["id"]]["published_at"] is None
    assert rows[failed["id"]]["published_at"] is None
    assert rows[skipped["id"]]["published_at"] is None
    # 投稿成功的取定时发布时刻，没有再退到投稿动作时刻
    assert rows[ok["id"]]["published_at"] == "2026-10-26T07:00:00+08:00"


def test_job_detail_route_includes_publish_plan(app_ctx, monkeypatch) -> None:
    fixed_now = datetime(2026, 8, 21, 20, 0, tzinfo=PUBLISH_TZ)
    monkeypatch.setattr(
        "app.services.publish.bilibili.schedule.datetime",
        type(
            "FixedDatetime",
            (),
            {"now": staticmethod(lambda tz=None: fixed_now)},
        ),
    )
    job = repo_job.create_job(
        "周末排期",
        info={"publish_schedule": {"enabled": True, "time": "09:00"}},
    )
    client = app_ctx.test_client()
    resp = client.get("/v_factory/api/jobs/get", query_string={"id": job["id"]})
    assert resp.status_code == 200
    assert resp.get_json()["publish_plan"] == {
        "enabled": True,
        "time": "09:00",
        "next_at": "2026-08-24T09:00:00+08:00",
        "defaulted": False,
    }
