"""Agnes AI 图生视频 ClipProvider（agnes-video-2.5-flash，keyframe 首帧）。"""

from __future__ import annotations

import base64
import json
import hashlib
import logging
import math
import mimetypes
import random
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

from gevent.lock import Semaphore
import requests

from app.config import get_settings
from app.services.llm.llm_mgr import llm_http_post, llm_call_context, record_llm_decision
from app.services.llm.llm_opencode_go import opencode_visual_review
from app.exceptions import JobStageFailureError
from app.services.segment.clip.clip_mgr import ClipProvider, clip_mgr
from app.services.segment.clip.clip_render import fit_video_duration
from app.services.media.ffmpeg_utils import ffmpeg_cmd_start, probe_duration, run_ffmpeg
from app.services.llm.llm_agnes import (
    AgnesApiKey,
    AgnesContentPolicyError,
    AgnesI2VError,
    AgnesQuotaExceeded,
    AgnesSourceUnavailable,
    AgnesUpstreamUnavailable,
    is_agnes_source_unavailable,
    agnes_api_base_from_url,
    agnes_api_keys,
    agnes_apply_host_failover,
    agnes_auth_header,
    agnes_key_base_url,
    agnes_key_pool,
    agnes_pool_is_paid,
    agnes_quota_exceeded_from_exception,
    agnes_should_switch_key,
    raise_if_agnes_quota,
)
from app.utils.job_cancel import JobCancelledError, job_cancel

logger = logging.getLogger(__name__)


def _candidate_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_pending_candidate(
    manifest_path: Path, binding: dict, raw_path: Path, unverified_path: Path,
) -> Path | None:
    """Only intact, input-bound, not-yet-decided generation artifacts are reusable."""
    try:
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (not isinstance(record, dict) or record.get("schema") != 1
                or record.get("state") not in {"pending_review", "review_unavailable"}
                or record.get("binding") != binding):
            return None
        candidate = next((path for path in (raw_path, unverified_path)
                          if path.name == record.get("video_file")), None)
        if candidate is None or not candidate.is_file() or candidate.stat().st_size <= 0:
            return None
        return candidate if _candidate_sha256(candidate) == record.get("video_sha256") else None
    except (OSError, ValueError, TypeError):
        return None


