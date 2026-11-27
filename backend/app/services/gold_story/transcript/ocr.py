"""H0b 烧录字幕 OCR：完整字框识别，按字幕带、排布和运动证据筛选。"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.config import Config
from . import merge as gs_merge
from . import detect as gs_detect
from .detect import (
    SubtitleRegion,
    detect_burned_subtitles,
    detect_subtitle_region_from_images,
    ensure_ocr_readable_region,
    fallback_subtitle_region,
    probe_duration,
)
from app.utils.async_util import run_subprocess_cmd, wait_futures_hub

logger = logging.getLogger(__name__)

_OCR_CONFIG_NAME = "rapidocr_gold_story.yaml"
# ocr.py → transcript → gold_story → services → app → backend
_BACKEND_DIR = Path(__file__).resolve().parents[4]
_OCR_SUBPROCESS_TIMEOUT_SEC = 600.0

_worker_engine = None
_worker_config_path: str | None = None
_worker_model_root: str | None = None
_worker_preprocess_min_h: int = 72


@dataclass(frozen=True, slots=True)
class OcrFrame:
    timestamp_sec: float
    image_path: Path


def ocr_config_path(config: Config | None = None) -> Path:
    _ = config
    return Path(__file__).with_name(_OCR_CONFIG_NAME)


def ocr_models_ready(config: Config) -> bool:
    model_dir = config.ocr_model_dir
    if not model_dir.is_dir():
        return False
    return (
        (model_dir / "ch_PP-OCRv4_det_mobile.onnx").is_file()
        and (model_dir / "ch_PP-OCRv4_rec_mobile.onnx").is_file()
    )


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg is required but was not found on PATH")
    return path


def _init_ocr_worker(
    config_path: str,
    model_root_dir: str,
    preprocess_min_h: int = 72,
) -> None:
    global _worker_engine, _worker_config_path, _worker_model_root, _worker_preprocess_min_h
    _worker_config_path = config_path
    _worker_model_root = model_root_dir
    _worker_preprocess_min_h = max(int(preprocess_min_h), 32)
    from rapidocr import RapidOCR  # type: ignore[import-not-found,unused-ignore]

    _worker_engine = RapidOCR(
        config_path=config_path,
        params={"Global.model_root_dir": model_root_dir},
    )


def _box_height(box: Any) -> float:
    points = np.asarray(box, dtype=float)
    # RapidOCR 四点按左上、右上、右下、左下排列。外接框的高度会把
    # 整行文字的倾斜量当成字号，从而误删同帧正常字号的另一行对白。
    return float((np.linalg.norm(points[3] - points[0])
                  + np.linalg.norm(points[2] - points[1])) / 2)


def _box_white_bg_ratio(
    image: Any,
    box: Any,
    *,
    pad: int = 4,
    white_threshold: int = 140,
) -> float:
    """框周亮底占比（特征，不作业务门控）。"""
    xs = [int(point[0]) for point in box]
    ys = [int(point[1]) for point in box]
    x0, x1 = max(0, min(xs)), min(image.shape[1] - 1, max(xs))
    y0, y1 = max(0, min(ys)), min(image.shape[0] - 1, max(ys))
    cy0 = max(0, y0 - pad)
    cy1 = min(image.shape[0], y1 + 1 + pad)
    cx0 = max(0, x0 - pad)
    cx1 = min(image.shape[1], x1 + 1 + pad)
    patch = image[cy0:cy1, cx0:cx1]
    if patch.size == 0:
        return 0.0
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    return float((gray > white_threshold).mean())


def _box_ink_color_key(image: Any, box: Any) -> str:
    """粗粒度字色：white / yellow / black / other（笔画亮部主色）。"""
    xs = [int(point[0]) for point in box]
    ys = [int(point[1]) for point in box]
    x0, x1 = max(0, min(xs)), min(image.shape[1] - 1, max(xs))
    y0, y1 = max(0, min(ys)), min(image.shape[0] - 1, max(ys))
    if x1 <= x0 or y1 <= y0:
        return "other"
    patch = image[y0 : y1 + 1, x0 : x1 + 1]
    if patch.size == 0:
        return "other"
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    # 亮笔画（白/黄描边字）；若整体偏暗则看暗笔画（黑字）
    bright_thr = float(np.percentile(gray, 80))
    bright = gray >= max(bright_thr, 140)
    if float(bright.mean()) >= 0.03:
        h = hsv[:, :, 0][bright]
        s = hsv[:, :, 1][bright]
        v = hsv[:, :, 2][bright]
    else:
        dark = gray <= min(float(np.percentile(gray, 25)), 90)
        if float(dark.mean()) < 0.03:
            return "other"
        h = hsv[:, :, 0][dark]
        s = hsv[:, :, 1][dark]
        v = hsv[:, :, 2][dark]
        if float(np.median(v)) <= 90:
            return "black"
        return "other"

    med_h = float(np.median(h))
    med_s = float(np.median(s))
    med_v = float(np.median(v))
    if med_v < 90:
        return "black"
    if med_s >= 50 and 12 <= med_h <= 45:
        return "yellow"
    if med_v >= 150 and med_s <= 90:
        return "white"
    return "other"


def infer_majority_ink_color(
    hits: list[dict[str, Any]],
) -> str:
    """全片字数加权，多数派字色 = 对白颜色。"""
    weights: dict[str, int] = {}
    for hit in hits:
        text = str(hit.get("text") or "").strip()
        if not text:
            continue
        key = str(hit.get("color_key") or "other")
        weights[key] = weights.get(key, 0) + max(len(text), 1)
    if not weights:
        return "white"
    return max(weights.items(), key=lambda kv: kv[1])[0]


def filter_hits_by_majority_color(
    hits: list[dict[str, Any]],
    *,
    color_key: str,
) -> list[dict[str, Any]]:
    return [
        hit
        for hit in hits
        if str(hit.get("color_key") or "other") == str(color_key)
    ]


def _preprocess_subtitle_crop(
    image: Any,
    *,
    min_height_px: int = 72,
) -> Any:
    """薄裁切 + 描边字：放大并轻度锐化，提升 mobile OCR 可读性。"""
    if image is None or getattr(image, "size", 0) == 0:
        return image
    h, w = image.shape[:2]
    out = image
    target = max(int(min_height_px), 1)
    if h < target:
        scale = target / max(h, 1)
        new_w = max(int(w * scale), w)
        new_h = max(int(h * scale), target)
        out = cv2.resize(out, (new_w, new_h), interpolation=cv2.INTER_CUBIC)
    blurred = cv2.GaussianBlur(out, (0, 0), 1.0)
    return cv2.addWeighted(out, 1.35, blurred, -0.35, 0)


def filter_repeat_watermark_hits(
    hits: list[dict[str, Any]],
    *,
    min_repeat: int = 4,
) -> list[dict[str, Any]]:
    """兼容旧入口：文字内容、重复次数均不能独立证明是水印。"""
    return [hit for hit in hits if str(hit.get("text") or "").strip()]


def infer_video_subtitle_fill_style(
    hits: list[dict[str, Any]],
    *,
    bubble_min: float = 0.42,
) -> str:
    """兼容旧名：由多数派字色映射粗风格（调试用）。"""
    key = infer_majority_ink_color(hits)
    if key == "black":
        # 黑字多见于白底气泡
        lit = sum(
            max(len(str(h.get("text") or "")), 1)
            for h in hits
            if str(h.get("color_key")) == "black"
            and float(h.get("white_bg") or 0) >= float(bubble_min)
        )
        return "bubble" if lit > 0 else "stroke"
    return "stroke"


def compose_frame_text(
    txts: tuple[str, ...] | list[str],
    scores: tuple[float, ...] | list[float],
    boxes: Any,
    *,
    crop_h: float = 0.0,
    min_height_ratio: float = 0.65,
    min_dialogue_box_px: float = 22.0,
) -> tuple[str, float]:
    """单帧多块 OCR：去掉小字号说明，保留文字块边界。

    注：生产路径先在片级按完整字框与字幕排布筛选，不按颜色筛选。
    """
    _ = crop_h
    box_list = list(boxes) if boxes is not None else []
    items: list[tuple[str, float, float]] = []
    for idx, txt in enumerate(txts):
        line = str(txt or "").strip()
        if not line:
            continue
        score = float(scores[idx] if idx < len(scores) else 0.0)
        box_h = _box_height(box_list[idx]) if idx < len(box_list) else 0.0
        items.append((line, score, box_h))

    if not items:
        return "", 0.0

    if len(items) == 1:
        line, score, box_h = items[0]
        if box_h > 0 and box_h < min_dialogue_box_px:
            return "", 0.0
        return line, score

    heights = [box_h for _, _, box_h in items if box_h > 0]
    frame_max_h = max(heights) if heights else 0.0
    threshold = frame_max_h * min_height_ratio if frame_max_h > 0 else 0.0

    kept: list[tuple[str, float]] = []
    for line, score, box_h in items:
        if threshold > 0 and box_h > 0 and box_h < threshold:
            continue
        kept.append((line, score))

    if not kept:
        return "", 0.0

    text = "\n".join(line for line, _ in kept)
    confidence = sum(score for _, score in kept) / len(kept)
    return text, confidence


def _ocr_single_frame(args: tuple[float, str], *, search_top_ratio: float = 0.0) -> dict[str, Any]:
    """单帧 OCR：只产出候选 hit（含 white_bg），不做片级颜色过滤。"""
    global _worker_engine
    if _worker_engine is None:
        if not _worker_config_path or not _worker_model_root:
            raise RuntimeError("OCR worker not initialized")
        _init_ocr_worker(_worker_config_path, _worker_model_root)

    timestamp_sec, image_path = args
    image = cv2.imread(str(image_path))
    if image is not None:
        proc = _preprocess_subtitle_crop(
            image,
            min_height_px=_worker_preprocess_min_h,
        )
        cv2.imwrite(str(image_path), proc)

    result = _worker_engine(str(image_path), use_cls=False)  # type: ignore[operator]
    empty = {
        "timestamp_sec": timestamp_sec,
        "image_path": image_path,
        "frame_width": int(proc.shape[1]) if image is not None else 0,
        "frame_height": int(proc.shape[0]) if image is not None else 0,
        "hits": [],
        "text": "",
        "confidence": 0.0,
        "lines": [],
    }
    txts = getattr(result, "txts", None)
    if result is None or not txts:
        return empty

    image = cv2.imread(str(image_path))

    txt_list = list(txts)
    scores = list(getattr(result, "scores", None) or ())
    boxes_raw = getattr(result, "boxes", None)
    boxes = list(boxes_raw) if boxes_raw is not None else []
    hits: list[dict[str, Any]] = []
    for idx, txt in enumerate(txt_list):
        text = str(txt or "").strip()
        if not text:
            continue
        box = boxes[idx] if idx < len(boxes) else None
        # 先识别完整字形，再按搜索带筛选，避免跨边界的斜字幕被截断。
        if search_top_ratio > 0.0:
            if image is None or box is None:
                continue
            if float(np.max(np.asarray(box)[:, 1])) <= image.shape[0] * search_top_ratio:
                continue
        white_bg = 0.0
        box_h = 0.0
        color_key = "other"
        if box is not None:
            box_h = _box_height(box)
            if image is not None:
                white_bg = _box_white_bg_ratio(image, box)
                color_key = _box_ink_color_key(image, box)
        hits.append(
            {
                "text": text,
                "score": float(scores[idx] if idx < len(scores) else 0.0),
                "white_bg": float(white_bg),
                "color_key": color_key,
                "box_h": float(box_h),
                "box": np.asarray(box, dtype=float).tolist() if box is not None else None,
            }
        )
    return {
        "timestamp_sec": timestamp_sec,
        "hits": hits,
        "text": "",
        "confidence": 0.0,
        "lines": [],
        "image_path": image_path,
        "frame_width": int(image.shape[1]) if image is not None else 0,
        "frame_height": int(image.shape[0]) if image is not None else 0,
    }


def _moving_text_keys(observations: list[dict[str, Any]]) -> set[tuple[int, int]]:
    """近似同文沿画面连续移动的几何证据；不以静止/重复本身删字。

    相似度只用于关联运动轨迹，原文、数字和标点均不改写或合并。
    同帧多角色说相同文字时不猜测关联，避免把两条字幕当物体运动。
    """
    families: list[list[dict[str, Any]]] = []
    for obs in observations:
        for family in families:
            if SequenceMatcher(None, obs["text"], family[0]["text"], autojunk=False).ratio() >= .8:
                family.append(obs)
                break
        else:
            families.append([obs])
    moving: set[tuple[int, int]] = set()
    for family in families:
        if len({obs["key"][0] for obs in family}) != len(family):
            continue
        for first, middle, last in zip(family, family[1:], family[2:]):
            if last["key"][0] - first["key"][0] > 4:
                continue
            scale = np.array([max(o["x_tol"] for o in (first, middle, last)),
                              max(o["h"] for o in (first, middle, last))])
            a = np.array([middle["x"] - first["x"], middle["y"] - first["y"]]) / scale
            b = np.array([last["x"] - middle["x"], last["y"] - middle["y"]]) / scale
            if (min(np.linalg.norm(a), np.linalg.norm(b)) >= .5
                    and np.linalg.norm(a + b) >= 2 and float(a @ b) > 0):
                moving.update(obs["key"] for obs in (first, middle, last))
    return moving


def _text_replacement_count(layout: list[dict[str, Any]]) -> int:
    """OCR 近似变体不算新的字幕替换证据；不改变入选排布内的原文。"""
    representatives: list[str] = []
    for obs in layout:
        text = str(obs["text"])
        if not any(SequenceMatcher(None, text, other, autojunk=False).ratio() >= .8
                   for other in representatives):
            representatives.append(text)
    return len(representatives)


def _select_subtitle_hits(
    rows: list[dict[str, Any]],
    region: SubtitleRegion,
    *,
    min_dialogue_box_px: float,
    min_height_ratio: float,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """字幕带是位置证据，不是裁切区；再按跨帧固定排布隔离同带装饰。

    一个排布允许字数、颜色和完整文字改变，但中心、字号、倾角应稳定。
    静止对白可属于变化排布，也可作为带内同字号的居中伴行保留。
    只有静止文字时仍保留带内居中排布，不能把“静止”等同于水印。
    """
    # 每个排布存首个观测作为锚点，避免跟随物体逐帧漂移。
    layouts: list[list[dict[str, Any]]] = []
    for row_idx, row in enumerate(rows):
        frame_h = float(row.get("frame_height") or 0)
        frame_w = float(row.get("frame_width") or 0)
        if frame_h <= 0 or frame_w <= 0:
            continue
        for hit_idx, hit in enumerate(row.get("hits") or []):
            if not str(hit.get("text") or "").strip() or hit.get("box") is None:
                continue
            box = np.asarray(hit["box"], dtype=np.float32)
            if box.shape != (4, 2) or not np.isfinite(box).all():
                continue
            font_h = _box_height(box)
            if font_h < min_dialogue_box_px:
                continue
            center = box.mean(axis=0)
            baseline = (box[1] - box[0] + box[2] - box[3]) / 2
            angle = float(np.degrees(np.arctan2(baseline[1], baseline[0])))
            band = np.array([[0, region.y_ratio * frame_h],
                             [frame_w, region.y_ratio * frame_h],
                             [frame_w, (region.y_ratio + region.h_ratio) * frame_h],
                             [0, (region.y_ratio + region.h_ratio) * frame_h]], dtype=np.float32)
            area = abs(float(cv2.contourArea(box)))
            if area <= 0:
                continue
            overlap, _ = cv2.intersectConvexConvex(box, band)
            obs = {"key": (row_idx, hit_idx), "text": str(hit["text"]),
                   "x": float(center[0]) / frame_w, "y": float(center[1]) / frame_h,
                   "h": font_h / frame_h, "x_tol": max(0.025, font_h / frame_w),
                   "angle": angle, "in_band": area > 0 and overlap / area >= 0.25,
                   "interior": float(box[:, 0].min()) < frame_w * 0.8
                               and float(box[:, 0].max()) > frame_w * 0.2}
            for layout in layouts:
                ref = layout[0]
                if (layout[-1]["key"][0] != row_idx
                        and abs(obs["x"] - ref["x"]) <= max(obs["x_tol"], ref["x_tol"])
                        and abs(obs["y"] - ref["y"]) <= 0.6 * max(obs["h"], ref["h"])
                        and min(obs["h"], ref["h"]) >= min_height_ratio * max(obs["h"], ref["h"])
                        and abs(obs["angle"] - ref["angle"]) <= 12):
                    layout.append(obs)
                    break
            else:
                layouts.append([obs])

    observations = sorted([obs for layout in layouts for obs in layout], key=lambda obs: obs["key"])
    moving = _moving_text_keys(observations)
    layouts = [[obs for obs in layout if obs["key"] not in moving] for layout in layouts]
    layouts = [layout for layout in layouts if layout]

    # 多个角色/多行各有自己的排布，绝不只选全片“多数派”。带外恢复
    # 需要更多替换观测，以免单帧包装或边角标签扩张字幕范围。
    changing = [layout for layout in layouts
                if _text_replacement_count(layout) >= 2
                and any(obs["interior"] for obs in layout)
                and (any(obs["in_band"] for obs in layout)
                     or _text_replacement_count(layout) >= 3)]
    changing_rows = {obs["key"][0] for layout in changing for obs in layout}
    selected: set[tuple[int, int]] = set()
    for layout in layouts:
        ref = layout[0]
        is_changing = any(layout is candidate for candidate in changing)
        companion = (not changing or any(
            abs(ref["y"] - other[0]["y"]) <= 2 * max(ref["h"], other[0]["h"])
            and min(ref["h"], other[0]["h"]) >= min_height_ratio * max(ref["h"], other[0]["h"])
            and abs(ref["angle"] - other[0]["angle"]) <= 12
            for other in changing))
        if is_changing:
            selected.update(obs["key"] for obs in layout)
        elif ref["interior"]:
            selected.update(obs["key"] for obs in layout if obs["in_band"]
                            and (companion or obs["key"][0] not in changing_rows))
    # 带外孤立/近似更正尚不足以证明是对白，也不足以证明是杂字。
    # 保留待核实证据，不能把过滤结果宣称为全片完整转写。
    ambiguous = {obs["key"] for layout in layouts for obs in layout
                 if obs["key"] not in selected and obs["interior"]}
    # 运动也可能来自动画字幕，几何证据只能降为待核实，不能据此删事实。
    ambiguous.update(obs["key"] for obs in observations if obs["key"] in moving and obs["interior"])
    return selected, ambiguous


def materialize_ocr_rows(
    raw_rows: list[dict[str, Any]],
    *,
    color_key: str,
    min_height_ratio: float,
    min_dialogue_box_px: float,
    subtitle_region: SubtitleRegion | None = None,
) -> list[dict[str, Any]]:
    """保留字幕带内各色对白；水印、字号过滤后压成 merge 可用行。

    color_key 保留调用兼容与诊断用途，不作为删字依据。
    """
    raw_rows = sorted(raw_rows, key=lambda row: float(row.get("timestamp_sec") or 0.0))
    selected, ambiguous = (_select_subtitle_hits(
        raw_rows, subtitle_region, min_dialogue_box_px=min_dialogue_box_px,
        min_height_ratio=min_height_ratio,
    ) if subtitle_region is not None else (None, set()))
    out: list[dict[str, Any]] = []
    for row_idx, row in enumerate(raw_rows):
        raw_hits = list(row.get("hits") or [])
        hits = [hit for hit_idx, hit in enumerate(raw_hits)
                if (selected is None or (row_idx, hit_idx) in selected)
                and str(hit.get("text") or "").strip()]
        if selected is not None:
            # 通过几何筛选的角色行不能再因同帧另一行字号较大而被删除。
            text = "\n".join(str(hit["text"]) for hit in hits)
            confidence = sum(float(hit["score"]) for hit in hits) / len(hits) if hits else 0.0
            out.append({**row, "text": text, "confidence": confidence,
                        "lines": text.splitlines(), "hits": raw_hits, "selected_hits": hits,
                        "ambiguous_hits": [hit for hit_idx, hit in enumerate(raw_hits)
                                           if (row_idx, hit_idx) in ambiguous]})
            continue
        if not hits:
            out.append(
                {
                    "timestamp_sec": row.get("timestamp_sec"),
                    "text": "",
                    "confidence": 0.0,
                    "lines": [],
                }
            )
            continue
        txt_list = [str(h["text"]) for h in hits]
        scores = [float(h["score"]) for h in hits]
        boxes = [
            [
                [0.0, 0.0],
                [10.0, 0.0],
                [10.0, float(h["box_h"])],
                [0.0, float(h["box_h"])],
            ]
            for h in hits
        ]
        text, confidence = compose_frame_text(
            txt_list,
            scores,
            boxes,
            min_height_ratio=min_height_ratio,
            min_dialogue_box_px=min_dialogue_box_px,
        )
        out.append(
            {
                "timestamp_sec": row.get("timestamp_sec"),
                "text": text,
                "confidence": confidence,
                "lines": text.splitlines() if text else [],
                "hits": hits,
            }
        )
    return out


def extract_subtitle_frames(
    video_path: Path,
    *,
    output_dir: Path,
    fps: float = 2.0,
    region: SubtitleRegion | None = None,
    crop_bottom_ratio: float = 0.10,
    config: Config | None = None,
) -> list[OcrFrame]:
    """ffmpeg 抽帧一次。OCR 主路径传底部搜索带 ratio，不定最终字幕带。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("frame_*.jpg"):
        old.unlink(missing_ok=True)

    cfg = config or Config()
    if region is not None:
        max_h = float(cfg.gold_story_ocr_region_max_h_ratio)
        vf = f"fps={fps},{region.crop_vf_expr(max_h_ratio=max_h)}"
    else:
        crop_y = 1.0 - crop_bottom_ratio
        vf = f"fps={fps},crop=iw:ih*{crop_bottom_ratio}:0:ih*{crop_y}"
    pattern = output_dir / "frame_%06d.jpg"
    cmd = [
        _ffmpeg(),
        "-y",
        "-i",
        str(video_path),
        "-vf",
        vf,
        str(pattern),
    ]
    run_subprocess_cmd(cmd, check=True)

    frames: list[OcrFrame] = []
    for idx, image_path in enumerate(sorted(output_dir.glob("frame_*.jpg")), start=1):
        ts = (idx - 1) / max(fps, 0.1)
        frames.append(OcrFrame(timestamp_sec=ts, image_path=image_path))
    return frames


