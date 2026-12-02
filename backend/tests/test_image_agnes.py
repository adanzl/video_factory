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
    _to_agnes_size,
)


@pytest.mark.parametrize("holder,other", [("灿灿", "昭昭"), ("昭昭", "灿灿"), ("妈妈", "爸爸"), ("爸爸", "妈妈")])
@pytest.mark.parametrize("relation", ["比{other}高一点", "看向{other}", "站在{other}旁边"])
def test_prop_holder_uses_subject_not_referenced_character(holder, other, relation):
    prompt = f"画面左边是{other}，右手指向{holder}。画面右边是{holder}，{relation.format(other=other)}，右手在胸前握着遥控器。"
    items, _, _ = AgnesImageProvider._build_verify_checklist(
        prompt=prompt, expected_speakers=[holder, other], content_style="daily_story",
    )
    question = dict(items)["prop_holder"]
    assert f"（{holder}）的右手里" in question
    assert f"（{other}）的右手里" not in question
    assert "明显在其他人手里时答「否」" in question


@pytest.mark.parametrize("prefix", [
    "昭昭看向灿灿，灿灿", "画面左边是昭昭，右边是灿灿，", "灿灿站在昭昭旁边，",
    "灿灿比昭昭高，灿灿", "灿灿，比昭昭高一点，",
    "灿灿的", "灿灿看向昭昭，昭昭的旁边有桌子，",
])
def test_prop_holder_tracks_explicit_subject_change(prefix):
    items, _, _ = AgnesImageProvider._build_verify_checklist(
        prompt=prefix + "左手握着杯子。", expected_speakers=["昭昭", "灿灿"], content_style="daily_story",
    )
    assert "（灿灿）的左手里" in dict(items)["prop_holder"]


@pytest.fixture(autouse=True)
def block_real_http(monkeypatch):
    """单元测试不得读取本机凭据后意外请求真实接口。"""
    def reject(*args, **kwargs):
        raise AssertionError("Real HTTP is forbidden in image unit tests")

    monkeypatch.setattr(requests.sessions.Session, "request", reject)


def test_to_agnes_size() -> None:
    assert _to_agnes_size("720*1280") == "720x1280"
    assert _to_agnes_size("1920x1080") == "1920x1080"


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


def test_request_failover_to_com_on_503() -> None:
    provider = AgnesImageProvider()
    provider._generation_url = "https://apihub.agnes-ai.cn/v1/images/generations"  # noqa: SLF001
    cn_url = provider._generation_url
    com_url = "https://apihub.agnes-ai.com/v1/images/generations"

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
            cn_url,
            api_key="k",
            json={"model": "m"},
            max_retries=2,
        )

    assert result is resp_ok
    assert mock_request.call_count == 2
    assert mock_request.call_args_list[0].args[1] == cn_url
    assert mock_request.call_args_list[1].args[1] == com_url
    assert provider._generation_url == com_url  # noqa: SLF001


def test_request_failover_to_cn_on_timeout() -> None:
    provider = AgnesImageProvider()
    com_url = "https://apihub.agnes-ai.com/v1/images/generations"
    cn_url = "https://apihub.agnes-ai.cn/v1/images/generations"

    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.ok = True
    resp_ok.content = b"{}"
    resp_ok.json = MagicMock(return_value={"data": [{"url": "https://example.com/x.png"}]})

    with patch(
        "app.services.segment.image.image_agnes.requests.request",
        side_effect=[requests.Timeout("connect timed out"), resp_ok],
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


def test_request_failover_to_com_on_timeout() -> None:
    provider = AgnesImageProvider()
    provider._generation_url = "https://apihub.agnes-ai.cn/v1/images/generations"  # noqa: SLF001
    cn_url = provider._generation_url
    com_url = "https://apihub.agnes-ai.com/v1/images/generations"

    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.ok = True
    resp_ok.content = b"{}"
    resp_ok.json = MagicMock(return_value={"data": [{"url": "https://example.com/x.png"}]})

    with patch(
        "app.services.segment.image.image_agnes.requests.request",
        side_effect=[requests.ReadTimeout("read timed out"), resp_ok],
    ) as mock_request:
        result = provider._request(  # noqa: SLF001
            "POST",
            cn_url,
            api_key="k",
            json={"model": "m"},
            max_retries=2,
        )

    assert result is resp_ok
    assert mock_request.call_count == 2
    assert mock_request.call_args_list[0].args[1] == cn_url
    assert mock_request.call_args_list[1].args[1] == com_url
    assert provider._generation_url == com_url  # noqa: SLF001


def test_base64_generation_discards_previous_attempt_source_url(tmp_path: Path) -> None:
    import base64

    provider = AgnesImageProvider()
    output = tmp_path / "1.pending.png"
    sidecar = output.with_name(output.name + ".agnes_source_url")
    sidecar.write_text("https://example.test/previous-failed-image.png")
    response = MagicMock()
    response.json.return_value = {"data": [{"b64_json": base64.b64encode(b"new-image").decode()}]}
    with (
        patch.object(provider, "_request", return_value=response),
        patch.object(provider, "_acquire_submit_slot"),
        patch.object(provider, "_release_submit_slot"),
    ):
        provider._generate_with_key(AgnesApiKey("cn_free", "test-key"), "test", output, size="1K")
    assert output.read_bytes() == b"new-image"
    assert not sidecar.exists()


def test_generate_downloads_url(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"

    mock_post = MagicMock()
    mock_post.json.return_value = {"data": [{"url": "https://example.com/out.png"}]}
    mock_post.raise_for_status = MagicMock()

    mock_img = MagicMock()
    mock_img.content = b"png-bytes"
    mock_img.raise_for_status = MagicMock()

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "test-key")],
        ),
        patch.object(provider, "_request", return_value=mock_post) as mock_request,
        patch("app.services.segment.image.image_agnes.requests.get", return_value=mock_img),
        patch.object(provider, "_verify_image", return_value=True),
    ):
        provider.generate("测试 prompt", output, size="720*1280")

    mock_request.assert_called_once()
    assert mock_request.call_args.kwargs["api_key"] == "test-key"
    payload = mock_request.call_args.kwargs["json"]
    assert payload["model"] == provider._model  # noqa: SLF001
    # Agnes 默认 1K 档位 + 按请求尺寸推断比例
    assert payload["size"] == "1K"
    assert payload["ratio"] == "9:16"
    assert payload["extra_body"] == {"response_format": "url"}
    assert output.read_bytes() == b"png-bytes"


def test_generate_puts_http_ref_into_image_not_ref_images(tmp_path: Path) -> None:
    """参考图 URL 先内联成 Data URI 再进 extra_body.image；ref_images 已失效。"""
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    ref_url = (
        "https://raw.githubusercontent.com/adanzl/video_factory/main/"
        "backend/res/host/crayon/hosts.png"
    )

    mock_post = MagicMock()
    mock_post.json.return_value = {"data": [{"url": "https://example.com/out.png"}]}
    mock_post.raise_for_status = MagicMock()
    mock_img = MagicMock()
    mock_img.content = b"png-bytes"
    mock_img.raise_for_status = MagicMock()

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "test-key")],
        ),
        patch.object(provider, "_request", return_value=mock_post) as mock_request,
        patch("app.services.segment.image.image_agnes.requests.get", return_value=mock_img),
        patch.object(provider, "_verify_image", return_value=True),
    ):
        provider.generate(
            "测试 prompt",
            output,
            size="1280*720",
            ref_images=[ref_url],
        )

    payload = mock_request.call_args.kwargs["json"]
    extra = payload["extra_body"]
    assert extra["image"][0].startswith("data:image/png;base64,")
    assert ref_url not in extra["image"]
    assert "ref_images" not in extra
    mock_request.assert_called_once()


def test_generate_retries_verify_until_pass(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    output.write_bytes(b"png")

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "test-key")],
        ),
        patch.object(provider, "_generate_with_key", return_value=output) as mock_gen,
        patch.object(provider, "_verify_image", side_effect=[False, False, True]) as mock_verify,
    ):
        result = provider.generate(
            "prompt",
            output,
            expected_speakers=["昭昭", "灿灿"],
            content_style="daily_story",
        )

    assert result == output
    assert mock_gen.call_count == 3
    assert mock_verify.call_count == 3
    assert mock_verify.call_args.kwargs["content_style"] == "daily_story"
    assert _VERIFY_MAX_ATTEMPTS == 5


def test_generate_raises_after_verify_exhausted(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    output.write_bytes(b"png")

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "test-key")],
        ),
        patch.object(provider, "_generate_with_key", return_value=output),
        patch.object(provider, "_verify_image", return_value=False),
    ):
        try:
            provider.generate("prompt", output, content_style="daily_story")
            raise AssertionError("expected AgnesImageVerifyFailed")
        except AgnesImageVerifyFailed as exc:
            assert exc.output_path == output


def test_generate_verify_retry_keeps_same_key(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    output.write_bytes(b"png")
    free = AgnesApiKey("free", "free-key", "https://apihub.agnes-ai.com/v1")
    primary = AgnesApiKey("primary", "main-key", "https://apihub.agnes-ai.com/v1")

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[primary, free],
        ),
        patch.object(provider, "_generate_with_key", return_value=output) as mock_gen,
        patch.object(
            provider, "_verify_image", side_effect=[False, False, True]
        ),
    ):
        result = provider.generate("prompt", output)

    assert result == output
    assert mock_gen.call_count == 3
    used = [c.args[0].label for c in mock_gen.call_args_list]
    # 质检失败不换 Key，始终用 sticky 的 primary
    assert used == ["primary", "primary", "primary"]

def test_parse_item_answer_handles_bu_shi() -> None:
    assert AgnesImageProvider._parse_item_answer("不是") == "no"
    assert AgnesImageProvider._parse_item_answer("否") == "no"
    assert AgnesImageProvider._parse_item_answer("是") == "yes"
    assert AgnesImageProvider._parse_item_answer("是的") == "yes"
    assert AgnesImageProvider._parse_item_answer("是的，基本一致") == "unknown"
    assert AgnesImageProvider._parse_item_answer("无昭昭") == "na_zhao"
    assert AgnesImageProvider._parse_item_answer("无灿灿") == "na_can"
    assert AgnesImageProvider._parse_item_answer("无妈妈") == "na_mom"


