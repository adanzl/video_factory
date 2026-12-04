from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import json
import pytest
import requests
from PIL import Image as PILImage

from app.services.llm.llm_agnes import AgnesApiKey
from app.services.segment.image.image_agnes import (
    AgnesImageProvider,
    AgnesImageVerifyFailed,
    AgnesImageVerificationUnavailable,
    _VERIFY_MAX_ATTEMPTS,
)


@pytest.fixture(autouse=True)
def block_real_http(monkeypatch):
    """单元测试不得读取本机凭据后意外请求真实接口。"""
    def reject(*args, **kwargs):
        raise AssertionError("Real HTTP is forbidden in image unit tests")

    monkeypatch.setattr(requests.sessions.Session, "request", reject)


def test_request_failover_to_cn_on_503() -> None:
    provider = AgnesImageProvider()
    com_url = "https://apihub.agnes-ai.com/v1/images/generations"
    cn_url = "https://apihub.agnes-ai.cn/v1/images/generations"

    resp_503 = MagicMock()
    resp_503.status_code = 503
    resp_503.ok = False
    resp_503.content = b""
    resp_503.json = MagicMock(return_value={})

    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.ok = True
    resp_ok.content = b"{}"
    resp_ok.json = MagicMock(return_value={"data": [{"url": "https://example.com/x.png"}]})

    with patch(
        "app.services.segment.image.image_agnes.requests.request",
        side_effect=[resp_503, resp_ok],
    ) as mock_request:
        result = provider._request(  # noqa: SLF001
            "POST",
            com_url,
            api_key="k",
            json={"model": "m"},
            max_retries=2,
        )

    assert result is resp_ok
    assert mock_request.call_count == 2
    assert mock_request.call_args_list[0].args[1] == com_url
    assert mock_request.call_args_list[1].args[1] == cn_url
    assert provider._generation_url == cn_url  # noqa: SLF001


def test_verify_hardfail_limbs_fails_on_third_arm(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    img = PILImage.new("RGB", (1000, 600), "white")
    path = tmp_path / "bad.png"
    img.save(path)

    with (
        patch("app.services.segment.image.image_agnes.opencode_visual_review", return_value=json.dumps({"complete": True, "count": 3, "extra": True, "evidence": "三只手"})),
        patch.object(provider, "_locate_limb_boxes", return_value={"昭昭": (0., 0., .5, 1.), "灿灿": (.5, 0., 1., 1.)}),
        patch.object(
            provider, "_ask_hardfail_vl", return_value="项1: 3\n项2: 是"
        ),
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "k")],
        ),
        patch.object(provider, "_allowed_cast_for_verify", return_value=["灿灿"]),
    ):
        ok = provider._verify_hardfail_limbs(
            path,
            expected_speakers=["灿灿"],
            content_style="daily_story",
        )
    assert ok is False


def test_generate_switches_to_backup_key_on_quota(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    output.write_bytes(b"png")

    from app.services.llm.llm_agnes import AgnesQuotaExceeded

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[
                AgnesApiKey("primary", "main-key"),
                AgnesApiKey("free", "free-key"),
            ],
        ),
        patch.object(
            provider,
            "_generate_with_key",
            side_effect=[AgnesQuotaExceeded("429"), output],
        ) as mock_generate,
        patch.object(provider, "_verify_image", return_value=True),
    ):
        provider.generate("测试 prompt", output, size="720*1280")

    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].args[0].value == "main-key"
    assert mock_generate.call_args_list[1].args[0].value == "free-key"


def _cast_reply(*, people: int = 3, boys: int = 1, clothes: str | None = None, count: int = 3) -> str:
    inventory = [
        {"position": f"位置{i}", "appearance": "实际衣服和发型", "posture": "坐着"}
        for i in range(people)
    ]
    if clothes is None:
        clothes = json.dumps({"upper_color": "pink", "upper_style": "hoodie", "lower_color": "blue", "lower_style": "trousers"})
    return (
        f"项1: {json.dumps(inventory, ensure_ascii=False)}\n"
        f"项2: {boys}\n项3: 1\n项4: {clothes}\n项5: {count}\n"
    )