def crop_search_band_frames_to_region(
    frames: list[OcrFrame],
    region: SubtitleRegion,
    *,
    search_band_top_ratio: float,
    config: Config | None = None,
) -> list[OcrFrame]:
    """将搜索带帧就地裁成定带结果（不再二次 ffmpeg）。"""
    if not frames:
        return []
    cfg = config or Config()

    band_top = max(0.0, min(float(search_band_top_ratio), 0.98))
    search_ratio = max(1.0 - band_top, 0.05)
    ocr_floor = float(cfg.gold_story_ocr_region_ocr_floor_h_ratio)
    clamped = ensure_ocr_readable_region(
        region,
        min_h_ratio=ocr_floor,
        max_h_ratio=float(cfg.gold_story_ocr_region_max_h_ratio),
    )
    local_y = (float(clamped.y_ratio) - band_top) / search_ratio
    local_h = float(clamped.h_ratio) / search_ratio
    local_y = max(0.0, min(local_y, 0.98))
    local_min_h = max(ocr_floor / search_ratio, 0.04)
    local_h = max(local_min_h, min(local_h, 1.0 - local_y))

    kept: list[OcrFrame] = []
    for frame in frames:
        img = cv2.imread(str(frame.image_path))
        if img is None:
            continue
        h = int(img.shape[0])
        y0 = int(round(h * local_y))
        y1 = int(round(h * (local_y + local_h)))
        y0 = max(0, min(y0, h - 1))
        y1 = max(y0 + 1, min(y1, h))
        crop = img[y0:y1, :]
        if crop.size == 0:
            continue
        cv2.imwrite(str(frame.image_path), crop)
        kept.append(frame)
    return kept