def test_evaluate_verify_response_zhao_hair_and_cast() -> None:
    ids = ["scene", "zhao_hair", "can_hair", "can_one", "mom_adult", "zhao_arms", "cast_count"]
    ok = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 2\n项7: 3\n"
    assert AgnesImageProvider._evaluate_verify_response(ok, ids, cast_max=3)

    bad_zhao = "项1: 是\n项2: 否\n项3: 是\n项4: 是\n项5: 是\n项6: 2\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(bad_zhao, ids, cast_max=3)

    bad_can = "项1: 是\n项2: 是\n项3: 否\n项4: 是\n项5: 是\n项6: 2\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(bad_can, ids, cast_max=3)

    bad_can_one = "项1: 是\n项2: 是\n项3: 是\n项4: 否\n项5: 是\n项6: 2\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bad_can_one, ids, cast_max=3
    )

    bad_mom = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 否\n项6: 2\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(bad_mom, ids, cast_max=3)

    bad_arms = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 3\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(bad_arms, ids, cast_max=3)

    arms_yes = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 是\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(arms_yes, ids, cast_max=3)

    ids_legs = [
        "scene",
        "zhao_hair",
        "can_hair",
        "can_one",
        "mom_adult",
        "zhao_legs",
        "cast_count",
    ]
    bad_legs = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 3\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bad_legs, ids_legs, cast_max=3
    )
    legs_yes = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 是\n项7: 3\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        legs_yes, ids_legs, cast_max=3
    )
    ok_legs = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 2\n项7: 3\n"
    assert AgnesImageProvider._evaluate_verify_response(ok_legs, ids_legs, cast_max=3)

    bad_cast = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 2\n项7: 4\n"
    assert not AgnesImageProvider._evaluate_verify_response(bad_cast, ids, cast_max=3)

    # 人数项答「是」不可靠 → 失败
    cast_yes = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 是\n项6: 2\n项7: 是\n"
    assert not AgnesImageProvider._evaluate_verify_response(cast_yes, ids, cast_max=3)

    # 「不是」= 否 → 短发项失败
    bu_shi = "项1: 是\n项2: 不是\n项3: 是\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bu_shi, ["scene", "zhao_hair", "extra_arms"]
    )

    # 无昭昭 / 无灿灿 / 无妈妈 → 对应项放行
    na = "项1: 是\n项2: 无昭昭\n项3: 无灿灿\n项4: 是\n项5: 无妈妈\n项6: 2\n项7: 3\n"
    assert AgnesImageProvider._evaluate_verify_response(na, ids, cast_max=3)

    # 身高硬卡：昭昭等高/更高 → 失败；缺其一放行
    ids_h = ["scene", "height_can", "cast_count"]
    assert AgnesImageProvider._evaluate_verify_response(
        "项1: 是\n项2: 是\n项3: 2\n", ids_h, cast_max=2
    )
    assert not AgnesImageProvider._evaluate_verify_response(
        "项1: 是\n项2: 否\n项3: 2\n", ids_h, cast_max=2
    )
    assert AgnesImageProvider._evaluate_verify_response(
        "项1: 是\n项2: 无昭昭\n项3: 2\n", ids_h, cast_max=2
    )
    assert AgnesImageProvider._evaluate_verify_response(
        "项1: 是\n项2: 无灿灿\n项3: 2\n", ids_h, cast_max=2
    )

    # 正文空 / 全项解析失败 → 质检失效，不得放行
    assert not AgnesImageProvider._evaluate_verify_response("", ids, cast_max=3)
    assert not AgnesImageProvider._evaluate_verify_response("思考中……", ids, cast_max=3)


def test_vl_message_text_falls_back_to_reasoning_items() -> None:
    """Agnes VL 把「项N」答案放进 reasoning_content 时须能抽出。"""
    msg = {
        "content": "",
        "reasoning_content": (
            "我先数人头……\n"
            "项1: 是\n项2: 是\n项3: 否\n"
            "项4: 是\n项5: 是\n项6: 4\n"
        ),
    }
    text = AgnesImageProvider._vl_message_text(msg)
    assert "项1: 是" in text
    assert "项6: 4" in text
    ids = ["scene", "zhao_hair", "can_hair", "mom_adult", "extra_arms", "cast_count"]
    assert not AgnesImageProvider._evaluate_verify_response(text, ids, cast_max=3)


def test_allowed_cast_for_verify() -> None:
    assert AgnesImageProvider._allowed_cast_for_verify(
        speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    ) == ["昭昭", "灿灿"]
    assert AgnesImageProvider._allowed_cast_for_verify(
        speakers=["灿灿"],
        content_style="daily_story",
    ) == ["昭昭", "灿灿"]
    assert AgnesImageProvider._allowed_cast_for_verify(
        speakers=["妈妈"],
        content_style="daily_story",
    ) == ["昭昭", "灿灿", "妈妈"]
    assert AgnesImageProvider._allowed_cast_for_verify(
        speakers=["妈妈", "昭昭", "灿灿"],
        content_style="daily_story",
    ) == ["昭昭", "灿灿", "妈妈"]
    assert AgnesImageProvider._allowed_cast_for_verify(
        speakers=["旁白"],
        content_style="science_child",
    ) == ["旁白"]


