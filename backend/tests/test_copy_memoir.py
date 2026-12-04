"""口播伪亲历体检测。"""

from app.quality.quality_mgr import check_narration
from app.utils.media import narration_accept_max_chars


MINER_SAMPLE = (
    "我当矿工时，老矿工教我用布蘸水捂口鼻防瓦斯。结果有一次警报响，我照做后差点晕倒。"
    "后来才知道，这个流传多年的方法，其实是致命的误区。"
)


def test_check_narration_accepts_short_material_narration():
    narration = "x" * 130
    report = check_narration(
        {
            "narration": narration,
            "narration_target_words": 138,
        }
    )
    assert report.level == "pass"
    assert report.details.get("word_count") == 130


def test_check_narration_rejects_below_target_accept_min():
    report = check_narration(
        {
            "narration": "x" * 50,
            "narration_target_words": 138,
        }
    )
    assert report.level == "major"
    assert report.details.get("reason") == "narration too short"
    assert report.details.get("min_expected") == 117


def test_check_narration_rejects_above_target_accept_max():
    target = 1646
    accept_max = narration_accept_max_chars(target)
    report = check_narration(
        {
            "narration": "x" * (accept_max + 100),
            "narration_target_words": target,
        }
    )
    assert report.level == "major"
    assert report.details.get("reason") == "narration too long"
    assert report.details.get("max_expected") == accept_max