def _frame_digest(image_path: Path) -> bytes | None:
    image = cv2.imread(str(image_path))
    if image is None:
        return None
    # 感知哈希会把一个字、数字或否定的变化压掉，只合并像素完全相同的帧。
    return hashlib.sha256(str(image.shape).encode() + image.tobytes()).digest()


def _subsample_uniform(frames: list[OcrFrame], max_frames: int) -> list[OcrFrame]:
    if len(frames) <= max_frames:
        return frames
    cap = max(2, int(max_frames))
    last_idx = len(frames) - 1
    picked: list[OcrFrame] = []
    seen: set[int] = set()
    for slot in range(cap):
        idx = round(slot * last_idx / (cap - 1))
        if idx in seen:
            continue
        seen.add(idx)
        picked.append(frames[idx])
    return picked


def dedupe_frames(
    frames: list[OcrFrame],
    *,
    max_frames: int = 0,
) -> list[OcrFrame]:
    """字幕静止时合并相邻帧；默认保留所有变化帧，显式上限仅用于预览。"""
    if not frames:
        return []
    if len(frames) == 1:
        return frames

    cap = max(2, int(max_frames))
    kept: list[OcrFrame] = [frames[0]]
    last_hash = _frame_digest(frames[0].image_path)
    use_hash = last_hash is not None

    for frame in frames[1:-1]:
        if not use_hash:
            kept.append(frame)
            continue
        current = _frame_digest(frame.image_path)
        if current is None:
            kept.append(frame)
            last_hash = None
            use_hash = False
            continue
        if last_hash is None or last_hash != current:
            kept.append(frame)
            last_hash = current

    if frames[-1] is not kept[-1]:
        kept.append(frames[-1])

    return _subsample_uniform(kept, cap) if max_frames > 0 else kept


