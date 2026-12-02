"""Observable mouth evidence survives occlusion; no silent/speaking guesses."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services.llm.llm_opencode_go import OpenCodeGoClient
from app.services.segment.clip.video_agnes import (
    AgnesClipProvider, _MouthMotionNotApplicable, _parse_mouth_observations,
)


def payload(states, motion, *, role="男孩", complete=True):
    people = [{"position": position, "role": identity,
               "mouth_states": states if identity == role else ["闭合"] * 4,
               "speaking_motion": motion if identity == role else False,
               "evidence": "按可见帧观察嘴部，遮挡帧不猜测。"}
              for position, identity in [("左侧", "男孩"), ("中间", "妈妈"), ("右侧", "女孩")]]
    return {"can_see_images": True, "complete": complete, "people": people}


def raw(value):
    return json.dumps(value, ensure_ascii=False)


def recheck(value, *, expected_role="男孩", replies=None, frames=None):
    provider = AgnesClipProvider()
    with (
        patch("app.services.segment.clip.video_agnes.get_settings",
              return_value=SimpleNamespace(opencode_go_api_key="mock-only")),
        patch.object(OpenCodeGoClient, "__init__", return_value=None),
        patch.object(OpenCodeGoClient, "chat_messages",
                     side_effect=replies or [(raw(value), "stop")]) as chat,
    ):
        result = provider._recheck_mouth_motion(
            frames or ["f1", "f2", "f3", "f4"], expected_side="左侧",
            expected_role=expected_role,
        )
    return result, chat.call_count


@pytest.mark.parametrize("states,motion", [
    (["遮挡"] * 4, False),
    (["遮挡"] * 4, True),
    (["闭合", "遮挡", "遮挡", "遮挡"], False),  # actual165 clip4
    (["闭合", "张开", "遮挡", "遮挡"], False),  # actual165 clip1 batch1
    (["遮挡", "闭合", "遮挡", "张开"], True),  # fewer than 3 clear frames
    (["不清晰"] * 4, False),
])
def test_not_observable_is_na_not_silence_or_speech(states, motion):
    value = payload(states, motion)
    parsed = _parse_mouth_observations(raw(value), 4, by_role=True)
    assert parsed is not None
    assert parsed[0] == set()
    assert parsed[2] == {"role:男孩"}
    assert getattr(parsed[2], "ambiguous") == set()
    result, calls = recheck(value)
    assert isinstance(result, _MouthMotionNotApplicable)
    assert result == set()  # does not fabricate speaking
    assert calls == 1


@pytest.mark.parametrize("states,role", [
    (["遮挡", "张开", "张开", "微张"], "女孩"),  # actual164 clip3
    (["闭合", "闭合", "张开", "遮挡"], "男孩"),  # actual165 clip1 batch0
    (["闭合", "遮挡", "张开", "闭合"], "男孩"),
])
def test_three_visible_frames_keep_independent_positive_observation(states, role):
    value = payload(states, True, role=role)
    parsed = _parse_mouth_observations(raw(value), 4, by_role=True)
    assert parsed is not None
    assert parsed[0] == {f"role:{role}"}
    assert parsed[2] == set()
    result, _ = recheck(value, expected_role=role)
    assert result == {f"role:{role}"}
    assert not isinstance(result, _MouthMotionNotApplicable)


def test_actual165_partial_true_plus_insufficient_false_preserves_positive():
    a = payload(["闭合", "闭合", "张开", "遮挡"], True)
    b = payload(["闭合", "张开", "遮挡", "遮挡"], False)
    result, calls = recheck(a, replies=[(raw(a), "stop"), (raw(b), "stop")],
                            frames=["f1", "f2", "f3", "f4", "f5"])
    assert calls == 2
    assert result == {"role:男孩"}
    assert isinstance(result, _MouthMotionNotApplicable)  # incomplete observation is disclosed


@pytest.mark.parametrize("obscured", [False, True])
def test_visible_wrong_speaker_still_rejects_even_expected_is_occluded(obscured):
    value = payload(["遮挡"] * 4, False)
    value["people"][2].update(
        mouth_states=["遮挡", "张开", "闭合", "张开"] if obscured else ["闭合", "张开", "闭合", "张开"],
        speaking_motion=True,
    )
    result, _ = recheck(value)
    assert result == {"role:女孩"}
    assert not isinstance(result, _MouthMotionNotApplicable)


@pytest.mark.parametrize("states", [
    ["闭合"] * 4, ["张开"] * 4,
    ["闭合", "闭合", "闭合", "遮挡"],
])
def test_sufficient_clear_static_negative_is_still_rejection(states):
    result, _ = recheck(payload(states, False))
    assert result == set()
    assert not isinstance(result, _MouthMotionNotApplicable)


@pytest.mark.parametrize("states", [
    ["闭合"] * 4, ["闭合", "遮挡", "闭合", "闭合"],
])
def test_true_claim_with_sufficient_static_visible_evidence_stays_ambiguous(states):
    value = payload(states, True)
    parsed = _parse_mouth_observations(raw(value), 4, by_role=True)
    assert parsed is not None and getattr(parsed[2], "ambiguous") == {"role:男孩"}
    result, _ = recheck(value)
    assert result is None


@pytest.mark.parametrize("bad", ["missing_role", "unknown_role", "missing_evidence",
                                 "bad_position", "missing_motion", "incomplete"])
def test_broken_identity_or_protocol_cannot_be_washed_into_na(bad):
    value = payload(["遮挡"] * 4, False)
    person = value["people"][0]
    if bad == "missing_role":
        del person["role"]
    elif bad == "unknown_role":
        person["role"] = "unknown"
    elif bad == "missing_evidence":
        del person["evidence"]
    elif bad == "bad_position":
        person["position"] = "猜测的位置"
    elif bad == "missing_motion":
        del person["speaking_motion"]
    else:
        value["complete"] = False
    result, _ = recheck(value)
    assert result is None


def test_cast_changes_across_batches_still_stop():
    a = payload(["遮挡"] * 4, False)
    b = payload(["遮挡"] * 4, False)
    b["people"][1]["role"] = "爸爸"
    result, _ = recheck(a, replies=[(raw(a), "stop"), (raw(b), "stop")],
                         frames=["f1", "f2", "f3", "f4", "f5"])
    assert result is None


def test_no_promotion_of_clear_single_open_false_to_speech():
    value = payload(["张开", "闭合", "闭合", "闭合"], False)
    result, _ = recheck(value)
    assert result == set()
    assert not isinstance(result, _MouthMotionNotApplicable)

@pytest.mark.parametrize("target_obscured", [False, True])
def test_unrelated_occlusion_does_not_wash_away_clear_target_silence(target_obscured):
    # The target has sufficient visible negative evidence even when another
    # person's lips cannot be seen. Only the unobservable person is unknown.
    states = ["闭合", "闭合", "闭合", "遮挡"] if target_obscured else ["闭合"] * 4
    value = payload(states, False)
    value["people"][1].update(mouth_states=["遮挡"] * 4, speaking_motion=None)
    parsed = _parse_mouth_observations(raw(value), 4, by_role=True)
    assert parsed is not None
    assert parsed[0] == set()
    assert parsed[2] == {"role:妈妈"}
    result, _ = recheck(value)
    assert result == set()
    assert not isinstance(result, _MouthMotionNotApplicable)