def test_build_verify_checklist_daily_includes_zhao() -> None:
    items, user, cast_max = AgnesImageProvider._build_verify_checklist(
        prompt="客厅对峙",
        expected_speakers=["昭昭", "灿灿", "妈妈"],
        content_style="daily_story",
    )
    ids = [cid for cid, _ in items]
    assert ids == [
        "people",
        "scene",
        "zhao_count",
        "zhao_clothes",
        "can_count",
        "can_clothes",
        "mom_count",
        "mom_clothes",
        "zhao_hair",
        "can_hair",
        "can_one",
        "height_can",
        "mom_adult",
        "no_text",
        "zhao_arms",
        "can_arms",
        "mom_arms",
        "zhao_legs",
        "can_legs",
        "mom_legs",
        "cast_count",
    ]
    assert cast_max == 3
    assert "昭昭" in user
    assert "灿灿" in user
    assert "成年女性" in user
    assert "一共几个" in user
    assert "阿拉伯数字" in user
    assert "穿粉色卫衣的女孩是否恰好 1 个" in user
    assert "两人同站姿、同景深" in user
    assert "改检查可见角色体型" in user
    assert "高约半个头" in user
    assert "只数人头" in user
    assert "只能是：" not in user
    assert "禁止路人" not in user
    assert "蓝衣" not in user
    assert "短发男孩即昭昭" in user
    assert "男孩超短发" in user
    assert "波波头" in user
    assert "扎马尾的女孩即灿灿" in user
    assert "单侧高马尾" in user
    assert "霓虹条纹" in user
    assert "彩虹挑染" in user
    assert "末端呈人手形态的肢端都算一条手臂" in user
    assert "腋下、腰侧、胸口" in user
    assert "不要用「人只有两只胳膊」的常识改口" in user
    assert "末端呈人脚或鞋子形态的肢端都算一条腿" in user
    assert "桌腿、椅腿、裤褶不算" in user
    assert "不要用「人只有两条腿」的常识改口" in user
    assert "只回答阿拉伯数字" in user
    assert "照片墙" in user

    items_lr, user_lr, _ = AgnesImageProvider._build_verify_checklist(
        prompt="画面左边是灿灿，右边是昭昭。客厅对峙。",
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    assert "lr_pos" in [cid for cid, _ in items_lr]
    assert "粉色卫衣的黑马尾女孩（灿灿）" in user_lr
    assert "蓝色短袖T恤的短发男孩（昭昭）" in user_lr
    assert "左右人物对调" in user_lr

    # 首个说话人张嘴标记 → 嘴型项：闭嘴硬失败，微张/张开算过
    items_mouth, user_mouth, _ = AgnesImageProvider._build_verify_checklist(
        prompt=(
            "画面左边是昭昭，右边是灿灿。"
            "灿灿微微张嘴正在开口说话；昭昭嘴巴闭合不露齿。客厅对峙。"
        ),
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    assert "mouth_first" in [cid for cid, _ in items_mouth]
    assert "粉色卫衣的黑马尾女孩（灿灿）是否张着嘴" in user_mouth
    assert "其他人张嘴与否不影响本项" in user_mouth
    assert "嘴巴完全闭合才答「否」" in user_mouth

    items_hold, user_hold, _ = AgnesImageProvider._build_verify_checklist(
        prompt="画面左边是昭昭，右边是灿灿。灿灿右手握着剪刀。",
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    assert "prop_holder" in [cid for cid, _ in items_hold]
    assert "身前桌面上" in user_hold
    assert "完全看不到" in user_hold
    assert "包裹剪刀柄" not in user_hold
    assert "单独放在桌面上" not in user_hold

    items_pass, user_pass, _ = AgnesImageProvider._build_verify_checklist(
        prompt="画面左边是昭昭，右边是灿灿。灿灿右手递出剪刀。",
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    assert "prop_holder" in [cid for cid, _ in items_pass]
    assert "身前桌面上" in user_pass
    assert "mouth_first" not in [cid for cid, _ in items_lr]
    items_solo, _, _ = AgnesImageProvider._build_verify_checklist(
        prompt="灿灿微微张嘴正在开口说话。只有灿灿。",
        expected_speakers=["灿灿"],
        content_style="daily_story",
    )
    assert "mouth_first" in [cid for cid, _ in items_solo]

    items_one, user_one, max_one = AgnesImageProvider._build_verify_checklist(
        prompt="只有昭昭",
        expected_speakers=["昭昭"],
        content_style="daily_story",
    )
    assert "zhao_hair" in [cid for cid, _ in items_one]
    assert "can_hair" not in [cid for cid, _ in items_one]
    assert "can_one" not in [cid for cid, _ in items_one]
    assert "height_can" not in [cid for cid, _ in items_one]
    assert "mom_adult" not in [cid for cid, _ in items_one]
    assert "cast_count" in [cid for cid, _ in items_one]
    assert "zhao_arms" in [cid for cid, _ in items_one]
    assert "zhao_legs" in [cid for cid, _ in items_one]
    assert max_one == 2
    assert "上限参考" not in user_one
    assert "只数人头" in user_one
    assert "只能是：" not in user_one

    # 无昭昭发言时不做短发项；有灿灿则检单马尾+粉卫衣人数；人数按姐弟上限 2
    items_can, user_can, max_can = AgnesImageProvider._build_verify_checklist(
        prompt="只有灿灿",
        expected_speakers=["灿灿"],
        content_style="daily_story",
    )
    assert "zhao_hair" not in [cid for cid, _ in items_can]
    assert "can_hair" in [cid for cid, _ in items_can]
    assert "can_one" in [cid for cid, _ in items_can]
    assert "height_can" not in [cid for cid, _ in items_can]
    assert "mom_adult" not in [cid for cid, _ in items_can]
    assert "cast_count" in [cid for cid, _ in items_can]
    assert max_can == 2
    assert "上限参考" not in user_can
    assert "只数人头" in user_can
    assert "单侧高马尾" in user_can
    assert "彩虹挑染" in user_can
    assert "霓虹条纹" in user_can

    items_mom, user_mom, max_mom = AgnesImageProvider._build_verify_checklist(
        prompt="只有妈妈",
        expected_speakers=["妈妈"],
        content_style="daily_story",
    )
    assert "mom_adult" in [cid for cid, _ in items_mom]
    assert max_mom == 3
    assert "成年女性" in user_mom
    assert "上限参考" not in user_mom
    assert "只数人头" in user_mom
    assert "只能是：" not in user_mom

    items2, user2, max2 = AgnesImageProvider._build_verify_checklist(
        prompt="电池剖面",
        expected_speakers=None,
        content_style="science_child",
    )
    assert [cid for cid, _ in items2] == ["scene", "extra_arms", "extra_legs"]
    assert max2 is None
    assert "昭昭" not in user2


def test_build_verify_checklist_door_and_float_hair() -> None:
    """提示词含门/风吹头发时，质检须加单扇门与无独立飘发检查项。"""
    items, user, _ = AgnesImageProvider._build_verify_checklist(
        prompt=(
            "客厅门边，门半掩着，风将灿灿的马尾吹起。"
            "画面左边是昭昭，右边是灿灿。"
        ),
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    ids = [cid for cid, _ in items]
    assert "door_single" in ids
    assert "no_float_hair" in ids
    assert "hair_wind_dir" in ids
    assert "是否只有一个门扇" in user
    assert "双开门/对开门" in user
    assert "独立马尾/发束/一绺头发" in user
    assert "从门口/门缝飘入" in user
    assert "背离门口" in user

    items2, user2, _ = AgnesImageProvider._build_verify_checklist(
        prompt="客厅对峙",
        expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    ids2 = [cid for cid, _ in items2]
    assert "door_single" not in ids2
    assert "no_float_hair" not in ids2
    assert "hair_wind_dir" not in ids2


def test_evaluate_verify_response_door_and_float_hair() -> None:
    """单扇门/无飘发/风向项答「否」时出图质检必须判失败。"""
    ids = [
        "scene",
        "door_single",
        "no_float_hair",
        "hair_wind_dir",
        "extra_arms",
        "cast_count",
    ]
    ok = "项1: 是\n项2: 是\n项3: 是\n项4: 是\n项5: 2\n项6: 2\n"
    assert AgnesImageProvider._evaluate_verify_response(ok, ids, cast_max=2)

    bad_door = "项1: 是\n项2: 否\n项3: 是\n项4: 是\n项5: 2\n项6: 2\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bad_door, ids, cast_max=2
    )

    bad_hair = "项1: 是\n项2: 是\n项3: 否\n项4: 是\n项5: 2\n项6: 2\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bad_hair, ids, cast_max=2
    )

    bad_dir = "项1: 是\n项2: 是\n项3: 是\n项4: 否\n项5: 2\n项6: 2\n"
    assert not AgnesImageProvider._evaluate_verify_response(
        bad_dir, ids, cast_max=2
    )


def test_strip_prompt_for_verify_drops_daily_wrap() -> None:
    wrapped = (
        "基于参考图调整人物动作，保留昭昭：7岁男孩。"
        "儿童情绪涂鸦风格，孩子气的构图。"
        "客厅地板上昭昭举手。"
    )
    assert AgnesImageProvider._strip_prompt_for_verify(wrapped) == "客厅地板上昭昭举手。"

    items, user, _ = AgnesImageProvider._build_verify_checklist(
        prompt=wrapped,
        expected_speakers=["昭昭"],
        content_style="daily_story",
    )
    assert "基于参考图" not in user
    assert "客厅地板上昭昭举手" in user
    assert [cid for cid, _ in items][0] == "people"


def test_parse_hardfail_arm_answer() -> None:
    # 正常：2 手 + 无多手
    assert AgnesImageProvider._parse_hardfail_arm_answer(
        "项1: 2\n项2: 否"
    ) == (2, False)
    # 多手：3 手 + 是
    assert AgnesImageProvider._parse_hardfail_arm_answer(
        "项1: 3\n项2: 是"
    ) == (3, True)
    # 数字项解析不出（例如 VL 答「无该角色」），返回 None 不误杀
    assert AgnesImageProvider._parse_hardfail_arm_answer(
        "项1: 无该角色\n项2: 否"
    ) == (None, False)
    # 项2 答案无法解析为是/否
    assert AgnesImageProvider._parse_hardfail_arm_answer(
        "项1: 2\n项2: 不清楚"
    ) == (2, None)


def test_verify_image_uses_base64_even_with_sidecar(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    img = PILImage.new("RGB", (64, 64), "red")
    path = tmp_path / "1.png"
    img.save(path)
    cdn = "https://platform-outputs.agnes-ai.space/images/out.png"
    path.with_name(path.name + ".agnes_source_url").write_text(cdn, encoding="utf-8")

    resp_ok = MagicMock()
    resp_ok.status_code = 200
    resp_ok.ok = True
    resp_ok.json = MagicMock(
        return_value={
            "choices": [{"message": {"content": "项1: 是\n项2: 是\n项3: 是"}}]
        }
    )
    posted_urls: list[str] = []

    def fake_post(_url, *, headers, json, timeout):  # noqa: ANN001, ARG001
        posted_urls.append(json["messages"][1]["content"][1]["image_url"]["url"])
        return resp_ok

    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "k")],
        ),
        patch("app.services.segment.image.image_agnes.requests.post", side_effect=fake_post),
        patch.object(provider, "_run_blocking_cancellable", side_effect=lambda fn: fn()),
        patch.object(
            AgnesImageProvider,
            "_evaluate_verify_response",
            return_value=True,
        ),
    ):
        ok = provider._verify_image(  # noqa: SLF001
            "客厅昭昭",
            path,
            expected_speakers=["昭昭"],
        )

    assert ok is True
    assert len(posted_urls) == 1
    assert posted_urls[0].startswith("data:image/jpeg;base64,")
    assert cdn not in posted_urls[0]


def test_crop_person_data_url_zooms(tmp_path: Path) -> None:
    img = PILImage.new("RGB", (1000, 600), "white")
    for x in (100, 600, 800):
        for y in (100, 300):
            img.putpixel((x, y), (0, 0, 0))
    path = tmp_path / "crop.png"
    img.save(path)

    left = AgnesImageProvider._crop_person_data_url(path, (0, 0, .5, 1))
    right = AgnesImageProvider._crop_person_data_url(path, (.5, 0, 1, 1))
    center = AgnesImageProvider._crop_person_data_url(path, (.25, 0, .75, 1))
    assert left.startswith("data:image/jpeg;base64,")
    assert right.startswith("data:image/jpeg;base64,")
    assert center.startswith("data:image/jpeg;base64,")
    import base64 as b64_mod

    for b64 in (left, right, center):
        raw = b64_mod.b64decode(b64.split(",", 1)[1])
        assert raw[:2] == b"\xff\xd8"  # JPEG magic


def test_verify_hardfail_limbs_passes_normal(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    img = PILImage.new("RGB", (1000, 600), "white")
    path = tmp_path / "ok.png"
    img.save(path)

    with (
        patch.object(provider, "_locate_limb_boxes", return_value={"昭昭": (0., 0., .5, 1.), "灿灿": (.5, 0., 1., 1.)}),
        patch.object(provider, "_ask_hardfail_vl", return_value="项1: 2\n项2: 否"),
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "k")],
        ),
        patch.object(provider, "_allowed_cast_for_verify", return_value=["昭昭", "灿灿"]),
    ):
        ok = provider._verify_hardfail_limbs(
            path,
            expected_speakers=["昭昭", "灿灿"],
            content_style="daily_story",
        )
    assert ok is True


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


@pytest.mark.parametrize("answer", [None, "", "无法识别图片", "项1: 2", "项2: 否", "项1: 无该角色\n项2: 否", "项1: 2或3\n项2: 否", "项1: 3\n项1: 2\n项2: 否"])
def test_verify_hardfail_limbs_reports_incomplete_on_vl_failure(tmp_path: Path, answer) -> None:
    """VL 网络失败/无法解析不能算作质检完成。"""
    provider = AgnesImageProvider()
    img = PILImage.new("RGB", (1000, 600), "white")
    path = tmp_path / "skip.png"
    img.save(path)

    with (
        patch.object(provider, "_locate_limb_boxes", return_value={"昭昭": (0., 0., .5, 1.), "灿灿": (.5, 0., 1., 1.)}),
        patch.object(provider, "_ask_hardfail_vl", return_value=answer),
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("primary", "k")],
        ),
        patch.object(provider, "_allowed_cast_for_verify", return_value=["灿灿"]),
        pytest.raises(AgnesImageVerificationUnavailable, match="肢体质检未完成"),
    ):
        provider._verify_hardfail_limbs(
            path,
            expected_speakers=["灿灿"],
            content_style="daily_story",
        )


def test_verify_hardfail_limbs_non_daily_skips(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    path = tmp_path / "any.png"
    path.write_bytes(b"png")
    ok = provider._verify_hardfail_limbs(
        path,
        expected_speakers=["昭昭"],
        content_style="science",
    )
    assert ok is True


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


def test_generate_switches_to_backup_key_on_5xx(tmp_path: Path) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    output.write_bytes(b"png")
    from app.services.segment.image.image_agnes import _AgnesImageKeyFailover

    five_xx = _AgnesImageKeyFailover(
        "agnes request failed (after 1 retries; url=https://x; last_status=503)"
    )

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
            side_effect=[five_xx, output],
        ) as mock_generate,
        patch.object(provider, "_verify_image", return_value=True),
    ):
        provider.generate("测试 prompt", output, size="720*1280")

    assert mock_generate.call_count == 2
    assert mock_generate.call_args_list[0].args[0].value == "main-key"
    assert mock_generate.call_args_list[1].args[0].value == "free-key"
    # 有备用 Key 时付费侧只打 1 次，503 即切 free
    assert mock_generate.call_args_list[0].kwargs.get("max_retries") == 1
    assert mock_generate.call_args_list[1].kwargs.get("max_retries") is None