def _iter_row_texts(row: dict[str, Any]) -> list[str]:
    """文字块独立保留，不能把衣服/背景文字拼进对白。"""
    text = str(row.get("text") or "").strip()
    return [line.strip() for line in text.splitlines() if line.strip()]


def merge_ocr_rows(rows: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], float]:
    """独立文字块仅跨相邻帧去重；其他块变化不能使同一句字幕重复。"""
    merged_lines: list[dict[str, Any]] = []
    previous: dict[tuple[str, int], dict[str, Any]] = {}

    for row in sorted(rows, key=lambda r: float(r.get("timestamp_sec") or 0.0)):
        ts = float(row.get("timestamp_sec") or 0.0)
        conf = float(row.get("confidence") or 0.0)
        current: dict[tuple[str, int], dict[str, Any]] = {}
        occurrences: dict[str, int] = {}
        hits = [hit for hit in row.get("selected_hits") or []
                for line in str(hit.get("text") or "").splitlines() if line.strip()]
        for idx, text in enumerate(_iter_row_texts(row)):
            hit = hits[idx] if idx < len(hits) else None
            line_conf = float(hit["score"]) if hit is not None else conf
            observation = ({"timestamp_sec": ts, "image_path": row.get("image_path"),
                            "frame_width": row.get("frame_width"),
                            "frame_height": row.get("frame_height"), **hit}
                           if hit is not None else None)
            occurrences[text] = occurrences.get(text, 0) + 1
            key = (text, occurrences[text])
            if key in previous:
                segment = previous[key]
                segment["end_sec"] = ts
                segment["confidence"] = max(float(segment["confidence"]), line_conf)
                if observation is not None:
                    segment.setdefault("observations", []).append(observation)
                current[key] = segment
                continue
            segment = {
                "timestamp_sec": ts,
                "end_sec": ts,
                "speaker": None,
                "text": text,
                "confidence": line_conf,
            }
            if observation is not None:
                segment["observations"] = [observation]
            merged_lines.append(segment)
            current[key] = segment
        previous = current
    plain = "\n".join(row["text"] for row in merged_lines)
    confidences = [float(row["confidence"]) for row in merged_lines]
    avg_conf = sum(confidences) / len(confidences) if confidences else 0.0
    return plain, merged_lines, avg_conf