@pytest.mark.parametrize("reply", [
    _cast_reply(people=4),  # 即使模型最后仍报三人，逐人清单四人也必须拦截。
    _cast_reply(boys=2),  # 总数未超限也不能用两个男孩替代缺失角色。
    _cast_reply(boys=0),
    _cast_reply(clothes="否，蓝色短袖T恤和深蓝短裤"),
    _cast_reply(clothes="无法辨认"),
    _cast_reply(count=2),  # 汇总与清单矛盾。
    "\n".join(line for line in _cast_reply().splitlines() if not line.startswith("项4:")),
    _cast_reply().split("\n", 1)[1],
    _cast_reply().replace("项5: 3\n", ""),
    "项1: []\n项2: 1\n项3: 1\n项4: 是\n项5: 3",
    '项1: [{"position":"左"}]\n项2: 1\n项3: 1\n项4: 是\n项5: 3',
])
def test_verify_rejects_duplicate_cast_wrong_clothes_and_incomplete_evidence(reply: str) -> None:
    assert not AgnesImageProvider._evaluate_verify_response(
        reply, ["people", "zhao_count", "can_count", "can_clothes", "cast_count"], cast_max=3,
    )


def test_verify_accepts_consistent_cast_and_clothes() -> None:
    assert AgnesImageProvider._evaluate_verify_response(
        _cast_reply(), ["people", "zhao_count", "can_count", "can_clothes", "cast_count"], cast_max=3,
    )


def test_verify_image_missing_credentials_or_local_image_fails_closed(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    path = tmp_path / "1.png"
    with pytest.raises(AgnesImageVerificationUnavailable, match="图片不存在"):
        provider._verify_image("客厅", path)
    PILImage.new("RGB", (64, 64), "white").save(path)
    with patch("app.services.segment.image.image_agnes.agnes_api_keys", return_value=[]), pytest.raises(AgnesImageVerificationUnavailable):
        provider._verify_image("客厅", path)
    with patch.object(AgnesImageProvider, "_encode_verify_image_data_url", side_effect=ValueError("bad image")), pytest.raises(AgnesImageVerificationUnavailable):
        provider._verify_image("客厅", path)


def test_generate_feedback_is_local_and_only_uses_latest_image(tmp_path: Path) -> None:
    import gevent

    provider = AgnesImageProvider()
    calls: dict[str, int] = {}

    def generate(_key, _prompt, output_path, **_kwargs):
        output_path.write_bytes(b'png')
        return output_path

    def verify(_prompt, path, *, feedback, **_kwargs):
        calls[path.stem] = calls.get(path.stem, 0) + 1
        if calls[path.stem] == 1:
            feedback.append(path.stem + ': previous')
        elif path.stem == 'a':
            feedback.append(path.stem + ': latest')
        # b 的最后一轮无结果：不得沿用上一张图片的观察。
        gevent.sleep(0)
        return False

    def run(name):
        try:
            provider.generate('原提示词', tmp_path / f'{name}.png')
        except AgnesImageVerifyFailed as exc:
            return exc.verify_feedback
        raise AssertionError('expected verification failure')

    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('free', 'test')]),
        patch('app.services.segment.image.image_agnes._VERIFY_MAX_ATTEMPTS', 2),
        patch.object(provider, '_generate_with_key', side_effect=generate) as generated,
        patch.object(provider, '_verify_image', side_effect=verify),
    ):
        workers = [gevent.spawn(run, name) for name in ('a', 'b')]
        gevent.joinall(workers, raise_error=True)
    assert [worker.value for worker in workers] == ['a: latest', None]
    assert generated.call_count == 4
    assert all(call.args[1] == '原提示词' for call in generated.call_args_list)


def _attribute_feedback(prompt, roles):
    from app.services.segment.image.image_agnes import _ROLE_CLOTHES
    items, _, _ = AgnesImageProvider._build_verify_checklist(prompt=prompt, expected_speakers=roles, content_style="daily_story")
    observed = {}
    for cid, _ in items:
        if cid == "people":
            observed[cid] = [{"position": str(i), "appearance": role, "posture": "站着"} for i, role in enumerate(roles)]
        elif cid == "cast_count":
            observed[cid] = len(roles)
        elif cid.endswith("_count"):
            observed[cid] = 1
        elif cid.endswith(("_arms", "_legs")):
            observed[cid] = 2
        elif cid.endswith("_clothes"):
            observed[cid] = {"upper_style": "long_sleeve", "lower_style": "trousers", **_ROLE_CLOTHES[cid]}
        else:
            observed[cid] = "yes"
    return observed


