from app.utils.job_info import (
    merge_job_script_params,
    resolve_estimated_duration_min,
    resolve_narration_target_words,
)
from app.utils.media import (
    DEFAULT_HISTORY_VIDEO_MINUTES,
    narration_target_for_minutes,
)


def test_resolve_narration_target_words_from_estimated_duration():
    script = {"estimated_duration_min": 6.0}
    assert resolve_narration_target_words(script) == narration_target_for_minutes(6.0)


def test_resolve_narration_target_words_prefers_estimated_duration():
    script = {
        "estimated_duration_min": 6.0,
        "narration_target_words": 400,
    }
    assert resolve_narration_target_words(script) == narration_target_for_minutes(6.0)


def test_resolve_estimated_duration_min_from_legacy_words():
    script = {"narration_target_words": 1800}
    assert resolve_estimated_duration_min(script) == DEFAULT_HISTORY_VIDEO_MINUTES


def test_merge_job_script_params_stores_explicit_estimated_duration():
    merged = merge_job_script_params(None, estimated_duration_min=5.5)
    assert merged["script"]["estimated_duration_min"] == 5.5


def test_resolve_segment_image_size_landscape():
    from types import SimpleNamespace

    from app.utils.job_info import resolve_segment_image_size

    settings = SimpleNamespace(
        image_provider="wan_t2i",
        wan_image_size="720*1280",
        z_image_size="720*1280",
    )
    job = {"info": {"orientation": "landscape"}}
    assert resolve_segment_image_size(job, settings=settings) == "1280*720"


def test_resolve_segment_image_size_portrait():
    from types import SimpleNamespace

    from app.utils.job_info import resolve_segment_image_size

    settings = SimpleNamespace(
        image_provider="wan_t2i",
        wan_image_size="720*1280",
        z_image_size="720*1280",
    )
    job = {"info": {"orientation": "portrait"}}
    assert resolve_segment_image_size(job, settings=settings) == "720*1280"


def test_resolve_image_provider_job_override():
    from types import SimpleNamespace

    from app.utils.job_info import resolve_image_provider

    settings = SimpleNamespace(image_provider="z_image_t2i")
    job = {"info": {"image_provider": "sd15_t2i"}}
    assert resolve_image_provider(job, settings=settings) == "sd15_t2i"


def test_resolve_segment_image_size_sd15_portrait():
    from types import SimpleNamespace

    from app.utils.job_info import resolve_segment_image_size

    settings = SimpleNamespace(
        image_provider="sd15_t2i",
        sd_image_size="360*640",
        wan_image_size="720*1280",
        z_image_size="720*1280",
    )
    job = {"info": {"orientation": "portrait"}}
    assert resolve_segment_image_size(job, settings=settings) == "360*640"


def test_job_list_keeps_story_type_after_error_is_cleared(app_ctx):
    from app.repositories import repo_daily_story, repo_job

    story_id = repo_daily_story.insert_story(theme="信息栏回归", story={}, story_type="C")
    job = repo_job.create_job(
        "信息栏回归", pipeline="chat", stage="publish",
        info={"daily_story_id": story_id, "tts": {"phrase_gap_sec": 0.2}},
        error_message="[C公平执念]",
    )
    client = app_ctx.test_client()

    def listed():
        response = client.get("/v_factory/api/jobs/list?pipeline=chat&limit=1")
        assert response.status_code == 200
        data = response.get_json()
        assert data["total"] == 1
        return data["items"][0]

    assert listed()["info_message"] == "[C公平执念]"
    repo_job.update_job(job["id"], error_message="clip 2: 口型质检失败", status="failed")
    assert listed()["info_message"] == "[C公平执念] clip 2: 口型质检失败"
    repo_job.update_job(job["id"], error_message=None, status="pending")
    row = listed()
    assert row["info_message"] == "[C公平执念]"
    assert row["error_message"] is None
    assert row["story_type"] == "C"
    stored = repo_job.get_job(job["id"])
    assert stored["info"] == job["info"]
    assert stored["error_message"] is None  # 读取列表不能补写错误字段
    repo_job.update_job(job["id"], status="done", stage="done")
    assert listed()["info_message"] == "[C公平执念] SUCCESS"