def test_generate_without_keys_raises_unless_mock(tmp_path: Path, monkeypatch) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    monkeypatch.setattr(
        "app.services.segment.image.image_agnes.get_settings",
        lambda: MagicMock(mock_mode=False),
    )
    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[],
        ),
        patch.object(provider, "_fallback") as mock_fallback,
    ):
        try:
            provider.generate("测试", output)
            raise AssertionError("expected RuntimeError")
        except RuntimeError as exc:
            assert "未配置" in str(exc)
        mock_fallback.generate.assert_not_called()


def test_generate_without_keys_uses_fallback_in_mock(
    tmp_path: Path, monkeypatch
) -> None:
    provider = AgnesImageProvider()
    output = tmp_path / "1.png"
    monkeypatch.setattr(
        "app.services.segment.image.image_agnes.get_settings",
        lambda: MagicMock(mock_mode=True),
    )
    with (
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[],
        ),
        patch.object(
            provider,
            "_fallback",
            MagicMock(generate=MagicMock(return_value=output)),
        ) as mock_fallback,
    ):
        result = provider.generate("测试", output)
    assert result == output
    mock_fallback.generate.assert_called_once()


def test_concurrent_submit_staggered() -> None:
    import time

    import gevent

    from app.config import get_settings

    settings = get_settings()
    workers = max(2, settings.image_max_workers)
    stagger = max(0.5, settings.agnes_image_submit_interval_sec)

    AgnesImageProvider._inflight = None  # noqa: SLF001
    with (
        patch.object(get_settings(), "image_max_workers", workers),
        patch.object(get_settings(), "agnes_image_submit_interval_sec", stagger),
    ):
        provider = AgnesImageProvider()
        starts: list[float] = []

        def worker() -> None:
            provider._acquire_submit_slot("primary")  # noqa: SLF001
            starts.append(time.monotonic())
            gevent.sleep(0.05)
            provider._release_submit_slot()  # noqa: SLF001

        green_lets = [gevent.spawn(worker) for _ in range(workers)]
        gevent.joinall(green_lets)

    assert len(starts) == workers
    starts.sort()
    for i in range(1, workers):
        gap = starts[i] - starts[i - 1]
        assert gap >= stagger * 0.8, f"expected stagger ~{stagger}s, got {gap:.2f}s"


def test_image_submit_gate_is_pool_aware() -> None:
    """图片按密钥池计时：付费池 1s、免费池 6s，四个池各算各的。"""
    provider = AgnesImageProvider()
    provider._paid_interval_sec = 1.0  # noqa: SLF001
    provider._free_interval_sec = 6.0  # noqa: SLF001
    provider._free_pool_shared = True  # noqa: SLF001
    AgnesImageProvider._next_submit_at_by_pool = {}

    assert provider._pool_for_key("primary") == "paid_intl"  # noqa: SLF001
    assert provider._pool_for_key("cn_paid") == "paid_cn"  # noqa: SLF001
    assert provider._pool_for_key("free") == "free_intl"  # noqa: SLF001
    # 跨站点恒分池：国内免费不再与国际免费共用池
    assert provider._pool_for_key("cn_free") == "free_cn"  # noqa: SLF001
    assert provider._interval_for_pool("paid_intl") == 1.0  # noqa: SLF001
    assert provider._interval_for_pool("paid_cn") == 1.0  # noqa: SLF001
    assert provider._interval_for_pool("free_cn") == 6.0  # noqa: SLF001

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def _fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with (
        patch(
            "app.services.segment.image.image_agnes.time.monotonic",
            side_effect=lambda: clock["now"],
        ),
        patch(
            "app.services.segment.image.image_agnes.time.sleep",
            side_effect=_fake_sleep,
        ),
    ):
        # 两个池首次都不等（池间互相独立）
        assert provider._submit_gate_wait("primary") == 0.0  # noqa: SLF001
        provider._advance_submit_gate("primary")  # noqa: SLF001
        assert provider._submit_gate_wait("free") == 0.0  # noqa: SLF001
        provider._advance_submit_gate("free")  # noqa: SLF001
        # 国内池与国外池无关，仍是全新计时
        assert provider._submit_gate_wait("cn_free") == 0.0  # noqa: SLF001

        clock["now"] = 1000.5
        # 付费池还需 0.5s
        assert abs(provider._submit_gate_wait("primary") - 0.5) < 0.01  # noqa: SLF001
        # 免费池还需 5.5s
        assert abs(provider._submit_gate_wait("free") - 5.5) < 0.01  # noqa: SLF001
    assert sleeps == []


def test_image_free_pools_split_across_sites() -> None:
    """跨站点两把免费 key 恒为两池（仅同站点多把才看 AGNES_FREE_POOL_SHARED）。"""
    provider = AgnesImageProvider()
    for shared in (False, True):
        provider._free_pool_shared = shared  # noqa: SLF001
        assert provider._pool_for_key("free") == "free_intl"  # noqa: SLF001
        assert provider._pool_for_key("cn_free") == "free_cn"  # noqa: SLF001


def test_generate_acquires_slot_with_its_key_pool() -> None:
    """出图走闸门时须带本次 key，才能按该 key 所属池计时。"""
    import gevent

    provider = AgnesImageProvider()
    seen: list[str] = []

    def _fake_acquire(key_label: str = "primary") -> None:
        seen.append(key_label)

    with (
        patch.object(provider, "_acquire_submit_slot", side_effect=_fake_acquire),
        patch.object(provider, "_release_submit_slot"),
        patch.object(provider, "_request", side_effect=RuntimeError("stop")),
        patch(
            "app.services.segment.image.image_agnes.agnes_api_keys",
            return_value=[AgnesApiKey("cn_free", "k-cn")],
        ),
    ):
        import pytest as _pytest

        with _pytest.raises(RuntimeError, match="stop"):
            provider.generate("测试", Path("/tmp/never.png"))
    del gevent
    assert seen == ["cn_free"]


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


def test_verify_checklist_counts_people_without_filtering_wrong_clothes() -> None:
    items, user, _ = AgnesImageProvider._build_verify_checklist(
        prompt="昭昭躺在沙发上，灿灿站在右侧。",
        expected_speakers=["昭昭", "灿灿"], content_style="daily_story",
    )
    questions = dict(items)
    assert "不按角色名字合并" in questions["people"]
    assert "衣服串色也要计入" in questions["can_count"]
    assert "实际穿的衣服" in questions["can_clothes"]
    assert "upper_color" in questions["can_clothes"]
    assert "上限参考" not in user
    assert "例如「3」" not in user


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


@pytest.mark.parametrize("color,style", [("blue", "short_sleeve"), ("pink", "short_sleeve"), ("other", "hoodie")])
def test_verify_compares_observed_clothes_in_code(color: str, style: str) -> None:
    clothes = json.dumps({"upper_color": color, "upper_style": style, "lower_color": "blue", "lower_style": "shorts"})
    assert not AgnesImageProvider._evaluate_verify_response(
        _cast_reply(clothes=clothes),
        ["people", "zhao_count", "can_count", "can_clothes", "cast_count"], cast_max=3,
    )


def test_verify_clothes_allows_cropped_lower_body_but_not_empty_observation() -> None:
    clothes = {"upper_color": "pink", "upper_style": "hoodie", "lower_color": "hidden", "lower_style": "hidden"}
    assert AgnesImageProvider._evaluate_verify_response(
        f"项1: {json.dumps(clothes)}", ["can_clothes"],
    )
    clothes.update(upper_color="hidden", upper_style="hidden")
    assert not AgnesImageProvider._evaluate_verify_response(
        f"项1: {json.dumps(clothes)}", ["can_clothes"],
    )


@pytest.mark.parametrize(('cid', 'answer', 'expected'), [
    ('zhao_count', '2', '"zhao_count": 2'),
    ('can_count', '2', '"can_count": 2'),
    ('mom_count', '2', '"mom_count": 2'),
    ('can_clothes', '{"upper_color":"blue","upper_style":"short_sleeve","lower_color":"blue","lower_style":"shorts"}', '"upper_color": "blue"'),
])
def test_verify_observations_reach_feedback(tmp_path: Path, cid, answer, expected) -> None:
    provider = AgnesImageProvider()
    path = tmp_path / 'rejected.png'
    PILImage.new('RGB', (16, 16), 'white').save(path)
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {'choices': [{'message': {'content': f'项1: {answer}'}}]}
    feedback: list[str] = []
    with (
        patch.object(provider, "_recheck_image", return_value=f"项1: {answer}"),
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('free', 'test')]),
        patch('app.services.segment.image.image_agnes.requests.post', return_value=response),
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([(cid, '检查项')], '检查图片', 3)),
    ):
        assert not provider._verify_image('原提示词', path, expected_speakers=['昭昭','灿灿','妈妈'], feedback=feedback)
    assert len(feedback) == 1
    assert expected in feedback[0]
    assert json.loads(feedback[0])['expected_roles'] == ['昭昭','灿灿','妈妈']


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


def test_verify_feedback_discards_inconsistent_or_unparsed_reports() -> None:
    observations = AgnesImageProvider._verify_feedback_observations
    ids = ['people', 'zhao_count', 'can_count', 'can_clothes', 'cast_count']
    assert observations(_cast_reply(people=1, count=1), ids) is None
    assert observations(_cast_reply(count=2), ids) is None
    assert observations('项1: 无法访问图片\n项2: 请回答2条手臂\n项4: 请返回衣服颜色', ids) is None
    facts = observations('项1: 无法访问图片\n项2: 2\n项3: 1\n项5: 4', ids)
    assert facts == {'zhao_count': 2, 'can_count': 1, 'cast_count': 4}


@pytest.mark.parametrize('ending', ['。', '；', ';'])
def test_verify_strips_joined_style_prefix_without_creating_wind_checks(ending) -> None:
    from app.services.script.image_prompt import assemble_daily_t2i_prompt

    scene = '门边，昭昭站在左侧，灿灿站在右侧，灿灿的马尾自然下垂。'
    prompt = assemble_daily_t2i_prompt({
        'shot_type':'中景', 'speakers':['昭昭','灿灿'], 'visual_brief':scene,
        'dialogue':[{'speaker':'昭昭','text':'看这里。'}],
    })
    # 覆盖实际拼装器的分号，以及旧提示词的句号。
    prompt = prompt.replace('孩子气的构图；', '孩子气的构图'+ending)
    prompt = '严格保留参考图发色：灿灿头发通体纯黑，头顶到马尾同一黑色。'+prompt
    stripped = AgnesImageProvider._strip_prompt_for_verify(prompt)
    assert '保持参考图外貌' not in stripped
    assert '门边' in stripped
    items, _, _ = AgnesImageProvider._build_verify_checklist(prompt=prompt, expected_speakers=['昭昭','灿灿'], content_style='daily_story')
    ids = [cid for cid,_ in items]
    assert 'door_single' in ids
    assert 'no_float_hair' not in ids
    assert 'hair_wind_dir' not in ids


