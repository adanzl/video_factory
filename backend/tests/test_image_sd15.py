from unittest.mock import patch

from app.services.segment.image.image_sd15 import (
    _stitch_horizontal,
)


def test_stitch_horizontal():
    from PIL import Image
    import io

    left = Image.new("RGB", (320, 360), color=(255, 0, 0))
    right = Image.new("RGB", (320, 360), color=(0, 0, 255))
    left_buf = io.BytesIO()
    right_buf = io.BytesIO()
    left.save(left_buf, format="PNG")
    right.save(right_buf, format="PNG")
    stitched = _stitch_horizontal(left_buf.getvalue(), right_buf.getvalue())
    out = Image.open(io.BytesIO(stitched))
    assert out.size == (640, 360)
    assert out.getpixel((0, 0)) == (255, 0, 0)
    assert out.getpixel((400, 0)) == (0, 0, 255)


def test_generate_single_uses_job_size(monkeypatch, tmp_path):
    from app.services.segment.image.image_sd15 import Sd15ImageProvider

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("MOCK_MODE", raising=False)

    from app.config import config

    monkeypatch.setattr(config, "deepseek_api_key", "test-key", raising=False)
    monkeypatch.setattr(config, "mock_mode", False, raising=False)
    monkeypatch.setattr(config, "sd_api_url", "http://127.0.0.1:9101", raising=False)

    captured: dict = {}

    def fake_post(url, json=None, timeout=None):
        if url.endswith("/sdapi/v1/options"):
            captured.setdefault("checkpoints", []).append(json.get("sd_model_checkpoint"))  # type: ignore[union-attr]
            class Resp:  # type: ignore[assignment]
                def raise_for_status(self):
                    return None

            return Resp()
        if url.endswith("/sdapi/v1/txt2img"):
            captured.setdefault("payloads", []).append(json)
            class Resp:  # type: ignore[assignment]
                def raise_for_status(self):
                    return None

                def json(self):
                    import base64

                    return {"images": [base64.b64encode(b"png").decode()]}

            return Resp()
        class Resp:  # type: ignore[assignment]
            def raise_for_status(self):
                return None

        return Resp()

    with patch(
        "app.services.segment.image.image_sd15.llm_mgr.prepare_sd15_image_prompt",
        return_value={
            "layout": "single",
            "prompt_en": "cell diagram",
            "business": "science",
            "lora": "Textbook_Line_Art",
        },
    ), patch("app.services.segment.image.image_sd15.requests.post", side_effect=fake_post):
        provider = Sd15ImageProvider()
        out = tmp_path / "seg.png"
        provider.generate("细胞结构示意图", out, size="360*640")

    payload = captured["payloads"][0]
    assert payload["width"] == 360
    assert payload["height"] == 640
    assert captured["checkpoints"][0] == "Deliberate_v6_SFW.safetensors"
    assert "white background, line art" in payload["prompt"]
    assert payload["steps"] == 25
    assert out.exists()


def test_generate_split_stitches_panels_vertical(monkeypatch, tmp_path):
    from app.services.segment.image.image_sd15 import Sd15ImageProvider

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("MOCK_MODE", raising=False)

    from app.config import config

    monkeypatch.setattr(config, "deepseek_api_key", "test-key", raising=False)
    monkeypatch.setattr(config, "mock_mode", False, raising=False)
    monkeypatch.setattr(config, "sd_api_url", "http://127.0.0.1:9101", raising=False)

    captured: dict = {}

    def fake_post(url, json=None, timeout=None):
        if url.endswith("/sdapi/v1/options"):
            captured.setdefault("checkpoints", []).append(json.get("sd_model_checkpoint"))  # type: ignore[union-attr]
            class Resp:  # type: ignore[assignment]
                def raise_for_status(self):
                    return None

            return Resp()
        if url.endswith("/sdapi/v1/txt2img"):
            captured.setdefault("payloads", []).append(json)
            from PIL import Image
            import base64
            import io

            height = json["height"]  # type: ignore[index,union-attr]
            color = (255, 0, 0) if height == 320 and len(captured["payloads"]) == 1 else (0, 0, 255)
            img = Image.new("RGB", (json["width"], height), color=color)  # type: ignore[index,union-attr]
            buf = io.BytesIO()
            img.save(buf, format="PNG")

            class Resp:  # type: ignore[assignment]
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"images": [base64.b64encode(buf.getvalue()).decode()]}

            return Resp()
        class Resp:  # type: ignore[assignment]
            def raise_for_status(self):
                return None

        return Resp()

    with patch(
        "app.services.segment.image.image_sd15.llm_mgr.prepare_sd15_image_prompt",
        return_value={
            "layout": "split",
            "left_en": "wet cloth fiber mesh, CO molecules",
            "right_en": "lung alveoli, blood cells",
            "business": "science",
            "lora": "Simple_Diagram",
        },
    ), patch("app.services.segment.image.image_sd15.requests.post", side_effect=fake_post):
        provider = Sd15ImageProvider()
        out = tmp_path / "seg.png"
        provider.generate("上方湿布下方肺泡，上下对比", out, size="360*640")

    assert len(captured["payloads"]) == 2
    # max_dim < 512 时会上采样到 512 短边比例（360/2=180 → 455）
    assert captured["payloads"][0]["height"] == 455
    assert captured["payloads"][1]["height"] == 455
    assert out.exists()

    from PIL import Image

    stitched = Image.open(out)
    assert stitched.size == (360, 640)
