"""Source-based scripts obey the original joint publication length gate."""
from copy import deepcopy
import pytest
from app.services.gold_story.gold_chat.validate import gold_chat_body_length_errors, gold_chat_effective_min_chars


def body(count, chars, source=True):
    return {"story_type": "J", "source_raw": "原有事件", "gold_source_grounded": source,
            "dialogue": [{"speaker": "昭昭" if i % 2 else "灿灿", "line": "字" * chars} for i in range(count)],
            "gold_source_line_plan": [{"line": i + 1, "speaker": "昭昭" if i % 2 else "灿灿"} for i in range(count)]}


@pytest.mark.parametrize("count,chars,passed", [(2, 15, False), (3, 20, False), (11, 20, False),
    (12, 17, False), (12, 18, True), (18, 12, True), (10, 24, True)])
@pytest.mark.parametrize("source", [True, False])
def test_joint_gate_matches_original_informative_line_and_character_boundaries(count, chars, passed, source):
    story = body(count, chars, source)
    before = deepcopy(story)
    assert (not gold_chat_body_length_errors(story)) is passed
    assert story == before
    assert gold_chat_effective_min_chars(story["dialogue"], story=story) >= 216


def test_empty_and_low_information_slots_cannot_satisfy_length():
    assert gold_chat_body_length_errors({"dialogue": []})
    assert gold_chat_body_length_errors(body(20, 2))


def test_old_reviewed_green_quality_cannot_publish_a_short_source_script():
    from app.services.daily_story.quality import story_production_eligibility, story_review_content_hash
    story = body(3, 15)
    story["quality"] = {"structure_score": 80, "humor": {"funny_score": 13}, "semantic_pass": True}
    story["quality"]["reviewed_content_hash"] = story_review_content_hash(story)
    result = story_production_eligibility(story)
    assert not result["ok"]
    assert any("对白句数" in reason for reason in result["reasons"])
    assert any("正文总字数" in reason for reason in result["reasons"])