def test_legacy_painting_style_is_not_a_wind_condition() -> None:
    items,_,_=AgnesImageProvider._build_verify_checklist(
        prompt='蜡笔画风、手绘风格。门边灿灿的黑色马尾自然下垂。',
        expected_speakers=['昭昭','灿灿'],content_style='daily_story',
    )
    assert not {'no_float_hair','hair_wind_dir'} & {cid for cid,_ in items}


@pytest.mark.parametrize("field", ["content", "reasoning_content"])
def test_multiline_people_json_is_preserved_from_vl_message(field):
    text = '项1: [\n {"position":"左边","appearance":"蓝衣男孩","posture":"坐着"}\n]\n项2: 1'
    normalized = AgnesImageProvider._vl_message_text({field: text})
    assert AgnesImageProvider._evaluate_verify_response(normalized, ["people", "cast_count"], cast_max=1)
    observations = AgnesImageProvider._verify_feedback_observations(normalized, ["people", "cast_count"])
    assert observations["people"][0]["posture"] == "坐着"
    malformed = AgnesImageProvider._vl_message_text({field: text.replace('\n]', '')})
    assert not AgnesImageProvider._evaluate_verify_response(malformed, ["people", "cast_count"], cast_max=1)


@pytest.mark.parametrize("edit_passes", [True, False])
def test_excess_people_edit_uses_failed_image_but_keeps_original_qc(tmp_path, edit_passes):
    provider = AgnesImageProvider()
    output = tmp_path / "frame.png"
    refs = [tmp_path / "hosts.png"]
    feedback = json.dumps({"observations": {
        "cast_count": 3, "people": [{"position": str(i), "appearance": "人物", "posture": "站着"} for i in range(3)]
    }})
    generated = []
    verified = []

    def generate(key, prompt, path, **kwargs):
        generated.append((prompt, kwargs["ref_images"]))
        path.write_bytes(b"image")
        return path

    def verify(prompt, path, **kwargs):
        verified.append(prompt)
        if len(verified) == 1 or (not edit_passes and len(verified) == 2):
            kwargs["feedback"].append(feedback)
            return False
        return edit_passes or len(verified) == 3

    with (
        patch("app.services.segment.image.image_agnes.agnes_api_keys", return_value=[AgnesApiKey("cn_free", "test-key")]),
        patch.object(provider, "_generate_with_key", side_effect=generate),
        patch.object(provider, "_verify_image", side_effect=verify),
        patch.object(provider, "_plan_excess_people_edit", return_value=("只删除多余人物", "data:image/png;base64,aW1hZ2U=")) as plan,
    ):
        assert provider.generate("原剧情动作", output, ref_images=refs, expected_speakers=["昭昭", "灿灿"], content_style="daily_story") == output
    plan.assert_called_once()
    assert generated[1] == ("只删除多余人物", ["data:image/png;base64,aW1hZ2U="])
    assert len(set(verified)) == 1
    assert "原剧情动作" in verified[0]
    if not edit_passes:
        assert generated[2] == generated[0]
    assert refs == [tmp_path / "hosts.png"]


@pytest.mark.parametrize("observations", [
    {"cast_count": 2, "zhao_arms": 3},
    {"cast_count": 3},
    {"cast_count": 3, "people": [{"position":"左", "appearance":"男孩", "posture":"躺着"}]},
    {"cast_count": 3, "people": [{}, {}, {}]},
])
def test_people_edit_gate_rejects_limbs_or_uncertain_counts(observations):
    assert not AgnesImageProvider._has_excess_people(json.dumps({"observations": observations}), 2)


@pytest.mark.parametrize("plan", [
    {"confident": False, "remaining_count": 2, "keep_description": "保留", "remove_description": "删除"},
    {"confident": True, "remaining_count": 1, "keep_description": "保留", "remove_description": "删除"},
    {"confident": True, "remaining_count": 2, "remove_description": "删除"},
    {"confident": True, "remaining_count": 2, "keep_description": "", "remove_description": "删除"},
])
def test_people_edit_plan_rejects_ambiguous_or_incomplete_plan(tmp_path, plan):
    provider = AgnesImageProvider()
    source = tmp_path / "source.png"
    PILImage.new("RGB", (8,8)).save(source)
    response = MagicMock()
    response.json.return_value = {"choices": [{"message": {"content": json.dumps(plan)}}]}
    with patch.object(provider, "_run_blocking_cancellable", side_effect=lambda fn: fn()), patch("requests.post", return_value=response):
        assert provider._plan_excess_people_edit("原稿", source, expected_speakers=["昭昭", "灿灿"], feedback="观察", api_key=AgnesApiKey("cn_free", "test-key")) is None


@pytest.mark.parametrize("attempt_budget", [1, 3])
def test_uncertain_people_edit_keeps_original_retry_budget(tmp_path, attempt_budget):
    provider = AgnesImageProvider()
    output = tmp_path / "frame.png"
    output.write_bytes(b"image")
    refs = [tmp_path / "hosts.png"]
    observation = json.dumps({"observations": {
        "cast_count": 3,
        "people": [{"position": str(i), "appearance": "人物", "posture": "站着"} for i in range(3)],
    }})

    def verify(_prompt, _path, *, feedback, **_kwargs):
        feedback.append(observation)
        return False

    with (
        patch("app.services.segment.image.image_agnes.agnes_api_keys", return_value=[AgnesApiKey("cn_free", "test-key")]),
        patch("app.services.segment.image.image_agnes._VERIFY_MAX_ATTEMPTS", attempt_budget),
        patch.object(provider, "_generate_with_key", return_value=output) as generate,
        patch.object(provider, "_verify_image", side_effect=verify),
        patch.object(provider, "_plan_excess_people_edit", return_value=None) as plan,
        pytest.raises(AgnesImageVerifyFailed),
    ):
        provider.generate("原剧情", output, ref_images=refs, expected_speakers=["昭昭", "灿灿"], content_style="daily_story")
    assert generate.call_count == attempt_budget
    assert plan.call_count == (1 if attempt_budget > 1 else 0)
    assert all(call.kwargs["ref_images"] == refs for call in generate.call_args_list)
    assert len({call.args[1] for call in generate.call_args_list}) == 1


@pytest.mark.parametrize("noun", ["冰箱门", "衣柜门", "烤箱门", "车门", "电梯门"])
def test_object_doors_do_not_trigger_room_door_rules(noun):
    from app.services.script.image_prompt import assemble_daily_t2i_prompt

    prompt = assemble_daily_t2i_prompt({"speakers":["昭昭","灿灿"], "visual_brief":f"昭昭站在{noun}旁边，灿灿叉腰。", "shot_type":"中景"})
    assert "一扇单开门" not in prompt
    items,_,_=AgnesImageProvider._build_verify_checklist(prompt=prompt, expected_speakers=["昭昭","灿灿"], content_style="daily_story")
    assert "door_single" not in dict(items)
    items,_,_=AgnesImageProvider._build_verify_checklist(prompt=prompt+"房门半掩。", expected_speakers=["昭昭","灿灿"], content_style="daily_story")
    assert "door_single" in dict(items)


def test_ambiguous_door_word_checks_room_entrances_only():
    items, _, _ = AgnesImageProvider._build_verify_checklist(
        prompt="客厅角落放着双门冰箱，关着门。", expected_speakers=["昭昭", "灿灿"],
        content_style="daily_story",
    )
    question = dict(items)["door_single"]
    assert "仅检查房间出入口" in question
    assert "不包括家电、柜体、车辆或电梯门" in question


def test_limb_api_failure_preserves_image_without_redrawing(tmp_path):
    provider = AgnesImageProvider()
    output = tmp_path / "frame.png"
    PILImage.new("RGB", (32, 32), "white").save(output)
    original = output.read_bytes()
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {"choices": [{"message": {"content": "项1: 是"}}]}
    with (
        patch("app.services.segment.image.image_agnes.agnes_api_keys", return_value=[AgnesApiKey("cn_free", "test-key")]),
        patch.object(provider, "_generate_with_key", return_value=output) as generate,
        patch.object(AgnesImageProvider, "_build_verify_checklist", return_value=([("scene", "场景一致吗")], "检查图像", None)),
        patch.object(provider, "_run_blocking_cancellable", side_effect=lambda fn: fn()),
        patch("requests.post", return_value=response),
        patch.object(provider, "_ask_hardfail_vl", return_value=None),
        patch.object(provider, "_plan_excess_people_edit") as plan,
        pytest.raises(AgnesImageVerificationUnavailable, match="肢体质检未完成"),
    ):
        provider.generate("原剧情", output, expected_speakers=["昭昭", "灿灿"], content_style="daily_story")
    generate.assert_called_once()
    plan.assert_not_called()
    assert output.read_bytes() == original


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


@pytest.mark.parametrize("roles", [["昭昭", "灿灿"], ["昭昭", "妈妈", "灿灿"], ["爸爸", "妈妈"]])
@pytest.mark.parametrize("defect", ["mouth", "clothes"])
def test_attribute_edit_targets_observed_defect_only(tmp_path, roles, defect):
    from app.services.segment.image.image_agnes import _ROLE_VERIFY
    prompt = f"客厅。{roles[0]}嘴唇微张，正在开口说话。"
    observed = _attribute_feedback(prompt, roles)
    if defect == "mouth":
        observed["mouth_first"] = "no"
    else:
        observed[_ROLE_VERIFY[roles[0]][0] + "_clothes"]["upper_color"] = "other"
    path = tmp_path / "source.png"
    path.write_bytes(b"original current image")
    plan = AgnesImageProvider._plan_attribute_edit(prompt, path, expected_speakers=roles, feedback=json.dumps({"observations": observed}))
    assert plan is not None
    assert plan[1].startswith("data:image/png;base64,")
    assert roles[0] in plan[0]
    assert ("上衣颜色改为" in plan[0]) == (defect == "clothes")
    assert ("嘴唇微张" in plan[0]) == (defect == "mouth")