def _write_pending_candidate(
    manifest_path: Path, binding: dict, video_path: Path, state: str,
) -> None:
    """Atomic sidecar; it describes a raw candidate, never an accepted clip."""
    temporary: Path | None = None
    try:
        record = {
            "schema": 1, "binding": binding, "state": state,
            "video_file": video_path.name, "video_sha256": _candidate_sha256(video_path),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=manifest_path.parent,
                                prefix=f".{manifest_path.name}.", suffix=".tmp",
                                delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(record, handle, ensure_ascii=False)
            handle.write("\n")
        temporary.replace(manifest_path)
    except OSError:
        # An old manifest must not describe a newly generated or rejected candidate.
        manifest_path.unlink(missing_ok=True)
        logger.warning("raw candidate manifest unavailable", exc_info=True)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class _MouthMotionNotApplicable(set[str]):
    """Valid visual evidence is obscured; do not treat it as a speaker mismatch."""


class AgnesInvalidRequest(AgnesI2VError):
    """参数不被接口接受；相同载荷不可重试或切换密钥。"""


# 含 Cloudflare 源站错误 52x（如 520 unknown error）
_RETRYABLE_HTTP = frozenset({500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527})
# Agnes 视频 RPM（官方 wiki tokenplan）：default 实际 1 RPM；TokenPlan 实际 5 RPM。
# 限制池按「密钥档位 × 站点」分池（付费/免费 × 国际/国内，共 4 池），
# 同池内多把 key 共享额度与队列，故按池计时/冷却而非按 key。
_TASK_RETRY_TOKENS = ("failed", "timeout", "429", "rate limit", "too many")
# 容量型 503 的 code：国际站 video_queue_full、国内站 video_queue_unavailable。
# 两者都是「本池此刻收不了」，按池冻结后轮换下一池，不等于网关故障。
_QUEUE_PRESSURE_CODES = ("video_queue_full", "video_queue_unavailable")
_TERMINAL_POLL_STATES = frozenset({"completed", "failed"})
# Video 2.5 Flash：图生视频用 keyframe + first_frame（保持成片真实首帧）
_I2V_MODE = "keyframe"
_FLASH_SIZE = "720P"
_MIN_SECONDS = 4
_MAX_SECONDS = 12
_DEFAULT_MOTION_PROMPT = (
    "画面元素轻微自然晃动，镜头固定不推近不拉远，面部表情与静图一致"
)
_STABILITY_HINT = "画面稳定，无快速运镜"
_FACE_LOCK_HINT = "面部表情与静图一致，不微笑不大笑，五官服装发型保持不变"
_CAMERA_LOCK_HINT = "镜头固定，不推近不拉远，不放大构图"
# I2V 对前缀更敏感：无字约束前置，避免被长 motion 末尾稀释
_CLEAN_VISUAL_STYLE_HINT = (
    "纯视觉画面，无任何字幕、水印、对话框或文字叠加"
)
# 静图有线稿留白时，I2V 易自动补色；用「保持/不动」禁「涂色/上色」动词
_COLOR_LOCK_HINT = "所有区域颜色与首帧完全一致，不补色不改色"
# Flash 无 negative_prompt；人数/表情等约束靠正向 motion 前缀
_ASPECT_PRESETS: tuple[tuple[str, float], ...] = (
    ("21:9", 21 / 9),
    ("16:9", 16 / 9),
    ("4:3", 4 / 3),
    ("1:1", 1.0),
    ("3:4", 3 / 4),
    ("9:16", 9 / 16),
)
_VALID_ASPECT_RATIOS = frozenset(name for name, _ in _ASPECT_PRESETS)
_CAST_LR_RE = re.compile(
    r"画面左边是\s*(昭昭|灿灿|妈妈|爸爸)\s*[，,；;]?\s*右边是\s*(昭昭|灿灿|妈妈|爸爸)"
)
_CAST_LCR_RE = re.compile(
    r"画面左边是\s*(昭昭|灿灿|妈妈|爸爸)\s*[，,；;]?\s*"
    r"中间是\s*(昭昭|灿灿|妈妈|爸爸)\s*[，,；;]?\s*"
    r"右边是\s*(昭昭|灿灿|妈妈|爸爸)"
)
_CAST_LTR_RE = re.compile(
    r"(?:画面)?从左到右是\s*(昭昭|灿灿|妈妈|爸爸)\s*[、,，]\s*"
    r"(昭昭|灿灿|妈妈|爸爸)\s*[、,，]\s*(昭昭|灿灿|妈妈|爸爸)"
)
_CAST_ONLY_RE = re.compile(
    r"(?:只能是|有且仅有\d+人[：:])"
    r"((?:昭昭|灿灿|妈妈|爸爸)(?:、(?:昭昭|灿灿|妈妈|爸爸))+)"
)
_CAST_SPEAK_RE = re.compile(r"(昭昭|灿灿|妈妈|爸爸)说话")
# 提交前去掉旧稿里的推近用语，避免 I2V 猛 zoom（勿误伤「不推近」）
_CAMERA_ZOOM_RE = re.compile(
    r"镜头(?:极缓|缓慢|轻轻|轻微|大幅|强烈)?(?:推近|推进|拉远|变焦)"
    r"|(?:极缓|缓慢|轻轻|轻微|大幅|强烈)(?:推近|推进|拉远)"
    r"|放大构图|放大画面"
    r"|slow\s*zoom(?:\s*in)?|zoom\s*in|dolly\s*in",
    re.IGNORECASE,
)
# ── 口型后校验：按说话窗口抽帧给 VL 判断是否开口 ──────────────────
# 兼容侧边身份（左侧男孩）与旧版角色名（昭昭）；三人含中间
_MOUTH_SPEAK_WINDOW_RE = re.compile(
    r"(?<![\d.\-])(?P<start>\d+(?:\.\d+)?)-(?P<end>\d+(?:\.\d+)?)秒"
    r"(?:"
    r"(?P<side>最左侧|最右侧|左中|右中|左侧|中间|右侧)(?P<role>男孩|女孩|妈妈|爸爸)"
    r"|"
    r"(?P<name>昭昭|灿灿|妈妈|爸爸)"
    r")"
    r"(?:开口说话|张嘴说话|嘴巴持续张合说话)"
)
_NAME_TO_SIDE_HINT = {"昭昭": "左侧", "灿灿": "右侧", "妈妈": "中间", "爸爸": "中间"}
# 口型开合有闭合瞬间，单帧易误判，窗口内多点抽帧对比口型变化
_MOUTH_VERIFY_FRACTIONS = (0.15, 0.35, 0.5, 0.65, 0.85)
_MOUTH_VERIFY_FRAME_WIDTH = 640
# 多帧 VL + 强制思考；对齐 image_agnes 图文校验 300s（120s 实测易 Read timed out）
_VL_READ_TIMEOUT_SEC = 300.0
_VL_MAX_ATTEMPTS = 3
# 国内 Agnes VL 上游单次最多 4 张图片；保留重叠帧覆盖批次边界的变化。
_VL_MAX_FRAMES = 4
# 不给出预期说话人；依据跨帧变化选边，静态张嘴不能证明正在说话。
_MOUTH_VERIFY_SYSTEM = (
    "你是视频抽帧质检员。用户给出同一段视频某时间段按时间顺序抽取的几帧画面。"
    "逐人比较各帧嘴唇与下巴，只有可见的嘴部开合或口型变化才算说话迹象。"
    "静态张嘴、露齿微笑、嘴部形状不变，以及仅头部或身体移动，都不能据此判为说话。"
    "按人物之间的左右顺序标记身份，不按画面的三等分区域；两人时只有左侧和右侧，"
    "三人按左中右标记，四人依次标最左侧、左中、右中、最右侧；单人按其画面位置标记，人物移动时保持同一身份。"
    "多个人都有口型变化则答多人。"
    "画面清晰且所有人嘴部均无变化答无人；嘴部遮挡、模糊或证据不足答无法判断，不要猜测。"
    "只回答实际说话位置：左侧/中间/右侧/最左侧/左中/右中/最右侧，多人用顿号列出；无人或无法判断也可，不要输出其他内容。"
)
_MOUTH_RECHECK_SYSTEM = (
    "你是独立的视频口型复检员。只依据按时间顺序提供的图片，不知道台词或预期说话人。"
    "逐人检查跨帧嘴部开合，头部或身体移动、静态张嘴和露齿都不算说话。"
    "必须列出全部人物，最多四人；两人标左侧/右侧，三人标左侧/中间/右侧，四人从左到右标最左侧/左中/右中/最右侧，单人按画面位置标记。"
    "身份跨帧保持一致；每人须给role：男孩/女孩/妈妈/爸爸/unknown。按可见外貌识别：蓝衣超短发儿童为男孩，粉衣黑马尾儿童为女孩，米色上衣黑长发成年女性为妈妈，灰衣黑短发成年男性为爸爸；不确定用unknown，不能根据站位猜身份。人物遮挡、身份不明或嘴部不清晰时不能猜测。"
    "只输出JSON：{\"can_see_images\":true,\"complete\":true,\"people\":["
    "{\"position\":\"左侧\",\"role\":\"男孩\",\"mouth_states\":[\"闭合\",\"张开\"],"
    "\"speaking_motion\":true,\"evidence\":\"具体跨帧变化\"}]}。"
    "mouth_states须逐帧列出，限闭合/微张/张开/露齿/遮挡/不清晰；"
    "speaking_motion独立判断连续说话迹象，用true/false，无法判断用null。状态标签变化不等于说话；一次张嘴、笑容变化也可为false。静态嘴型不能报true。"
    "遮挡不等于静音；遮挡导致证据不足时用null，不凭不可见嘴部判失败。部分遮挡但至少3帧嘴部清楚可见时，可依据这些可见帧的实际动态独立判断说话，不能因1帧遮挡否定其余帧。"
    "必须列全每人的每帧状态；未完整检查所有人或身份无法覆盖时complete=false。"
)
_SUBTITLE_VERIFY_SYSTEM = (
    "你是视频抽帧质检员。这些图按时间顺序取自同一段图生视频。"
    "判断画面上是否出现烧录字幕、字幕条、汉字、拼音、对白气泡或可读文字。"
    "衣服花纹、食物、家具纹理不算文字。"
    "只回答「有字幕」或「无字幕」。"
)


def _extract_speak_windows(
    prompt: str, *, duration: float | None = None,
) -> list[tuple[float, float, str]]:
    """从注入后的 motion_prompt 提取说话窗口 (start, end, 侧边身份)。"""
    # 站位句优先：名字 → 实际站位侧（三人中间妈妈、二人右灿等）
    name_side: dict[str, str] = {}
    lcr = _CAST_LCR_RE.search(prompt or "") or _CAST_LTR_RE.search(prompt or "")
    if lcr:
        name_side = {
            lcr.group(1): "左侧",
            lcr.group(2): "中间",
            lcr.group(3): "右侧",
        }
    else:
        lr = _CAST_LR_RE.search(prompt or "")
        if lr:
            name_side = {lr.group(1): "左侧", lr.group(2): "右侧"}

    matches = list(_MOUTH_SPEAK_WINDOW_RE.finditer(prompt or ""))
    # 有说话指令但未解析成时间窗时停止；不能降级为无对白的环境镜头。
    for marker in re.finditer(r"开口说话|张嘴说话|嘴巴持续张合说话|说话(?=[，,]同时)", prompt or ""):
        if not any(m.start() <= marker.start() and marker.end() <= m.end() for m in matches):
            raise AgnesI2VError("口型质检未完成：说话指令缺少可识别的角色或时间窗口")
    windows: list[tuple[float, float, str]] = []
    for m in matches:
        start, end = float(m.group("start")), float(m.group("end"))
        if not math.isfinite(start) or not math.isfinite(end) or end <= start:
            raise AgnesI2VError("口型质检未完成：说话时间窗口必须为正时长")
        if windows and start < windows[-1][1]:
            raise AgnesI2VError("口型质检未完成：说话时间窗口重叠或顺序错误")
        if duration is not None and (not math.isfinite(duration) or end > duration):
            raise AgnesI2VError("口型质检未完成：说话时间窗口超出视频时长")
        if m.group("side"):
            label = f"{m.group('side')}{m.group('role')}"
        else:
            name = m.group("name")
            side = name_side.get(name) or _NAME_TO_SIDE_HINT.get(name, "左侧")
            role = {"昭昭": "男孩", "灿灿": "女孩", "妈妈": "妈妈", "爸爸": "爸爸"}.get(name, name)
            label = f"{side}{role}"
        windows.append((start, end, label))
    return windows


def _frame_data_uri(video_path: Path, at_sec: float, tmp_path: Path) -> tuple[str, float] | None:
    """抽单帧，返回 JPEG Data URI 与实际帧时间；证据不完整返回 None。"""
    try:
        result = run_ffmpeg([
            *ffmpeg_cmd_start(hide_banner=True, hwaccel=False),
            # 保留 seek 后的源帧时间，归零文件自身起始偏移，不能把每次抽帧都记为 0。
            "-copyts",
            "-start_at_zero",
            "-ss",
            f"{max(0.0, at_sec):.2f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"showinfo,scale={_MOUTH_VERIFY_FRAME_WIDTH}:-2",
            "-q:v",
            "5",
            str(tmp_path),
        ])
        if not tmp_path.is_file():
            return None
        stamp = re.search(r"\bn:\s*0\s+pts:\s*-?\d+\s+pts_time:(\S+)", result.stderr)
        if not stamp or not math.isfinite(frame_time := float(stamp[1])):
            logger.warning("mouth verify frame timestamp missing at %.2fs", at_sec)
            return None
        data = base64.b64encode(tmp_path.read_bytes()).decode("ascii")
        return f"data:image/jpeg;base64,{data}", frame_time
    except Exception as exc:
        logger.warning("mouth verify frame extract failed at %.2fs: %s", at_sec, exc)
        return None
    finally:
        tmp_path.unlink(missing_ok=True)


def _sample_window_frames(
    video_path: Path,
    start: float,
    end: float,
    duration: float,
    work_dir: Path,
    segment_index: int,
    window_index: int,
) -> list[str]:
    """按比例抽帧；请求时间与实际源帧时间分别去重，实际帧必须在窗口内。"""
    if not math.isfinite(duration) or not 0 <= start < end <= duration:
        raise AgnesI2VError("口型质检未完成：抽帧窗口超出视频时长或时长无效")
    span = end - start
    frames: list[str] = []
    sampled_times: set[float] = set()
    frame_times: set[float] = set()
    for fraction in _MOUTH_VERIFY_FRACTIONS:
        # 与 _frame_data_uri 的 .2f 保持一致；不能把越界窗口钳到最后一帧。
        t = float(f"{start + span * fraction:.2f}")
        if not start <= t < end or t in sampled_times:
            continue
        sampled_times.add(t)
        sample = _frame_data_uri(
            video_path,
            t,
            work_dir
            / f"{segment_index}.mouth_{window_index}_{int(fraction * 100)}.jpg",
        )
        if sample:
            uri, frame_time = sample
            if start <= frame_time < end and frame_time not in frame_times:
                frame_times.add(frame_time)
                frames.append(uri)
    return frames


def _sample_verify_windows(
    video_path: Path,
    prompt: str,
    *,
    work_dir: Path,
    segment_index: int,
) -> list[tuple[float, float, str, list[str]]]:
    """口型/字幕共用抽帧：有说话窗按窗抽，否则按全片同一套比例点。"""
    duration = probe_duration(video_path)
    windows = _extract_speak_windows(prompt, duration=duration)
    if not windows:
        frames = _sample_window_frames(
            video_path, 0.0, max(duration, 0.0), duration,
            work_dir, segment_index, 0,
        )
        return [(0.0, max(duration, 0.0), "", frames)] if frames else []
    sampled: list[tuple[float, float, str, list[str]]] = []
    for w_idx, (start, end, label) in enumerate(windows):
        frames = _sample_window_frames(
            video_path, start, end, duration,
            work_dir, segment_index, w_idx,
        )
        sampled.append((start, end, label, frames))
    return sampled


_MOUTH_POSITIONS = {"左侧", "中间", "右侧", "最左侧", "左中", "右中", "最右侧"}
_MOUTH_ROLES = {"男孩", "女孩", "妈妈", "爸爸"}


class _MouthUnknowns(set[str]):
    """Unclear pictures and inconsistent observations need different dispositions."""
    def __init__(self) -> None:
        super().__init__()
        self.ambiguous: set[str] = set()


def _mouth_expected_position(label: str) -> str | None:
    return next((side for side in sorted(_MOUTH_POSITIONS, key=len, reverse=True)
                 if label.startswith(side)), None)


def _parse_speaking_sides(content: str) -> set[str] | None:
    text = (content or "").strip().strip("。．.！! 「」“”\"'")
    if text in {"无人", "都没有说话", "都没说话"}:
        return set()
    if text in _MOUTH_POSITIONS:
        return {text}
    if text in {"多人", "两者"}:
        return {"左侧", "右侧"}
    pieces = re.split(r"[和与、]", re.sub(r"都在说(?:话)?$", "", text))
    return set(pieces) if len(pieces) >= 2 and all(x in _MOUTH_POSITIONS for x in pieces) else None


def _parse_mouth_observations(
    content: str, frame_count: int, *, by_role: bool = False,
) -> tuple[set[str], set[str], set[str], bool] | None:
    """Validate complete rows; keep one person's uncertainty separate from others."""
    try:
        body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
        if not isinstance(body, dict) or body.get("can_see_images") is not True or type(body.get("complete")) is not bool:
            return None
        people = body.get("people")
        if not isinstance(people, list) or not 1 <= len(people) <= 4:
            return None
        positions: set[str] = set()
        cast: set[str] = set()
        speaking: set[str] = set()
        unknown = _MouthUnknowns()
        for person in people:
            if (not isinstance(person, dict)
                    or not {"position", "mouth_states", "speaking_motion", "evidence"}.issubset(person)):
                return None
            position = person.get("position")
            if position not in _MOUTH_POSITIONS or position in positions:
                return None
            positions.add(position)
            side = position
            role_unknown = False
            if by_role:
                role = person.get("role")
                if role not in _MOUTH_ROLES | {"unknown"}:
                    return None
                role_unknown = role == "unknown"
                side = f"unknown:{position}" if role_unknown else f"role:{role}"
            if side in cast:
                return None
            states, motion, evidence = person.get("mouth_states"), person.get("speaking_motion"), person.get("evidence")
            if (not isinstance(states, list) or len(states) != frame_count
                    or any(not isinstance(state, str) or state not in {"闭合", "微张", "张开", "露齿", "遮挡", "不清晰", "无法判断"} for state in states)
                    or not isinstance(evidence, str) or not evidence.strip()
                    or (motion is not None and type(motion) is not bool)):
                return None
            cast.add(side)
            visible = [state for state in states if state not in {"遮挡", "不清晰", "无法判断"}]
            obscured = len(visible) != len(states)
            if role_unknown:
                unknown.add(side)
                unknown.ambiguous.add(side)
            elif obscured and (len(visible) < 3 or motion is None):
                # Not observable is neither a silent mouth nor a positive speech claim.
                unknown.add(side)
            elif motion is True and len(set(visible)) == 1:
                unknown.add(side)
                unknown.ambiguous.add(side)
            elif obscured and motion is False and len(set(visible)) > 1:
                # Sparse visible changes do not prove continuous speech or its absence.
                unknown.add(side)
            elif motion is None:
                unknown.add(side)
                unknown.ambiguous.add(side)
            elif motion:
                speaking.add(side)
        if not by_role and len(positions) == 2 and positions != {"左侧", "右侧"}:
            return None
        if not by_role and len(positions) == 3 and positions != {"左侧", "中间", "右侧"}:
            return None
        if not by_role and len(positions) == 4 and positions not in (
                {"最左侧", "左中", "右中", "最右侧"}, {"左侧", "中间", "右侧", "最右侧"}):
            return None
        return speaking, cast, unknown, body["complete"]
    except (ValueError, TypeError):
        return None


def _parse_mouth_recheck(content: str, frame_count: int) -> tuple[set[str], set[str]] | None:
    """完整逐帧证据才可放行；未知、矛盾或缺人不能放行。"""
    parsed = _parse_mouth_observations(content, frame_count)
    if parsed is None:
        return None
    speaking, cast, unknown, complete = parsed
    return (speaking, cast) if complete and not unknown else None


def _vl_frame_batches(frames: list[str]) -> list[list[str]]:
    """重叠覆盖所有帧及相邻帧对；尾批向前补齐上下文，避免只看末尾两帧。"""
    if not frames:
        return []
    if len(frames) <= _VL_MAX_FRAMES:
        return [frames]
    starts = list(range(0, len(frames) - _VL_MAX_FRAMES + 1, _VL_MAX_FRAMES - 1))
    if starts[-1] + _VL_MAX_FRAMES < len(frames):
        starts.append(len(frames) - _VL_MAX_FRAMES)
    return [
        frames[start:start + _VL_MAX_FRAMES]
        for start in starts
    ]


def _parse_subtitle_recheck(content: str, frame_count: int) -> bool | None:
    """每帧均有明确观察才作判定；任何位置的可读文字仍然不合格。"""
    try:
        body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
        if not isinstance(body, dict) or body.get("complete") is not True:
            return None
        frames = body.get("frames")
        if not isinstance(frames, list) or len(frames) != frame_count:
            return None
        seen: set[int] = set()
        hit = False
        for row in frames:
            if not isinstance(row, dict) or row.get("clear") is not True:
                return None
            index, texts = row.get("index"), row.get("texts")
            if type(index) is not int or not 1 <= index <= frame_count or index in seen or not isinstance(texts, list):
                return None
            seen.add(index)
            for item in texts:
                if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip() for k in ("text", "position", "category")):
                    return None
                hit = True
        return hit
    except (ValueError, TypeError):
        return None


