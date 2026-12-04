from app.services.segment.image.image_sd15 import (
    normalize_sd15_prompt_en,
    parse_sd15_prompt_payload,
    weight_for_lora,
)


def test_parse_sd15_prompt_payload_rejects_invalid_lora():
    raw = {
        "prompt_en": "test scene",
        "business": "science",
        "lora": "Not_A_Real_Lora",
    }
    try:
        parse_sd15_prompt_payload(raw)
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "invalid lora" in str(exc)


def test_weight_for_lora():
    assert weight_for_lora("Food_Photo") == 0.6
    assert weight_for_lora("Simple_Diagram") == 0.65
    assert weight_for_lora("Science_DNA_Style") == 0.7


def test_normalize_sd15_prompt_en_truncates_long_prompt():
    parts = [f"detail clause number {index} with extra descriptive words" for index in range(30)]
    raw = ", ".join(parts)
    cleaned = normalize_sd15_prompt_en(
        raw,
        business="science",
        lora="Simple_Diagram",
    )
    assert _word_count(cleaned) <= 55


def _word_count(text: str) -> int:
    import re

    return len(re.findall(r"[A-Za-z0-9']+", text))