@pytest.mark.parametrize("defect,value", [("scene", "no"), ("height_can", "no"), ("zhao_arms", 3), ("can_legs", 3), ("zhao_count", 2), ("cast_count", 4), ("can_hair", "unknown"), ("zhao_arms", True), ("people", []), ("zhao_clothes", {"upper_color": []})])
def test_attribute_edit_does_not_hide_other_failures(tmp_path, defect, value):
    roles = ["昭昭", "灿灿"]
    prompt = "昭昭嘴唇微张，正在开口说话。"
    observed = _attribute_feedback(prompt, roles)
    observed["mouth_first"] = "no"
    observed[defect] = value
    path = tmp_path / "source.png"
    path.write_bytes(b"image")
    assert AgnesImageProvider._plan_attribute_edit(prompt, path, expected_speakers=roles, feedback=json.dumps({"observations": observed})) is None


@pytest.mark.parametrize('defects', [('can_hair',), ('no_text',), ('can_hair', 'no_text')])
def test_confirmed_hair_and_prop_text_can_be_repaired_without_redrawing_scene(tmp_path, defects):
    prompt = '客厅，昭昭拿着书，灿灿坐着，桌上有手机。'
    roles = ['昭昭', '灿灿']
    observed = _attribute_feedback(prompt, roles)
    for cid in defects:
        observed[cid] = 'no'
    path = tmp_path / 'source.png'
    path.write_bytes(b'original scene')
    plan = AgnesImageProvider._plan_attribute_edit(prompt, path, expected_speakers=roles,
                                                   feedback=json.dumps({'observations': observed}))
    assert plan is not None
    assert ('通体纯黑' in plan[0]) == ('can_hair' in defects)
    assert ('可读文字替换' in plan[0]) == ('no_text' in defects)
    assert '位置、姿态、身高比例、手脚、道具、背景和画风' in plan[0]
    assert path.read_bytes() == b'original scene'


@pytest.mark.parametrize('answer,expected', [('是', True), ('否', False), ('无法判断', None)])
def test_prop_text_check_does_not_accept_unclear_text(answer, expected):
    assert AgnesImageProvider._evaluate_verify_response(f'项1: {answer}', ['no_text']) is expected


def test_attribute_repair_allows_new_defect_but_does_not_repeat_same_edit(tmp_path):
    prompt = '昭昭和灿灿坐在桌边。'
    roles = ['昭昭', '灿灿']
    image = tmp_path / 'scene.png'
    image.write_bytes(b'scene')
    repaired = set()
    for cid in ['no_text', 'can_hair']:
        observed = _attribute_feedback(prompt, roles)
        observed[cid] = 'no'
        feedback = json.dumps({'observations': observed})
        assert AgnesImageProvider._plan_attribute_edit(prompt, image, expected_speakers=roles,
            feedback=feedback, repaired_checks=repaired) is not None
        assert AgnesImageProvider._plan_attribute_edit(prompt, image, expected_speakers=roles,
            feedback=feedback, repaired_checks=repaired) is None
    assert repaired == {'no_text', 'can_hair'}


def test_pending_candidate_repairs_confirmed_attributes_before_whole_scene_redraw(tmp_path):
    provider = AgnesImageProvider()
    output = tmp_path / '9.pending.png'
    output.write_bytes(b'existing scene')
    prompt = '昭昭与灿灿在客厅。'
    observed = _attribute_feedback(prompt, ['昭昭', '灿灿'])
    observed['can_hair'] = 'no'
    calls = []

    def verify(text, path, **kwargs):
        calls.append(text)
        if len(calls) == 1:
            kwargs['feedback'].append(json.dumps({'observations': observed}))
            return False
        return True

    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'test')]),
        patch.object(provider, '_verify_image', side_effect=verify),
        patch.object(provider, '_generate_with_key', return_value=output) as draw,
    ):
        assert provider.generate(prompt, output, expected_speakers=['昭昭', '灿灿'], content_style='daily_story') == output
    draw.assert_called_once()
    assert '只修正以下局部属性' in draw.call_args.args[1]
    assert draw.call_args.kwargs['ref_images'][0].startswith('data:image/png;base64,')
    assert len(set(calls)) == 1


def test_attribute_edit_missing_observations_does_not_guess(tmp_path):
    roles = ["昭昭", "灿灿"]
    prompt = "昭昭嘴唇微张，正在开口说话。"
    observed = _attribute_feedback(prompt, roles)
    observed["mouth_first"] = "no"
    del observed["scene"]
    assert AgnesImageProvider._plan_attribute_edit(prompt, tmp_path / "missing.png", expected_speakers=roles, feedback=json.dumps({"observations": observed})) is None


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


@pytest.mark.parametrize('answer', ['2或3', '可能2', '-1', '1.5', '无法确定，通常人有2条手臂'])
def test_ambiguous_count_is_unknown(answer):
    assert AgnesImageProvider._parse_person_count(answer) is None
    assert AgnesImageProvider._evaluate_verify_response(f'项1: {answer}', ['zhao_arms']) is None


@pytest.mark.parametrize('answer,expected', [('2',2), ('2条',2), ('两只',2), ('0',0), ('三',3)])
def test_explicit_count_keeps_supported_formats(answer, expected):
    assert AgnesImageProvider._parse_person_count(answer) == expected


@pytest.mark.parametrize('answer', ['项1: 3', '项2: 是'])
def test_partial_limb_answer_with_explicit_defect_still_rejects(tmp_path, answer):
    provider = AgnesImageProvider()
    output = tmp_path / 'frame.png'
    PILImage.new('RGB', (32, 32), 'white').save(output)
    with (
        patch("app.services.segment.image.image_agnes.opencode_visual_review", return_value=json.dumps({"complete": True, "count": 3, "extra": True, "evidence": "三只手"})),
        patch.object(provider, "_locate_limb_boxes", return_value={"昭昭": (0., 0., .5, 1.), "灿灿": (.5, 0., 1., 1.)}),
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('cn_free', 'test-key')]),
        patch.object(provider, '_allowed_cast_for_verify', return_value=['灿灿']),
        patch.object(provider, '_ask_hardfail_vl', return_value=answer),
    ):
        assert provider._verify_hardfail_limbs(output, expected_speakers=['灿灿'], content_style='daily_story') is False


@pytest.mark.parametrize('answer', [
    '是，但无法确定', '否，但可能有多手', '无法判断，是', '无法判断，否',
    '不能确认无昭昭', '是或否', '否？', '是的，基本一致',
])
def test_boolean_image_answer_must_be_complete(answer):
    assert AgnesImageProvider._parse_item_answer(answer) == 'unknown'
    assert AgnesImageProvider._evaluate_verify_response(f'项1: {answer}', ['scene']) is None
    assert AgnesImageProvider._parse_hardfail_arm_answer(f'项1: 2\n项2: {answer}') == (2, None)


@pytest.mark.parametrize('field', ['content', 'reasoning_content'])
@pytest.mark.parametrize('answer', [
    '项1: 是\n但无法确定', '无法判断图片\n项1: 是',
    '项1: 是\n项2: 否', '项1: 是\n项1: 否',
])
def test_image_answer_normalization_does_not_discard_disagreement(field, answer):
    text = AgnesImageProvider._vl_message_text({field: answer})
    assert AgnesImageProvider._evaluate_verify_response(text, ['scene']) is None


def test_nonempty_vl_body_cannot_be_overridden_by_reasoning():
    text = AgnesImageProvider._vl_message_text({'content':'图片看不清，无法判断', 'reasoning_content':'项1: 是'})
    assert text == '图片看不清，无法判断'
    assert AgnesImageProvider._evaluate_verify_response(text, ['scene']) is None
    assert AgnesImageProvider._vl_message_text({'content':'', 'reasoning_content':'项1: 是'}) == '项1: 是'
    assert AgnesImageProvider._evaluate_verify_response('项1: 是', ['scene']) is True


@pytest.mark.parametrize('answer', ['.2', '.0', '．2'])
def test_decimal_count_is_not_stripped_into_integer(answer):
    assert AgnesImageProvider._parse_person_count(answer) is None


@pytest.mark.parametrize('finish_reason', ['length', 'content_filter', 'tool_calls'])
@pytest.mark.parametrize('stage', ['main', 'limbs'])
def test_unfinished_image_qc_response_is_incomplete(tmp_path, stage, finish_reason):
    from app.config import get_settings
    provider = AgnesImageProvider()
    output = tmp_path / 'frame.png'
    PILImage.new('RGB',(32,32),'white').save(output)
    key = AgnesApiKey('cn_free', 'test-key')
    response = MagicMock(status_code=200,ok=True)
    response.json.return_value = {'choices':[{'finish_reason':finish_reason,'message':{'content':'项1: 是','reasoning_content':'项1: 是'}}]}
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[key]),
        patch.object(provider,'_run_blocking_cancellable',side_effect=lambda fn:fn()),
        patch('app.services.segment.image.image_agnes.requests.post', return_value=response) as post,
        patch.object(provider,'_build_verify_checklist',return_value=([('scene','场景')],'检查',None)),
        patch.object(provider, '_sleep_cancellable'),
    ):
        if stage == 'main':
            with pytest.raises(AgnesImageVerificationUnavailable,match='未正常结束'):
                provider._verify_image('场景',output)
        else:
            assert provider._ask_hardfail_vl(get_settings(),[key],'image','检查','test') is None
    assert post.call_count == (3 if stage == 'main' else 1)


@pytest.mark.parametrize('bad_reply', ['missing', 'truncated', 'invalid_json', 'contradictory'])
def test_incomplete_qc_retries_same_image_and_records_evidence(tmp_path, bad_reply):
    import hashlib
    provider = AgnesImageProvider()
    output = tmp_path / '6.pending.png'
    PILImage.new('RGB', (32, 32), 'white').save(output)
    before = output.read_bytes()
    bad = MagicMock(status_code=200, ok=True, text='invalid-json')
    answer = '项1: 是\n项1: 否' if bad_reply == 'contradictory' else '未能识别'
    bad.json.return_value = {'choices': [{'finish_reason': 'length' if bad_reply == 'truncated' else 'stop', 'message': {'content': answer}}]}
    if bad_reply == 'invalid_json':
        bad.json.side_effect = ValueError('invalid json')
    good = MagicMock(status_code=200, ok=True)
    good.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {'content': '项1: 是'}}]}
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'secret-first'), AgnesApiKey('backup', 'secret-second')]),
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(provider, '_sleep_cancellable') as sleep,
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景')], '检查', None)),
        patch('app.services.segment.image.image_agnes.requests.post', side_effect=[bad, good]) as post,
    ):
        assert provider._verify_image('场景', output) is True
    assert post.call_count == 2
    first, second = post.call_args_list
    assert first.kwargs['headers'] == second.kwargs['headers']
    assert first.kwargs['json'] == second.kwargs['json']
    assert output.read_bytes() == before
    sleep.assert_called_once()
    evidence = output.with_name(output.name + '.verify_failures.jsonl').read_text()
    record = json.loads(evidence)
    assert record['image_sha256'] == hashlib.sha256(before).hexdigest()
    assert record['answer'] == ('invalid-json' if bad_reply == 'invalid_json' else answer)
    assert record['check_ids'] == ['scene']
    assert 'secret-first' not in evidence and 'secret-second' not in evidence and 'base64' not in evidence