def ocr_frames_parallel(
    frames: list[OcrFrame],
    config: Config,
    *,
    search_top_ratio: float = 0.0,
) -> list[dict[str, Any]]:
    if not frames:
        return []

    cfg_path = str(ocr_config_path(config))
    model_root = str(config.ocr_model_dir)
    workers = max(1, int(config.gold_story_ocr_frame_workers))
    workers = min(workers, len(frames))

    tasks = [(frame.timestamp_sec, str(frame.image_path)) for frame in frames]
    init_args = (
        cfg_path,
        model_root,
        int(config.gold_story_ocr_preprocess_min_height_px),
    )
    if workers <= 1:
        _init_ocr_worker(*init_args)
        return [_ocr_single_frame(task, search_top_ratio=search_top_ratio) for task in tasks]

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init_ocr_worker,
        initargs=init_args,
    ) as pool:
        batch_size = max(1, int(config.gold_story_ocr_max_frames))
        for offset in range(0, len(tasks), batch_size):
            batch = tasks[offset:offset + batch_size]
            futures = [pool.submit(_ocr_single_frame, task, search_top_ratio=search_top_ratio) for task in batch]
            batch_rows = [future.result() for future in wait_futures_hub(futures)]
            if len(batch_rows) != len(batch):
                raise RuntimeError("OCR batch returned incomplete frame results")
            rows.extend(batch_rows)
    return rows


