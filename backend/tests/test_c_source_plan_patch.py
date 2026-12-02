"""C creative repairs must not rewrite source-bound ownership or factual criteria."""
import copy

import pytest

from app.services.daily_story.story_types.c.patch import (
    patch_c_force_sibling_alternate,
    patch_c_possession_criterion,
)
from app.services.gold_story.gold_chat.source_structure import (
    has_complete_source_structure,
    is_source_grounded_dialogue,
)


def source_story(speakers):
    lines = ["妈，您来一个。", "老妈一个，我一个。", "老爸一个，我一个。", "最后还是我。"]
    return {
        "story_type": "C", "gold_source_grounded": True,
        "source_raw": "孩子按四轮给他人和自己分配肉饼，最后拿走剩余。",
        "dialogue": [{"speaker": sp, "line": text} for sp, text in zip(speakers, lines)],
        "gold_source_line_plan": [
            {"line": i, "speaker": sp, "role": "content", "source_seed_ids": [i],
             "intent": text, "beat": i}
            for i, (sp, text) in enumerate(zip(speakers, lines), 1)
        ],
    }


@pytest.mark.parametrize("speakers", [
    ["灿灿", "昭昭", "昭昭", "昭昭"],  # One public helper request; private portions stay primary.
    ["灿灿", "昭昭", "灿灿", "昭昭"],  # An already alternating source also stays unchanged.
])
def test_source_plan_ownership_survives_both_c_patches(speakers):
    story = source_story(speakers)
    if speakers == ["灿灿", "昭昭", "灿灿", "昭昭"]:
        story["source_raw"] = "两个孩子商量如何分配物品。"
        for row, slot, line in zip(story["dialogue"], story["gold_source_line_plan"],
                                  ["你先拿这一块吧。", "好，我拿这一块。", "剩下那块留谁呢？", "留给妈妈吧。"]):
            row["line"] = slot["intent"] = line
    before = copy.deepcopy(story)
    for patch in [patch_c_force_sibling_alternate, patch_c_possession_criterion]:
        story, changed = patch(story)
        assert changed is False
        assert story == before


def test_source_criterion_is_not_replaced_with_creative_possession_rule():
    story = source_story(["灿灿", "昭昭", "昭昭", "昭昭"])
    story["source_raw"] = "孩子原话：谁先碰到就归谁。"
    story["dialogue"][1]["line"] = "谁先碰到就归谁。"
    story["gold_source_line_plan"][1]["intent"] = "谁先碰到就归谁。"
    before = copy.deepcopy(story)
    out, changed = patch_c_possession_criterion(story)
    assert out == before and changed is False


@pytest.mark.parametrize("mutation", ["stale_speaker", "missing_row", "bad_index", "old_structure_hash"])
def test_bad_source_plan_is_preserved_for_validation_without_granting_evidence(mutation):
    story = source_story(["灿灿", "昭昭", "昭昭", "昭昭"])
    if mutation == "stale_speaker":
        story["gold_source_line_plan"][1]["speaker"] = "灿灿"
    elif mutation == "missing_row":
        story["gold_source_line_plan"].pop()
    elif mutation == "bad_index":
        story["gold_source_line_plan"][1]["line"] = 99
    else:
        story["gold_source_structure_review"] = {
            "version": "source_structure_evidence_v1", "source_record_hash": "a" * 64,
            "content_hash": "old", "progression_complete": True, "closing_complete": True,
        }
    before = copy.deepcopy(story)
    assert not has_complete_source_structure(story)
    for patch in [patch_c_force_sibling_alternate, patch_c_possession_criterion]:
        out, changed = patch(story)
        assert out == before and changed is False
        assert not has_complete_source_structure(out)


@pytest.mark.parametrize("missing", ["gold_source_grounded", "source_raw", "gold_source_line_plan"])
def test_source_marker_subset_does_not_disable_creative_repairs(missing):
    story = source_story(["昭昭", "昭昭", "昭昭", "昭昭"])
    story.pop(missing)
    assert not is_source_grounded_dialogue(story)
    out, changed = patch_c_force_sibling_alternate(story)
    assert changed
    assert [x["speaker"] for x in out["dialogue"]] == ["昭昭", "灿灿", "昭昭", "灿灿"]


def test_creative_c_alternation_still_repairs_and_does_not_mutate_input():
    story = {"story_type": "C", "dialogue": [
        {"speaker": "昭昭", "line": "我先拿到的。"},
        {"speaker": "昭昭", "line": "谁先碰到就归谁。"},
    ]}
    before = copy.deepcopy(story)
    out, changed = patch_c_force_sibling_alternate(story)
    assert changed and out["dialogue"][1]["speaker"] == "灿灿"
    assert story == before


def test_creative_c_possession_criterion_still_repairs_and_does_not_mutate_input():
    story = {"story_type": "C", "dialogue": [{"speaker": "昭昭", "line": "谁先碰到就归谁。"}]}
    before = copy.deepcopy(story)
    out, changed = patch_c_possession_criterion(story)
    assert changed and out["dialogue"][0]["line"] == "谁先拿到就归谁。"
    assert story == before