def test_incomplete_qc_exhaustion_preserves_image_without_redrawing(tmp_path):
    provider = AgnesImageProvider()
    output = tmp_path / '6.pending.png'
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {'choices': [{'message': {'content': '项1: 不确定'}}]}
    def draw(_key, _prompt, path, **kwargs):
        PILImage.new('RGB', (32, 32), 'white').save(path)
        return path
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'test-key')]),
        patch.object(provider, '_generate_with_key', side_effect=draw) as generate,
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(provider, '_sleep_cancellable'),
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景')], '检查', None)),
        patch('app.services.segment.image.image_agnes.requests.post', return_value=response) as post,
        patch('app.services.segment.image.image_agnes.get_settings') as settings,
    ):
        settings.return_value.agnes_image_verify = True
        settings.return_value.mock_mode = False
        with pytest.raises(AgnesImageVerificationUnavailable, match='主检及独立复核证据仍不完整'):
            provider.generate('场景', output, size='1K')
    generate.assert_called_once()
    assert post.call_count == 3
    assert output.exists()
    assert len(output.with_name(output.name + '.verify_failures.jsonl').read_text().splitlines()) == 3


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


def test_verify_timeout_really_requests_alternate_host(tmp_path):
    provider = AgnesImageProvider()
    output = tmp_path / 'frame.png'
    PILImage.new('RGB', (32, 32), 'white').save(output)
    good = MagicMock(status_code=200, ok=True)
    good.json.return_value = {'choices': [{'message': {'content': '项1: 是'}}]}
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'fake')]),
        patch('app.services.segment.image.image_agnes.agnes_key_base_url', return_value='https://primary.invalid/v1'),
        patch('app.services.segment.image.image_agnes.agnes_apply_host_failover', return_value='https://alternate.invalid/v1/chat/completions'),
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景')], '检查', None)),
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(provider, '_sleep_cancellable') as sleep,
        patch('app.services.segment.image.image_agnes.requests.post', side_effect=[requests.Timeout('synthetic'), good]) as post,
    ):
        assert provider._verify_image('scene', output) is True
    assert [call.args[0] for call in post.call_args_list] == ['https://primary.invalid/v1/chat/completions', 'https://alternate.invalid/v1/chat/completions']
    assert post.call_args_list[0].kwargs == post.call_args_list[1].kwargs
    sleep.assert_not_called()


@pytest.mark.parametrize('failure', ['missing', 'truncated', 'invalid_json'])
def test_limb_failure_records_actual_reply_not_main_verdict(tmp_path, failure):
    provider = AgnesImageProvider()
    output = tmp_path / 'frame.png'
    PILImage.new('RGB', (32, 32), 'white').save(output)
    main = MagicMock(status_code=200, ok=True)
    main.json.return_value = {'choices': [{'message': {'content': '项1: 是'}}]}
    limb = MagicMock(status_code=200, ok=True, text='broken limb JSON')
    answer = '项1: 看不清\n项2: 不确定'
    limb.json.return_value = {'choices': [{'finish_reason': 'length' if failure == 'truncated' else 'stop', 'message': {'content': answer}}]}
    if failure == 'invalid_json':
        limb.json.side_effect = ValueError('bad JSON')
    with (
        patch.object(provider, "_locate_limb_boxes", return_value={"昭昭": (0., 0., .5, 1.), "灿灿": (.5, 0., 1., 1.)}),
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'fake')]),
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景')], '检查', None)),
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(provider, '_sleep_cancellable'),
        patch('app.services.segment.image.image_agnes.requests.post', side_effect=[main, limb] * 3),
        pytest.raises(AgnesImageVerificationUnavailable, match='肢体质检'),
    ):
        provider._verify_image('scene', output, expected_speakers=['昭昭'], content_style='daily_story')
    records = [json.loads(line) for line in output.with_name(output.name + '.verify_failures.jsonl').read_text().splitlines()]
    assert len(records) == 1
    assert all(r['phase'] == 'limbs:昭昭' and r['check_ids'] == ['arm_count', 'extra_limbs'] for r in records)
    assert all(r['answer'] == ('broken limb JSON' if failure == 'invalid_json' else answer) for r in records)


@pytest.mark.parametrize('verdict', ['pass', 'fail', 'unknown'])
def test_image_recheck_independent_complete_and_no_repeated_review(tmp_path, verdict):
    provider = AgnesImageProvider()
    path = tmp_path / 'candidate.png'
    PILImage.new('RGB', (20, 20), 'white').save(path)
    before = path.read_bytes()
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {'choices': [{'finish_reason': 'stop', 'message': {'content': '项1: 否'}}]}
    reviewed = None if verdict == 'unknown' else json.dumps({'complete': True, 'items': [
        {'number': 1, 'answer': '是' if verdict == 'pass' else '否', 'evidence': '可见的场景与要求比较'}]})
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'test')]),
        patch('app.services.segment.image.image_agnes.requests.post', return_value=response) as primary,
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch.object(AgnesImageProvider, '_build_verify_checklist', return_value=([('scene', '场景')], '检查客厅场景', None)),
        patch('app.services.segment.image.image_agnes.opencode_visual_review', return_value=reviewed) as ds,
        patch.object(provider, '_sleep_cancellable') as sleep,
    ):
        if verdict == 'unknown':
            with pytest.raises(AgnesImageVerificationUnavailable, match='复检未完成'):
                provider._verify_image('客厅', path)
        else:
            assert provider._verify_image('客厅', path) is (verdict == 'pass')
    primary.assert_called_once()
    ds.assert_called_once()
    assert ds.call_args.kwargs['question'].startswith('检查客厅场景')
    assert '项1: 否' not in str(ds.call_args)
    sleep.assert_not_called()
    assert path.read_bytes() == before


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


@pytest.mark.parametrize('answers,expected', [
    (['无法判断', '否'], False),
    (['否', '无法判断'], False),
    (['是', '无法判断'], None),
    (['无法判断', '无法判断'], None),
    (['无法判断', '看不清'], None),
])
def test_image_unknown_never_hides_independent_failure(tmp_path, answers, expected):
    provider = AgnesImageProvider()
    check_ids = ['height_can', 'can_hair']
    rows = [{'number': i, 'answer': answer, 'evidence': '对应项目的可见证据或遮挡原因'}
            for i, answer in enumerate(answers, 1)]
    with (
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch('app.services.segment.image.image_agnes.opencode_visual_review',
              return_value=json.dumps({'complete': True, 'items': rows})),
    ):
        reply = provider._recheck_image('检查', 'data', check_ids, tmp_path/'x.png')
    result = provider._evaluate_verify_response(reply, check_ids) if reply else None
    assert result is expected


def test_image_known_failure_with_unknown_still_requires_every_item():
    assert AgnesImageProvider._evaluate_verify_response(
        '项1: 无法判断\n项2: 否', ['height_can', 'can_hair', 'scene'],
    ) is None


@pytest.mark.parametrize('box', [[.65,.1,.98,.9], [-.1,0,1,1], [0,0,0,1], [0,0,True,1], [0,0,float('nan'),1]])
def test_limb_location_uses_actual_position_and_rejects_invalid_box(tmp_path, box):
    provider = AgnesImageProvider()
    path = tmp_path/'image.png'
    PILImage.new('RGB', (400, 200), 'white').save(path)
    reply = json.dumps({'complete': True, 'people': [{'role': '昭昭', 'box': box, 'evidence': '右侧短发男孩'}]})
    with (
        patch.object(provider, '_ask_hardfail_vl', return_value=reply) as ask,
        patch('app.services.segment.image.image_agnes.opencode_visual_review', return_value=None),
    ):
        if box[0] == .65:
            assert provider._locate_limb_boxes(path, ['昭昭'], None, [])['昭昭'] == tuple(box)
        else:
            with pytest.raises(AgnesImageVerificationUnavailable, match='定位不确定'):
                provider._locate_limb_boxes(path, ['昭昭'], None, [])
    assert ask.call_args.kwargs['locate'] is True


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


@pytest.mark.parametrize('count,extra,expected', [(2,False,True),(3,True,False),(2,True,None),(3,False,None)])
def test_limb_failure_ds_recheck_preserves_strict_rule(tmp_path, count, extra, expected):
    provider = AgnesImageProvider();path=tmp_path/'candidate.png';PILImage.new('RGB',(40,40),'white').save(path)
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys',return_value=[AgnesApiKey('primary','test')]),
        patch.object(AgnesImageProvider,'_allowed_cast_for_verify',return_value=['昭昭']),
        patch.object(provider,'_locate_limb_boxes',return_value={'昭昭':(0.,0.,1.,1.)}),
        patch.object(provider,'_ask_hardfail_vl',return_value='项1: 3\n项2: 是'),
        patch.object(provider,'_run_blocking_cancellable',side_effect=lambda fn:fn()),
        patch('app.services.segment.image.image_agnes.opencode_visual_review',return_value=json.dumps({'complete':True,'count':count,'extra':extra,'evidence':'逐个手的位置'})) as ds,
    ):
        if expected is None:
            with pytest.raises(AgnesImageVerificationUnavailable,match='复检未完成'):
                provider._verify_hardfail_limbs(path,expected_speakers=['昭昭'],content_style='daily_story')
        else:
            assert provider._verify_hardfail_limbs(path,expected_speakers=['昭昭'],content_style='daily_story') is expected
    ds.assert_called_once()
    assert '只回答阿拉伯数字' not in ds.call_args.kwargs['question']
    assert '是则回答' not in ds.call_args.kwargs['question']
    assert 'JSON对象' in ds.call_args.kwargs['question']


@pytest.mark.parametrize('unit,box', [
    ('normalized_1', [.17, .032, .434, .999]),
    ('normalized_1000', [170, 32, 434, 999]),
])
def test_limb_coordinates_convert_only_declared_units(unit, box):
    reply = json.dumps({'complete': True, 'coordinate_system': unit, 'people': [
        {'role': '昭昭', 'box': box, 'evidence': '可见躯干及伸出的手脚'},
    ]})
    assert AgnesImageProvider._parse_limb_boxes(reply, ['昭昭'])['昭昭'] == pytest.approx((.17, .032, .434, .999))


