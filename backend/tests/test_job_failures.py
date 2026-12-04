from app.exceptions import JobStageFailureError, is_expected_job_failure
from app.services.llm.llm_agnes import (
    AgnesContentPolicyError,
    AgnesI2VError,
    AgnesQuotaExceeded,
)
from worker.stages.standard.script import ScriptValidationError


def test_is_expected_job_failure_script_validation():
    assert is_expected_job_failure(ScriptValidationError("narration too short"))


def test_is_expected_job_failure_quality_major():
    assert is_expected_job_failure(
        JobStageFailureError("quality[copy] major, rollback to script")
    )


def test_is_expected_job_failure_agnes_quota():
    assert is_expected_job_failure(AgnesQuotaExceeded("429 rate_limit_exceeded"))


def test_is_expected_job_failure_agnes_i2v():
    assert is_expected_job_failure(
        AgnesI2VError("agnes request failed after 2 retries: https://apihub.agnes-ai.cn/v1/videos")
    )


def test_is_expected_job_failure_agnes_image():
    from app.services.llm.llm_agnes import AgnesImageError

    assert is_expected_job_failure(
        AgnesImageError(
            "agnes request failed (after 1 retries; "
            "url=https://apihub.agnes-ai.cn/v1/images/generations; "
            "last_exc=Read timed out)"
        )
    )


def test_is_expected_job_failure_agnes_content_policy():
    assert is_expected_job_failure(
        AgnesContentPolicyError(
            "agnes api 400: {'error': {'code': 'content_policy_violation'}}"
        )
    )