def _parse_subtitle_hit(content: str) -> bool | None:
    """True=有字幕，False=无字幕，None=无法解析。"""
    text = (content or "").strip().strip("。．.！! 「」“”\"'")
    if text in {"无字幕", "没有字幕", "未见字幕", "无", "没有", "否"}:
        return False
    if text in {"有字幕", "有", "是"}:
        return True
    return None


def _backoff_seconds(attempt: int, *, is_timeout: bool = False) -> float:
    if is_timeout:
        return min(45.0 + attempt * 30.0, 180.0)
    return min(2**attempt * 2, 60.0)


def _rate_limit_wait_seconds(response: requests.Response, default: float) -> float:
    """尊重上游 Retry-After 和降速窗口，不把日额度降速误当普通60秒限流。"""
    waits = [max(0.0, default)]
    now = datetime.now(timezone.utc)
    try:
        date = parsedate_to_datetime(response.headers.get("Date", ""))
        if date.tzinfo is not None:
            now = date
    except (ValueError, TypeError, AttributeError):
        pass
    retry = response.headers.get("Retry-After", "")
    try:
        seconds = float(retry)
        if math.isfinite(seconds) and seconds >= 0:
            waits.append(seconds)
    except (ValueError, TypeError):
        try:
            when = parsedate_to_datetime(retry)
            if when.tzinfo is not None:
                waits.append(max(0.0, (when - now).total_seconds()))
        except (ValueError, TypeError, AttributeError):
            pass
    body = _response_body(response)
    message = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    match = re.search(r"limited to\s+1\s+requests?\s+every\s+(\d+(?:\.\d+)?)\s+(seconds?|minutes?|hours?)", message, re.I)
    if match:
        multiplier = 3600 if match[2].lower().startswith("hour") else 60 if match[2].lower().startswith("minute") else 1
        interval = float(match[1]) * multiplier
        if math.isfinite(interval):
            waits.append(interval)
    return max(waits)


def _inject_mouth_motion(prompt: str, subtitle_cues: list[tuple[str, float]]) -> str:
    """如有对话，在 motion_prompt 前注入开口说话动作。

    从 subtitle_cues 提取发言角色及累计时长，为每位 speaker 生成
    嘴巴张合动作描述（部位+幅度+次数+时长），避免 I2V 模型自由发挥。
    """
    if not subtitle_cues:
        return prompt
    speaker_sec: dict[str, float] = {}
    prev_end = 0.0
    for speaker, end_sec in subtitle_cues:
        name = str(speaker or "").strip()
        if not name:
            prev_end = end_sec
            continue
        dur = max(0.0, end_sec - prev_end)
        speaker_sec[name] = speaker_sec.get(name, 0.0) + dur
        prev_end = end_sec
    if not speaker_sec:
        return prompt
    parts: list[str] = []
    for name, total_sec in speaker_sec.items():
        n = max(2, int(total_sec * 3))
        dur = min(total_sec, 2.0)
        parts.append(
            f"{name}嘴巴快速张合约3毫米{n}次持续{dur:.1f}秒后闭合"
        )
    if not parts:
        return prompt
    mouth = "；".join(parts) + "。"
    return mouth + prompt


def _unique_cast_names(*names: str | None) -> list[str]:
    ordered: list[str] = []
    for name in names:
        if name and name not in ordered:
            ordered.append(name)
    return ordered


def _cast_names_from_text(text: str) -> list[str]:
    """从构图/站位/人数锁收集角色；不扫外貌小传，避免两人镜误吞妈妈。"""
    text = text or ""
    ltr = _CAST_LTR_RE.search(text)
    if ltr:
        return _unique_cast_names(*ltr.groups())
    lcr = _CAST_LCR_RE.search(text)
    if lcr:
        return _unique_cast_names(*lcr.groups())
    only = _CAST_ONLY_RE.search(text)
    if only:
        locked = _unique_cast_names(*only.group(1).split("、"))
        if len(locked) >= 3:
            return locked
    ordered: list[str] = []

    def _add(name: str | None) -> None:
        if name and name not in ordered:
            ordered.append(name)

    lr = _CAST_LR_RE.search(text)
    if lr:
        _add(lr.group(1))
        _add(lr.group(2))
    for parent in ("妈妈", "爸爸"):
        if f"{parent}在中间" in text:
            if len(ordered) == 2 and parent not in ordered:
                ordered = [ordered[0], parent, ordered[1]]
            else:
                _add(parent)
    mid = re.search(r"中间是\s*(昭昭|灿灿|妈妈|爸爸)", text)
    if mid:
        name = mid.group(1)
        if len(ordered) == 2 and name not in ordered:
            ordered = [ordered[0], name, ordered[1]]
        else:
            _add(name)
    for sm in _CAST_SPEAK_RE.finditer(text):
        _add(sm.group(1))
    if only:
        for name in only.group(1).split("、"):
            _add(name)
    return ordered


def _cast_names_from_speakers(speakers: list[str] | None) -> list[str]:
    allowed = {str(s).strip() for s in (speakers or []) if str(s).strip()}
    return [n for n in ("昭昭", "灿灿", "妈妈", "爸爸") if n in allowed]


def _cast_names_from_motion(
    text: str,
    image_prompt: str | None = None,
    speakers: list[str] | None = None,
) -> list[str]:
    """谁在场看 speakers；左右中顺序看构图/站位，避免把灿灿锁到妈妈的位置。"""
    speaker_names = _cast_names_from_speakers(speakers)
    motion_names = _cast_names_from_text(text)
    image_names = _cast_names_from_text(image_prompt or "")
    layout = None
    if len(motion_names) >= 3:
        layout = motion_names
    elif len(image_names) >= 3:
        layout = image_names

    parents = [name for name in ("妈妈", "爸爸") if name in speaker_names]
    if parents:
        if layout and any(name in layout for name in parents):
            ordered = list(layout)
            for name in speaker_names:
                if name not in ordered:
                    ordered.append(name)
            return ordered
        pair = motion_names if len(motion_names) == 2 else image_names
        if len(pair) == 2 and not set(parents).intersection(pair):
            return [pair[0], *parents, pair[1]]
        if set(speaker_names) >= {"昭昭", "灿灿"}:
            return ["昭昭", *parents, "灿灿"]
        return speaker_names

    if layout:
        return layout
    return motion_names or image_names or speaker_names


def _has_clean_visual_hint(text: str) -> bool:
    return any(
        marker in text
        for marker in (
            "纯视觉",
            "无字幕",
            "无文字",
            "无对话框",
            "文字叠加",
            "无任何文字",
        )
    )


def _has_clean_visual_prefix(text: str) -> bool:
    """无字约束须在 prompt 最前；仅尾部写「无字幕」不算。"""
    head = (text or "").strip()[:24]
    return head.startswith("纯视觉") or head.startswith("禁止画面出现任何字幕")


def _cast_lock_hint(
    text: str,
    image_prompt: str | None = None,
    speakers: list[str] | None = None,
) -> str | None:
    """按本段入画角色锁定。E 有妈妈同框时按从左到右枚举；无妈妈才强调无第三人。"""
    names = _cast_names_from_motion(text, image_prompt, speakers)
    if not names:
        return None
    cast = "、".join(names)
    n = len(names)
    # A partial three-person layout cannot establish the order of four people.
    layout = f"从左到右是{cast}" if n == 3 else f"{cast}各自保持首帧站位" if n >= 4 else cast
    parts = [
        f"{n}人同框全程可见，{layout}，人数与静图完全一致",
        f"{n}人全部在场、位置固定、不被裁切",
    ]
    if "妈妈" not in names:
        parts.append("仅上述角色入画，无路人无额外人物")
    return "，".join(parts)


def _stabilize_motion_prompt(
    prompt: str,
    image_prompt: str | None = None,
    speakers: list[str] | None = None,
) -> str:
    """补齐 I2V 稳定性与面部锁定，并压掉推近/变焦（易裁脸）。"""
    text = prompt.strip() or _DEFAULT_MOTION_PROMPT
    text = _CAMERA_ZOOM_RE.sub("", text)
    text = re.sub(r"[，,]{2,}", "，", text).strip("，, ").strip()
    if not text:
        text = _DEFAULT_MOTION_PROMPT
    extras: list[str] = []
    if _STABILITY_HINT not in text and not any(
        word in text for word in ("稳定", "平滑", "无抖动", "镜头固定")
    ):
        extras.append(_STABILITY_HINT)
    if not any(
        word in text
        for word in ("面部", "表情", "静图一致", "不微笑", "五官", "脸")
    ):
        extras.append(_FACE_LOCK_HINT)
    if not any(
        word in text for word in ("镜头固定", "不推近", "不拉远", "不放大")
    ):
        extras.append(_CAMERA_LOCK_HINT)
    if _MOUTH_SPEAK_WINDOW_RE.search(text):
        extras.append(
            "各说话窗口内，仅当前发言者自然讲话；手或道具可自然遮挡口部，"
            "非发言者保持原有动作和闭嘴"
        )
    cast_hint = _cast_lock_hint(text, image_prompt, speakers)
    cast_count = len(_cast_names_from_motion(text, image_prompt, speakers))
    if cast_count >= 4:
        # Correct only stale whole-frame count locks, never two-person actions.
        text = re.sub(r"(?:两|二|三|[23])人(?=同框|全程在画面内|全程可见|全部在场|均在画面内)",
                      f"{cast_count}人", text)
    chunks: list[str] = []
    if not _has_clean_visual_prefix(text):
        chunks.append(_CLEAN_VISUAL_STYLE_HINT)
    # 色彩锁紧跟无字 Style：防止静图留白区被 I2V 补色
    if not any(
        word in text
        for word in ("颜色与首帧", "色彩不动", "不补色不改色", "色彩与静图")
    ):
        chunks.append(_COLOR_LOCK_HINT)
    # 人数锁定紧跟色彩锁：I2V 对前缀更敏感
    if (
        cast_hint
        and "人数与静图" not in text
        and "只能是" not in text
        and "有且仅有" not in text
    ):
        chunks.extend([cast_hint, text])
    else:
        chunks.append(text)
    chunks.extend(extras)
    return "，".join(chunks) if len(chunks) > 1 else chunks[0]


def _pick_seconds(target_sec: float) -> str:
    """Flash 仅支持整数秒字符串 \"4\"–\"12\"；四舍五入后钳制到合法区间。"""
    # 正数四舍五入：floor(x + 0.5)，避免 Python round 的银行家舍入
    sec = int(math.floor(float(target_sec) + 0.5))
    return str(max(_MIN_SECONDS, min(_MAX_SECONDS, sec)))


def _resolve_aspect_ratio(width: int, height: int) -> str:
    """由宽高算 Flash 合法 aspect_ratio（精确约分优先，否则取最近预设）。"""
    if width <= 0 or height <= 0:
        return "16:9"
    g = math.gcd(width, height)
    exact = f"{width // g}:{height // g}"
    allowed = {name for name, _ in _ASPECT_PRESETS}
    if exact in allowed:
        return exact
    ratio = width / height
    best = min(_ASPECT_PRESETS, key=lambda item: abs(item[1] - ratio))
    return best[0]