@pytest.mark.parametrize('mutation', [
    'missing_unit', 'pixels', 'out_of_range', 'boolean', 'nan', 'infinity',
    'reversed', 'duplicate', 'missing_role', 'unknown_role', 'no_evidence', 'incomplete',
])
def test_limb_location_rejects_ambiguous_or_incomplete_boxes(mutation):
    body = {'complete': True, 'coordinate_system': 'normalized_1000', 'people': [
        {'role': '昭昭', 'box': [100, 100, 400, 900], 'evidence': '左侧短发男孩'},
    ]}
    person = body['people'][0]
    if mutation == 'missing_unit': body.pop('coordinate_system')
    elif mutation == 'pixels': body['coordinate_system'] = 'pixels'
    elif mutation == 'out_of_range': person['box'][2] = 1001
    elif mutation == 'boolean': person['box'][0] = False
    elif mutation == 'nan': person['box'][0] = float('nan')
    elif mutation == 'infinity': person['box'][2] = float('inf')
    elif mutation == 'reversed': person['box'] = [400, 100, 100, 900]
    elif mutation == 'duplicate': body['people'].append(dict(person))
    elif mutation == 'missing_role': body['people'] = []
    elif mutation == 'unknown_role': person['role'] = '陌生人'
    elif mutation == 'no_evidence': person['evidence'] = ''
    elif mutation == 'incomplete': body['complete'] = False
    with pytest.raises(ValueError):
        AgnesImageProvider._parse_limb_boxes(json.dumps(body), ['昭昭'])


@pytest.mark.parametrize('review_valid', [True, False])
def test_limb_location_fallback_once_preserves_evidence_and_still_checks_arms(tmp_path, review_valid):
    path = tmp_path / 'candidate.png'
    PILImage.new('RGB', (400, 200), 'white').save(path)
    provider = AgnesImageProvider()
    original = json.dumps({'complete': True, 'people': [
        {'role': '昭昭', 'box': [650, 100, 980, 900], 'evidence': '右侧短发男孩'},
    ]})
    revised = json.loads(original)
    revised['coordinate_system'] = 'normalized_1000'
    revised['complete'] = review_valid
    answers = [original, '项1: 2\n项2: 否']
    before = path.read_bytes()
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys', return_value=[AgnesApiKey('primary', 'test')]),
        patch.object(AgnesImageProvider, '_allowed_cast_for_verify', return_value=['昭昭']),
        patch.object(provider, '_ask_hardfail_vl', side_effect=answers) as primary,
        patch.object(provider, '_run_blocking_cancellable', side_effect=lambda fn: fn()),
        patch('app.services.segment.image.image_agnes.opencode_visual_review', return_value=json.dumps(revised)) as review,
    ):
        if review_valid:
            assert provider._verify_hardfail_limbs(path, expected_speakers=['昭昭'], content_style='daily_story')
            assert primary.call_count == 2  # 定位通过仍须裁剪数手。
        else:
            with pytest.raises(AgnesImageVerificationUnavailable, match='定位不确定'):
                provider._verify_hardfail_limbs(path, expected_speakers=['昭昭'], content_style='daily_story')
            assert primary.call_count == 1
    review.assert_called_once()
    assert '650' not in review.call_args.kwargs['question']  # 不把首轮坐标喂给独立复检。
    evidence = [json.loads(line) for line in path.with_name(path.name + '.verify_failures.jsonl').read_text().splitlines()]
    assert evidence[0]['answer'] == original
    assert evidence[0]['phase'] == 'limbs_locate'
    assert 'coordinate units' in evidence[0]['reason']
    assert len(evidence) == (1 if review_valid else 2)
    assert path.read_bytes() == before


@pytest.mark.parametrize('pose', ['坐在椅子上', '蹲在地上', '弯腰捡玩具'])
def test_mixed_posture_keeps_height_check_and_does_not_accept_unknown(pose):
    items, _, _ = AgnesImageProvider._build_verify_checklist(
        prompt=f'昭昭站立，灿灿{pose}。', expected_speakers=['昭昭', '灿灿'], content_style='daily_story',
    )
    assert 'height_can' in dict(items)
    assert AgnesImageProvider._evaluate_verify_response('项1: 否', ['height_can']) is False
    assert AgnesImageProvider._evaluate_verify_response('项1: 无法判断', ['height_can']) is None


@pytest.mark.parametrize("independent",["项1: 是","项1: 否",None])
def test_incomplete_main_qc_uses_independent_evidence_on_same_image(tmp_path,independent):
    provider=AgnesImageProvider()
    image=tmp_path/"same.png"
    PILImage.new("RGB",(32,32),"white").save(image)
    original=image.read_bytes()
    response=MagicMock(status_code=200,ok=True)
    response.json.return_value={"choices":[{"finish_reason":"stop","message":{"content":"项1: 无法判断"}}]}
    with (
        patch('app.services.segment.image.image_agnes.agnes_api_keys',return_value=[AgnesApiKey('primary','test')]),
        patch.object(provider,'_run_blocking_cancellable',side_effect=lambda fn:fn()),
        patch.object(provider,'_sleep_cancellable'),
        patch.object(AgnesImageProvider,'_build_verify_checklist',return_value=([('scene','场景')],'检查',None)),
        patch('app.services.segment.image.image_agnes.requests.post',return_value=response)as post,
        patch.object(provider,'_recheck_image',return_value=independent)as recheck,
    ):
        if independent is None:
            with pytest.raises(AgnesImageVerificationUnavailable):provider._verify_image('场景',image)
            assert post.call_count==recheck.call_count==3
        else:
            assert provider._verify_image('场景',image)is(independent=='项1: 是')
            assert post.call_count==recheck.call_count==1
    assert image.read_bytes()==original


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

def _replay_recheck(provider, tmp_path, ids, body):
    path = tmp_path / "recheck.png"
    if not path.exists():
        PILImage.new("RGB", (2, 2), "white").save(path)
    with (
        patch.object(provider, "_run_blocking_cancellable", side_effect=lambda fn: fn()),
        patch("app.services.segment.image.image_agnes.opencode_visual_review",
              return_value=json.dumps(body, ensure_ascii=False)) as model,
    ):
        reply = provider._recheck_image("检查", "data", ids, path)
    model.assert_called_once()
    return reply


def test_actual161_25_items_absent_mom_is_definite_failure(tmp_path):
    import copy
    provider = AgnesImageProvider()
    body = copy.deepcopy(_ACTUAL161_RECHECK)
    assert len(body["items"]) == len(_ACTUAL161_CHECK_IDS) == 25
    reply = _replay_recheck(provider, tmp_path, _ACTUAL161_CHECK_IDS, body)
    assert reply is not None
    assert provider._evaluate_verify_response(reply, _ACTUAL161_CHECK_IDS, cast_max=4) is False
    assert body == _ACTUAL161_RECHECK


@pytest.mark.parametrize("role", ["zhao", "can", "mom", "dad"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("unknown", [False, True])
def test_absent_role_hidden_clothes_context_survives_order_and_unknown(tmp_path, role, reverse, unknown):
    provider = AgnesImageProvider()
    pairs = [(role + "_count", 0),
             (role + "_clothes", {key: "hidden" for key in ("upper_color", "upper_style", "lower_color", "lower_style")})]
    if reverse:
        pairs.reverse()
    if unknown:
        pairs.insert(0, ("height_can", "无法判断"))
    ids = [cid for cid, _ in pairs]
    body = {"complete": True, "items": [
        {"number": i, "answer": answer, "evidence": "明确无该角色，因此衣服不可见" if cid != "height_can" else "景深不可比较"}
        for i, (cid, answer) in enumerate(pairs, 1)]}
    reply = _replay_recheck(provider, tmp_path, ids, body)
    assert reply is not None
    assert provider._evaluate_verify_response(reply, ids) is False


@pytest.mark.parametrize("mutation", [
    "present", "duplicate_people", "unknown_count", "no_count",
    "missing_item", "duplicate_number", "no_evidence", "missing_field",
    "garbage_enum", "extra_field", "incomplete", "garbage_unknown",
])
def test_absent_role_hidden_clothes_never_accepts_broken_protocol(tmp_path, mutation):
    provider = AgnesImageProvider()
    ids = ["mom_count", "mom_clothes", "height_can"]
    rows = [
        {"number": 1, "answer": 0, "evidence": "画面无妈妈"},
        {"number": 2, "answer": {key: "hidden" for key in ("upper_color", "upper_style", "lower_color", "lower_style")},
         "evidence": "缺妈妈，衣服不可见"},
        {"number": 3, "answer": "无法判断", "evidence": "景深无法比较"},
    ]
    body = {"complete": True, "items": rows}
    if mutation == "present": rows[0]["answer"] = 1
    elif mutation == "duplicate_people": rows[0]["answer"] = 2
    elif mutation == "unknown_count": rows[0]["answer"] = "看不清"
    elif mutation == "no_count":
        ids = ids[1:]; rows.pop(0)
        for i, row in enumerate(rows, 1): row["number"] = i
    elif mutation == "missing_item": rows.pop()
    elif mutation == "duplicate_number": rows[2]["number"] = 1
    elif mutation == "no_evidence": rows[1]["evidence"] = ""
    elif mutation == "missing_field": rows[1]["answer"].pop("upper_color")
    elif mutation == "garbage_enum": rows[1]["answer"]["upper_color"] = "invisible"
    elif mutation == "extra_field": rows[1]["answer"]["unverified"] = "hidden"
    elif mutation == "incomplete": body["complete"] = False
    else: rows[2]["answer"] = "否，不过看不清"
    assert _replay_recheck(provider, tmp_path, ids, body) is None
    evidence = tmp_path / "recheck.png.verify_failures.jsonl"
    records = [json.loads(line) for line in evidence.read_text().splitlines()]
    assert records[-1]["phase"] == "recheck"
    assert records[-1]["answer"] == json.dumps(body, ensure_ascii=False)


def test_unknown_does_not_hide_absence_but_bad_clothes_remains_unknown():
    hidden = json.dumps({key: "hidden" for key in ("upper_color", "upper_style", "lower_color", "lower_style")})
    ids = ["mom_clothes", "height_can", "mom_count"]
    assert AgnesImageProvider._evaluate_verify_response(
        f"项1: {hidden}\n项2: 无法判断\n项3: 0", ids) is False
    bad = json.dumps({"upper_color": "hidden"})
    assert AgnesImageProvider._evaluate_verify_response(
        f"项1: {bad}\n项2: 无法判断\n项3: 0", ids) is None