def transcribe_video_ocr(
    video_path: Path,
    *,
    config: Config,
    workspace: Path,
    source_id: str,
    title: str = "",
    duration_sec: float | None = None,
) -> dict[str, Any]:
    """识别完整画面，以字幕带及跨帧排布筛选完整文字框。"""
    frame_dir = workspace / "ocr_frames" / source_id
    if duration_sec is None:
        duration_sec = probe_duration(video_path)

    search_ratio = float(config.gold_story_ocr_region_search_ratio)
    search_ratio = max(0.15, min(search_ratio, 0.55))
    search_band_top = 1.0 - search_ratio

    # 搜索带边界也可能截断斜字幕，必须先识别再按完整字框筛选。
    frames = extract_subtitle_frames(
        video_path,
        output_dir=frame_dir,
        fps=float(config.gold_story_ocr_fps),
        region=None,
        crop_bottom_ratio=1.0,
        config=config,
    )
    region = (detect_subtitle_region_from_images(
        [frame.image_path for frame in frames], config=config, log_tag=source_id,
    ) if config.gold_story_ocr_region_detect else fallback_subtitle_region(config))

    # 完整转写不能均匀丢弃变化字幕；上限只约束每批任务数。
    frames = dedupe_frames(frames)

    # 2) 全片 OCR 候选（先不过滤）
    raw_rows = ocr_frames_parallel(frames, config, search_top_ratio=search_band_top)
    all_hits: list[dict[str, Any]] = []
    for row in raw_rows:
        all_hits.extend(list(row.get("hits") or []))

    # 3) 字色只作诊断，不删除另一种颜色的角色字幕
    color_key = infer_majority_ink_color(all_hits)
    ocr_rows = materialize_ocr_rows(
        raw_rows,
        color_key=color_key,
        min_height_ratio=float(config.gold_story_ocr_min_box_height_ratio),
        min_dialogue_box_px=float(config.gold_story_ocr_min_dialogue_box_px),
        subtitle_region=region,
    )
    filtered_text, _, _ = merge_ocr_rows(ocr_rows)
    # 不确定的带外文字可能是数字/否定更正或真实结尾，不能仅留一条
    # warning 就从下游事实依据中消失。原样纳入待审核来源；明确筛选视图
    # 单独保留为诊断，完整性由后续语义审核判断。
    evidence_rows = []
    for row in ocr_rows:
        chosen = row.get("selected_hits") or []
        ambiguous = row.get("ambiguous_hits") or []
        evidence_hits = [hit for hit in row.get("hits") or []
                         if any(hit is candidate for candidate in (*chosen, *ambiguous))]
        evidence_text = "\n".join(str(hit["text"]) for hit in evidence_hits)
        evidence_rows.append({**row, "text": evidence_text, "lines": evidence_text.splitlines(),
                              "selected_hits": evidence_hits})
    text, line_rows, avg_conf = merge_ocr_rows(evidence_rows)
    ambiguous_count = sum(len(row.get("ambiguous_hits") or []) for row in ocr_rows)

    quality = gs_merge.score_transcript_text(
        text,
        title=title,
        duration_sec=float(duration_sec or 0.0),
        avg_confidence=avg_conf,
    )
    return {
        "region_recovery": None,
        "text": text,
        "lines": line_rows,
        "segments": line_rows,
        "engine": "rapidocr",
        "model": "PP-OCRv4_mobile",
        "source": "ocr",
        "avg_confidence": avg_conf,
        "quality_score": quality,
        "quality_warn": "ocr_ambiguous_candidates" if ambiguous_count else None,
        "ocr_filter": {"ambiguous_hit_count": ambiguous_count, "completeness_verified": False},
        "frame_count": len(frames),
        "ocr_frame_dir": str(frame_dir),
        "ocr_rows": ocr_rows,
        "filtered_text": filtered_text,
        "subtitle_color_key": color_key,
        "subtitle_fill_style": infer_video_subtitle_fill_style(all_hits),
        "subtitle_region": {
            "y_ratio": region.y_ratio,
            "h_ratio": region.h_ratio,
            "method": region.method,
            "samples": region.samples,
            "confidence": region.confidence,
        },
    }