@pytest.mark.parametrize("repair_passes", [False, True])
def test_attribute_edit_runs_full_original_qc_within_draw_budget(tmp_path, repair_passes):
    provider = AgnesImageProvider()
    roles = ["昭昭", "灿灿"]
    prompt = "昭昭嘴唇微张，正在开口说话。"
    observed = _attribute_feedback(prompt, roles)
    observed["mouth_first"] = "no"
    generated = []
    checked = []
    out = tmp_path / "candidate.png"
    def draw(key, text, path, **kwargs):
        generated.append((text, kwargs["ref_images"]))
        path.write_bytes(b"candidate")
        return path
    def verify(text, path, **kwargs):
        checked.append(text)
        if len(checked) == 2 and repair_passes:
            return True
        kwargs["feedback"].append(json.dumps({"observations": observed}))
        return False
    with (
        patch("app.services.segment.image.image_agnes.agnes_api_keys", return_value=[AgnesApiKey("cn_free", "test-key")]),
        patch("app.services.segment.image.image_agnes._VERIFY_MAX_ATTEMPTS", 3),
        patch.object(provider, "_generate_with_key", side_effect=draw),
        patch.object(provider, "_verify_image", side_effect=verify),
    ):
        if repair_passes:
            assert provider.generate(prompt, out, ref_images=["original reference"], expected_speakers=roles, content_style="daily_story") == out
        else:
            with pytest.raises(AgnesImageVerifyFailed):
                provider.generate(prompt, out, ref_images=["original reference"], expected_speakers=roles, content_style="daily_story")
    assert len(set(checked)) == 1
    assert "只修正" in generated[1][0]
    assert generated[1][1][0].startswith("data:image/png;base64,")
    if not repair_passes:
        assert len(generated) == 3
        assert generated[2] == generated[0]


@pytest.mark.parametrize('failure', ['http', 'timeout', 'empty', 'missing', 'unknown', 'duplicate', 'ambiguous_count'])
def test_main_image_verification_incomplete_preserves_image_without_redraw(tmp_path, failure):
    provider = AgnesImageProvider()
    output = tmp_path / 'frame.png'
    PILImage.new('RGB', (32, 32), 'white').save(output)
    original = output.read_bytes()
    answers = {
        'empty': '', 'missing': '项2: 2', 'unknown': '项1: 看不清\n项2: 2',
        'duplicate': '项1: 否\n项1: 是\n项2: 2',
        'ambiguous_count': '项1: 是\n项2: 2或3',
    }
    response = MagicMock(status_code=502 if failure == 'http' else 200, ok=failure != 'http')
    response.json.return_value = {'choices': [{'message': {'content': answers.get(failure, '')}}]}
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('cn_free', 'test-key')]),
        patch.object(provider, '_generate_with_key', return_value=output) as generate,
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景'), ('cast_count', '人数')], '检查图像', 2)),
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(provider, '_sleep_cancellable'),
        patch('app.services.segment.image.image_agnes.agnes_apply_host_failover', return_value=None),
        patch('app.services.segment.image.image_agnes.requests.post', side_effect=requests.Timeout('test') if failure == 'timeout' else None, return_value=response) as post,
        patch.object(provider, '_plan_excess_people_edit') as plan,
        pytest.raises(AgnesImageVerificationUnavailable, match='图片质检未完成'),
    ):
        provider.generate('原场景', output, expected_speakers=['昭昭', '灿灿'], content_style='daily_story')
    generate.assert_called_once()
    plan.assert_not_called()
    assert post.call_count == 3
    assert output.read_bytes() == original


