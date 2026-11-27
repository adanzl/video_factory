"""H0b 多源逐字稿融合与质量评分。"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any

_OVERLAY_RES = (
    re.compile(r"近日"),
    re.compile(r"素材来源"),
    re.compile(r"应来自"),
    re.compile(r"陶泥|小猴子|bilibili", re.IGNORECASE),
)
_EMAIL_URL_RE = re.compile(
    r"@|[.](?:com|cn|net|org)\b|https?://|qq\.com",
    re.IGNORECASE,
)
_LATIN_NOISE_RE = re.compile(r"^[A-Za-z0-9._%+\-]{2,}$")

ASR_QUALITY_VERSION = "asr-language-v2"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_GARBLED_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9，。！？、；：\"\"''（）…\\s]")
_REPEAT_RE = re.compile(r"(.{2,8})\1{2,}")
# 描边字幕 mobile OCR 常见形近误字（背→育、来→米、什→竹 等）
_OCR_CONFUSION_CHARS = frozenset("育竹工姿卜适言诉取扇")


def normalize_transcript_line(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").strip())


def _transcript_lines(text: str) -> list[str]:
    return [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]


def _overlay_line_ratio(text: str) -> float:
    lines = _transcript_lines(text)
    if not lines:
        return 0.0
    bad = 0
    for ln in lines:
        if any(pat.search(ln) for pat in _OVERLAY_RES):
            bad += 1
        elif len(ln) > 36 and "：" not in ln:
            bad += 1
    return bad / len(lines)


def _noise_line_ratio(text: str) -> float:
    """邮箱/链接/纯拉丁噪声行占比（常见于无烧录字幕的水印误 OCR）。"""
    lines = _transcript_lines(text)
    if not lines:
        return 0.0
    bad = 0
    for ln in lines:
        if _EMAIL_URL_RE.search(ln) or _LATIN_NOISE_RE.fullmatch(ln):
            bad += 1
    return bad / len(lines)


def _near_variant_line_ratio(text: str) -> float:
    """近重复但未并成同一句的行占比。

    无稳定烧录字幕时，OCR 常对同一花字输出「逗乐介多/个多/谷多」
    一类变体簇；真字幕合并后该比例应很低。
    """
    lines = [normalize_transcript_line(ln) for ln in _transcript_lines(text)]
    lines = [ln for ln in lines if len(ln) >= 4]
    n = len(lines)
    if n < 4:
        return 0.0
    variant = 0
    for i, a in enumerate(lines):
        for j, b in enumerate(lines):
            if i == j:
                continue
            ratio = SequenceMatcher(None, a, b).ratio()
            if 0.5 <= ratio < 0.92:
                variant += 1
                break
    return variant / n


def _ocr_confusion_char_ratio(text: str) -> float:
    """形近误字占比；真对白里「育/竹/工米」类组合应极少。"""
    compact = normalize_transcript_line(text)
    cjk = _CJK_RE.findall(compact)
    if len(cjk) < 8:
        return 0.0
    bad = sum(1 for ch in cjk if ch in _OCR_CONFUSION_CHARS)
    return bad / len(cjk)


def score_transcript_text(
    text: str,
    *,
    title: str = "",
    duration_sec: float = 0.0,
    avg_confidence: float | None = None,
    source: str = "ocr",
) -> float:
    """机读质量分 0–1，用于 OCR / ASR 选主稿。"""
    raw = str(text or "").strip()
    compact = normalize_transcript_line(raw)
    if not compact:
        return 0.0

    total = len(compact)
    cjk_count = len(_CJK_RE.findall(compact))
    is_asr = source == "asr"
    cjk_ratio = (sum(ch.isalpha() for ch in compact) if is_asr else cjk_count) / total
    garbled_ratio = (sum(not (ch.isalnum() or unicodedata.category(ch).startswith("P")) for ch in compact)
                     if is_asr else len(_GARBLED_RE.findall(compact))) / total
    # 语音中的短词重复可能是孩子真实口吃；仅整句连续重复按 ASR 噪声扣分。
    spoken_lines = [normalize_transcript_line(line) for line in _transcript_lines(raw)]
    repeated_sentence = any(a == b == c for a, b, c in zip(spoken_lines, spoken_lines[1:], spoken_lines[2:]))
    repeat_penalty = 0.15 if (repeated_sentence if is_asr else _REPEAT_RE.search(compact)) else 0.0

    title_chars = [c for c in str(title or "") if _CJK_RE.match(c)]
    keyword_hits = sum(1 for c in set(title_chars) if c in compact)
    keyword_ratio = keyword_hits / max(len(set(title_chars)), 1)

    lines = _transcript_lines(raw)
    line_count = len(lines)
    duration_bonus = 0.0
    if duration_sec > 0:
        lines_per_min = line_count / max(duration_sec / 60.0, 0.1)
        if 4 <= lines_per_min <= 40:
            duration_bonus = 0.08

    conf_bonus = 0.0
    if avg_confidence is not None:
        conf_bonus = max(0.0, min(float(avg_confidence), 1.0)) * 0.15

    # OCR 水印、纯拉丁词、形近字和跨帧变体规则不能用于语音识别结果。
    overlay_penalty = 0.0 if is_asr else _overlay_line_ratio(raw) * 0.25
    noise_penalty = (sum(bool(_EMAIL_URL_RE.search(ln)) for ln in lines) / len(lines) if is_asr
                     else _noise_line_ratio(raw)) * 0.45
    variant_ratio = 0.0 if is_asr else _near_variant_line_ratio(raw)
    # 变体簇 ≥35%：典型无字幕误 OCR，重罚到跳过 ASR 阈值以下
    variant_penalty = 0.0
    if variant_ratio >= 0.35:
        variant_penalty = 0.25 + min(variant_ratio, 1.0) * 0.35
    elif variant_ratio >= 0.2:
        variant_penalty = variant_ratio * 0.35
    if avg_confidence is not None:
        # 反复追问也是近似句；高置信字幕不应被当作低置信 OCR 抖动变体重罚。
        # 保留其他噪声、形近字检测，质量分本身不用于放行交叉验证。
        variant_penalty *= max(0.1, min(1.0, (1.0 - float(avg_confidence)) / 0.1))

    confusion_ratio = 0.0 if is_asr else _ocr_confusion_char_ratio(raw)
    confusion_penalty = 0.0
    if confusion_ratio >= 0.12:
        confusion_penalty = 0.18 + min(confusion_ratio, 0.35) * 0.55
    elif confusion_ratio >= 0.06:
        confusion_penalty = confusion_ratio * 0.65

    score = (
        0.45 * cjk_ratio
        + 0.20 * keyword_ratio
        + 0.12 * min(line_count / 8.0, 1.0)
        + duration_bonus
        + conf_bonus
        - garbled_ratio * 0.35
        - repeat_penalty
        - overlay_penalty
        - noise_penalty
        - variant_penalty
        - confusion_penalty
    )
    return max(0.0, min(round(score, 4), 1.0))


def texts_similar(a: str, b: str, *, threshold: float = 0.92) -> bool:
    na = normalize_transcript_line(a)
    nb = normalize_transcript_line(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= threshold


def cross_check_transcripts(
    primary: dict[str, Any] | None,
    secondary: dict[str, Any] | None,
    *,
    min_agreement: float = 0.55,
) -> dict[str, Any]:
    """两路转写交叉验证：OCR 与 ASR 是否描述同一段对白。

    为什么需要它：单路转写无法发现自己错在哪里。烧录字幕走 OCR 时会出现
    **系统性形近误认**（实测 #138：找←我、定←你、暴踩←暴躁、游←有），
    整段读起来「像话」但每个关键词都错；这类稿子拿去抽 seed，会把乱码
    当成台词写进对白，下游怎么修稿都救不回来。

    两路互相印证才能发现：OCR 与 ASR 各自独立出错的方向不同，
    若一致度很低，需要修复转写，不能据此认定原素材不合格。
    统一全半角并忽略标点、空白；保留文字差异和原始证据。
    禁用长文本高频字符过滤，避免中文常用字被当成噪声。
    """
    a_text = str((primary or {}).get("text") or "").strip()
    b_text = str((secondary or {}).get("text") or "").strip()
    if not a_text or not b_text:
        # 只有一路可用：无从交叉验证，标记为未验证（不等于失败）。
        return {
            "available": False,
            "agreement": None,
            "passed": None,
            "a_source": (primary or {}).get("source"),
            "b_source": (secondary or {}).get("source"),
        }
    def comparable(text: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())

    na = comparable(a_text)
    nb = comparable(b_text)
    if not na or not nb:
        return {
            "available": False,
            "agreement": None,
            "passed": None,
            "a_source": (primary or {}).get("source"),
            "b_source": (secondary or {}).get("source"),
        }
    # difflib 的匹配方向可能影响结果；取较低分，避免交换来源就被放行。
    ratio = min(SequenceMatcher(None, na, nb, autojunk=False).ratio(),
                SequenceMatcher(None, nb, na, autojunk=False).ratio())
    return {
        "available": True,
        "agreement": round(ratio, 4),
        "passed": ratio >= float(min_agreement),
        "min_agreement": float(min_agreement),
        "a_source": (primary or {}).get("source"),
        "b_source": (secondary or {}).get("source"),
        "a_chars": len(na),
        "b_chars": len(nb),
        "method": "normalized_symmetric_sequence_v2",
    }


def pick_transcript_candidate(
    candidates: list[dict[str, Any]],
    *,
    title: str = "",
    duration_sec: float = 0.0,
    min_quality: float = 0.35,
) -> dict[str, Any]:
    """在 OCR / ASR 等候选中选主稿。"""
    scored: list[dict[str, Any]] = []
    for row in candidates:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        quality = score_transcript_text(
            text,
            title=title,
            duration_sec=duration_sec,
            avg_confidence=row.get("avg_confidence"),
            source=str(row.get("source") or "ocr"),
        )
        scored.append({**row, "quality_score": quality})

    if not scored:
        raise RuntimeError("no transcript candidate produced text")

    priority = {"ocr": 3, "cc": 3, "asr": 1}
    scored.sort(
        key=lambda r: (
            r.get("quality_score", 0.0),
            priority.get(str(r.get("source") or ""), 0),
        ),
        reverse=True,
    )
    best = scored[0]
    if float(best.get("quality_score") or 0.0) < min_quality:
        # 仍返回最高分，但打 warn 标记
        best = {**best, "quality_warn": True}
    return best