def should_skip_asr_after_ocr(ocr_result: dict[str, Any], config: Config) -> bool:
    text = str(ocr_result.get("text") or "").strip()
    if not text:
        return False
    quality = float(ocr_result.get("quality_score") or 0.0)
    return quality >= float(config.gold_story_ocr_skip_asr_min)


def _ocr_cache_path(video_path: Path, config: Config, workspace: Path, *,
                    source_id: str, title: str, duration_sec: float | None) -> Path:
    digest = hashlib.sha256()
    inputs = [video_path, Path(__file__), Path(gs_merge.__file__), Path(gs_detect.__file__), ocr_config_path(config)]
    inputs += sorted(config.ocr_model_dir.glob("*.onnx"))
    for path in inputs:
        item = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                item.update(block)
        digest.update(item.digest())
    options = {key: value for key, value in vars(config).items() if key.startswith("gold_story_ocr_")}
    digest.update(json.dumps([source_id, title, duration_sec, options], sort_keys=True, default=str).encode())
    return workspace / "metadata" / "ocr" / (digest.hexdigest() + ".json")


def _save_ocr_cache(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 唯一临时文件+原子替换；子进程先保存，再通知父进程，父进程被重启也不丢已完成结果。
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.stem, suffix=".writing",
                                     encoding="utf-8", delete=False) as handle:
        temporary = Path(handle.name)
        json.dump({"key": path.stem, "result": result}, handle, ensure_ascii=False)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _run_ocr_worker(input_path: Path, output_path: Path) -> None:
    payload = json.loads(input_path.read_text(encoding="utf-8"))
    cfg = Config()
    if payload.get("ocr_model_dir"):
        cfg.ocr_model_dir = Path(str(payload["ocr_model_dir"]))
    if payload.get("gold_story_ocr_fps") is not None:
        cfg.gold_story_ocr_fps = float(payload["gold_story_ocr_fps"])
    if payload.get("gold_story_ocr_frame_workers") is not None:
        cfg.gold_story_ocr_frame_workers = int(payload["gold_story_ocr_frame_workers"])
    if payload.get("gold_story_ocr_max_frames") is not None:
        cfg.gold_story_ocr_max_frames = int(payload["gold_story_ocr_max_frames"])

    result = transcribe_video_ocr(
        Path(str(payload["video_path"])),
        config=cfg,
        workspace=Path(str(payload["workspace"])),
        source_id=str(payload["source_id"]),
        title=str(payload.get("title") or ""),
        duration_sec=payload.get("duration_sec"),
    )
    if payload.get("cache_path"):
        _save_ocr_cache(Path(payload["cache_path"]), result)
    output_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