def _effective_aspect_ratio(
    width: int,
    height: int,
    *,
    configured: str | None = None,
) -> str:
    """优先用 AGNES_VIDEO_ASPECT_RATIO；auto/非法则按画布推算。"""
    raw = (configured if configured is not None else get_settings().agnes_video_aspect_ratio)
    value = str(raw or "").strip()
    if value and value.lower() != "auto" and value in _VALID_ASPECT_RATIOS:
        return value
    return _resolve_aspect_ratio(width, height)


_TIMELINE_WINDOW_RE = re.compile(
    r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)秒"
)


def _remap_prompt_timeline(prompt: str, src_sec: float, dst_sec: float) -> str:
    """把口型/动作窗口从语音时长映射到 API 整数秒（再 scale 回语音时对齐）。"""
    if src_sec <= 0 or dst_sec <= 0 or src_sec == dst_sec:
        return prompt
    factor = dst_sec / src_sec

    def _repl(match: re.Match[str]) -> str:
        # 注入口型窗口时保留一位小数；末端可能比真实语音长不到 0.05 秒。
        # 仅恢复这个舍入端点，真正越界的窗口仍交由调用方拒绝。
        def _map_endpoint(value: str) -> float:
            seconds = float(value)
            if seconds == round(src_sec, 1):
                seconds = src_sec
            return seconds * factor

        start = _map_endpoint(match.group(1))
        end = _map_endpoint(match.group(2))
        return f"{start:.1f}-{end:.1f}秒"

    return _TIMELINE_WINDOW_RE.sub(_repl, prompt or "")