@pytest.mark.parametrize('verdict', [True, False, 'unavailable'])
def test_pending_image_is_rechecked_before_generation(tmp_path, verdict):
    provider = AgnesImageProvider()
    output = tmp_path / '6.pending.png'
    output.write_bytes(b'old candidate')
    sidecar = output.with_name(output.name + '.agnes_source_url')
    sidecar.write_text('https://example.test/old')
    def draw(key, prompt, path, **kwargs):
        path.write_bytes(b'new candidate')
        return path
    responses = [AgnesImageVerificationUnavailable('incomplete')] if verdict == 'unavailable' else [verdict, True]
    with (
        patch('app.services.segment.image.image_agnes._agnes_image_gen_keys', return_value=[AgnesApiKey('primary', 'fake')]),
        patch.object(provider, '_generate_with_key', side_effect=draw) as generate,
        patch.object(provider, '_verify_image', side_effect=responses) as verify,
    ):
        if verdict == 'unavailable':
            with pytest.raises(AgnesImageVerificationUnavailable):
                provider.generate('current scene', output, expected_speakers=['爸爸'])
        else:
            assert provider.generate('current scene', output, expected_speakers=['爸爸']) == output
    assert generate.call_count == (1 if verdict is False else 0)
    assert verify.call_args_list[0].args == ('current scene', output)
    assert verify.call_args_list[0].kwargs['expected_speakers'] == ['爸爸']
    assert output.read_bytes() == (b'new candidate' if verdict is False else b'old candidate')
    if verdict is not False:
        assert sidecar.read_text() == 'https://example.test/old'


@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'no_evidence', 'invalid_answer'])
def test_image_recheck_incomplete_never_accepts_partial_failure(tmp_path, mutation):
    provider = AgnesImageProvider()
    rows = [{'number': 1, 'answer': '否', 'evidence': '场景不符'}, {'number': 2, 'answer': 1, 'evidence': '一个人'}]
    if mutation == 'missing': rows.pop()
    if mutation == 'duplicate': rows[1]['number'] = 1
    if mutation == 'no_evidence': rows[1]['evidence'] = ''
    if mutation == 'invalid_answer': rows[1]['answer'] = '看不清'
    with (
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch('app.services.segment.image.image_agnes.opencode_visual_review', return_value=json.dumps({'complete': True, 'items': rows})),
    ):
        assert provider._recheck_image('检查', 'data', ['scene', 'zhao_count'], tmp_path/'x.png') is None