def transcribe_video_ocr_subprocess(
    video_path: Path,
    *,
    config: Config,
    workspace: Path,
    source_id: str,
    title: str = "",
    duration_sec: float | None = None,
) -> dict[str, Any]:
    """子进程隔离 OCR，避免与 Whisper/GPU 同进程 segfault。"""
    if not ocr_models_ready(config):
        raise RuntimeError(
            f"OCR model dir not ready: {config.ocr_model_dir} (set OCR_MODEL_DIR)"
        )

    cache = _ocr_cache_path(video_path, config, workspace, source_id=source_id,
                            title=title, duration_sec=duration_sec)
    if cache.is_file():
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            result = saved.get("result")
            if saved.get("key") == cache.stem and isinstance(result, dict) and isinstance(result.get("text"), str):
                logger.info("gold_story OCR cache hit bvid=%s", source_id)
                return result
        except (OSError, ValueError, AttributeError):
            logger.warning("gold_story OCR cache unreadable bvid=%s", source_id)

    payload = {
        "cache_path": str(cache),
        "video_path": str(video_path),
        "workspace": str(workspace),
        "source_id": source_id,
        "title": title,
        "duration_sec": duration_sec,
        "ocr_model_dir": str(config.ocr_model_dir),
        "gold_story_ocr_fps": config.gold_story_ocr_fps,
        "gold_story_ocr_frame_workers": config.gold_story_ocr_frame_workers,
        "gold_story_ocr_max_frames": config.gold_story_ocr_max_frames,
    }
    module = "app.services.gold_story.transcript.ocr"
    with tempfile.TemporaryDirectory(prefix="gold_story_ocr_") as tmp:
        input_path = Path(tmp) / "input.json"
        output_path = Path(tmp) / "output.json"
        input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        cmd = [
            sys.executable,
            "-m",
            module,
            "--worker",
            str(input_path),
            str(output_path),
        ]
        logger.info(
            "gold_story OCR subprocess bvid=%s workers=%s",
            source_id,
            config.gold_story_ocr_frame_workers,
        )
        try:
            run_subprocess_cmd(
                cmd,
                timeout=_OCR_SUBPROCESS_TIMEOUT_SEC,
                cwd=str(_BACKEND_DIR),
                check=True,
            )
        except TimeoutError as exc:
            raise TimeoutError(
                f"OCR subprocess timed out after {_OCR_SUBPROCESS_TIMEOUT_SEC}s"
            ) from exc

        if not output_path.is_file():
            raise RuntimeError("OCR subprocess produced no output")
        data = json.loads(output_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise RuntimeError("OCR subprocess returned invalid payload")
        _save_ocr_cache(cache, data)
        return data


def should_try_ocr(video_path: Path, *, config: Config, workspace: Path) -> bool:
    if not config.gold_story_ocr_enabled:
        return False
    if not ocr_models_ready(config):
        logger.warning("OCR models not ready under %s", config.ocr_model_dir)
        return False
    try:
        return detect_burned_subtitles(
            video_path,
            workspace=workspace / "ocr_detect",
            config=config,
        )
    except Exception as exc:
        logger.warning("subtitle detect failed, skip OCR: %s", exc)
        return False


def _cli_worker() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="gold_story OCR subprocess worker")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("input_json")
    parser.add_argument("output_json")
    args = parser.parse_args()
    if not args.worker:
        parser.error("missing --worker")
    _run_ocr_worker(Path(args.input_json), Path(args.output_json))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_worker())