def _scale_video_to_duration(
    src: Path,
    dst: Path,
    target_sec: float,
) -> Path:
    """用 setpts 把成片时长 scale 到语音时长（整数秒 API → 小数秒口播）。"""
    raw_dur = probe_duration(src)
    if raw_dur <= 0 or target_sec <= 0:
        return src
    if abs(raw_dur - target_sec) <= 0.05:
        return src
    factor = target_sec / raw_dur
    dst.parent.mkdir(parents=True, exist_ok=True)
    logger.info(
        "agnes i2v time-scale: %.3fs -> %.3fs (setpts factor=%.6f)",
        raw_dur,
        target_sec,
        factor,
    )
    run_ffmpeg(
        [
            *ffmpeg_cmd_start(hwaccel=False),
            "-i",
            str(src),
            "-vf",
            f"setpts=PTS*{factor:.6f}",
            "-an",
            "-c:v",
            "libx264",
            "-crf",
            str(get_settings().ffmpeg_crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-t",
            f"{target_sec:.3f}",
            "-y",
            str(dst),
        ]
    )
    return dst


def _encode_image_data_uri(path: Path) -> str:
    """本地分镜图 → Data URI Base64（与 agnes-image-2.5-flash 文档一致）。"""
    mime, _ = mimetypes.guess_type(str(path))
    mime = mime or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _resolve_i2v_image(image_path: Path) -> str:
    """首帧一律用本地分镜图的 Data URI。侧车 CDN 交给国内站经常拉不到。"""
    logger.info(
        "agnes i2v image: using Data URI (%s, %s bytes)",
        image_path.name,
        image_path.stat().st_size,
    )
    return _encode_image_data_uri(image_path)


def _format_image_ref_for_log(image_ref: str) -> str:
    if image_ref.startswith("http"):
        return image_ref[:96]
    return f"data-uri({len(image_ref)} chars)"


def _strip_optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _normalize_submit_ids(
    *,
    video_id: str | None,
    task_id: str | None,
) -> tuple[str | None, str | None]:
    """纠正 submit 响应里被回填成 task id 的 video_id。

    Agnes 异步排队时常返回 video_id=task_xxx（与 id/task_id 相同），
    这不是可走 agnes-api?video_id= 的真实 video id，应归入 task_id，
    走 /videos/{task_id} 轮询。
    """
    if video_id and video_id.startswith("task_"):
        return None, task_id or video_id
    if video_id and task_id and video_id == task_id:
        return None, task_id
    return video_id, task_id


def _response_body(resp: requests.Response) -> dict | str | None:
    try:
        return resp.json()
    except Exception:
        return resp.text[:500]


def _body_summary_for_log(body: dict | str | None) -> str:
    """5xx body 摘要：优先 code/message（如 video_queue_full）。"""
    if isinstance(body, dict):
        code = str(body.get("code") or "").strip()
        message = str(body.get("message") or "").strip()
        detail = str(body.get("detail") or "").strip()
        parts = [p for p in (code, message or detail) if p]
        if parts:
            return " | ".join(parts)[:200]
        return str(body)[:200]
    if isinstance(body, str):
        return body[:200]
    return "-"


def _is_queue_pressure_body(body: dict | str | None) -> bool:
    """识别「队列压力」型 503：容量受限，稍后可重试，应按池轮换。

    已观测到两种 code（都属于容量型限流，而非网关故障）：

    - ``video_queue_full``（国际站）：``video queue is full, please retry later``
    - ``video_queue_unavailable``（国内站）：``视频队列暂不可用，请稍后重试``
    """
    if isinstance(body, dict):
        code = str(body.get("code") or "").lower()
        message = str(body.get("message") or "").lower()
        detail = str(body.get("detail") or "").lower()
        if code in _QUEUE_PRESSURE_CODES:
            return True
        text = f"{message} {detail}"
        return "queue is full" in text or "queue is not available" in text
    if isinstance(body, str):
        lowered = body.lower()
        return any(code in lowered for code in _QUEUE_PRESSURE_CODES) or (
            "queue is full" in lowered
        )
    return False


def _raise_i2v_api_error(phase: str, err: object, *, body: dict | None = None) -> None:
    raise_if_agnes_quota(body=body, message=str(err))
    if isinstance(err, dict):
        raise AgnesI2VError(
            f"agnes i2v {phase} error: {err.get('code')} - {err.get('message')}"
        )
    raise AgnesI2VError(f"agnes i2v {phase} error: {err}")


def _is_retriable_task_error(message: str) -> bool:
    lowered = message.lower()
    return any(token in lowered for token in _TASK_RETRY_TOKENS)


def _agnes_api_root(base_url: str) -> str:
    cleaned = base_url.rstrip("/")
    if cleaned.endswith("/v1"):
        return cleaned[:-3]
    return cleaned.rsplit("/", 1)[0]


def _loop_video_to_duration(
    raw_path: Path,
    *,
    work_dir: Path,
    segment_index: int,
    total_duration: float,
) -> Path:
    raw_dur = probe_duration(raw_path)
    if raw_dur <= 0 or total_duration <= raw_dur * 1.15:
        return raw_path
    loop = math.ceil(total_duration / raw_dur) - 1
    looped = work_dir / f"{segment_index}.agnes_loop.mp4"
    run_ffmpeg([
        *ffmpeg_cmd_start(hwaccel=False),
        "-stream_loop",
        str(loop),
        "-i",
        str(raw_path),
        "-c",
        "copy",
        "-y",
        str(looped),
    ])
    return looped


class AgnesClipProvider(ClipProvider):
    # 视频 RPM 按「限制池」计时：付费池（TokenPlan 5 RPM→12s）与免费池（1 RPM→60s）。
    # 官方：限制池按「密钥档位 × 站点」分池，同池多把 key 共用一个额度与队列。
    _submit_lock = Semaphore(value=1)
    _last_submit_at_by_pool: dict[str, float] = {}
    # 池冷却（429 或队列满）期内轮换到下一池；全部冷却才整批等待
    _cooldown_until_by_pool: dict[str, float] = {}
    # 池冷却成因：rate_limit（429）/ queue_full（503 容量型限流）
    _pool_cooldown_reason: dict[str, str] = {}
    # 上游 5xx 冷却：跨 key / 池 / 任务共享（换 key 对上游故障无效）
    _upstream_lock = Semaphore(value=1)
    _upstream_retry_at: float = 0.0
    _upstream_fail_streak: int = 0
    _upstream_queue_full: bool = False
    # 状态查询全局错峰，避免多路并发把 poll RPM 打爆
    _poll_lock = Semaphore(value=1)
    _last_poll_at = 0.0

    def __init__(self) -> None:
        settings = get_settings()
        base = settings.agnes_api_base_url.rstrip("/")
        self._create_url = f"{base}/videos"
        self._poll_root = _agnes_api_root(base)
        self._model = settings.agnes_video_model
        self._submit_interval = settings.agnes_submit_interval_sec
        self._free_submit_interval = settings.agnes_free_submit_interval_sec
        self._free_pool_shared = settings.agnes_free_pool_shared
        self._rate_limit_cooldown_sec = settings.agnes_video_rate_limit_cooldown_sec
        self._key_wait_budget_sec = settings.agnes_video_key_wait_budget_sec
        self._upstream_wait_budget_sec = settings.agnes_video_upstream_wait_budget_sec
        self._upstream_cooldown_base_sec = settings.agnes_video_upstream_cooldown_base_sec
        self._upstream_cooldown_max_sec = settings.agnes_video_upstream_cooldown_max_sec
        self._queue_full_cooldown_base_sec = settings.agnes_video_queue_full_cooldown_base_sec
        self._http_max_retries = settings.agnes_http_max_retries
        self._connect_timeout = settings.agnes_http_connect_timeout_sec
        self._submit_read_timeout = settings.agnes_http_submit_read_timeout_sec
        self._poll_read_timeout = settings.agnes_http_poll_read_timeout_sec
        self._download_timeout = settings.agnes_video_download_timeout_sec
        self._task_max_retries = settings.agnes_video_task_max_retries
        self._submit_max_retries = settings.agnes_video_submit_max_retries
        self._poll_max_attempts = settings.agnes_video_poll_max_attempts
        self._poll_interval_sec = settings.agnes_video_poll_interval_sec
        self._active_job_id: int | None = None
        self._last_video_url: str | None = None

    def _sync_endpoints_from_api_url(self, api_url: str) -> None:
        """备用域名切换后同步 videos 提交与 poll 根路径。"""
        base = agnes_api_base_from_url(api_url)
        if not base:
            return
        self._create_url = f"{base}/videos"
        self._poll_root = _agnes_api_root(base)

    def _raise_if_job_cancelled(self) -> None:
        if self._active_job_id is not None:
            job_cancel.raise_if_cancelled(self._active_job_id)

    def _pool_for_key(self, key_label: str) -> str:
        """key → 视频限制池（付费/免费 × 国际/国内）。"""
        return agnes_key_pool(key_label, free_shared=self._free_pool_shared)

    def _interval_for_pool(self, pool: str) -> float:
        """池内最小请求间隔：付费 TokenPlan 5 RPM→12s；免费 1 RPM→60s。"""
        if agnes_pool_is_paid(pool):
            return max(0.0, self._submit_interval)
        return max(0.0, self._free_submit_interval)

    def _mark_pool_cooldown(
        self,
        key_label: str,
        *,
        seconds: float | None = None,
        reason: str = "rate_limit",
    ) -> float:
        """冻结该池一个窗口，期间请求轮换到下一池；返回该池剩余冷却秒数。

        ``reason`` 区分 429（``rate_limit``，受密钥等待预算约束）与
        队列满（``queue_full``，受上游等待预算约束），两者预算口径不同。
        """
        pool = self._pool_for_key(key_label)
        secs = self._rate_limit_cooldown_sec if seconds is None else float(seconds)
        until = time.monotonic() + max(0.0, secs)
        if until > self._cooldown_until_by_pool.get(pool, 0.0):
            self._cooldown_until_by_pool[pool] = until
            self._pool_cooldown_reason[pool] = reason
        return max(0.0, until - time.monotonic())

    def _pool_cooldown_left(self, key_label: str) -> float:
        pool = self._pool_for_key(key_label)
        return max(0.0, self._cooldown_until_by_pool.get(pool, 0.0) - time.monotonic())

    def _pool_queue_full_cooling(self, keys: list[AgnesApiKey]) -> bool:
        """是否所有池都在「队列满」冷却中（决定按上游预算等待）。"""
        cls = type(self)
        for key in keys:
            pool = self._pool_for_key(key.label)
            if self._pool_cooldown_left(key.label) <= 0:
                return False
            if cls._pool_cooldown_reason.get(pool) != "queue_full":
                return False
        return True

    def _upstream_cooldown_left(self) -> float:
        return max(0.0, type(self)._upstream_retry_at - time.monotonic())

    def _note_upstream_failure(self, *, queue_full: bool = False) -> float:
        """上游全局冷却指数退避（带抖动），返回本次冷却秒数。

        ``queue_full`` 表示**四个限制池全部**报队列满，此时单池轮换已无出路，
        才升级为全局冷却，基准取队列满专用值（排空是分钟级）。
        """
        base = (
            self._queue_full_cooldown_base_sec
            if queue_full
            else self._upstream_cooldown_base_sec
        )
        with self._upstream_lock:
            cls = type(self)
            cls._upstream_fail_streak += 1
            cls._upstream_queue_full = queue_full
            delay = min(
                base * (2 ** (cls._upstream_fail_streak - 1)),
                self._upstream_cooldown_max_sec,
            )
            delay *= random.uniform(0.8, 1.2)
            cls._upstream_retry_at = max(cls._upstream_retry_at, time.monotonic() + delay)
            streak = cls._upstream_fail_streak
        logger.warning(
            "agnes upstream unavailable (%s): streak=%s, global cooldown %.0fs",
            "all pools queue full" if queue_full else "gateway 5xx",
            streak,
            delay,
        )
        return delay

    def _note_upstream_success(self) -> None:
        with self._upstream_lock:
            cls = type(self)
            if cls._upstream_fail_streak or cls._upstream_retry_at:
                logger.info(
                    "agnes upstream recovered after %s failure(s)", cls._upstream_fail_streak
                )
            cls._upstream_fail_streak = 0
            cls._upstream_retry_at = 0.0
            cls._upstream_queue_full = False

    @classmethod
    def upstream_backpressure_active(cls) -> bool:
        """是否有未消散的上游冷却（队列满/5xx）。

        供并发层降速：队列满时提交越多越糟，批量应退回串行。
        """
        return time.monotonic() < cls._upstream_retry_at

    @classmethod
    def upstream_queue_full_active(cls) -> bool:
        """当前冷却是否由「视频队列满」引起。"""
        return cls.upstream_backpressure_active() and cls._upstream_queue_full

    def _wait_for_upstream(self, deadline: float) -> None:
        """冷却期内等待上游恢复；超出预算则抛 AgnesUpstreamUnavailable。"""
        while True:
            self._raise_if_job_cancelled()
            left = self._upstream_cooldown_left()
            if left <= 0:
                return
            if time.monotonic() + left > deadline:
                reason = "视频队列满" if type(self)._upstream_queue_full else "上游 5xx"
                raise AgnesUpstreamUnavailable(
                    f"agnes upstream unavailable: {reason}，等待超过 "
                    f"{self._upstream_wait_budget_sec / 60:.0f} 分钟预算，"
                    f"已重试 {type(self)._upstream_fail_streak} 次",
                    queue_full=type(self)._upstream_queue_full,
                )
            logger.warning("agnes upstream cooling: wait %.0fs before retry", left)
            time.sleep(left)
            self._raise_if_job_cancelled()

    def _throttle_submit(self, key_label: str = "primary") -> None:
        """提交闸门：按池记账，首次提交、重试、换域名重试都要过这里。"""
        self._raise_if_job_cancelled()
        pool = self._pool_for_key(key_label)
        interval = self._interval_for_pool(pool)
        with self._submit_lock:
            now = time.monotonic()
            wait = max(
                self._cooldown_until_by_pool.get(pool, 0.0) - now,
                interval - (now - self._last_submit_at_by_pool.get(pool, 0.0)),
                0.0,
            )
            if wait > 0:
                logger.info(
                    "agnes i2v throttle (%s pool): wait %.1fs (interval=%.1fs)",
                    pool,
                    wait,
                    interval,
                )
                time.sleep(wait)
                self._raise_if_job_cancelled()
            self._last_submit_at_by_pool[pool] = time.monotonic()

    def _throttle_poll(self) -> None:
        """多路 i2v 共用同一状态查询节奏，避免 status query 429。"""
        self._raise_if_job_cancelled()
        interval = max(0.0, self._poll_interval_sec)
        with self._poll_lock:
            elapsed = time.monotonic() - self._last_poll_at
            if elapsed < interval:
                wait = interval - elapsed
                logger.debug(
                    "agnes i2v poll throttle: wait %.1fs (interval=%.1fs)",
                    wait,
                    interval,
                )
                time.sleep(wait)
                self._raise_if_job_cancelled()
            AgnesClipProvider._last_poll_at = time.monotonic()

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        json: dict | None = None,
        max_retries: int | None = None,
        timeout: float | tuple[float, float] | None = None,
        label: str = "request",
        key_label: str | None = None,
    ) -> requests.Response:
        retries = self._submit_max_retries if label == "submit" and max_retries is None else (
            max_retries if max_retries is not None else self._http_max_retries
        )
        read_timeout = self._submit_read_timeout if label == "submit" else self._poll_read_timeout
        req_timeout = timeout if timeout is not None else (self._connect_timeout, read_timeout)
        last_exc: Exception | None = None
        # 末次响应状态码：重试耗尽时用它判断是否算「上游不可用」
        last_status: int | None = None
        host_failover_tried: set[str] = {url}
        retryable_hits = 0

        for attempt in range(retries):
            try:
                if key_label:
                    # 每一次请求（含重试与换域名）都按池记账，勿只挡首次提交
                    self._throttle_submit(key_label)
                resp = requests.request(
                    method, url, headers=headers or {}, json=json, timeout=req_timeout
                )
                last_status = resp.status_code
                if resp.status_code in _RETRYABLE_HTTP:
                    retryable_hits += 1
                    body = _response_body(resp)
                    body_txt = _body_summary_for_log(body)
                    queue_full = _is_queue_pressure_body(body)
                    # 5xx 的 body 必须留痕：503 的真身往往是容量型限流
                    # （video_queue_full / video_queue_unavailable），
                    # 只记状态码会把「本池不收」误判成「网关故障」。
                    logger.warning(
                        "agnes %s %s %s, body=%s, retry %s/%s",
                        label,
                        resp.status_code,
                        url,
                        body_txt,
                        attempt + 1,
                        retries,
                    )
                    alt = None
                    # 队列满与域名无关（同后端），且换域名只会加重队列
                    if resp.status_code == 503 and not queue_full:
                        alt = agnes_apply_host_failover(
                            url,
                            host_failover_tried,
                            reason="503",
                            tag=f"i2v {label}",
                            on_switch=self._sync_endpoints_from_api_url,
                        )
                    # 提交：队列满立刻停手，或两个域名都 5xx 即视为上游不可用
                    if label == "submit" and (queue_full or retryable_hits >= 2):
                        detail = "queue pressure" if queue_full else "both domains 5xx"
                        raise AgnesUpstreamUnavailable(
                            "agnes upstream unavailable: HTTP "
                            f"{resp.status_code} ({detail}, body={body_txt}, "
                            f"tries={attempt + 1}, url={url})",
                            queue_full=queue_full,
                        )
                    if alt:
                        url = alt
                        continue
                    wait = _backoff_seconds(attempt)
                    time.sleep(wait)
                    continue
                if label == "submit" and resp.status_code == 400:
                    body = _response_body(resp)
                    if is_agnes_source_unavailable(body=body):
                        # 400 换 URL 重试没有意义，交给上层换 Key 或失败
                        raise AgnesSourceUnavailable(
                            "agnes source_unavailable: " + _body_summary_for_log(body)
                        )
                    raise_if_agnes_quota(status_code=resp.status_code, body=body)
                    raise AgnesInvalidRequest("agnes i2v invalid request: " + _body_summary_for_log(body))
                if resp.status_code == 429:
                    body = _response_body(resp)
                    # 429=RPM 窗口：冻结该池并立刻换下一把 key，不在同 key 上睡满窗口
                    if key_label:
                        cooldown = self._mark_pool_cooldown(
                            key_label, seconds=_rate_limit_wait_seconds(resp, self._rate_limit_cooldown_sec),
                        )
                        logger.warning(
                            "agnes %s %s rate limited (%s pool): cooldown %.0fs, switch key",
                            label,
                            url,
                            self._pool_for_key(key_label),
                            cooldown,
                        )
                    raise_if_agnes_quota(status_code=resp.status_code, body=body)
                if not resp.ok:
                    raise_if_agnes_quota(
                        status_code=resp.status_code,
                        body=_response_body(resp),
                    )
                resp.raise_for_status()
                return resp
            except AgnesQuotaExceeded:
                raise
            except (AgnesSourceUnavailable, AgnesInvalidRequest):
                raise
            except requests.Timeout as exc:
                last_exc = exc
                alt = agnes_apply_host_failover(
                    url,
                    host_failover_tried,
                    reason="timeout",
                    tag=f"i2v {label}",
                    on_switch=self._sync_endpoints_from_api_url,
                )
                if alt:
                    url = alt
                    continue
                wait = _backoff_seconds(attempt, is_timeout=True)
                hint = "（异步 API 提交应秒级返回 video_id）" if label == "submit" else ""
                logger.warning(
                    "agnes %s %s %s read timeout%s: %s, retry %s/%s in %ss",
                    label,
                    method,
                    url,
                    hint,
                    exc,
                    attempt + 1,
                    retries,
                    wait,
                )
                time.sleep(wait)
            except requests.RequestException as exc:
                last_exc = exc
                if agnes_quota_exceeded_from_exception(exc):
                    raise AgnesQuotaExceeded(str(exc)) from exc
                wait = _backoff_seconds(attempt)
                detail = ""
                if isinstance(exc, requests.HTTPError) and exc.response is not None:
                    try:
                        detail = f" body={exc.response.text[:500]}"
                    except Exception:
                        detail = " body=<unreadable>"
                logger.warning(
                    "agnes %s %s %s error: %s%s, retry %s/%s in %ss",
                    label,
                    method,
                    url,
                    exc,
                    detail,
                    attempt + 1,
                    retries,
                    wait,
                )
                time.sleep(wait)

        if last_status in _RETRYABLE_HTTP or isinstance(
            last_exc, requests.ConnectionError
        ):
            raise AgnesUpstreamUnavailable(
                "agnes upstream unavailable: "
                f"last_status={last_status} after {retries} tries: {url}"
            ) from last_exc
        if last_exc:
            if isinstance(last_exc, JobStageFailureError):
                raise last_exc
            raise AgnesI2VError(str(last_exc)) from last_exc
        raise AgnesI2VError(f"agnes request failed after {retries} retries: {url}")

    @staticmethod
    def _extract_video_url(body: dict) -> str | None:
        for key in ("remixed_from_video_id", "video_url", "url"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        # completed 返回体有时把地址嵌在 output/metadata 里（如 metadata.url）
        for nested_key in ("output", "metadata"):
            nested = body.get(nested_key)
            if not isinstance(nested, dict):
                continue
            for key in ("video_url", "url"):
                value = nested.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None

    def _build_i2v_payload(
        self,
        *,
        prompt: str,
        image_ref: str,
        seconds: str,
        aspect_ratio: str,
    ) -> dict:
        return {
            "model": self._model,
            "prompt": prompt,
            "mode": _I2V_MODE,
            "seconds": seconds,
            "size": _FLASH_SIZE,
            "first_frame": image_ref,
            "n": 1,
        }

    def _with_api_key_fallback(self, operation: Callable[[AgnesApiKey], Path]) -> Path:
        """按 key 链轮询四池：跳过冷却中的池；四池皆冷却才整体等待。

        三类等待分开计时：

        - **429（配额/限流）**：冻结该池并换下一把 key，等待受
          ``AGNES_VIDEO_KEY_WAIT_BUDGET_SEC`` 约束；
        - **队列压力（503 video_queue_full / video_queue_unavailable）**：
          按池计，冻结该池后轮换到下一池（两个站点、付费/免费四池队列
          彼此独立）；四池都不收才进全局冷却，等待受
          ``AGNES_VIDEO_UPSTREAM_WAIT_BUDGET_SEC`` 约束（默认 60 分钟），
          超预算才失败；
        - **其它上游 5xx（网关故障）**：换 key、换站点皆无效，直接进全局
          冷却，同样受上游等待预算约束。
        """
        keys = agnes_api_keys()
        if not keys:
            raise AgnesI2VError(
                "AGNES_API_KEY / AGNES_FREE_API_KEY / "
                "AGNES_CN_FREE_API_KEY 未配置，无法调用 Agnes 图生视频"
            )

        # 密钥等待预算从首次实际等待开始计时；请求耗时不应使一次
        # 合法的 300 秒 Retry-After 刚收到就超过默认 300 秒预算。
        quota_deadline: float | None = None
        upstream_deadline = time.monotonic() + max(0.0, self._upstream_wait_budget_sec)
        last_exc: Exception | None = None
        while True:
            # 别的分镜/任务刚撞过网关 5xx：先等冷却，别拿本次提交去试探
            self._wait_for_upstream(upstream_deadline)
            queue_full_seen = False
            for idx, key in enumerate(keys):
                cooling = self._pool_cooldown_left(key.label)
                if cooling > 0:
                    logger.info(
                        "agnes %s key skipped (%s pool cooling %.1fs)",
                        key.label,
                        self._pool_for_key(key.label),
                        cooling,
                    )
                    continue
                try:
                    result = operation(key)
                    self._note_upstream_success()
                    return result
                except (AgnesContentPolicyError, AgnesInvalidRequest):
                    raise
                except AgnesUpstreamUnavailable as exc:
                    last_exc = exc
                    if not exc.queue_full:
                        # 网关 5xx：换 key 无效，进全局冷却后重试
                        self._note_upstream_failure(queue_full=False)
                        break
                    # 队列满按池计：冻结该池、轮换到下一池，先别惊动全局冷却
                    queue_full_seen = True
                    cooled = self._mark_pool_cooldown(
                        key.label,
                        seconds=self._queue_full_pool_cooldown_sec(),
                        reason="queue_full",
                    )
                    logger.warning(
                        "agnes %s key queue full (%s pool), rotate to next pool "
                        "(pool cooling %.0fs)",
                        key.label,
                        self._pool_for_key(key.label),
                        cooled,
                    )
                except Exception as exc:
                    last_exc = exc
                    if not agnes_should_switch_key(exc):
                        raise
                    if idx < len(keys) - 1:
                        logger.warning(
                            "agnes %s key failed (%s), switching to backup",
                            key.label,
                            type(exc).__name__,
                        )
            else:
                # key 链走完（无 break）：四池要么冷却、要么都满
                cooldowns = [
                    left
                    for left in (self._pool_cooldown_left(k.label) for k in keys)
                    if left > 0
                ]
                if not cooldowns:
                    break
                all_queue_full = self._pool_queue_full_cooling(keys)
                if all_queue_full:
                    # 四池皆满：升级为全局冷却，让并发层也看到背压
                    self._note_upstream_failure(queue_full=True)
                sleep_for = min(cooldowns)
                # 有池因队列满而冷却时按上游预算等（60 分钟），
                # 纯 429 冷却仍按密钥预算等
                queue_cooling = queue_full_seen or any(
                        self._pool_cooldown_left(key.label) > 0
                        and self._pool_cooldown_reason.get(self._pool_for_key(key.label)) == "queue_full"
                        for key in keys
                )
                if queue_cooling:
                    deadline = upstream_deadline
                else:
                    if quota_deadline is None:
                        quota_deadline = time.monotonic() + max(0.0, self._key_wait_budget_sec)
                    deadline = quota_deadline
                if time.monotonic() + sleep_for > deadline:
                    logger.warning(
                        "agnes video pools busy: %.1fs wait exceeds budget, giving up",
                        sleep_for,
                    )
                    break
                logger.warning(
                    "agnes video pools busy: all pools cooling, wait %.1fs then retry",
                    sleep_for,
                )
                time.sleep(sleep_for)
                self._raise_if_job_cancelled()

        if last_exc is not None:
            raise last_exc
        raise AgnesI2VError("agnes i2v failed: all keys rate limited")

    def _queue_full_pool_cooldown_sec(self) -> float:
        """单池队列满后的冷却时长（比网关 5xx 基准长，排空是分钟级）。"""
        return max(0.0, self._queue_full_cooldown_base_sec)

    def _generate_raw_with_key(
        self,
        api_key: AgnesApiKey,
        image_path: Path,
        prompt: str,
        output_path: Path,
        *,
        seconds: str,
        aspect_ratio: str,
        segment_index: int | None = None,
    ) -> Path:
        base = agnes_key_base_url(api_key)
        self._create_url = f"{base}/videos"
        self._poll_root = _agnes_api_root(base)
        image_ref = _resolve_i2v_image(image_path)
        headers = agnes_auth_header(api_key.value, extra={"Connection": "close"})
        payload = self._build_i2v_payload(
            prompt=prompt,
            image_ref=image_ref,
            seconds=seconds,
            aspect_ratio=aspect_ratio,
        )
        logger.info(
            "agnes i2v submit (%s key): model=%s mode=%s seconds=%s size=%s "
            "canvas_ratio=%s (follows first frame) image=%s prompt_chars=%s",
            api_key.label,
            self._model,
            _I2V_MODE,
            seconds,
            _FLASH_SIZE,
            aspect_ratio,
            _format_image_ref_for_log(image_ref),
            len(prompt),
        )

        max_attempts = max(1, self._task_max_retries)
        last_exc: Exception | None = None
        for attempt in range(max_attempts):
            try:
                return self._submit_and_poll(
                    headers=headers,
                    payload=payload,
                    output_path=output_path,
                    segment_index=segment_index,
                    key_label=api_key.label,
                )
            except AgnesQuotaExceeded:
                raise
            except (AgnesSourceUnavailable, AgnesInvalidRequest):
                raise
            except RuntimeError as exc:
                last_exc = exc
                msg = str(exc)
                if agnes_quota_exceeded_from_exception(exc):
                    raise AgnesQuotaExceeded(msg) from exc
                if attempt >= max_attempts - 1 or not _is_retriable_task_error(msg):
                    raise
                wait = 10 * (attempt + 1)
                logger.warning(
                    "agnes i2v attempt %s/%s failed, retry in %ss: %s",
                    attempt + 1,
                    max_attempts,
                    wait,
                    msg[:200],
                )
                time.sleep(wait)

        if last_exc:
            raise last_exc
        raise AgnesI2VError("agnes i2v failed without exception")

    def _generate_raw(
        self,
        image_path: Path,
        prompt: str,
        output_path: Path,
        *,
        seconds: str,
        aspect_ratio: str,
        segment_index: int | None = None,
    ) -> Path:
        return self._with_api_key_fallback(
            lambda key: self._generate_raw_with_key(
                key,
                image_path,
                prompt,
                output_path,
                seconds=seconds,
                aspect_ratio=aspect_ratio,
                segment_index=segment_index,
            )
        )

    def _submit_task(
        self,
        *,
        headers: dict,
        payload: dict,
        key_label: str | None = None,
    ) -> tuple[str | None, str | None, str, dict]:
        resp = self._request(
            "POST",
            self._create_url,
            headers=headers,
            json=payload,
            label="submit",
            key_label=key_label,
        )
        body = resp.json()
        if body.get("error"):
            _raise_i2v_api_error("submit", body["error"], body=body)

        video_id, task_id = _normalize_submit_ids(
            video_id=_strip_optional_str(body.get("video_id")),
            task_id=_strip_optional_str(body.get("task_id") or body.get("id")),
        )
        if not video_id and not task_id:
            raise AgnesI2VError(f"agnes i2v submit missing task id: {body}")

        state = str(body.get("status") or "queued")
        # 日志约定：video_id=Agnes 侧 id，task_id=本地 DB 主键
        agnes_id = video_id or task_id
        logger.info(
            "agnes i2v task queued (async): video_id=%s task_id=%s status=%s",
            agnes_id or "-",
            self._active_job_id if self._active_job_id is not None else "-",
            state,
        )
        return video_id, task_id, state, body

    def _poll_url(self, video_id: str | None, task_id: str | None) -> str:
        # Flash keyframe：推荐 video_id + model_name；task_id 作兼容回退
        if video_id:
            return (
                f"{self._poll_root}/agnesapi?"
                f"{urlencode({'video_id': video_id, 'model_name': self._model})}"
            )
        if task_id:
            return f"{self._create_url}/{task_id}"
        raise AgnesI2VError("agnes poll missing both video_id and task_id")

    def _download_video(self, poll: dict, output_path: Path, task_label: str) -> Path:
        video_url = self._extract_video_url(poll)
        if not video_url:
            logger.error(
                "agnes i2v task %s completed but missing video url, body=%s",
                task_label,
                repr(poll)[:800],
            )
            raise AgnesI2VError(f"agnes i2v task {task_label} completed but missing video url")
        self._last_video_url = video_url
        video = requests.get(
            video_url,
            timeout=(self._connect_timeout, self._download_timeout),
        )
        video.raise_for_status()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(video.content)
        return output_path

    def _poll_task(
        self,
        *,
        headers: dict,
        video_id: str | None,
        task_id: str | None,
        output_path: Path,
        segment_index: int | None = None,
    ) -> Path:
        agnes_id = video_id or task_id or "unknown"
        state = "queued"
        for poll_idx in range(self._poll_max_attempts):
            self._raise_if_job_cancelled()
            self._throttle_poll()
            try:
                poll_resp = self._request(
                    "GET",
                    self._poll_url(video_id, task_id),
                    headers={**headers, "Connection": "close"},
                    label="poll",
                )
                poll = poll_resp.json()
                if poll.get("error"):
                    _raise_i2v_api_error("poll", poll["error"], body=poll)
            except AgnesQuotaExceeded as exc:
                # 状态查询限流：退避后继续轮询，不要切 key / 整批失败
                wait = max(self._poll_interval_sec, 15.0) * (1 + poll_idx % 3)
                logger.warning(
                    "agnes i2v poll rate-limited (%s), retry in %.0fs: %s",
                    agnes_id,
                    wait,
                    str(exc)[:160],
                )
                time.sleep(wait)
                continue

            self._raise_if_job_cancelled()
            state = str(poll.get("status") or "unknown")
            if poll_idx % 4 == 0 and state not in _TERMINAL_POLL_STATES:
                logger.info(
                    "agnes i2v polling... seg=%s task_id=%s video_id=%s state=%s "
                    "(~%ss)",
                    segment_index if segment_index is not None else "?",
                    self._active_job_id if self._active_job_id is not None else "?",
                    agnes_id,
                    state,
                    int((poll_idx + 1) * self._poll_interval_sec),
                )
            if state == "completed":
                return self._download_video(poll, output_path, agnes_id)
            if state == "failed":
                err = poll.get("error")
                detail = err if isinstance(err, str) else repr(err)
                raise AgnesI2VError(f"agnes i2v task {agnes_id} failed: {detail}")

        raise AgnesI2VError(f"agnes i2v task {agnes_id} timeout, last state={state}")

    def _ask_vl_content(
        self,
        *,
        system: str,
        question: str,
        frames: list[str],
        tag: str,
    ) -> str | None:
        """抽帧问 VL，返回回复正文；调用失败返回 None。"""
        settings = get_settings()
        keys = agnes_api_keys()
        if not keys:
            return None
        content: list[dict] = [{"type": "text", "text": question}]
        content.extend(
            {"type": "image_url", "image_url": {"url": uri}} for uri in frames
        )
        payload = {
            "model": settings.agnes_vl_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            # agnes-2.0-flash 强制思考且无法关闭，预算须容纳思考过程，
            # 否则 content 恒为空（finish_reason=length）
            "max_tokens": 16384,
        }
        for api_key in keys:
            url = f"{agnes_key_base_url(api_key, settings)}/chat/completions"
            host_failover_tried: set[str] = {url}
            for attempt in range(_VL_MAX_ATTEMPTS):
                self._raise_if_job_cancelled()
                try:
                    resp = llm_http_post(
                        url, provider="agnes", operation=tag, key_label=api_key.label,
                        job_id=self._active_job_id, attempt=attempt + 1, retry_reason="upstream_retry" if attempt else None,
                        headers=agnes_auth_header(api_key.value),
                        json=payload,
                        timeout=(self._connect_timeout, _VL_READ_TIMEOUT_SEC),
                    )
                    self._raise_if_job_cancelled()
                    if resp.status_code == 503:
                        alt = agnes_apply_host_failover(
                            url,
                            host_failover_tried,
                            reason="503",
                            tag=tag,
                        )
                        if alt:
                            url = alt
                            continue
                    if not resp.ok:
                        if resp.status_code in _RETRYABLE_HTTP and attempt + 1 < _VL_MAX_ATTEMPTS:
                            wait = _backoff_seconds(attempt)
                            logger.warning(
                                "%s http %s (%s key), retry %s/%s in %ss",
                                tag,
                                resp.status_code,
                                api_key.label,
                                attempt + 1,
                                _VL_MAX_ATTEMPTS,
                                wait,
                            )
                            time.sleep(wait)
                            continue
                        logger.warning(
                            "%s http %s (%s key)",
                            tag,
                            resp.status_code,
                            api_key.label,
                        )
                        break
                    choice = resp.json().get("choices", [{}])[0]
                    if choice.get("finish_reason") not in (None, "stop"):
                        logger.warning("%s reply did not finish normally: %s", tag, choice.get("finish_reason"))
                        return None
                    msg = choice.get("message") or {}
                    reply = (msg.get("content") or "").strip()
                    if not reply:
                        reasoning = (msg.get("reasoning_content") or "").strip()
                        if len(reasoning) <= 20:
                            reply = reasoning
                    return reply or None
                except JobCancelledError:
                    raise
                except requests.Timeout as exc:
                    self._raise_if_job_cancelled()
                    alt = agnes_apply_host_failover(
                        url,
                        host_failover_tried,
                        reason="timeout",
                        tag=tag,
                    )
                    if alt:
                        url = alt
                        continue
                    wait = _backoff_seconds(attempt)
                    if attempt + 1 < _VL_MAX_ATTEMPTS:
                        logger.warning(
                            "%s timeout (%s key), retry %s/%s "
                            "in %ss (read=%ss): %s",
                            tag,
                            api_key.label,
                            attempt + 1,
                            _VL_MAX_ATTEMPTS,
                            wait,
                            int(_VL_READ_TIMEOUT_SEC),
                            exc,
                        )
                        time.sleep(wait)
                        continue
                    logger.warning(
                        "%s timeout exhausted (%s key, "
                        "read=%ss, attempts=%s): %s",
                        tag,
                        api_key.label,
                        int(_VL_READ_TIMEOUT_SEC),
                        _VL_MAX_ATTEMPTS,
                        exc,
                    )
                except Exception as exc:
                    self._raise_if_job_cancelled()
                    logger.warning(
                        "%s call failed (%s key): %s",
                        tag,
                        api_key.label,
                        exc,
                    )
                    break
        return None

    def _ask_vl_speaking_sides(
        self, question: str, frames: list[str]
    ) -> set[str] | None:
        """分批检查并合并说话人；任一批未知都不能当作完成质检。"""
        if not frames:
            return None
        sides: set[str] = set()
        for batch in _vl_frame_batches(frames):
            reply = self._ask_vl_content(
                system=_MOUTH_VERIFY_SYSTEM,
                question=question,
                frames=batch,
                tag="mouth verify vl",
            )
            observed = _parse_speaking_sides(reply or "")
            if observed is None:
                logger.warning("mouth verify vl reply unparsable: %s", str(reply)[:80])
                return None
            sides.update(observed)
        return sides

    def _record_mouth_recheck_evidence(
        self, reply: str, *, finish: str | None, frames: list[str], batch_index: int,
        expected_side: str | None, expected_role: str | None, parsed: bool,
    ) -> None:
        job_id = getattr(self, "_active_job_id", None)
        if not isinstance(job_id, int) or job_id <= 0:
            return
        try:
            path = get_settings().root_dir / "data" / "media" / str(job_id) / "mouth-recheck-evidence.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            record = {"at": datetime.now(timezone.utc).isoformat(), "batch_index": batch_index,
                      "frame_hashes": [hashlib.sha256(frame.encode()).hexdigest() for frame in frames],
                      "finish_reason": finish, "expected_side": expected_side, "expected_role": expected_role,
                      "protocol_valid": parsed, "raw_reply": reply}
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except (OSError, TypeError, AttributeError):
            logger.warning("mouth recheck evidence persistence failed", exc_info=True)

    def _recheck_mouth_motion(
        self, frames: list[str], *, expected_side: str | None = None, expected_role: str | None = None,
    ) -> set[str] | None:
        """OpenCode Go 独立复检一次；不用直连 DeepSeek，也不循环问到通过。"""
        if len(frames) < 2 or not get_settings().opencode_go_api_key:
            return None
        from app.services.llm.llm_opencode_go import OpenCodeGoClient

        client = OpenCodeGoClient()
        speaking: set[str] = set()
        cast: set[str] | None = None
        uncertain = False
        expected_known_all = expected_side is not None
        unknown_sides: set[str] = set()
        ambiguous = False
        incomplete = False
        expected_identity = expected_side
        for batch_index, batch in enumerate(_vl_frame_batches(frames)):
            self._raise_if_job_cancelled()
            try:
                with llm_call_context(job_id=self._active_job_id, stage="mouth_recheck"):
                    reply, finish = client.chat_messages(
                        [
                            {"role": "system", "content": _MOUTH_RECHECK_SYSTEM},
                            {"role": "user", "content": [
                                {"type": "text", "text": f"共{len(batch)}帧，按顺序检查全部人物嘴部变化。"},
                                *[{"type": "image_url", "image_url": {"url": uri}} for uri in batch],
                            ]},
                        ],
                        max_tokens=4096, thinking_enabled=False, temperature=0,
                    )
            except JobCancelledError:
                raise
            except Exception as exc:
                logger.warning("mouth recheck OpenCode Go unavailable (%s)", type(exc).__name__)
                return None
            self._raise_if_job_cancelled()
            try:
                body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip()))
                rows = body.get("people") if isinstance(body, dict) else None
                use_roles = isinstance(rows, list) and any(isinstance(row, dict) and "role" in row for row in rows)
                # Four people cannot be matched to a legacy left/middle/right actor hint.
                if isinstance(rows, list) and len(rows) == 4 and not use_roles and expected_role is not None:
                    use_roles = True
            except (ValueError, TypeError):
                use_roles = False
            expected_identity = f"role:{expected_role}" if use_roles and expected_role is not None else expected_side
            parsed = _parse_mouth_observations(reply, len(batch), by_role=use_roles) if finish == "stop" else None
            self._record_mouth_recheck_evidence(reply, finish=finish, frames=batch, batch_index=batch_index,
                                                expected_side=expected_side, expected_role=expected_role,
                                                parsed=parsed is not None)
            if parsed is None:
                logger.warning("mouth recheck OpenCode Go evidence incomplete: %s", reply[:500])
                return None
            observed, people, unknown, complete = parsed
            ambiguous |= bool(getattr(unknown, "ambiguous", set()))
            incomplete |= not complete
            uncertain |= not complete or bool(unknown)
            unknown_sides.update(unknown)
            expected_known_all &= expected_identity in people and expected_identity not in unknown
            if cast is not None and people != cast:
                logger.warning("mouth recheck OpenCode Go cast changed across batches")
                return None
            cast = people
            speaking.update(observed)
            logger.info("mouth recheck OpenCode Go evidence: %s", reply)
        if uncertain:
            # 可见的错误发言者优先；遮挡不等于静音，也不等于说话人错位。
            wrong_speaker = expected_identity is not None and bool(speaking - {expected_identity})
            missing_speech = expected_known_all and expected_identity not in speaking
            if wrong_speaker or missing_speech:
                return speaking
            if ambiguous or incomplete:
                return None
            if expected_identity is not None and cast and expected_identity in cast and unknown_sides:
                return _MouthMotionNotApplicable(speaking)
            return None
        return speaking

    def _verify_mouth_motion(
        self,
        sampled: list[tuple[float, float, str, list[str]]],
        *,
        segment_index: int,
    ) -> bool:
        """用已抽帧问 VL 说话人是否开口；全窗口通过返回 True。"""
        if not sampled:
            raise AgnesI2VError(f"clip {segment_index}: 口型质检未完成，未取得抽帧")
        for start, end, label, frames in sampled:
            if not label:
                continue
            if len(frames) < 2:
                raise AgnesI2VError(f"clip {segment_index}: 口型质检未完成，说话窗口抽帧不足")
            question = (
                "这些图按时间顺序取自同一段视频 "
                f"{start:.1f}-{end:.1f} 秒。逐人对比跨帧嘴部变化，谁有说话口型变化？"
                "按实际人数位置回答；四人依次为最左侧、左中、右中、最右侧；多人用顿号列出，无人或无法判断也可。"
            )
            with llm_call_context(resource=f"segment:{segment_index} window:{start:g}-{end:g}"):
                sides = self._ask_vl_speaking_sides(question, frames)
            expected_side = _mouth_expected_position(label)
            expected_role = next((role for role in _MOUTH_ROLES if label.endswith(role)), None)
            if expected_side is None:
                raise AgnesI2VError(f"clip {segment_index}: 口型质检未完成，无法识别预期人物位置")
            ok = sides == {expected_side}
            logger.info(
                "clip %s mouth verify %.1f-%.1fs expect=%s vl=%s: %s",
                segment_index,
                start,
                end,
                label,
                "/".join(sorted(sides)) if sides else ("?" if sides is None else "无人"),
                "ok" if ok else "SPEAKING SIDES MISMATCH",
            )
            if not ok:
                # 原样复用初检的 640px 抽帧，仅换独立模型，不放大、不重新抽帧。
                # 遮挡/不清晰记为不适用；接口或证据格式错误仍保留候选待处理。
                with llm_call_context(resource=f"segment:{segment_index} window:{start:g}-{end:g}"):
                    rechecked = self._recheck_mouth_motion(frames, expected_side=expected_side, expected_role=expected_role)
                if rechecked is None:
                    raise AgnesI2VError(f"clip {segment_index}: 口型复检未完成，未取得完整有效证据")
                if isinstance(rechecked, _MouthMotionNotApplicable):
                    logger.info(
                        "clip %s mouth review %.1f-%.1fs expect=%s: not_applicable (occluded or unclear)",
                        segment_index, start, end, label,
                    )
                    record_llm_decision(
                        operation="mouth_verify", job_id=self._active_job_id,
                        resource=f"segment:{segment_index} window:{start:g}-{end:g}",
                        action="not_applicable", reason="mouth_occluded_or_unclear", attempt=1,
                    )
                    continue
                expected = {f"role:{expected_role}"} if any(x.startswith("role:") for x in rechecked) else {expected_side}
                ok = rechecked == expected
                logger.info(
                    "clip %s mouth recheck %.1f-%.1fs expect=%s opencode=%s: %s",
                    segment_index, start, end, label,
                    "/".join(sorted(rechecked)) or "无人", "ok" if ok else "SPEAKING SIDES MISMATCH",
                )
                if not ok:
                    return False
        return True

    def _verify_no_burned_subtitles(
        self,
        frames: list[str],
        *,
        segment_index: int,
    ) -> bool:
        """有字幕返回 False；无帧或 VL 无有效判断时停止，不重抽视频。"""
        if not frames:
            raise AgnesI2VError(f"clip {segment_index}: 字幕质检未完成，未取得抽帧")
        question = (
            "这些图按时间顺序取自同一段视频。"
            "画面上有没有烧录字幕、汉字、拼音或对白条？"
            "回答「有字幕」或「无字幕」。"
        )
        for batch in _vl_frame_batches(frames):
            reply = self._ask_vl_content(
                system=_SUBTITLE_VERIFY_SYSTEM,
                question=question,
                frames=batch,
                tag="subtitle verify vl",
            )
            hit = _parse_subtitle_hit(reply or "")
            if hit is None:
                raise AgnesI2VError(f"clip {segment_index}: 字幕质检未完成，接口无有效判断")
            logger.info(
                "clip %s subtitle verify vl=%s: %s",
                segment_index,
                (reply or "?")[:20],
                "BURNED SUBTITLES" if hit else "ok",
            )
            if hit:
                reply = opencode_visual_review(
                    system=("你是独立画面文字检查员。逐帧检查所有可读文字，包括字幕、水印、对白条、"
                            "道具、牌子或包装上的文字；道具文字也不允许。纹理不算文字。"
                            "只输出JSON：{\"complete\":true,\"frames\":[{\"index\":1,\"clear\":true,"
                            "\"texts\":[{\"text\":\"实际文字\",\"position\":\"具体位置\",\"category\":\"字幕/水印/道具/其他\"}]}]}。"
                            "每帧都要列出，无字用空texts；看不清用clear=false，不猜测。"),
                    question=f"共{len(batch)}帧，按顺序检查画面文字。",
                    frames=batch, operation="subtitle_recheck", job_id=self._active_job_id,
                )
                self._raise_if_job_cancelled()
                rechecked = _parse_subtitle_recheck(reply or "", len(batch))
                logger.info("clip %s subtitle recheck opencode hit=%s evidence=%s", segment_index, rechecked, reply)
                if rechecked is None:
                    raise AgnesI2VError(f"clip {segment_index}: 字幕复检未完成，保留视频待处理")
                if rechecked:
                    return False
        return True

    def _submit_and_poll(
        self,
        *,
        headers: dict,
        payload: dict,
        output_path: Path,
        segment_index: int | None = None,
        key_label: str | None = None,
    ) -> Path:
        video_id, task_id, state, body = self._submit_task(
            headers=headers,
            payload=payload,
            key_label=key_label,
        )
        agnes_id = video_id or task_id or "unknown"
        if state == "completed":
            return self._download_video(body, output_path, agnes_id)
        return self._poll_task(
            headers=headers,
            video_id=video_id,
            task_id=task_id,
            output_path=output_path,
            segment_index=segment_index,
        )

    def build_segment_clip(
        self,
        *,
        image_path: Path,
        subtitle_cues: list[tuple[str, float]],
        output_path: Path,
        motion_preset: str,
        work_dir: Path,
        segment_index: int,
        motion_prompt: str | None = None,
        image_prompt: str | None = None,
        speakers: list[str] | None = None,
        width: int | None = None,
        height: int | None = None,
        job_id: int | None = None,
    ) -> Path:
        _ = motion_preset
        self._active_job_id = job_id
        t0 = time.time()
        try:
            total_duration = clip_mgr.cue_total_duration(subtitle_cues)
            if total_duration <= 0:
                raise ValueError(f"segment {segment_index} has zero duration")

            clip_width = width or get_settings().video_width
            clip_height = height or get_settings().video_height
            # Flash 用 aspect_ratio：由当前分镜画布宽高约分推算
            aspect_ratio = _resolve_aspect_ratio(clip_width, clip_height)
            api_seconds = _pick_seconds(total_duration)
            api_sec_f = float(api_seconds)
            prompt = _stabilize_motion_prompt(
                motion_prompt or "",
                image_prompt=image_prompt,
                speakers=speakers,
            )
            _extract_speak_windows(
                prompt, duration=max(total_duration, round(total_duration, 1)),
            )
            # 口型窗口按语音轴写；提交前映射到 API 整数秒，scale 回语音后对齐
            prompt = _remap_prompt_timeline(prompt, total_duration, api_sec_f)
            # 在提交生成前确认每条说话指令都有窗口，避免花完生成成本才发现漏检。
            expected_windows = _extract_speak_windows(prompt, duration=api_sec_f)
            raw_path = work_dir / f"{segment_index}.agnes_raw.mp4"
            scaled_path = work_dir / f"{segment_index}.agnes_scaled.mp4"
            unverified_path = work_dir / f"{segment_index}.agnes_unverified.mp4"
            manifest_path = work_dir / f"{segment_index}.agnes_candidate.json"
            binding: dict | None = None
            if image_path.is_file():
                binding = {
                    "job_id": job_id, "segment_index": segment_index,
                    "image_sha256": _candidate_sha256(image_path),
                    "submitted_prompt": prompt, "model": self._model,
                    "mode": _I2V_MODE, "seconds": api_seconds,
                    "aspect_ratio": aspect_ratio, "size": _FLASH_SIZE,
                }
            candidate_ready = False
            candidate_state = "review_unavailable"

            logger.info(
                "segment %s: speech=%.2fs n_cues=%s; submitting agnes i2v "
                "(seconds=%s, aspect_ratio=%s, motion=%s)",
                segment_index,
                total_duration,
                len(subtitle_cues),
                api_seconds,
                aspect_ratio,
                prompt,
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            pending_path: Path | None = None
            accepted = False
            try:
                settings = get_settings()
                verify_attempts = max(1, settings.agnes_video_mouth_verify_attempts)
                for v_attempt in range(1, verify_attempts + 1):
                    cached = (
                        _load_pending_candidate(manifest_path, binding, raw_path, unverified_path)
                        if binding is not None and v_attempt == 1 else None
                    )
                    candidate_ready = False
                    if cached is not None:
                        if cached != raw_path:
                            cached.replace(raw_path)
                        logger.info("clip %s: reusing input-bound raw candidate; fresh review required",
                                    segment_index)
                    else:
                        manifest_path.unlink(missing_ok=True)
                        self._generate_raw(
                            image_path, prompt, raw_path,
                            seconds=api_seconds,
                            aspect_ratio=aspect_ratio,
                            segment_index=segment_index,
                        )
                    candidate_ready = True
                    candidate_state = "review_unavailable"
                    if binding is not None and raw_path.is_file():
                        _write_pending_candidate(manifest_path, binding, raw_path, "pending_review")
                    self._raise_if_job_cancelled()
                    logger.info(
                        "clip %s: i2v raw ready (%s), download=%s, "
                        "verify before accept (attempt %s/%s)",
                        segment_index,
                        raw_path.name,
                        self._last_video_url or "-",
                        v_attempt,
                        verify_attempts,
                    )
                    sampled = _sample_verify_windows(
                        raw_path,
                        prompt,
                        work_dir=work_dir,
                        segment_index=segment_index,
                    )
                    all_frames = [
                        uri for *_, frames in sampled for uri in frames
                    ]
                    mouth_ok = True
                    if settings.agnes_video_mouth_verify:
                        if len([window for window in sampled if window[2]]) != len(expected_windows):
                            raise AgnesI2VError(f"clip {segment_index}: 口型质检未完成，说话窗口抽帧缺失")
                        mouth_ok = self._verify_mouth_motion(
                            sampled,
                            segment_index=segment_index,
                        )
                    if mouth_ok is False:
                        candidate_state = "rejected"
                        if binding is not None and raw_path.is_file():
                            _write_pending_candidate(manifest_path, binding, raw_path, candidate_state)
                    sub_ok = self._verify_no_burned_subtitles(
                        all_frames,
                        segment_index=segment_index,
                    )
                    if sub_ok is False:
                        candidate_state = "rejected"
                        if binding is not None and raw_path.is_file():
                            _write_pending_candidate(manifest_path, binding, raw_path, candidate_state)
                    if mouth_ok and sub_ok:
                        candidate_state = "pending_review"
                        break
                    record_llm_decision(operation="video_verify", job_id=self._active_job_id, resource=f"segment:{segment_index}",
                                        action="regenerate" if v_attempt < verify_attempts else "stop",
                                        reason="subtitle_present" if not sub_ok else "speaker_mismatch", attempt=v_attempt)
                    if not sub_ok:
                        if v_attempt < verify_attempts:
                            logger.warning(
                                "clip %s: subtitle verify FAILED, resubmitting i2v "
                                "(attempt %s/%s)",
                                segment_index,
                                v_attempt,
                                verify_attempts,
                            )
                            continue
                        raise AgnesI2VError(
                            f"clip {segment_index}: 画面出现烧录字幕"
                        )
                    if v_attempt < verify_attempts:
                        logger.warning(
                            "clip %s: mouth verify FAILED, resubmitting i2v "
                            "(attempt %s/%s)",
                            segment_index,
                            v_attempt,
                            verify_attempts,
                        )
                    else:
                        raise AgnesI2VError(
                            f"clip {segment_index}: 口型质检失败，"
                            f"{verify_attempts} 次生成后说话人仍不匹配"
                        )
                self._raise_if_job_cancelled()
                logger.info(
                    "clip %s: raw done, scale+fit to speech %.3fs",
                    segment_index,
                    total_duration,
                )
                # 对白必须与提交前的时间映射互逆，循环会重复整段说话顺序。
                # 无对白的环境镜头继续沿用循环铺满。
                looped = raw_path if expected_windows else _loop_video_to_duration(
                    raw_path, work_dir=work_dir, segment_index=segment_index,
                    total_duration=total_duration,
                )
                timed = _scale_video_to_duration(
                    looped,
                    scaled_path,
                    total_duration,
                )
                # 字幕改在 merge 阶段 ASS 烧录；此处做画布缩放与残差对齐
                # 在目标目录编码临时文件，完成且未取消后才原子替换已有成片。
                with NamedTemporaryFile(
                    prefix=f".{output_path.stem}.", suffix=".mp4",
                    dir=output_path.parent, delete=False,
                ) as pending:
                    pending_path = Path(pending.name)
                fit_video_duration(
                    timed,
                    pending_path,
                    total_duration,
                    width=clip_width,
                    height=clip_height,
                )
                self._raise_if_job_cancelled()
                if pending_path.stat().st_size == 0:
                    raise AgnesI2VError(f"clip {segment_index}: 最终编码未生成有效文件")
                pending_path.replace(output_path)
                accepted = True
            finally:
                if pending_path is not None:
                    pending_path.unlink(missing_ok=True)
                if accepted:
                    raw_path.unlink(missing_ok=True)
                    manifest_path.unlink(missing_ok=True)
                elif raw_path.is_file():
                    # Preserve generation artifacts only; every resume repeats full review.
                    raw_path.replace(unverified_path)
                    if binding is not None and candidate_ready:
                        _write_pending_candidate(manifest_path, binding, unverified_path, candidate_state)
                scaled_path.unlink(missing_ok=True)
                loop_path = work_dir / f"{segment_index}.agnes_loop.mp4"
                loop_path.unlink(missing_ok=True)

            logger.info("clip %s: done in %.1fs", segment_index, time.time() - t0)
            return output_path
        finally:
            self._active_job_id = None