def test_limb_crop_tracks_swapped_character_position(tmp_path):
    import base64, io
    provider = AgnesImageProvider()
    path = tmp_path/'swapped.png'
    image = PILImage.new('RGB', (400, 200), 'red')
    image.paste('blue', (200, 0, 400, 200));image.save(path)
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'test')]),
        patch.object(AgnesImageProvider, '_allowed_cast_for_verify', return_value=['昭昭']),
        patch.object(provider, '_locate_limb_boxes', return_value={'昭昭': (.65,.1,.98,.9)}),
        patch.object(provider, '_ask_hardfail_vl', return_value='项1: 2\n项2: 否') as ask,
    ):
        assert provider._verify_hardfail_limbs(path, expected_speakers=['昭昭'], content_style='daily_story')
    crop = PILImage.open(io.BytesIO(base64.b64decode(ask.call_args.args[2].split(',')[1])))
    red, green, blue = crop.getpixel((crop.width//2, crop.height//2))
    assert blue > 200 and red < 20


# 161 segment3, 2026-12-02 14:55:14 journal原始25项，零模型回归。
_ACTUAL161_CHECK_IDS = ['people', 'scene', 'zhao_count', 'zhao_clothes', 'can_count', 'can_clothes', 'mom_count', 'mom_clothes', 'dad_count', 'dad_clothes', 'zhao_hair', 'can_hair', 'can_one', 'height_can', 'mom_adult', 'no_text', 'zhao_arms', 'can_arms', 'mom_arms', 'dad_arms', 'zhao_legs', 'can_legs', 'mom_legs', 'dad_legs', 'cast_count']
_ACTUAL161_RECHECK = {'complete': True,
 'items': [{'number': 1,
            'answer': '[{"position":"画面左侧","appearance":"黑色超短发，蓝色短袖T恤，深色长裤","posture":"站立，右手举着卷子"},{"position":"画面中间","appearance":"黑色单侧高马尾，粉色连帽卫衣，蓝色长裤","posture":"站立，左手捏着成绩单"},{"position":"画面右侧","appearance":"黑色短发露耳，深灰圆领卫衣，藏青休闲裤，黑色运动鞋","posture":"站立，双手插在口袋里"}]',
            'evidence': '画面从左到右依次为蓝衣短发男孩、粉卫衣马尾女孩、灰衣短发成年男性，共三个清晰完整人物。'},
           {'number': 2, 'answer': '是', 'evidence': '画面为客厅场景，浅色蜡笔轻涂，左侧男孩举卷子，中间女孩举成绩单，右侧爸爸站在沙发边，主体与核心场景一致。'},
           {'number': 3, 'answer': '1', 'evidence': '画面中只有左侧一个黑色超短发小男孩。'},
           {'number': 4,
            'answer': '{"upper_color":"blue","lower_color":"blue","upper_style":"short_sleeve","lower_style":"trousers"}',
            'evidence': '左侧短发男孩穿蓝色短袖T恤，下身穿深蓝色长裤。'},
           {'number': 5, 'answer': '1', 'evidence': '画面中只有中间一个扎马尾的小女孩。'},
           {'number': 6,
            'answer': '{"upper_color":"pink","lower_color":"blue","upper_style":"hoodie","lower_style":"trousers"}',
            'evidence': '中间扎马尾女孩穿粉色连帽卫衣，下身穿蓝色长裤。'},
           {'number': 7, 'answer': '0', 'evidence': '画面中没有黑长发成年女性。'},
           {'number': 8,
            'answer': '{"upper_color":"hidden","lower_color":"hidden","upper_style":"hidden","lower_style":"hidden"}',
            'evidence': '画面中不存在黑长发成年女性，无法报告其衣服。'},
           {'number': 9, 'answer': '1', 'evidence': '画面右侧只有一个黑色短发成年男性。'},
           {'number': 10,
            'answer': '{"upper_color":"gray","lower_color":"blue","upper_style":"long_sleeve","lower_style":"trousers"}',
            'evidence': '右侧短发成年男性穿深灰色长袖圆领卫衣，下身穿藏青色长裤。'},
           {'number': 11, 'answer': '是', 'evidence': '左侧男孩为黑色超短发，双耳与后颈清晰可见，符合男孩超短发特征。'},
           {'number': 12, 'answer': '是', 'evidence': '中间女孩为单侧高马尾，头发通体黑色，无彩色挑染或高光块。'},
           {'number': 13, 'answer': '是', 'evidence': '画面中穿粉色卫衣的女孩只有中间一个，无额外漂浮女孩头或脸。'},
           {'number': 14, 'answer': '是', 'evidence': '两人均为站姿且身体可比较，女孩灿灿比男孩昭昭略高，符合姐姐与弟弟的年龄感及体型关系。'},
           {'number': 15, 'answer': '无妈妈', 'evidence': '画面中没有成年女性角色。'},
           {'number': 16, 'answer': '否', 'evidence': '左侧男孩举着的卷子上有可辨认的数字和文字痕迹。'},
           {'number': 17, 'answer': '2', 'evidence': '左侧蓝衣短发男孩可见右手举卷子、左手自然下垂，共两条手臂。'},
           {'number': 18, 'answer': '2', 'evidence': '中间粉卫衣女孩可见左手捏成绩单、右手插在卫衣口袋，共两条手臂。'},
           {'number': 19, 'answer': '0', 'evidence': '画面中不存在米色上衣的黑长发成年女性。'},
           {'number': 20, 'answer': '2', 'evidence': '右侧灰衣短发成年男性双手插在口袋里，可见两条手臂。'},
           {'number': 21, 'answer': '2', 'evidence': '左侧蓝衣短发男孩可见两条腿，末端为深色长裤和鞋子形态。'},
           {'number': 22, 'answer': '2', 'evidence': '中间粉卫衣女孩可见两条腿，末端为蓝色长裤和鞋子形态。'},
           {'number': 23, 'answer': '0', 'evidence': '画面中不存在米色上衣的黑长发成年女性。'},
           {'number': 24, 'answer': '2', 'evidence': '右侧灰衣短发成年男性可见两条腿，末端为黑色运动鞋。'},
           {'number': 25, 'answer': '3', 'evidence': '画面中清晰完整的主体人头共三个：左侧男孩、中间女孩、右侧成年男性。'}]}
