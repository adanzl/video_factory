"""Zero-model mouth protocol regressions from job161/163.

The journal-derived cases below retain the observed states/motion semantics.
The job161 fourth evidence text was truncated in the journal: its evidence here
is deliberately a synthetic protocol fixture, not a claimed recovered raw reply.
"""
from __future__ import annotations

import copy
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
    _parse_speaking_sides,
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


@pytest.mark.parametrize("speaker", ["最左侧", "左中", "右中", "最右侧"])
def test_four_people_each_position_has_its_own_speech_identity(speaker: str) -> None:
    payload = body(*(closed(p) for p in ("最左侧", "左中", "右中", "最右侧")))
    for item in payload["people"]:
        if item["position"] == speaker:
            item.update(mouth_states=["闭合", "张开", "闭合", "张开"],
                        speaking_motion=True, evidence="四帧中嘴唇反复开合。")
    assert _parse_mouth_recheck(encode(payload), 4) == (
        {speaker}, {"最左侧", "左中", "右中", "最右侧"},
    )
    assert _parse_speaking_sides(speaker) == {speaker}


def test_actual163_motion_false_with_smile_change_retains_actual_speaker(actual163) -> None:
    assert _parse_mouth_observations(encode(actual163), 4) == (
        {"中间"}, {"左侧", "中间", "右侧"}, set(), True,
    )
    assert _parse_mouth_recheck(encode(actual163), 4) == (
        {"中间"}, {"左侧", "中间", "右侧"},
    )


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


def test_true_motion_with_static_states_is_local_unknown_not_pass() -> None:
    payload = body(person("中间", ["微张"] * 4, True,
                          "四帧均归类微张，但嘴唇收拢、展开交替且下巴连续运动。"))
    assert _parse_mouth_observations(encode(payload), 4) == (
        set(), {"中间"}, {"中间"}, True,
    )
    assert _parse_mouth_recheck(encode(payload), 4) is None


@pytest.mark.parametrize("uncertain", [
    person("右侧", ["遮挡"] * 4, None, "右侧嘴部持续被手遮挡，无法判断。"),
    person("右侧", ["不清晰"] * 4, None, "右侧嘴部像素不足，无法判断。"),
    person("右侧", ["闭合"] * 4, True, "四帧嘴唇紧闭且下巴不动。"),
])
def test_unknown_or_true_conflict_is_local_and_preserves_other_speaker(
    actual163, uncertain,
) -> None:
    actual163["people"][2] = uncertain
    assert _parse_mouth_observations(encode(actual163), 4) == (
        {"中间"}, {"左侧", "中间", "右侧"}, {"右侧"}, True,
    )
    # Unknown cannot be silently discarded to make a complete passing result.
    assert _parse_mouth_recheck(encode(actual163), 4) is None


def test_incomplete_flag_preserves_partial_evidence_but_does_not_pass(actual163) -> None:
    actual163["complete"] = False
    assert _parse_mouth_observations(encode(actual163), 4) == (
        {"中间"}, {"左侧", "中间", "右侧"}, set(), False,
    )
    assert _parse_mouth_recheck(encode(actual163), 4) is None


@pytest.mark.parametrize("field,value", [
    ("position", "远处"),
    ("position", 1),
    ("mouth_states", ["闭合"] * 3),
    ("mouth_states", ["闭合"] * 5),
    ("mouth_states", ["闭合", "笑脸", "闭合", "闭合"]),
    ("mouth_states", ["闭合", None, "闭合", "闭合"]),
    ("mouth_states", "闭合"),
    ("speaking_motion", "false"),
    ("speaking_motion", 0),
    ("speaking_motion", 1),
    ("evidence", ""),
    ("evidence", "   "),
    ("evidence", None),
])
def test_malformed_person_is_still_protocol_failure(actual163, field, value) -> None:
    actual163["people"][0][field] = value
    assert _parse_mouth_observations(encode(actual163), 4) is None
    assert _parse_mouth_recheck(encode(actual163), 4) is None


