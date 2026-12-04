"""Zero-model mouth protocol regressions from job161/163.

The journal-derived cases below retain the observed states/motion semantics.
The job161 fourth evidence text was truncated in the journal: its evidence here
is deliberately a synthetic protocol fixture, not a claimed recovered raw reply.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
from typing import Any

import pytest

from app.services.llm.llm_agnes import AgnesI2VError
from app.services.llm.llm_opencode_go import OpenCodeGoClient

from app.services.segment.clip.video_agnes import (
    AgnesClipProvider,
    _MouthMotionNotApplicable,
    _parse_mouth_observations,
    _parse_mouth_recheck,
)


def person(position: str, states: list[str], motion: bool | None,
           evidence: str = "四帧均可见嘴部，嘴唇保持闭合。") -> dict[str, Any]:
    return {"position": position, "mouth_states": states,
            "speaking_motion": motion, "evidence": evidence}


def body(*people: dict[str, Any]) -> dict[str, Any]:
    return {"can_see_images": True, "complete": True, "people": list(people)}


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def closed(position: str) -> dict[str, Any]:
    return person(position, ["闭合"] * 4, False)


@pytest.fixture
def actual163() -> dict[str, Any]:
    # Actual clip1 response: right changes to a static smile, not speech.
    return body(
        closed("左侧"),
        person("中间", ["张开", "张开", "闭合", "闭合"], True,
               "前两帧张开，随后闭合，可见跨帧嘴唇开合。"),
        person("右侧", ["闭合", "露齿", "露齿", "露齿"], False,
               "第一帧嘴部闭合，后三帧露齿但形态基本一致，未见明显开合说话动作。"),
    )


def test_actual161_clip3_four_people_are_complete_not_protocol_failure() -> None:
    payload = body(*(closed(p) for p in ("左侧", "中间", "右侧", "最右侧")))
    expected_cast = {"左侧", "中间", "右侧", "最右侧"}
    assert _parse_mouth_observations(encode(payload), 4) == (
        set(), expected_cast, set(), True,
    )
    # This is valid evidence of no speech, NOT a passing expected-speaker check.
    assert _parse_mouth_recheck(encode(payload), 4) == (set(), expected_cast)


def test_actual161_clip5_single_open_frame_is_not_promoted_to_speech() -> None:
    payload = body(
        closed("左侧"),
        person("中间", ["张开", "闭合", "闭合", "闭合"], False,
               "第1帧嘴部张开，第2至4帧均为闭合，仅单帧张开，无连续开合动作。"),
        person("右侧", ["张开"] * 4, False, "四帧嘴部均张开，形态保持不变。"),
    )
    assert _parse_mouth_recheck(encode(payload), 4) == (
        set(), {"左侧", "中间", "右侧"},
    )


def test_incomplete_flag_preserves_partial_evidence_but_does_not_pass(actual163) -> None:
    actual163["complete"] = False
    assert _parse_mouth_observations(encode(actual163), 4) == (
        {"中间"}, {"左侧", "中间", "右侧"}, set(), False,
    )
    assert _parse_mouth_recheck(encode(actual163), 4) is None


# New role-aware protocol: identity comes from visible fixed character appearance,
# not the expected dialogue speaker or a guessed "middle mother" position.
def role_payload() -> dict[str, Any]:
    payload = body(*(closed(p) for p in ("最左侧", "左中", "右中", "最右侧")))
    for item, role in zip(payload["people"], ("男孩", "妈妈", "女孩", "爸爸")):
        item["role"] = role
    payload["people"][2].update(
        mouth_states=["闭合", "张开", "闭合", "张开"],
        speaking_motion=True, evidence="女孩嘴唇跨帧反复开合。",
    )
    return payload


def test_role_identity_follows_person_when_positions_change() -> None:
    payload = role_payload()
    payload["people"][1]["position"], payload["people"][2]["position"] = (
        payload["people"][2]["position"], payload["people"][1]["position"],
    )
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:女孩", "role:妈妈", "role:爸爸"}, set(), True,
    )


def test_missing_one_role_is_not_complete_role_evidence() -> None:
    payload = role_payload()
    del payload["people"][0]["role"]
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None


def test_role_mode_conflict_preserves_unrelated_real_speaker() -> None:
    payload = role_payload()
    payload["people"][1].update(
        speaking_motion=True, evidence="妈妈四帧嘴唇紧闭且下巴不动。",
    )
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:女孩", "role:妈妈", "role:爸爸"},
        {"role:妈妈"}, True,
    )


def test_role_mode_occlusion_preserves_unrelated_real_speaker() -> None:
    payload = role_payload()
    payload["people"][1].update(
        mouth_states=["遮挡"] * 4, speaking_motion=None, evidence="妈妈嘴部被手遮挡。",
    )
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:女孩", "role:妈妈", "role:爸爸"},
        {"role:妈妈"}, True,
    )

# Integration tests call the real parser, recheck and verify methods, mocking
# only model transport/settings. They never render, upload or call a real LLM.
_FRAMES = ["local-frame-1", "local-frame-2", "local-frame-3", "local-frame-4"]


def speaking_roles(*roles: str) -> dict[str, Any]:
    payload = role_payload()
    for item in payload["people"]:
        active = item["role"] in roles
        item.update(
            mouth_states=["闭合", "张开", "闭合", "张开"] if active else ["闭合"] * 4,
            speaking_motion=active,
            evidence="嘴唇跨帧反复开合。" if active else "四帧嘴唇闭合且下巴不动。",
        )
    return payload


@contextmanager
def mock_review(payload, tmp_path: Path, *, finish="stop", primary=None):
    provider = AgnesClipProvider()
    provider._active_job_id = 9163
    raw = payload if isinstance(payload, str) else encode(payload)
    with (
        patch("app.services.segment.clip.video_agnes.get_settings",
              return_value=SimpleNamespace(opencode_go_api_key="mock-only", root_dir=tmp_path)),
        patch.object(provider, "_raise_if_job_cancelled"),
        patch.object(OpenCodeGoClient, "__init__", return_value=None),
        patch.object(OpenCodeGoClient, "chat_messages", return_value=(raw, finish)) as chat,
        patch.object(provider, "_ask_vl_speaking_sides", return_value=primary),
        patch("app.services.segment.clip.video_agnes.record_llm_decision") as decision,
    ):
        yield provider, chat, decision


@pytest.mark.parametrize("legacy_positions", [
    ("左侧", "中间", "右侧", "最右侧"),
    ("最左侧", "左中", "右中", "最右侧"),
])
def test_four_people_without_roles_never_resolve_expected_role_by_position(
    tmp_path, legacy_positions,
) -> None:
    payload = body(*(closed(position) for position in legacy_positions))
    with mock_review(payload, tmp_path) as (provider, chat, decision):
        assert provider._recheck_mouth_motion(
            _FRAMES, expected_side="中间", expected_role="妈妈",
        ) is None
        with pytest.raises(AgnesI2VError, match="口型复检未完成"):
            provider._verify_mouth_motion(
                [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
            )
    assert chat.call_count == 2
    decision.assert_not_called()


@pytest.mark.parametrize("kind", ["unknown_role", "static_true", "occluded_true"])
@pytest.mark.parametrize("wrong_speaker", [False, True])
def test_semantic_ambiguity_is_not_occlusion_na_and_preserves_wrong_speaker(
    tmp_path, kind, wrong_speaker,
) -> None:
    payload = speaking_roles("女孩") if wrong_speaker else speaking_roles()
    mother = payload["people"][1]
    if kind == "unknown_role":
        mother["role"] = "unknown"
        mother["evidence"] = "该成人身份不可确定，不猜测是妈妈。"
    elif kind == "static_true":
        mother.update(speaking_motion=True, evidence="四帧嘴唇紧闭且下巴不动。")
    else:
        mother.update(mouth_states=["遮挡"] * 4, speaking_motion=True,
                      evidence="嘴部持续被手遮挡，不能观察到嘴唇。")
    with mock_review(payload, tmp_path) as (provider, chat, decision):
        result = provider._recheck_mouth_motion(
            _FRAMES, expected_side="中间", expected_role="妈妈",
        )
        if wrong_speaker:
            assert not isinstance(result, _MouthMotionNotApplicable)
            assert result == {"role:女孩"}
            assert provider._verify_mouth_motion(
                [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
            ) is False
        elif kind == "occluded_true":
            # Fully hidden lips cannot substantiate the positive motion claim.
            # Disclose N/A without fabricating any observed speaking identity.
            assert isinstance(result, _MouthMotionNotApplicable)
            assert result == set()
            assert provider._verify_mouth_motion(
                [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
            ) is True
        else:
            assert not isinstance(result, _MouthMotionNotApplicable)
            assert result is None
            with pytest.raises(AgnesI2VError, match="口型复检未完成"):
                provider._verify_mouth_motion(
                    [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
                )
    assert chat.call_count == 2
    if kind == "occluded_true" and not wrong_speaker:
        decision.assert_called_once()
        assert decision.call_args.kwargs["action"] == "not_applicable"
        assert decision.call_args.kwargs["reason"] == "mouth_occluded_or_unclear"
    else:
        decision.assert_not_called()


@pytest.mark.parametrize("state", ["遮挡", "不清晰"])
@pytest.mark.parametrize("wrong_speaker", [False, True])
def test_true_occlusion_still_na_only_without_clear_wrong_role(
    tmp_path, state, wrong_speaker,
) -> None:
    payload = speaking_roles("女孩") if wrong_speaker else speaking_roles()
    payload["people"][1].update(
        mouth_states=[state] * 4, speaking_motion=None,
        evidence="妈妈嘴部被手遮挡或像素不清，无法观察开合。",
    )
    with mock_review(payload, tmp_path) as (provider, chat, decision):
        result = provider._recheck_mouth_motion(
            _FRAMES, expected_side="中间", expected_role="妈妈",
        )
        if wrong_speaker:
            assert result == {"role:女孩"}
            assert not isinstance(result, _MouthMotionNotApplicable)
        else:
            assert isinstance(result, _MouthMotionNotApplicable)
        assert provider._verify_mouth_motion(
            [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
        ) is (not wrong_speaker)
    assert chat.call_count == 2
    if wrong_speaker:
        decision.assert_not_called()
    else:
        assert decision.call_count == 1
        assert decision.call_args.kwargs["action"] == "not_applicable"
