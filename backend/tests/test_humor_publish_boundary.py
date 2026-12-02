"""User's publication boundary is nine; other completed-review gates still apply."""
import pytest
from app.services.daily_story.quality import HUMOR_PUBLISH_MIN, story_production_eligibility, stamp_story_review_binding


@pytest.mark.parametrize("score,ready", [(0,False),(8,False),(9,True),(10,True),(None,False)])
def test_nine_point_publication_boundary(score, ready):
    story = {"dialogue":[{"speaker":"昭昭","line":"姐姐，妈妈去上班了。"}],
             "quality":{"structure_score":75,"score":75,"humor":{"funny_score":score}}}
    stamp_story_review_binding(story, semantic_pass=True)
    assert HUMOR_PUBLISH_MIN == 9
    gate = story_production_eligibility(story)
    assert gate["ok"] is ready
    if score == 8: assert "好笑分不足：8<9" in gate["reasons"]


@pytest.mark.parametrize("failure", ["structure", "semantics", "stale_body"])
def test_nine_never_bypasses_other_quality_requirements(failure):
    story = {"dialogue":[{"speaker":"昭昭","line":"姐姐，妈妈去上班了。"}],
             "quality":{"structure_score":75,"score":75,"humor":{"funny_score":9}}}
    stamp_story_review_binding(story, semantic_pass=True)
    if failure == "structure": story["quality"]["structure_score"] = 74
    elif failure == "semantics": story["quality"]["semantic_pass"] = False
    else: story["dialogue"][0]["line"] = "姐姐，妈妈去买菜了。"
    assert not story_production_eligibility(story)["ok"]