@pytest.mark.parametrize("field", ["position", "mouth_states", "speaking_motion", "evidence"])
def test_missing_person_field_is_not_downgraded_to_valid_unknown(actual163, field) -> None:
    del actual163["people"][0][field]
    assert _parse_mouth_observations(encode(actual163), 4) is None


@pytest.mark.parametrize("field,value", [
    ("can_see_images", False), ("can_see_images", 1),
    ("complete", "true"), ("complete", 1),
    ("people", []), ("people", {}), ("people", [None]),
])
def test_invalid_root_protocol_still_rejected(actual163, field, value) -> None:
    actual163[field] = value
    assert _parse_mouth_observations(encode(actual163), 4) is None


@pytest.mark.parametrize("field", ["can_see_images", "complete", "people"])
def test_missing_root_field_is_rejected(actual163, field) -> None:
    del actual163[field]
    assert _parse_mouth_observations(encode(actual163), 4) is None


def test_duplicate_person_position_cannot_count_as_four_people() -> None:
    payload = body(closed("左侧"), closed("中间"), closed("右侧"), closed("右侧"))
    assert _parse_mouth_observations(encode(payload), 4) is None


def test_more_than_four_people_remains_unsupported() -> None:
    payload = body(*(closed(p) for p in ("最左侧", "左侧", "中间", "右侧", "最右侧")))
    assert _parse_mouth_observations(encode(payload), 4) is None


def test_two_people_must_keep_left_right_identity() -> None:
    assert _parse_mouth_recheck(encode(body(closed("左侧"), closed("右侧"))), 4) == (
        set(), {"左侧", "右侧"},
    )
    assert _parse_mouth_observations(encode(body(closed("左侧"), closed("中间"))), 4) is None


@pytest.mark.parametrize("raw", ["", "{", "null", "[]", "不是JSON"])
def test_invalid_json_never_passes(raw: str) -> None:
    assert _parse_mouth_observations(raw, 4) is None


def test_fixture_mutation_does_not_change_another_person(actual163) -> None:
    before = copy.deepcopy(actual163["people"][1])
    actual163["people"][2]["mouth_states"] = ["遮挡"] * 4
    actual163["people"][2]["speaking_motion"] = None
    actual163["people"][2]["evidence"] = "嘴部被遮挡。"
    parsed = _parse_mouth_observations(encode(actual163), 4)
    assert parsed is not None
    assert parsed[0] == {"中间"}
    assert actual163["people"][1] == before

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


def test_four_canonical_positions_are_supported_without_role_mode() -> None:
    payload = role_payload()
    assert _parse_mouth_observations(encode(payload), 4) == (
        {"右中"}, {"最左侧", "左中", "右中", "最右侧"}, set(), True,
    )


def test_role_mode_returns_identity_sets_not_position_sets() -> None:
    assert _parse_mouth_observations(encode(role_payload()), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:女孩", "role:妈妈", "role:爸爸"}, set(), True,
    )


def test_role_identity_follows_person_when_positions_change() -> None:
    payload = role_payload()
    payload["people"][1]["position"], payload["people"][2]["position"] = (
        payload["people"][2]["position"], payload["people"][1]["position"],
    )
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:女孩", "role:妈妈", "role:爸爸"}, set(), True,
    )


def test_role_mode_cannot_invent_identity_from_four_legacy_positions() -> None:
    payload = body(*(closed(p) for p in ("左侧", "中间", "右侧", "最右侧")))
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None


@pytest.mark.parametrize("role", ["昭昭", "灿灿", "中间妈妈", "", 1, None])
def test_invalid_role_enum_is_protocol_failure(role) -> None:
    payload = role_payload()
    payload["people"][0]["role"] = role
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None


def test_duplicate_known_roles_cannot_silently_merge_two_people() -> None:
    payload = role_payload()
    payload["people"][0]["role"] = "女孩"
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None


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


