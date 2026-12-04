from app.quality.quality_mgr import (
    check_image_prompt,
)
from app.quality.image_prompt import (
    audit_image_prompt_slots,
)


def _script(chars: int) -> dict:
    return {
        "segments": [{"segment_index": 1, "image_prompt": "x" * chars}],
    }


def test_check_image_prompt_pass_at_pass_threshold():
    report = check_image_prompt(_script(150))
    assert report.level == "pass"


def test_check_image_prompt_minor_when_below_pass_threshold():
    report = check_image_prompt(_script(120))
    assert report.level == "minor"
    assert report.details["reason"] == "image_prompt slightly short"


def test_audit_does_not_block_negation_words():
    issues = audit_image_prompt_slots(
        "昭昭坐在餐桌左边，右手扶额，无奈。不要画出字幕。"
    )
    assert not any(i.get("kind") == "negation" for i in issues)