@pytest.mark.parametrize("active_role,expected", [("妈妈", True), ("女孩", False), ("爸爸", False)])
def test_verify_four_people_uses_mother_identity_not_legacy_middle_hint(
    tmp_path, active_role, expected,
) -> None:
    payload = speaking_roles(active_role)
    assert payload["people"][1]["position"] == "左中"
    assert payload["people"][1]["role"] == "妈妈"
    with mock_review(payload, tmp_path) as (provider, chat, decision):
        assert provider._verify_mouth_motion(
            [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
        ) is expected
        assert provider._recheck_mouth_motion(
            _FRAMES, expected_side="中间", expected_role="妈妈",
        ) == {f"role:{active_role}"}
    assert chat.call_count == 2
    decision.assert_not_called()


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


def test_role_unknown_stays_local_in_parser_not_guessed_mother() -> None:
    payload = speaking_roles("女孩")
    payload["people"][1]["role"] = "unknown"
    parsed = _parse_mouth_observations(encode(payload), 4, by_role=True)
    assert parsed is not None
    observed, cast, unknown, complete = parsed
    assert observed == {"role:女孩"}
    assert cast == {"role:男孩", "unknown:左中", "role:女孩", "role:爸爸"}
    assert unknown == {"unknown:左中"}
    assert complete is True


@pytest.mark.parametrize("kind", ["missing_evidence", "truncated_json", "non_stop"])
def test_failure_persists_full_raw_reply_beyond_log_500_chars(tmp_path, kind) -> None:
    payload = speaking_roles("妈妈")
    payload["people"][0]["evidence"] = "完整证据保留不得截断" * 120 + "END_OF_LONG_EVIDENCE"
    finish = "stop"
    if kind == "missing_evidence":
        del payload["people"][3]["evidence"]
    raw = encode(payload)
    if kind == "truncated_json":
        raw = raw[:-2]
    elif kind == "non_stop":
        finish = "length"
    assert len(raw) > 500
    with mock_review(raw, tmp_path, finish=finish) as (provider, chat, decision):
        assert provider._recheck_mouth_motion(
            _FRAMES, expected_side="中间", expected_role="妈妈",
        ) is None
    records = [
        json.loads(line) for line in (
            tmp_path / "data/media/9163/mouth-recheck-evidence.jsonl"
        ).read_text().splitlines()
    ]
    assert len(records) == 1
    record = records[0]
    assert record["raw_reply"] == raw
    assert "END_OF_LONG_EVIDENCE" in record["raw_reply"]
    assert record["protocol_valid"] is False
    assert record["finish_reason"] == finish
    assert record["expected_role"] == "妈妈"
    assert record["expected_side"] == "中间"
    assert len(record["frame_hashes"]) == 4
    assert all(len(value) == 64 for value in record["frame_hashes"])
    assert all(frame not in encode(record) for frame in _FRAMES)
    chat.assert_called_once()
    decision.assert_not_called()


def test_legacy_three_person_reply_without_roles_still_works(tmp_path) -> None:
    payload = body(
        closed("左侧"),
        person("中间", ["闭合", "张开", "闭合", "张开"], True, "嘴唇反复开合。"),
        closed("右侧"),
    )
    with mock_review(payload, tmp_path) as (provider, chat, decision):
        assert provider._verify_mouth_motion(
            [(0, 3, "中间妈妈", _FRAMES)], segment_index=3,
        ) is True
    chat.assert_called_once()
    decision.assert_not_called()



def test_actual_role_identified_three_person_reply_ignores_unused_ordinal_convention():
    payload = body(closed("最左侧"), closed("左中"),
                   person("最右侧", ["张开", "闭合", "张开", "闭合"], True))
    for item, role in zip(payload["people"], ["男孩", "爸爸", "女孩"]): item["role"] = role
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) == (
        {"role:女孩"}, {"role:男孩", "role:爸爸", "role:女孩"}, set(), True)
    # The same ordinal labels cannot silently satisfy a position-only reviewer.
    assert _parse_mouth_observations(encode(payload), 4) is None


def test_role_mode_still_rejects_duplicate_or_unknown_position_syntax():
    payload = body(closed("最左侧"), closed("左中"), closed("最右侧"))
    for item, role in zip(payload["people"], ["男孩", "爸爸", "女孩"]): item["role"] = role
    payload["people"][2]["position"] = "左中"
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None
    payload["people"][2]["position"] = "随便哪里"
    assert _parse_mouth_observations(encode(payload), 4, by_role=True) is None
