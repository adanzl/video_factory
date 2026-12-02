"""Agnes AI 文生图 ImageProvider（OpenAI-compatible /v1/images/generations）。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import time
from pathlib import Path

from gevent.lock import Semaphore
from gevent import sleep as gevent_sleep
from gevent import spawn as gevent_spawn
from gevent.event import AsyncResult
from PIL import Image as PILImage

from typing import Any, cast

import requests

from app.config import get_settings
from app.services.llm.llm_mgr import llm_http_post, record_llm_decision
from app.services.llm.llm_opencode_go import opencode_visual_review
from app.services.daily_story.speaker import DAILY_STORY_SPEAKER_NAMES
from app.utils.job_cancel import JobCancelledError, job_cancel
from app.services.llm.llm_agnes import (
    AgnesApiKey,
    AgnesContentPolicyError,
    AgnesImageError,
    AgnesQuotaExceeded,
    agnes_api_keys,
    agnes_apply_host_failover,
    agnes_auth_header,
    agnes_key_base_url,
    agnes_key_pool,
    agnes_pool_is_paid,
    agnes_quota_exceeded_from_exception,
    agnes_should_switch_key,
    raise_if_agnes_content_policy,
    raise_if_agnes_quota,
)
from app.services.segment.image.image_mock import MockImageProvider
from app.services.segment.image.image_mgr import ImageProvider
from app.utils.job_info import CONTENT_STYLE_DAILY_STORY

logger = logging.getLogger(__name__)

# 含 Cloudflare 源站错误 52x（如 520 unknown error）
_RETRYABLE = frozenset({500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526, 527})
# 有备用 Key 时，5xx 同 Key 只打 1 次，失败立刻切
_FAILOVER_HTTP_RETRIES = 1
# 同一文生图提示词的质检重试次数；耗尽后由上层重生提示词再开一轮
_VERIFY_MAX_ATTEMPTS = 5
# 验证接口超时、网络失败或回答不完整时的重试次数（不重生图）。
_VERIFY_RETRY_COUNT = 2
_VERIFY_RETRY_DELAY = 10
_ITEM_LINE_RE = re.compile(r"^项\s*(\d+)\s*[:：]\s*(.*)$")
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)

# 日常故事固定角色顺序；姐弟未发言也可同框
_DAILY_SIBLINGS = ("昭昭", "灿灿")
_DAILY_SPEAKER_ORDER = DAILY_STORY_SPEAKER_NAMES
# 供质检项引用的角色外观速写
_DAILY_LOOK = {
    "昭昭": "蓝色短袖T恤的短发男孩（昭昭）",
    "灿灿": "粉色卫衣的黑马尾女孩（灿灿）",
    "妈妈": "米色上衣的黑长发成年女性（妈妈）",
    "爸爸": "深灰卫衣的短发成年男性（爸爸）",
}
_DAILY_ARM_IDS = {
    "昭昭": "zhao_arms",
    "灿灿": "can_arms",
    "妈妈": "mom_arms",
    "爸爸": "dad_arms",
}
_ARM_COUNT_IDS = frozenset(
    {"zhao_arms", "can_arms", "mom_arms", "dad_arms", "extra_arms"}
)
_MAX_ARMS_PER_PERSON = 2
_DAILY_LEG_IDS = {
    "昭昭": "zhao_legs",
    "灿灿": "can_legs",
    "妈妈": "mom_legs",
    "爸爸": "dad_legs",
}
_LEG_COUNT_IDS = frozenset(
    {"zhao_legs", "can_legs", "mom_legs", "dad_legs", "extra_legs"}
)
_MAX_LEGS_PER_PERSON = 2

# 先按年龄、发型识别角色，再核衣服，避免串衣时把本人漏掉。
_ROLE_VERIFY = {
    "昭昭": ("zhao", "短发小男孩"),
    "灿灿": ("can", "扎马尾的小女孩"),
    "妈妈": ("mom", "黑长发成年女性"),
    "爸爸": ("dad", "短发成年男性"),
}
_ROLE_COUNT_IDS = frozenset(f"{role}_count" for role, _ in _ROLE_VERIFY.values())
_ROLE_CLOTHES = {
    "zhao_clothes": {"upper_color": "blue", "upper_style": "short_sleeve", "lower_color": "blue", "lower_style": "shorts"},
    "can_clothes": {"upper_color": "pink", "upper_style": "hoodie", "lower_color": "blue"},
    "mom_clothes": {"upper_color": "beige", "lower_color": "blue"},
    "dad_clothes": {"upper_color": "gray", "lower_color": "blue"},
}
_ROLE_CLOTHES_IDS = frozenset(_ROLE_CLOTHES)
_CLOTHES_VALUES = {
    "upper_color": {"pink", "blue", "beige", "gray", "other", "hidden"},
    "upper_style": {"short_sleeve", "long_sleeve", "hoodie", "other", "hidden"},
    "lower_color": {"pink", "blue", "beige", "gray", "other", "hidden"},
    "lower_style": {"shorts", "trousers", "other", "hidden"},
}
_REQUIRED_VERIFY_IDS = (
    {"people", "cast_count"} | _ROLE_COUNT_IDS | _ROLE_CLOTHES_IDS | _ARM_COUNT_IDS | _LEG_COUNT_IDS
)

_HEIGHT_VERIFY_RULE = (
    "先观察实际姿态与景深：两人同站姿、同景深且身体可比较时，灿灿应比昭昭高约半个头，"
    "昭昭等高或更高答「否」。坐站混合、弯腰或身体被遮挡时，改检查可见角色体型："
    "两人应为儿童，女孩呈姐姐的年龄感，男孩呈弟弟的年龄感，头身、躯干及肢体比例协调一致；"
    "若男孩明显被画得更年长或体型更大，答「否」，可见体型符合上述关系答「是」。"
    "不得以头顶坐标推断站立身高，不要求从遮挡部分证明高半个头，也不能按设定补全。"
    "脸与身体可见信息仍不足以判断体型关系时答「无法判断」。"
)
_TEXT_FREE_VISUAL_RULE = (
    "视觉呈现：手机屏幕、书页、纸张及其他道具上的信息用纯色色块或空白表示；"
    "下文提到的具体文字仅作剧情背景，画面保留道具和动作，采用无可读文字的呈现。"
)

# ── 多手硬卡（裁剪放大数手）────────────────────────────────
# 主校验整图数手对低分辨率下的多手会漏（图9 双手抱头+第三只手握遥控器）。
# 按当前图的角色边界裁剪 ×2 放大，再数手并确认多手。
_HARD_FAIL_ARM_SYSTEM_PROMPT = (
    "你是图像质检员。只根据用户列出的检查项逐项判断，每项单独一行回答。"
    "回答格式必须为「项N: 是」或「项N: 否」，数字项只回答阿拉伯数字。"
    "不要解释、不要编号列表外的文字。"
)
_HARD_FAIL_ARM_Q1 = (
    "项1: 只看{look}本人。该角色身上凡是末端呈人手形态的肢端都算一条手臂"
    "（起点是肩膀、腋下、腰侧、胸口或身前都要数，明显多出来的第3只手必须计入）。"
    "手里握着东西的手也要算进去——手和握着的东西是两回事。"
    "不要用「人只有两只胳膊」的常识改口。只回答阿拉伯数字"
)
_HARD_FAIL_ARM_Q2 = (
    "项2: {look}本人是否出现了多于正常两只手的情况？"
    "（数清楚她/他身上所有的手，包括握着东西的手、"
    "从腰侧/背后/胸前伸出的手）是则回答「是」，否则回答「否」。"
)
_HARD_FAIL_ZOOM = 2


def _arm_count_question(look: str) -> str:
    """手臂条数问法：要数字。是/否和「人只有两臂」先验都会漏三臂。"""
    return (
        f"只看{look}本人。"
        "该角色身上凡是末端呈人手形态的肢端都算一条手臂"
        "（起点是肩膀、腋下、腰侧、胸口或身前都要数，"
        "明显多出来的第3只手必须计入）。"
        "手里握着东西的手也要算进去——手和握着的东西是两回事；"
        "剪柄、纸边不算。"
        "不要用「人只有两只胳膊」的常识改口。"
        "只回答阿拉伯数字"
    )


def _leg_count_question(look: str) -> str:
    """腿条数问法：要数字。是/否和「人只有两腿」先验都会漏三腿。"""
    return (
        f"只看{look}本人。"
        "该角色身上凡是末端呈人脚或鞋子形态的肢端都算一条腿"
        "（起点是髋、臀、膝盖或桌下都要数，"
        "明显多出来的第3条腿必须计入）。"
        "桌腿、椅腿、裤褶不算。"
        "不要用「人只有两条腿」的常识改口。"
        "只回答阿拉伯数字"
    )
# 拼装器写入 image_prompt 的首个说话人张嘴标记（须与 image_prompt.py 一致）
_MOUTH_FIRST_SPEAKER_RE = re.compile(
    r"(昭昭|灿灿|妈妈|爸爸)(?:嘴唇微张，|(?:嘴巴明显张开|微微张嘴|嘴巴微张)?)正在开口说话"
)
_PROP_HOLDER_RE = re.compile(
    r"(?:(?P<hand>右手|左手|双手)(?:在[^，。；、]{1,6})?)?"
    r"(?:握着|握住|握|拿着|持着|持|举着|端着|托着|托住|提着|接过|递出|抓住|抓着|拿起|紧握)"
    r"(?P<prop>[^，。；、]{1,8})"
)
_PROP_SUBJECT_RE = re.compile(
    r"(?:^|[，,])\s*"
    r"(?:(?:画面)?(?:左边|右边|左侧|右侧|中间|中央)(?:站着|站的是|是)?)?"
    r"(?P<role>昭昭|灿灿|妈妈|爸爸)(?!和|与|、|的(?![左右双两]?手))"
)


class AgnesImageVerifyFailed(RuntimeError):
    """同提示词质检重试耗尽；最后一版图片仍在 output_path。"""

    def __init__(
        self,
        message: str,
        *,
        output_path: Path,
        prompt: str,
        verify_feedback: str | None = None,
    ) -> None:
        super().__init__(message)
        self.output_path = output_path
        self.prompt = prompt
        self.verify_feedback = verify_feedback


class AgnesImageVerificationUnavailable(AgnesImageError):
    """质检未完成；保留图片并中止，不作为质量不合格继续重画。"""


class _AgnesImageKeyFailover(AgnesImageError):
    """生图：配额/限流或持续 5xx，应切备用 Key。"""


def _should_switch_image_key(exc: BaseException) -> bool:
    """生图切备用 Key：4xx/5xx/配额/限流；提示词违规不换。"""
    if isinstance(exc, AgnesContentPolicyError):
        return False
    if isinstance(exc, _AgnesImageKeyFailover):
        return True
    return agnes_should_switch_key(exc)


def _agnes_image_gen_keys(settings=None) -> list[AgnesApiKey]:
    """生图 Key 顺序：与全局一致（收费优先，失败再切 free）。"""
    return agnes_api_keys(settings)


def _maybe_failover_generation_host(
    provider: AgnesImageProvider,
    url: str,
    host_failover_tried: set[str],  # type: ignore[var-annotated]
    *,
    reason: str,
    tag: str,
) -> str | None:
    """images/generations 在 .com/.cn 间切换一次；已试过的域名不再切。"""
    if "/images/generations" not in url:
        return None
    return agnes_apply_host_failover(
        url,
        host_failover_tried,  # type: ignore[var-annotated]
        reason=reason,
        tag=tag,
        on_switch=lambda alt: setattr(provider, "_generation_url", alt),
    )


def _to_agnes_size(size: str) -> str:
    """项目内 720*1280 → Agnes API 720x1280；档位 2K 保留大小写。"""
    text = size.strip()
    if re.fullmatch(r"[1-4][Kk]", text):
        return text.upper()
    return text.lower().replace("*", "x")


def _guess_agnes_ratio(size: str) -> str:
    """按请求尺寸推断宽高比；横屏 16:9，竖屏 9:16。"""
    text = size.strip().lower().replace("*", "x")
    if "x" in text:
        try:
            w, h = text.split("x", 1)[:2]
            width = int(float(w))
            height = int(float(h))
            return "16:9" if width > height else "9:16"
        except (ValueError, TypeError):
            pass
    return "16:9"


def _resp_body_summary(resp: requests.Response, *, limit: int = 500) -> str:
    """截断响应体，便于日志排查（不含密钥）。HTML 错误页只保留 title。"""
    try:
        body = resp.json()  # type: ignore[attr-defined,assignment]
        text = str(body)
    except Exception:
        raw = (resp.text or "").strip() or "<empty>"
        head = raw[:300].lower()
        if head.startswith("<!doctype") or "<html" in head:
            m = _HTML_TITLE_RE.search(raw)
            title = " ".join(m.group(1).split()) if m else ""
            text = f"<html: {title}>" if title else f"<html status={resp.status_code}>"  # type: ignore[attr-defined,assignment]
        else:
            text = raw
    text = " ".join(text.split())
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _local_crayon_asset(url: str) -> Path | None:
    """GitHub raw 上的定妆图在仓库里有同名文件，国内站拉不到时改读本地。"""
    marker = "res/host/crayon/"
    idx = url.find(marker)
    if idx < 0:
        return None
    raw_name = url[idx + len(marker):].split("?", 1)[0].split("#", 1)[0]
    name = Path(raw_name).name
    if not name or name != raw_name:
        return None
    path = Path(__file__).resolve().parents[4] / "res" / "host" / "crayon" / name
    if path.is_file():
        return path
    return None


def _encode_ref_file(path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


class AgnesImageProvider(ImageProvider):
    """Agnes 文生图：IMAGE_MAX_WORKERS 路并发 + 按密钥池错峰发起。

    图片 RPM 按分辨率与密钥类型分档（官方 wiki tokenplan，1K 档）：
    TokenPlan 实际 100 RPM → 1s；免费/默认 10 RPM → 6s。
    限制池按密钥类型共享，故按池计时而非按 key 计时。
    """

    _concurrency_lock = Semaphore(value=1)
    _schedule_lock = Semaphore(value=1)
    _inflight: Semaphore | None = None
    _max_concurrent: int = 1
    _paid_interval_sec: float = 1.0
    _free_interval_sec: float = 6.0
    _next_submit_at_by_pool: dict[str, float] = {}

    def __init__(self) -> None:
        settings = get_settings()
        base = settings.agnes_api_base_url.rstrip("/")
        self._generation_url = f"{base}/images/generations"
        self._model = settings.agnes_image_model
        self._default_size = settings.agnes_image_size
        self._fallback = MockImageProvider()
        self._http_max_retries = settings.agnes_http_max_retries
        self._free_pool_shared = settings.agnes_free_pool_shared
        self._active_job_id: int | None = None
        self._ensure_concurrency()

    def _raise_if_job_cancelled(self) -> None:
        if self._active_job_id is not None:
            job_cancel.raise_if_cancelled(self._active_job_id)

    def _run_blocking_cancellable(self, fn):
        """在子 greenlet 跑阻塞 HTTP，主 greenlet 轮询中止。"""
        result = AsyncResult()

        def _worker() -> None:
            try:
                result.set(fn())
            except Exception as exc:
                result.set_exception(exc)

        worker = gevent_spawn(_worker)
        try:
            while not result.ready():
                self._raise_if_job_cancelled()
                gevent_sleep(0.3)
            self._raise_if_job_cancelled()
            return result.get()
        finally:
            if not worker.dead:
                worker.kill(block=True)

    def _sleep_cancellable(self, seconds: float) -> None:
        if seconds <= 0:
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self._raise_if_job_cancelled()
            gevent_sleep(min(0.3, max(0.0, deadline - time.monotonic())))

    @classmethod
    def _ensure_concurrency(cls) -> None:
        settings = get_settings()
        max_concurrent = max(1, settings.image_max_workers)
        paid_interval = max(0.0, settings.agnes_image_submit_interval_sec)
        free_interval = max(0.0, settings.agnes_free_image_submit_interval_sec)
        with cls._concurrency_lock:
            if (
                cls._inflight is None
                or cls._max_concurrent != max_concurrent
                or cls._paid_interval_sec != paid_interval
                or cls._free_interval_sec != free_interval
            ):
                cls._max_concurrent = max_concurrent
                cls._paid_interval_sec = paid_interval
                cls._free_interval_sec = free_interval
                cls._inflight = Semaphore(max_concurrent)
                cls._next_submit_at_by_pool = {}

    def _pool_for_key(self, key_label: str) -> str:
        return agnes_key_pool(key_label, free_shared=self._free_pool_shared)

    def _interval_for_pool(self, pool: str) -> float:
        """池内最小请求间隔：付费池 5 RPM→1s；免费池 1 RPM→6s 起。"""
        if agnes_pool_is_paid(pool):
            return self._paid_interval_sec
        return self._free_interval_sec

    def describe_params(self, *, size: str | None = None) -> str:
        size = size or self._default_size
        return (
            f"provider=agnes_t2i, model={self._model}, size={size}, "
            f"workers={self._max_concurrent}, "
            f"stagger=paid {self._paid_interval_sec}s / free {self._free_interval_sec}s, "
            f"api={self._generation_url}"
        )

    def _submit_gate_wait(self, key_label: str) -> float:
        """按池记账：返回还需等待的秒数（不改状态，调用方在锁内统一推进）。"""
        pool = self._pool_for_key(key_label)
        interval = self._interval_for_pool(pool)
        now = time.monotonic()
        return max(0.0, self._next_submit_at_by_pool.get(pool, 0.0) - now)

    def _advance_submit_gate(self, key_label: str) -> None:
        pool = self._pool_for_key(key_label)
        interval = self._interval_for_pool(pool)
        now = time.monotonic()
        base = max(now, self._next_submit_at_by_pool.get(pool, 0.0))
        self._next_submit_at_by_pool[pool] = base + interval

    def _wait_submit_gate(self, key_label: str) -> None:
        """按池等待下一次可提交时刻（重试路径复用；不占并发额度）。"""
        with self._schedule_lock:
            wait = self._submit_gate_wait(key_label)
            self._advance_submit_gate(key_label)
        if wait:
            self._sleep_cancellable(wait)

    def _acquire_submit_slot(self, key_label: str = "primary") -> None:
        self._ensure_concurrency()
        assert self._inflight is not None
        self._inflight.acquire()
        try:
            self._wait_submit_gate(key_label)
        except Exception:
            self._inflight.release()
            raise

    def _release_submit_slot(self) -> None:
        if self._inflight is not None:
            self._inflight.release()

    def _request(
        self,
        method: str,
        url: str,
        *,
        api_key: str,
        json: dict | None = None,
        max_retries: int | None = None,
        timeout: int | None = None,
        log_tag: str = "",
        key_label: str | None = None,
    ) -> requests.Response:
        retries = max_retries if max_retries is not None else self._http_max_retries
        timeout = int(get_settings().agnes_image_timeout_sec) if timeout is None else int(timeout)  # type: ignore[arg-type]
        headers = agnes_auth_header(api_key)
        tag = f"{log_tag} " if log_tag else ""
        last_exc: Exception | None = None
        last_status: int | None = None
        last_body: str | None = None
        host_failover_tried = set()  # type: ignore[var-annotated]
        for attempt in range(retries):
            self._raise_if_job_cancelled()
            if attempt > 0 and key_label:
                # 5xx 重试也要按池记账，不能在窗口内连打
                self._wait_submit_gate(key_label)
            t0 = time.monotonic()
            try:
                resp = self._run_blocking_cancellable(
                    lambda: requests.request(
                        method,
                        url,
                        headers=headers,
                        json=json,
                        timeout=timeout,
                    )
                )
                elapsed = time.monotonic() - t0
                last_status = resp.status_code  # type: ignore[attr-defined,assignment]
                last_body = _resp_body_summary(resp)  # type: ignore[arg-type]
                if resp.status_code == 503:  # type: ignore[attr-defined,assignment]
                    alt_url = _maybe_failover_generation_host(
                        self,
                        url,
                        host_failover_tried,  # type: ignore[var-annotated]
                        reason="503",
                        tag=tag,
                    )
                    if alt_url:
                        url = alt_url
                        continue
                if resp.status_code in _RETRYABLE:  # type: ignore[attr-defined,assignment]
                    if attempt + 1 >= retries:
                        # 最后一次仍 5xx：不再 sleep，交给上层切 Key / 失败
                        logger.warning(
                            "%sagnes %s %s in %.1fs, body=%s, giving up after %s/%s",
                            tag,
                            resp.status_code,  # type: ignore[attr-defined,assignment]
                            url,
                            elapsed,
                            last_body,
                            attempt + 1,
                            retries,
                        )
                        break
                    wait = min(2**attempt * 2, 60)
                    logger.warning(
                        "%sagnes %s %s in %.1fs, body=%s, retry %s/%s in %ss",
                        tag,
                        resp.status_code,  # type: ignore[attr-defined,assignment]
                        url,
                        elapsed,
                        last_body,
                        attempt + 1,
                        retries,
                        wait,
                    )
                    self._sleep_cancellable(wait)
                    continue
                if resp.status_code == 429:  # type: ignore[attr-defined,assignment]
                    body: dict | str | None = None
                    try:
                        body = resp.json()  # type: ignore[attr-defined,assignment]
                    except Exception:
                        body = _resp_body_summary(resp)  # type: ignore[arg-type]
                    raise_if_agnes_quota(status_code=resp.status_code, body=body)  # type: ignore[attr-defined,assignment]
                if not resp.ok:  # type: ignore[attr-defined,assignment]
                    body = None
                    try:
                        body = resp.json()  # type: ignore[attr-defined,assignment]
                    except Exception:
                        body = _resp_body_summary(resp)  # type: ignore[arg-type]
                    raise_if_agnes_quota(status_code=resp.status_code, body=body)  # type: ignore[attr-defined,assignment]
                    raise_if_agnes_content_policy(
                        status_code=resp.status_code, body=body  # type: ignore[attr-defined,assignment]
                    )
                    logger.warning(
                        "%sagnes api %s %s in %.1fs: %s",
                        tag,
                        resp.status_code,  # type: ignore[attr-defined,assignment]
                        url,
                        elapsed,
                        body,
                    )
                    raise AgnesImageError(f"agnes api {resp.status_code}: {body}")  # type: ignore[attr-defined,assignment]
                logger.info(
                    "%sagnes http %s %s ok in %.1fs, bytes=%s",
                    tag,
                    resp.status_code,  # type: ignore[attr-defined,assignment]
                    url,
                    elapsed,
                    len(resp.content or b""),  # type: ignore[attr-defined,assignment]
                )
                return cast(requests.Response, resp)  # type: ignore[return-value]
            except RuntimeError:
                raise
            except AgnesQuotaExceeded:  # type: ignore[unreachable]
                raise
            except requests.RequestException as exc:
                elapsed = time.monotonic() - t0
                last_exc = exc
                if agnes_quota_exceeded_from_exception(exc):
                    raise AgnesQuotaExceeded(str(exc)) from exc
                if isinstance(exc, requests.Timeout):
                    alt_url = _maybe_failover_generation_host(
                        self,
                        url,
                        host_failover_tried,  # type: ignore[var-annotated]
                        reason="timeout",
                        tag=tag,
                    )
                    if alt_url:
                        url = alt_url
                        continue
                wait = min(2**attempt * 2, 60)
                logger.warning(
                    "%sagnes request error in %.1fs: %s, retry %s/%s in %ss",
                    tag,
                    elapsed,
                    exc,
                    attempt + 1,
                    retries,
                    wait,
                )
                self._sleep_cancellable(wait)
        detail_parts = [f"after {retries} retries", f"url={url}"]
        if last_status is not None:
            detail_parts.append(f"last_status={last_status}")
        if last_body:
            detail_parts.append(f"last_body={last_body}")
        if last_exc:
            detail_parts.append(f"last_exc={last_exc}")
        detail = f"agnes request failed ({'; '.join(detail_parts)})"
        if last_status in _RETRYABLE:
            raise _AgnesImageKeyFailover(detail)
        raise AgnesImageError(detail)

    @staticmethod
    def _extract_image(body: dict) -> tuple[str | None, bytes | None]:
        if body.get("error"):
            err = body["error"]
            raise_if_agnes_quota(body=body if isinstance(body, dict) else None, message=str(err))
            raise_if_agnes_content_policy(
                body=body if isinstance(body, dict) else None,
                message=str(err),
            )
            if isinstance(err, dict):
                raise AgnesImageError(
                    f"agnes api error: {err.get('code')} - {err.get('message')}"
                )
            raise AgnesImageError(f"agnes api error: {err}")
        data = body.get("data") or []
        if not data:
            return None, None
        item = data[0] if isinstance(data[0], dict) else {}
        url = item.get("url")
        b64 = item.get("b64_json")
        if isinstance(url, str) and url.strip():
            return url.strip(), None
        if isinstance(b64, str) and b64.strip():
            return None, base64.b64decode(b64)
        return None, None

    def _http_ref_to_data_uri(self, url: str) -> str | None:
        local = _local_crayon_asset(url)
        if local is not None:
            return _encode_ref_file(local)
        try:
            resp = self._run_blocking_cancellable(
                lambda: requests.get(url, timeout=20)
            )
            resp.raise_for_status()  # type: ignore[attr-defined]
            content = resp.content  # type: ignore[attr-defined]
        except Exception:
            logger.warning("agnes ref url unreachable, cannot inline: %s", url[:120])
            return None
        if not content:
            return None
        content_type = str(
            getattr(resp, "headers", {}).get("Content-Type") or "image/png"
        ).split(";", 1)[0].strip()
        if not content_type.startswith("image/"):
            content_type = "image/png"
        encoded = base64.b64encode(content).decode("ascii")
        return f"data:{content_type};base64,{encoded}"

    def _generate_with_key(
        self,
        api_key: AgnesApiKey,
        prompt: str,
        output_path: Path,
        *,
        size: str,
        ref_images: list[Path | str] | None = None,
        max_retries: int | None = None,
    ) -> Path:
        settings = get_settings()
        cfg_size = settings.agnes_image_size.strip()
        if re.fullmatch(r"[1-4][Kk]", cfg_size):
            agnes_size = cfg_size.upper()
            ratio = settings.agnes_image_ratio.strip() or _guess_agnes_ratio(size)
        else:
            agnes_size = _to_agnes_size(size)
            ratio = ""
        log_tag = f"[out={output_path.name}]"
        t0 = time.monotonic()
        self._acquire_submit_slot(api_key.label)
        try:
            extra_body: dict = {"response_format": "url"}
            ref_names: list[str] = []
            if ref_images:
                # 角色参考图走 extra_body.image（Agnes 现行有效字段）；
                # ref_images 已失效，勿再写入。
                ref_payload: list[str] = []
                for ref in ref_images:
                    if isinstance(ref, str) and ref.startswith(("http://", "https://")):
                        data_uri = self._http_ref_to_data_uri(ref)
                        if not data_uri:
                            logger.warning(
                                "%s agnes ref image url not inlined: %s",
                                log_tag,
                                ref[:120],
                            )
                            continue
                        ref_payload.append(data_uri)
                        ref_names.append("data-uri")
                        logger.info(
                            "%s agnes ref image inlined from url: %s",
                            log_tag,
                            ref[:120],
                        )
                        continue
                    if isinstance(ref, str) and ref.startswith("data:image/"):
                        ref_payload.append(ref)
                        ref_names.append("data-uri")
                        logger.info("%s agnes ref image data-uri", log_tag)
                        continue
                    ref_path = Path(ref)
                    if ref_path.exists():
                        mime = (
                            "image/jpeg"
                            if ref_path.suffix.lower() in {".jpg", ".jpeg"}
                            else "image/png"
                        )
                        ref_b64 = base64.b64encode(
                            ref_path.read_bytes()
                        ).decode("ascii")
                        ref_payload.append(f"data:{mime};base64,{ref_b64}")
                        ref_names.append(ref_path.name)
                        logger.info(
                            "%s agnes ref image: %s, size=%s bytes",
                            log_tag,
                            ref_path.name,
                            ref_path.stat().st_size,
                        )
                    else:
                        logger.warning(
                            "%s agnes ref image not found: %s",
                            log_tag,
                            ref_path,
                        )
                if ref_payload:
                    extra_body["image"] = ref_payload
            payload = {
                "model": self._model,
                "prompt": prompt,
                "size": agnes_size,
                "extra_body": extra_body,
            }
            if ratio:
                payload["ratio"] = ratio
            logger.info(
                "%s agnes request (%s key): %s, refs=%s, prompt_chars=%s, %s",
                log_tag,
                api_key.label,
                self.describe_params(size=size),
                ref_names or None,
                len(prompt),
                prompt,
            )
            gen_url = f"{agnes_key_base_url(api_key)}/images/generations"
            resp = self._request(
                "POST",
                gen_url,
                api_key=api_key.value,
                json=payload,
                max_retries=max_retries,
                log_tag=log_tag,
                key_label=api_key.label,
            )
            image_url, image_bytes = self._extract_image(resp.json())  # type: ignore[attr-defined,assignment]
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if image_bytes is not None:
                output_path.write_bytes(image_bytes)
                output_path.with_name(output_path.name + ".agnes_source_url").unlink(missing_ok=True)
                logger.info(
                    "%s agnes saved b64 image (%s key) in %.1fs, bytes=%s path=%s",
                    log_tag,
                    api_key.label,
                    time.monotonic() - t0,
                    len(image_bytes),
                    output_path,
                )
                return output_path
            if not image_url:
                raise AgnesImageError("agnes response missing image url or b64_json")
            logger.info(
                "%s agnes downloading image url (%s key): %s",
                log_tag,
                api_key.label,
                image_url[:120],
            )
            img = self._run_blocking_cancellable(
                lambda: requests.get(
                    image_url, timeout=get_settings().agnes_image_timeout_sec
                )
            )
            img.raise_for_status()  # type: ignore[attr-defined]
            output_path.write_bytes(img.content)  # type: ignore[attr-defined]
            sidecar = output_path.with_name(output_path.name + ".agnes_source_url")
            sidecar.write_text(image_url.strip(), encoding="utf-8")
            logger.info(
                "%s agnes saved url image (%s key) in %.1fs, bytes=%s path=%s",
                log_tag,
                api_key.label,
                time.monotonic() - t0,
                len(img.content),  # type: ignore[attr-defined]
                output_path,
            )
            return output_path
        finally:
            self._release_submit_slot()

    def generate(
        self,
        prompt: str,
        output_path: Path,
        *,
        size: str | None = None,
        ref_images: list[Path | str] | None = None,
        expected_speakers: list[str] | None = None,
        content_style: str | None = None,
    ) -> Path:
        size = size or self._default_size
        log_tag = f"[out={output_path.name}]"
        if content_style == CONTENT_STYLE_DAILY_STORY:
            prompt = _TEXT_FREE_VISUAL_RULE + prompt
        # chat 有参考图时再钉发色：涂鸦高饱和易把灿灿马尾画成彩色。
        # 无条件前置——LLM 已把硬锁写进提示词末尾时，句末权重最低等于没锁。
        # 锁必须纯正面表述：图像模型把否定词当生成指令，
        # "禁止蓝粉黄绿霓虹条纹或彩色挑染"会诱发全图彩虹化（实测连妈妈黑发都中招）
        if (
            ref_images
            and content_style == CONTENT_STYLE_DAILY_STORY
            and expected_speakers
            and "灿灿" in expected_speakers
        ):
            prompt = "严格保留参考图发色：灿灿头发通体纯黑，头顶到马尾同一黑色。" + prompt
        verify_feedback: list[str] = []
        pending_edit: tuple[str, str] | None = None
        repaired_checks: set[str] = set()
        # 未完成质检的候选只在重新通过当前要求后复用，不作为已验收缓存。
        if (output_path.name.endswith(".pending.png") and output_path.is_file()
                and get_settings().agnes_image_verify):
            self._raise_if_job_cancelled()
            if self._verify_image(prompt, output_path, expected_speakers=expected_speakers,
                                  content_style=content_style, feedback=verify_feedback):
                logger.info("%s pending image verified; generation skipped", log_tag)
                return output_path
            if content_style == CONTENT_STYLE_DAILY_STORY and expected_speakers and verify_feedback:
                pending_edit = self._plan_attribute_edit(
                    prompt, output_path, expected_speakers=expected_speakers,
                    feedback=verify_feedback[-1], repaired_checks=repaired_checks,
                )
        keys = _agnes_image_gen_keys()
        if not keys:
            if get_settings().mock_mode:
                return self._fallback.generate(prompt, output_path, size=size)
            raise RuntimeError(
                "Agnes API Key 未配置（AGNES_API_KEY / AGNES_FREE_API_KEY / "
                "AGNES_CN_FREE_API_KEY）；非 MOCK_MODE 下拒绝静默出占位图"
            )

        exhausted: set[str] = set()
        result: Path | None = None
        last_exc: Exception | None = None
        last_key: AgnesApiKey | None = None
        # 质检失败不换 Key：沿用上一把成功出图的 key
        sticky_key: AgnesApiKey | None = None
        edit_attempted = False

        for attempt in range(_VERIFY_MAX_ATTEMPTS):
            self._raise_if_job_cancelled()
            draw_prompt = pending_edit[0] if pending_edit else prompt
            draw_refs: list[Path | str] | None = [pending_edit[1]] if pending_edit else ref_images
            pending_edit = None
            usable = [k for k in keys if k.value not in exhausted]
            if not usable:
                break

            if sticky_key and sticky_key.value not in exhausted:
                ordered = [sticky_key] + [
                    k for k in usable if k.value != sticky_key.value
                ]
            else:
                ordered = usable

            generated = False
            for key in ordered:
                last_key = key
                has_backup = any(
                    k.value != key.value and k.value not in exhausted for k in keys
                )
                key_retries = (
                    min(_FAILOVER_HTTP_RETRIES, self._http_max_retries)
                    if has_backup
                    else None
                )
                try:
                    result = self._generate_with_key(
                        key,
                        draw_prompt,
                        output_path,
                        size=size,
                        ref_images=draw_refs,
                        max_retries=key_retries,
                    )
                    sticky_key = key
                    generated = True
                    break
                except AgnesContentPolicyError:
                    raise
                except Exception as exc:
                    if _should_switch_image_key(exc):
                        exhausted.add(key.value)
                        last_exc = exc
                        nxt = next(
                            (k for k in keys if k.value not in exhausted),
                            None,
                        )
                        if nxt is not None:
                            logger.warning(
                                "%s agnes %s key failed (%s), "
                                "switching to backup (%s)",
                                log_tag,
                                key.label,
                                type(exc).__name__,
                                nxt.label,
                            )
                            continue
                        raise
                    logger.error(
                        "%s agnes generate failed (%s key): %s",
                        log_tag,
                        key.label,
                        exc,
                    )
                    if get_settings().mock_mode:
                        return self._fallback.generate(
                            prompt, output_path, size=size
                        )
                    raise

            if not generated:
                break
            if result is None or not result.exists():
                return result  # type: ignore[return-value]

            if not get_settings().agnes_image_verify:
                logger.info(
                    "%s agnes generate ok (%s key, verify disabled)",
                    log_tag,
                    last_key.label if last_key else "?",
                )
                return result

            # 每张图单独收集，避免上次结果或并发分镜的结果串入当前反馈。
            verify_feedback.clear()
            verified = self._verify_image(
                prompt,
                result,
                expected_speakers=expected_speakers,
                content_style=content_style,
                feedback=verify_feedback,
            )
            key_label = last_key.label if last_key else "?"
            if verified:
                logger.info(
                    "%s agnes generate ok (%s key, verify_attempt=%s/%s)",
                    log_tag,
                    key_label,
                    attempt + 1,
                    _VERIFY_MAX_ATTEMPTS,
                )
                return result
            more = attempt + 1 < _VERIFY_MAX_ATTEMPTS
            record_llm_decision(operation="image_verify", job_id=self._active_job_id, resource=str(result),
                                action="regenerate" if more else "stop", reason="verified_image_mismatch", attempt=attempt + 1)
            if (
                more and not edit_attempted and last_key is not None
                and content_style == CONTENT_STYLE_DAILY_STORY
                and expected_speakers and verify_feedback
                and self._has_excess_people(verify_feedback[-1], len(set(expected_speakers)))
            ):
                edit_attempted = True
                pending_edit = self._plan_excess_people_edit(
                    prompt, result, expected_speakers=expected_speakers,
                    feedback=verify_feedback[-1], api_key=last_key,
                )
                if pending_edit:
                    logger.info("%s next attempt uses targeted people removal; original scene remains the QC target", log_tag)
            if (
                more and pending_edit is None
                and content_style == CONTENT_STYLE_DAILY_STORY
                and expected_speakers and verify_feedback
            ):
                pending_edit = self._plan_attribute_edit(
                    prompt, result, expected_speakers=expected_speakers,
                    feedback=verify_feedback[-1], repaired_checks=repaired_checks,
                )
                if pending_edit:
                    logger.info("%s next attempt repairs observed local attributes; original scene remains the QC target", log_tag)
            logger.warning(
                "%s agnes image verify FAILED (%s key, attempt=%s/%s, "
                "prompt_chars=%s, speakers=%s)%s",
                log_tag,
                key_label,
                attempt + 1,
                _VERIFY_MAX_ATTEMPTS,
                len(prompt),
                expected_speakers,
                ", regenerating with same key…" if more else ", raise for prompt re_gen",
            )

        if result is not None and result.exists():
            raise AgnesImageVerifyFailed(
                f"agnes image verify failed after {_VERIFY_MAX_ATTEMPTS} attempts",
                output_path=result,
                prompt=prompt,
                verify_feedback=verify_feedback[-1] if verify_feedback else None,
            )
        if last_exc:
            raise last_exc
        raise AgnesImageError("agnes generate failed without exception")

    @staticmethod
    def _has_excess_people(feedback: str, expected_count: int) -> bool:
        try:
            observations = json.loads(feedback).get("observations", {})
        except (ValueError, AttributeError, TypeError):
            return False
        if not isinstance(observations, dict):
            return False
        people, total = observations.get("people"), observations.get("cast_count")
        return (
            isinstance(people, list) and isinstance(total, int)
            and len(people) == total and total > expected_count > 0
            and all(isinstance(p, dict) and all(isinstance(p.get(k), str) and p[k].strip()
                    for k in ("position", "appearance", "posture")) for p in people)
        )

    @staticmethod
    def _plan_attribute_edit(
        prompt: str, image_path: Path, *, expected_speakers: list[str], feedback: str,
        repaired_checks: set[str] | None = None,
    ) -> tuple[str, str] | None:
        """人数与其余检查通过后，仅修已确认的服装/嘴型/头发/文字问题。"""
        try:
            observed = json.loads(feedback).get("observations")
        except (ValueError, AttributeError, TypeError):
            return None
        if not isinstance(observed, dict) or any(name not in _ROLE_VERIFY for name in expected_speakers):
            return None
        roles = set(expected_speakers)
        people = observed.get("people")
        if not isinstance(people, list) or len(people) != len(roles) or type(observed.get("cast_count")) is not int or observed["cast_count"] != len(roles):
            return None
        items, _, cast_max = AgnesImageProvider._build_verify_checklist(
            prompt=prompt, expected_speakers=expected_speakers, content_style=CONTENT_STYLE_DAILY_STORY,
        )
        check_ids = [cid for cid, _ in items]
        if any(cid not in observed for cid in check_ids):
            return None
        if any(
            observed[cid] not in ("yes", "no")
            for cid in check_ids if cid not in _REQUIRED_VERIFY_IDS
        ):
            return None
        for name in roles:
            role = _ROLE_VERIFY[name][0]
            if type(observed.get(f"{role}_count")) is not int or observed[f"{role}_count"] != 1:
                return None
            for limb in ("arms", "legs"):
                count = observed.get(f"{role}_{limb}")
                if type(count) is not int or not 0 <= count <= 2:
                    return None
        fields = {"upper_color": "上衣颜色", "lower_color": "下装颜色", "upper_style": "上衣款式", "lower_style": "下装款式"}
        values = {"pink": "粉色", "blue": "蓝色", "beige": "米色", "gray": "灰色", "short_sleeve": "短袖", "hoodie": "连帽卫衣", "shorts": "短裤"}
        corrections: list[str] = []
        changed_checks: set[str] = set()
        for name in sorted(roles):
            role, look = _ROLE_VERIFY[name]
            cid = f"{role}_clothes"
            clothes = observed.get(cid)
            if not isinstance(clothes, dict) or any(not isinstance(clothes.get(field), str) or clothes[field] not in allowed for field, allowed in _CLOTHES_VALUES.items()):
                return None
            changes = []
            for field, target in _ROLE_CLOTHES[cid].items():
                if clothes[field] not in {target, "hidden"}:
                    changes.append(f"{fields[field]}改为{values[target]}")
                    clothes[field] = target
            if changes:
                corrections.append(f"{look}（{name}）：{'，'.join(changes)}")
                changed_checks.add(cid)
        if observed.get("mouth_first") == "no":
            speaker = _MOUTH_FIRST_SPEAKER_RE.search(prompt)
            if not speaker or speaker[1] not in roles:
                return None
            corrections.append(f"{speaker[1]}嘴唇微张，正在开口说话，其余人物嘴巴自然闭合")
            observed["mouth_first"] = "yes"
            changed_checks.add("mouth_first")
        if observed.get("can_hair") == "no" and "灿灿" in roles:
            corrections.append("灿灿的头发恢复为通体纯黑的单侧高马尾，保留原有发束位置与自然明暗")
            observed["can_hair"] = "yes"
            changed_checks.add("can_hair")
        if observed.get("no_text") == "no":
            corrections.append("将道具表面可读文字替换为纯色色块或空白，保留道具轮廓、位置、持握动作、原有底色与光照")
            observed["no_text"] = "yes"
            changed_checks.add("no_text")
        if not corrections or (repaired_checks is not None and changed_checks & repaired_checks):
            return None
        # 只假设以上属性被修好；其他项仍用原观察，不可隐藏场景/比例/道具等错误。
        answers = []
        for i, cid in enumerate(check_ids, 1):
            value = observed[cid]
            if isinstance(value, str) and value in ("yes", "no"):
                value = "是" if value == "yes" else "否"
            elif isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            answers.append(f"项{i}: {value}")
        reply = '\n'.join(answers)
        if not AgnesImageProvider._evaluate_verify_response(reply, check_ids, cast_max=cast_max):
            return None
        # 同一缺陷只局部修一次；新发现的独立缺陷仍在原总出图预算内修复。
        if repaired_checks is not None:
            repaired_checks.update(changed_checks)
        edit = (
            "在当前图片上只修正以下局部属性：" + "；".join(corrections) + "。"
            f"保留原图全部{len(roles)}个人及其身份、位置、姿态、身高比例、手脚、道具、背景和画风，"
            "未列出的服装与表情保持原样。"
        )
        mime = "image/jpeg" if image_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        return edit, f"data:{mime};base64," + base64.b64encode(image_path.read_bytes()).decode("ascii")

    def _plan_excess_people_edit(
        self, prompt: str, image_path: Path, *, expected_speakers: list[str],
        feedback: str, api_key: AgnesApiKey,
    ) -> tuple[str, str] | None:
        """一次 VL 定位保留/删除对象；不确定就继续原重抽，不编辑肢体。"""
        try:
            image_url = self._encode_verify_image_data_url(image_path)
            question = (
                '你是图像修复审核员。人数质检发现图片有多余人物。请结合图片与目标描述，'
                '定位应删除的人物，保留符合目标姿态的原有人物。只返回JSON：'
                '{"confident":true,"remove_description":"明确空间位置、服装与姿态，80字以内",'
                '"keep_description":"逐一列出应保留人物的空间位置、服装与现有姿态，150字以内，'
                '特别区分相同外貌但姿态不同的人","remaining_count":整数}。'
                '无法确定则confident=false；只删除多余人物，不新增人物或改动剧情。'
                f'目标出场角色：{"、".join(expected_speakers)}。目标分镜：{prompt}。'
                f'上一轮观察仅供核对，必须以图片为准：{feedback}'
            )
            response = cast(requests.Response, self._run_blocking_cancellable(lambda: llm_http_post(
                agnes_key_base_url(api_key, get_settings()) + "/chat/completions",
                provider="agnes", operation="people_edit_plan", key_label=api_key.label, job_id=self._active_job_id, resource=str(image_path),
                headers=agnes_auth_header(api_key.value),
                json={"model": get_settings().agnes_vl_model, "max_tokens": 2048,
                      "messages": [{"role": "user", "content": [
                          {"type": "text", "text": question},
                          {"type": "image_url", "image_url": {"url": image_url}},
                      ]}]}, timeout=(10, 60),
            )))
            response.raise_for_status()
            body = response.json()
            logger.info("[out=%s] people edit plan (%s key), usage=%s", image_path.name, api_key.label, body.get("usage"))
            raw = body.get("choices", [{}])[0].get("message", {}).get("content") or ""
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
            plan = json.loads(raw)
            if not isinstance(plan, dict) or plan.get("confident") is not True:
                return None
            if type(plan.get("remaining_count")) is not int or plan["remaining_count"] != len(set(expected_speakers)):
                return None
            keep, remove = plan.get("keep_description"), plan.get("remove_description")
            if not all(isinstance(text, str) and 0 < len(text.strip()) <= 400 for text in (keep, remove)):
                return None
            edit = (
                f'保留这些原有人物：{keep}。只移除这些多余人物：{remove}。'
                f'编辑后共{plan["remaining_count"]}个人。移除区域补回连续背景，'
                '保留人物的动作、表情、服装以及原画风和道具。'
            )
            # 先编码成不可变数据，下一次出图可安全覆盖原路径，并发镜头互不共享状态。
            mime = "image/jpeg" if image_path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
            source = f"data:{mime};base64," + base64.b64encode(image_path.read_bytes()).decode("ascii")
            return edit, source
        except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError, OSError) as exc:
            logger.warning("[out=%s] people edit plan unavailable (%s); continue original generation", image_path.name, type(exc).__name__)
            return None

    # ── image-text match verification ────────────────────────────────

    _VERIFY_SYSTEM_PROMPT = (
        "你是图像质检员。只根据用户列出的检查项逐项判断，每项单独一行回答。"
        "先列出观察到的人物，再核对要求，禁止把提示词要求当成图片事实。"
        "所有项必须保留「项N: 」前缀，前缀后："
        "人物清单项返回单行JSON数组，人数和肢体条数项返回数字，"
        "服装项返回实际颜色与款式的JSON对象；其他项回答是或否"
        "（昭昭短发项无该角色可答「项N: 无昭昭」；"
        "灿灿发型项无该角色可答「项N: 无灿灿」；"
        "身高项缺其一可答「项N: 无昭昭」或「项N: 无灿灿」；"
        "妈妈成年项无该角色可答「项N: 无妈妈」）。"
        "不要输出编号列表外的文字，不要复述提示词。"
        "项「场景」：只看主场景/主体是否明显跑偏；"
        "画风套话、参考图指令前缀、次要细节差异一律算通过（答是）。"
        "项「手臂」：只报该角色末端呈人手形态的肢端条数，只答阿拉伯数字；"
        "起点是肩膀/腋下/腰侧/胸口/身前都要数，多出来的第3只手必须计入；"
        "手里握着东西的手也要算进去——手和握着的东西是两回事；"
        "剪柄、纸边不算；不要用「人只有两臂」改口；不要用是/否。"
        "项「腿」：只报该角色末端呈人脚或鞋子形态的肢端条数，只答阿拉伯数字；"
        "起点是髋/臀/膝盖/桌下都要数，多出来的第3条腿必须计入；"
        "桌腿、椅腿、裤褶不算；不要用「人只有两腿」改口；不要用是/否。"
        "项「嘴型」：只看该项写明角色本人是否张着嘴，微张即算张（答是）；"
        "完全闭合才答「否」；其他人物的嘴型与本项无关。"
        "项「人数」：数清晰完整的主体人头，只回答阿拉伯数字；"
        "不判断是谁；两个相同服装/双胞胎/额外漂浮人头各算一人；"
        "背景照片墙/镜子虚影/玩具人脸/远处剪影一律不算。"
        "项「粉卫衣」：穿粉色卫衣的女孩是否恰好 1 个；多了（含漂浮头）答否。"
        "项「身高」：" + _HEIGHT_VERIFY_RULE +
        "缺其一可答「无昭昭」或「无灿灿」。"
        "项「单扇门」：门是否只有一个门扇（单开门）；"
        "左右各一扇的双开门/对开门答「否」。"
        "项「无飘发」：画面里是否没有不连在任何人头上的独立马尾/发束/一绺头发"
        "（含从门缝/门外飘入的）；有则答「否」，没有答「是」。"
        "项「风向」：风吹头发时，发丝是否顺着风背离门口飘（不朝门口方向）；"
        "朝门口方向飘答「否」。"
    )

    @staticmethod
    def _strip_prompt_for_verify(prompt: str) -> str:
        """去掉 daily wrap 硬编码前缀，只留给 VL 核心场景句。"""
        body = (prompt or "").strip()
        marker = "孩子气的构图"
        if "基于参考图调整人物动作" in body and marker in body:
            idx = body.find(marker)
            if idx >= 0:
                stripped = body[idx + len(marker) :].lstrip("。；;. \n\t")
                if stripped:
                    return stripped
        return body

    @staticmethod
    def _parse_item_answer(body: str) -> str:
        """归一化为 yes / no / na_zhao / na_can / na_mom / unknown。

        只接受完整答案，不能从不确定或自相矛盾的解释中摘出「是/否」。
        """
        text = (body or "").strip().strip("。．. 「」【】[]\"'“”")
        return {
            "是": "yes", "是的": "yes", "否": "no", "不是": "no",
            "无昭昭": "na_zhao", "无灿灿": "na_can", "无妈妈": "na_mom",
        }.get(text, "unknown")

    _CN_COUNT = {
        "零": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
    }

    @staticmethod
    def _parse_person_count(body: str) -> int | None:
        """解析人数项答案为整数；是/否等非数字返回 None。"""
        text = (body or "").strip().rstrip("。．.")
        if not text:
            return None
        m = re.fullmatch(r"(\d+)\s*(?:个|人|位|条|只)?", text)
        if m:
            return int(m.group(1))
        m = re.fullmatch(r"([零一二两三四五六七八九十])\s*(?:个|人|位|条|只)?", text)
        if m:
            return AgnesImageProvider._CN_COUNT.get(m.group(1))
        return None

    @staticmethod
    def _allowed_cast_for_verify(
        *,
        speakers: list[str],
        content_style: str | None,
    ) -> list[str]:
        """本段允许出镜角色（有序）→ cast_count 上限 = len(结果)。

        - 以 expected_speakers（发言 ∪ 台词写明在场）为底
        - daily_story：始终可带昭昭/灿灿（未发言也可同框）
        - 妈妈：传入的 speakers 已含「妈妈」时保留（含未发言但台词写明在场）
        """
        allowed: set[str] = {s for s in speakers if s}
        if content_style == CONTENT_STYLE_DAILY_STORY:
            allowed.update(_DAILY_SIBLINGS)
        ordered = [name for name in _DAILY_SPEAKER_ORDER if name in allowed]
        for name in speakers:
            if name and name not in ordered:
                ordered.append(name)
        return ordered

    @staticmethod
    def _build_verify_checklist(
        *,
        prompt: str,
        expected_speakers: list[str] | None,
        content_style: str | None,
    ) -> tuple[list[tuple[str, str]], str, int | None]:
        """返回 ([(check_id, question), ...], user_prompt, cast_max)。"""
        speakers = [str(s).strip() for s in (expected_speakers or []) if str(s).strip()]
        scene_prompt = AgnesImageProvider._strip_prompt_for_verify(prompt)
        # 风格/画风属于绘画描述，不是场景里的吹风条件。
        wind_prompt = re.sub(r"画风|风格", "", scene_prompt)

        items: list[tuple[str, str]] = [
            (
                "scene",
                "画面主场景/主体是否与提示词核心场景一致？"
                "仅当主体或场景明显跑偏时答「否」；"
                "画风套话、参考图前缀、次要细节差异答「是」。"
                "回答「是」或「否」",
            ),
        ]
        if content_style == CONTENT_STYLE_DAILY_STORY:
            items.insert(0, (
                "people",
                "先观察图片，从左到右逐个列出所有人物，不按角色名字合并。"
                "同样外形的站立、坐着、躺着的人必须分别列出；半身或被遮挡的人也计入。"
                "照片、镜子反射、玩具不算。不要根据故事要求补人或删人。"
                '本项冒号后写单行JSON数组，每个人包含position（位置）、appearance（实际发型和衣服）、'
                'posture（姿态）三个字符串字段；无人则返回空数组。',
            ))
            for name in dict.fromkeys(speakers):
                if name not in _ROLE_VERIFY:
                    continue
                role, appearance = _ROLE_VERIFY[name]
                items.extend([
                    (f"{role}_count",
                     f"刚才逐人清单中，{appearance}实际共有几个？"
                     "衣服串色也要计入，躺着与站着的同外形人物分别计数，不按姓名去重。"
                     "只回答阿拉伯数字。"),
                    (f"{role}_clothes",
                     f"只报告图中{appearance}（{name}）实际穿的衣服，不判断对错，不照抄场景要求。"
                     "按年龄和发型找人，不要因衣服错误改认成另一角色。"
                     "本项冒号后返回单行JSON对象，必须含四个字段："
                     "upper_color、lower_color均从pink（粉）、blue（蓝含深蓝藏青）、"
                     "beige（米色）、gray（灰含深灰）、other（其他）、hidden（不可见）选择；"
                     "upper_style从short_sleeve（短袖）、long_sleeve（长袖无帽）、"
                     "hoodie（连帽卫衣）、other、hidden选择；"
                     "lower_style从shorts（短裤）、trousers（长裤）、other、hidden选择。"
                     "不可见部位填hidden，不能按故事或常识补全。"),
                ])
        if content_style == CONTENT_STYLE_DAILY_STORY and "昭昭" in speakers:
            items.append(
                (
                    "zhao_hair",
                    "图中短发男孩即昭昭。"
                    "其发型是否为男孩超短发"
                    "（耳上短发、双耳与后颈清晰可见，圆寸/学生头感；"
                    "若为女童波波头、齐肩短发、厚刘海遮额或任何马尾则答「否」）？"
                    "回答「是」或「否」；"
                    "仅当画面完全没有短发男孩时才答「无昭昭」",
                )
            )
        if content_style == CONTENT_STYLE_DAILY_STORY and "灿灿" in speakers:
            items.append(
                (
                    "can_hair",
                    "图中扎马尾的女孩即灿灿。"
                    "其发型与发色是否同时满足："
                    "①单侧高马尾（仅一根，非双马尾/麻花辫/披肩长发）；"
                    "②头发通体黑色或深黑棕，从头顶到马尾同一深色；"
                    "若马尾、刘海或发丝出现蓝/粉/黄/绿等霓虹条纹、彩虹挑染、"
                    "彩色高光块，即使发根偏黑也答「否」。"
                    "回答「是」或「否」；"
                    "仅当画面完全没有扎马尾女孩时才答「无灿灿」",
                )
            )
            items.append(
                (
                    "can_one",
                    "画面中穿粉色卫衣的女孩是否恰好 1 个？"
                    "出现两个及以上粉卫衣女孩、或额外漂浮的女孩头/脸答「否」。"
                    "回答「是」或「否」",
                )
            )
        # 同姿态比较身高；混合姿态检查可见年龄及体型，不能按头顶坐标误判。
        if (
            content_style == CONTENT_STYLE_DAILY_STORY
            and "昭昭" in speakers
            and "灿灿" in speakers
        ):
            items.append(
                (
                    "height_can",
                    _HEIGHT_VERIFY_RULE +
                    "回答「是」或「否」，可见证据不足答「无法判断」；"
                    "仅当缺短发男孩答「无昭昭」、缺马尾女孩答「无灿灿」",
                )
            )
        if content_style == CONTENT_STYLE_DAILY_STORY and "妈妈" in speakers:
            items.append(
                (
                    "mom_adult",
                    "角色妈妈是否为成年女性"
                    "（成人脸与体型、黑长发、米色上衣牛仔裤；"
                    "若画成小孩脸/童装/与姐弟同龄感则答「否」）？"
                    "回答「是」或「否」；图中无妈妈时回答「无妈妈」",
                )
            )
        # 左右站位：提示词写了「左边是A，右边是B」时校验，防 T2I 对调导致后续嘴型全反
        lr = re.search(
            r"画面左边是\s*(昭昭|灿灿|妈妈|爸爸)\s*[，,；;]?\s*右边是\s*(昭昭|灿灿|妈妈|爸爸)",
            scene_prompt,
        )
        if content_style == CONTENT_STYLE_DAILY_STORY and lr:
            left, right = lr.group(1), lr.group(2)
            items.append(
                (
                    "lr_pos",
                    f"画面左边是否为{_DAILY_LOOK.get(left, left)}、"
                    f"右边是否为{_DAILY_LOOK.get(right, right)}？"
                    "若左右人物对调答「否」。"
                    "回答「是」或「否」",
                )
            )
        # 嘴型：首个说话人必须张嘴；完全闭合（闭嘴）硬失败。
        mouth = _MOUTH_FIRST_SPEAKER_RE.search(scene_prompt)
        if content_style == CONTENT_STYLE_DAILY_STORY and mouth:
            first = mouth.group(1)
            items.append(
                (
                    "mouth_first",
                    f"{_DAILY_LOOK.get(first, first)}是否张着嘴"
                    "（微张/张开做说话状都算「是」）？"
                    "只看该角色本人，其他人张嘴与否不影响本项；"
                    "该角色嘴巴完全闭合才答「否」。"
                    "回答「是」或「否」",
                )
            )
        # 道具归属：提示词写「XX手持道具」时只拦「不见了 / 别人拿着」。
        # 涂鸦风经常把小物件画到持物人身前桌上，不当硬失败。
        prop_match = None
        for clause in re.split(r"[；;。]", scene_prompt):
            m = _PROP_HOLDER_RE.search(clause)
            if not m:
                continue
            # 只认明确主语；比较、看向、相对位置中的角色名是宾语。
            subjects = [
                subject for subject in _PROP_SUBJECT_RE.finditer(clause)
                if subject.start() < m.start()
            ]
            if subjects:
                prop_match = (
                    subjects[-1].group("role"),
                    m.group("hand") or "手中",
                    m.group("prop"),
                )
                break
        if content_style == CONTENT_STYLE_DAILY_STORY and prop_match:
            holder, hand, prop = prop_match
            others = [
                name
                for name in ("昭昭", "灿灿", "妈妈", "爸爸")
                if name in speakers and name != holder
            ]
            look = _DAILY_LOOK.get(holder, holder)
            question = (
                f"画面中是否能看到{prop}？"
                f"在{look}的{hand}里、碰到该手，或就在其身前桌面上，都算「是」。"
                f"仅当完全看不到{prop}，或明显在其他人手里时答「否」。"
            )
            if others:
                question += (
                    "其他人指"
                    + "、".join(_DAILY_LOOK.get(name, name) for name in others)
                    + "。"
                )
            question += "回答「是」或「否」"
            items.append(("prop_holder", question))
        # 承托物/关键道具在场：提示词写了托盘等就必须可见，防止道具凭空消失
        if "托盘" in scene_prompt:
            items.append(
                (
                    "prop_present",
                    "画面中场景里的托盘是否清晰可见？"
                    "若托盘缺失、被完全遮挡或画成其他物体答「否」。"
                    "回答「是」或「否」",
                )
            )
        # 只约束房间出入口，不能把双门冰箱等道具误判成双开房门。
        from app.services.script.image_prompt import scene_has_room_door

        if scene_has_room_door(scene_prompt):
            items.append(
                (
                    "door_single",
                    "仅检查房间出入口的门，不包括家电、柜体、车辆或电梯门。"
                    "画面中房间出入口的门是否只有一个门扇（单扇门/单开门）？"
                    "若为双开门/对开门（左右各一个门扇）答「否」。"
                    "画面没有房间出入口的门则答「是」。"
                    "回答「是」或「否」",
                )
            )
        # 无独立飘发：提示词写风吹头发时校验，防独立马尾/发丝从门外飘入
        if any(w in wind_prompt for w in ("风", "吹")) and any(
            w in scene_prompt for w in ("头发", "马尾")
        ):
            items.append(
                (
                    "no_float_hair",
                    "画面中是否没有不连在任何人头上的独立马尾/发束/一绺头发"
                    "（尤其从门口/门缝飘入的）？没有答「是」，有则答「否」。"
                    "回答「是」或「否」",
                )
            )
        # 风向：门+风吹头发时，发丝须背离门口（顺风），防逆风朝门飘
        if (
            "门" in scene_prompt
            and any(w in wind_prompt for w in ("风", "吹"))
            and any(w in scene_prompt for w in ("头发", "马尾"))
        ):
            items.append(
                (
                    "hair_wind_dir",
                    "画面中头发被风吹起时，发丝是否顺着风背离门口方向飘动"
                    "（不朝门口方向）？若发丝朝门口方向飘答「否」。"
                    "回答「是」或「否」",
                )
            )
        allowed = AgnesImageProvider._allowed_cast_for_verify(
            speakers=speakers,
            content_style=content_style,
        )
        # 手臂/腿条数：是/否不可靠（三臂/三腿仍答「是」）。按人报数字。
        if content_style == CONTENT_STYLE_DAILY_STORY:
            items.append((
                "no_text",
                "画面是否没有可读文字？检查屏幕、书页、纸张等道具及所有画面区域。"
                "有可辨认的字、字母、数字或字幕答「否」，空白、纯色色块、普通图形答「是」；"
                "疑似文字但无法辨认、看不清时答「无法判断」，不能默认无字。"
                "只判断实际画面，提示词中的剧情文字不算图片证据。",
            ))
            for name in _DAILY_SPEAKER_ORDER:
                if name in allowed and name in _DAILY_ARM_IDS:
                    items.append(
                        (
                            _DAILY_ARM_IDS[name],
                            _arm_count_question(_DAILY_LOOK[name]),
                        )
                    )
            for name in _DAILY_SPEAKER_ORDER:
                if name in allowed and name in _DAILY_LEG_IDS:
                    items.append(
                        (
                            _DAILY_LEG_IDS[name],
                            _leg_count_question(_DAILY_LOOK[name]),
                        )
                    )
        else:
            items.append(
                (
                    "extra_arms",
                    "画面中手臂最多的那个人，末端呈人手形态的肢端一共几条？"
                    "起点是肩膀/腋下/腰侧/胸口/身前都要数；剪柄纸边不算。"
                    "不要用「人只有两臂」改口。只回答阿拉伯数字",
                )
            )
            items.append(
                (
                    "extra_legs",
                    "画面中腿最多的那个人，末端呈人脚或鞋子形态的肢端一共几条？"
                    "起点是髋/臀/膝盖/桌下都要数；桌腿椅腿裤褶不算。"
                    "不要用「人只有两腿」改口。只回答阿拉伯数字",
                )
            )
        cast_max: int | None = None
        if allowed:
            cast_max = len(allowed)
            # 要数字而非是/否：VL 对「是否不超过 N」常把双胞胎/漂浮头漏算。
            items.append(
                (
                    "cast_count",
                    f"画面清晰完整的主体人头一共几个？"
                    "只数人头，不判断是谁；"
                    "同外形男孩或女孩、躺着与站着的人、额外漂浮人头各算一人；"
                    "背景照片墙/镜子虚影/玩具人脸/远处剪影不算。"
                    "只回答阿拉伯数字，须与逐人清单的条目数一致。",
                )
            )

        lines = [
            f"【核心场景】\n{scene_prompt}\n",
            f"请检查以下 {len(items)} 项，每项一行：",
        ]
        for i, (_cid, q) in enumerate(items, start=1):
            lines.append(f"项{i}: {q}")
        lines.append("不要输出任何其他内容。")
        return items, "\n".join(lines), cast_max

    @staticmethod
    def _extract_item_lines(text: str) -> str:
        """抽取编号答案；完整的跨行 JSON 规范成单行，残缺 JSON 仍交由校验拒绝。"""
        items: list[list[str]] = []
        for line in (text or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if _ITEM_LINE_RE.match(line):
                items.append([line])
            elif items:
                items[-1].append(line)
            else:
                # 带额外说明的答案保留原文，由完整性检查拒绝，不能只摘取后面的肯定项。
                return text.strip()
        lines = []
        for item in items:
            match = _ITEM_LINE_RE.match(item[0])
            if match is None:
                continue
            raw = " ".join([match.group(2).strip(), *item[1:]]).strip()
            if raw.startswith(("[", "{")):
                # 只接受完整 JSON；不从错误报告中截取看似正确的部分。
                try:
                    value = json.loads(raw)
                    raw = json.dumps(value, ensure_ascii=False)
                except (ValueError, TypeError):
                    pass
            lines.append(f"项{match.group(1)}: {raw}")
        return "\n".join(lines)

    @staticmethod
    def _vl_message_text(msg: dict) -> str:
        """取出可用于质检解析的文本。

        Agnes VL 常把短答案放进 reasoning_content，content 为空；
        嘴型质检已处理，出图质检须同样回退，否则全项 unknown。
        """
        content = (msg.get("content") or "").strip()
        if content:
            return AgnesImageProvider._extract_item_lines(content) or content
        reasoning = (msg.get("reasoning_content") or "").strip()
        extracted = AgnesImageProvider._extract_item_lines(reasoning)
        if extracted:
            return extracted
        return content or reasoning

    @staticmethod
    def _absent_role_hidden_clothes(
        answer: str, cid: str, check_ids: list[str], answers: dict[int, str],
    ) -> bool:
        """全hidden仅表示已明确缺失角色的附属属性；不是衣服合格。"""
        if cid not in _ROLE_CLOTHES_IDS:
            return False
        count_id = cid.removesuffix("_clothes") + "_count"
        if count_id not in check_ids:
            return False
        count = AgnesImageProvider._parse_person_count(answers.get(check_ids.index(count_id) + 1, ""))
        if count != 0:
            return False
        try:
            clothes = json.loads(answer)
        except (ValueError, TypeError):
            return False
        return (isinstance(clothes, dict) and set(clothes) == set(_CLOTHES_VALUES)
                and all(clothes[field] == "hidden" for field in _CLOTHES_VALUES))

    @staticmethod
    def _evaluate_verify_response(
        content: str,
        check_ids: list[str],
        *,
        cast_max: int | None = None,
    ) -> bool | None:
        """按检查项判定。

        True=全部合格，False=存在明确不合格，None=漏答、格式错误，
        或仅有无法判断而无明确不合格证据；None 不能触发重画。
        cast_count 须报数字，并由 cast_max 卡上限（是/否已不可靠）。
        手臂/腿条数须报数字，超过 2 失败。
        其余项：答「是」通过；答「否」失败
        （zhao_hair「无昭昭」、can_hair「无灿灿」、mom_adult「无妈妈」放行）。
        """
        raw_answers: dict[int, str] = {}
        for raw in content.split("\n"):
            line = raw.strip()
            if not line:
                continue
            m = _ITEM_LINE_RE.match(line)
            if not m:
                return None
            item_index = int(m.group(1))
            if item_index in raw_answers or not 1 <= item_index <= len(check_ids):
                return None
            raw_answers[item_index] = m.group(2)

        # 明确报告“无法判断”与漏答/格式错误不同；其他项目有独立的
        # 不合格证据时仍可修复图片，但未知项绝不能使图片通过。
        unknown_items = {
            i for i, cid in enumerate(check_ids, start=1)
            if raw_answers.get(i, "").strip() == "无法判断"
            and cid not in {"people", "cast_count"}
            and cid not in _ROLE_COUNT_IDS | _ROLE_CLOTHES_IDS | _ARM_COUNT_IDS | _LEG_COUNT_IDS
        }
        if unknown_items:
            results = [
                True if AgnesImageProvider._absent_role_hidden_clothes(
                    raw_answers.get(i, ""), cid, check_ids, raw_answers,
                ) else AgnesImageProvider._evaluate_verify_response(
                    f"项1: {raw_answers.get(i, '')}", [cid], cast_max=cast_max,
                )
                for i, cid in enumerate(check_ids, start=1) if i not in unknown_items
            ]
            if any(result is None for result in results):
                return None
            return False if any(result is False for result in results) else None

        parsed_any = False
        people_count: int | None = None
        for i, cid in enumerate(check_ids, start=1):
            raw = raw_answers.get(i)
            if raw is None:
                return None
            if cid == "people":
                try:
                    people = json.loads(raw)
                except (ValueError, TypeError):
                    return None
                if not isinstance(people, list) or any(
                    not isinstance(person, dict) or any(
                        not isinstance(person.get(field), str) or not person[field].strip()
                        for field in ("position", "appearance", "posture")
                    ) for person in people
                ):
                    return None
                people_count = len(people)
                parsed_any = True
                if cast_max is not None and people_count > cast_max:
                    return False
                continue
            if cid in _ROLE_COUNT_IDS:
                count = AgnesImageProvider._parse_person_count(raw)
                if count is None:
                    return None
                if count != 1:
                    return False
                parsed_any = True
                continue
            if cid in _ROLE_CLOTHES_IDS:
                try:
                    clothes = json.loads(raw)
                except (ValueError, TypeError):
                    return None
                if not isinstance(clothes, dict) or any(
                    not isinstance(clothes.get(field), str) or clothes[field] not in values
                    for field, values in _CLOTHES_VALUES.items()
                ):
                    return None
                if all(clothes[field] == "hidden" for field in _CLOTHES_VALUES):
                    if AgnesImageProvider._absent_role_hidden_clothes(raw, cid, check_ids, raw_answers):
                        parsed_any = True
                        continue  # 对应count=0仍使整体明确失败，不能放行。
                    return None
                if any(clothes[field] not in {expected, "hidden"}
                       for field, expected in _ROLE_CLOTHES[cid].items()):
                    return False
                parsed_any = True
                continue
            if cid == "cast_count":
                n = AgnesImageProvider._parse_person_count(raw)
                if n is None:
                    # 人数项必须给出数字；是/否或空答表示质检未完成。
                    return None
                parsed_any = True
                if cast_max is not None and n > cast_max:
                    return False
                if people_count is not None and n != people_count:
                    return False
                continue
            if cid in _ARM_COUNT_IDS:
                n = AgnesImageProvider._parse_person_count(raw)
                if n is None:
                    return None
                parsed_any = True
                if n > _MAX_ARMS_PER_PERSON:
                    return False
                continue
            if cid in _LEG_COUNT_IDS:
                n = AgnesImageProvider._parse_person_count(raw)
                if n is None:
                    return None
                parsed_any = True
                if n > _MAX_LEGS_PER_PERSON:
                    return False
                continue
            verdict = AgnesImageProvider._parse_item_answer(raw)
            if verdict == "unknown":
                return None
            parsed_any = True
            if cid == "zhao_hair" and verdict == "na_zhao":
                continue
            if cid == "can_hair" and verdict == "na_can":
                continue
            if cid == "height_can" and verdict in ("na_zhao", "na_can"):
                continue
            if cid == "mom_adult" and verdict == "na_mom":
                continue
            if verdict == "no" and cid in {
                "scene",
                "zhao_hair",
                "can_hair",
                "can_one",
                "height_can",
                "mom_adult",
                "lr_pos",
                "mouth_first",
                "prop_holder",
                "prop_present",
                "door_single",
                "no_float_hair",
                "hair_wind_dir",
                "no_text",
            }:
                return False
            if verdict != "yes":
                return None
        if people_count is not None and people_count < len(set(check_ids) & _ROLE_COUNT_IDS):
            return False
        return True if parsed_any else None

    @staticmethod
    def _verify_feedback_observations(content: str, check_ids: list[str]) -> dict[str, Any] | None:
        """仅回传可解析、人数自洽的观察，避免把漏答或复述题目当成事实。"""
        observed: dict[str, Any] = {}
        for line in content.splitlines():
            match = _ITEM_LINE_RE.match(line.strip())
            if not match or not 1 <= int(match.group(1)) <= len(check_ids):
                continue
            cid = check_ids[int(match.group(1)) - 1]
            raw = match.group(2).strip()
            if cid in _ROLE_COUNT_IDS | _ARM_COUNT_IDS | _LEG_COUNT_IDS | {"cast_count"}:
                number = re.fullmatch(r"(\d+)\s*(?:人|位|条)?", raw)
                if number:
                    observed[cid] = int(number.group(1))
            elif cid == "people" or cid in _ROLE_CLOTHES_IDS:
                try:
                    value = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if cid == "people":
                    if isinstance(value, list) and all(
                        isinstance(p, dict) and all(isinstance(p.get(k), str) and p[k].strip()
                        for k in ("position", "appearance", "posture")) for p in value
                    ):
                        observed[cid] = value
                elif isinstance(value, dict) and all(
                    isinstance(value.get(k), str) and value[k] in allowed
                    for k, allowed in _CLOTHES_VALUES.items()
                ):
                    observed[cid] = {k: value[k] for k in _CLOTHES_VALUES}
            else:
                answer = AgnesImageProvider._parse_item_answer(raw)
                if answer in {"yes", "no"}:
                    observed[cid] = answer
        people = observed.get("people")
        total = observed.get("cast_count")
        if isinstance(people, list):
            if total is not None and len(people) != total:
                return None
            total = len(people)
        known_roles = sum(observed.get(cid, 0) for cid in _ROLE_COUNT_IDS)
        if total is not None and known_roles > total:
            return None
        return observed or None

    @staticmethod
    def _format_verify_reply(content: str, check_ids: list[str]) -> str:
        """解析回复，生成「scene=yes cast_count=4 …」格式的简短日志。"""
        raw_answers: dict[int, str] = {}
        for raw in content.split("\n"):
            line = raw.strip()
            if not line:
                continue
            m = _ITEM_LINE_RE.match(line)
            if not m:
                continue
            raw_answers[int(m.group(1))] = m.group(2)
        parts: list[str] = []
        for i, cid in enumerate(check_ids, start=1):
            raw = raw_answers.get(i)
            if raw is None:
                parts.append(f"{cid}=unknown")
                continue
            if cid == "people" or cid in _ROLE_CLOTHES_IDS:
                parts.append(f"{cid}={raw}")
                continue
            if cid in {"cast_count", "arm_count"} or cid in _ROLE_COUNT_IDS or cid in _ARM_COUNT_IDS or cid in _LEG_COUNT_IDS:
                n = AgnesImageProvider._parse_person_count(raw)
                parts.append(f"{cid}={n if n is not None else 'unknown'}")
                continue
            parts.append(f"{cid}={AgnesImageProvider._parse_item_answer(raw)}")
        return " ".join(parts)

    @staticmethod
    def _encode_verify_image_data_url(image_path: Path) -> str:
        img = PILImage.open(image_path)
        max_dim = 1024
        if max(img.size) > max_dim:
            ratio = max_dim / max(img.size)
            new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
            img = img.resize(new_size, PILImage.LANCZOS)  # type: ignore[attr-defined]
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    @staticmethod
    def _record_verify_failure(
        image_path: Path, *, reason: str, content: str, check_ids: list[str],
        finish_reason: Any, retry: int, key_label: str, phase: str,
        message: Any,
    ) -> None:
        """只保存答复和图片指纹，不保存请求、凭据或图片 base64。"""
        evidence = image_path.with_name(image_path.name + ".verify_failures.jsonl")
        try:
            record = {
                "at": time.time(), "image_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest(),
                "reason": reason, "phase": phase, "retry": retry,
                "key_label": key_label, "finish_reason": finish_reason,
                "check_ids": check_ids, "answer": content,
                "response_message": message,
                "parsed": AgnesImageProvider._format_verify_reply(content, check_ids),
            }
            with evidence.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("[out=%s] cannot save verification evidence: %s", image_path.name, exc)

    def _recheck_image(
        self, user: str, image_url: str, check_ids: list[str], image_path: Path,
    ) -> str | None:
        """独立观察同一图片；保持原检查项，不传初检结论。"""
        criteria = self._VERIFY_SYSTEM_PROMPT.split("项「场景」：", 1)[1]
        question = user.replace("每项一行：", "逐项观察：").removesuffix("不要输出任何其他内容。")
        question += "\n项编号仅标识检查项目。统一输出带complete和items的JSON对象，每项包含number、answer、evidence。"
        reply = self._run_blocking_cancellable(lambda: opencode_visual_review(
            system=("你是独立图片质检员，只依据图片逐项回答用户检查项，不知道其他模型结论。"
                    "项「场景」：" + criteria +
                    "不要把要求当成已观察事实。不清楚就complete=false。只输出JSON："
                    '{"complete":true,"items":[{"number":1,"answer":"是","evidence":"具体可见证据"}]}。'
                    "items必须覆盖全部编号，answer按检查项要求使用数字、字符串、JSON对象或数组。"),
            question=question, frames=[image_url], operation="image_recheck",
            job_id=self._active_job_id, resource=str(image_path),
        ))
        self._raise_if_job_cancelled()
        logger.info("[out=%s] image recheck evidence: %s", image_path.name, reply)
        def reject(reason: str) -> None:
            # 无答复沿用主检/网关错误记录；只保存实际返回的复检证据，避免空记录重复。
            if reply:
                self._record_verify_failure(
                    image_path, reason=reason, content=reply, check_ids=check_ids,
                    finish_reason="stop", retry=0,
                    key_label="opencode_go", phase="recheck", message=None,
                )
            return None

        try:
            body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", str(reply or "").strip()))
            if not isinstance(body, dict) or body.get("complete") is not True:
                return reject("独立复检协议不完整：complete不是true")
            rows = body.get("items")
            if not isinstance(rows, list) or len(rows) != len(check_ids):
                return reject("独立复检协议不完整：检查项数量不匹配")
            answers: dict[int, str] = {}
            # 先验证全体编号和证据，明确失败也不能放过残缺协议。
            for row in rows:
                if not isinstance(row, dict):
                    return reject("独立复检协议无效：检查项不是对象")
                number, value, evidence = row.get("number"), row.get("answer"), row.get("evidence")
                if type(number) is not int or not 1 <= number <= len(check_ids) or number in answers:
                    return reject("独立复检协议无效：检查项编号缺失、越界或重复")
                if not isinstance(evidence, str) or not evidence.strip():
                    return reject(f"独立复检协议不完整：项{number}({check_ids[number - 1]})缺少evidence")
                answer = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                if "\n" in answer:
                    return reject(f"独立复检协议无效：项{number}答案不是单行")
                answers[number] = answer
            for number, answer in answers.items():
                cid = check_ids[number - 1]
                explicit_unknown = (
                    answer.strip() == "无法判断"
                    and cid not in {"people", "cast_count"}
                    and cid not in _ROLE_COUNT_IDS | _ROLE_CLOTHES_IDS | _ARM_COUNT_IDS | _LEG_COUNT_IDS
                )
                absent_clothes = self._absent_role_hidden_clothes(answer, cid, check_ids, answers)
                if (not explicit_unknown and not absent_clothes
                        and self._evaluate_verify_response(f"项1: {answer}", [cid]) is None):
                    return reject(f"独立复检协议无效：项{number}({cid})字段或答案无法校验")
            normalized = "\n".join(f"项{i}: {answers[i]}" for i in range(1, len(check_ids) + 1))
            outcome = self._evaluate_verify_response(normalized, check_ids)
            if outcome is not True:
                reject("独立复检明确不合格" if outcome is False else "独立复检仍有无法判断项")
            return normalized
        except (ValueError, TypeError):
            return reject("独立复检协议无效：JSON无法解析")


    def _verify_image(
        self,
        prompt: str,
        image_path: Path,
        *,
        expected_speakers: list[str] | None = None,
        content_style: str | None = None,
        feedback: list[str] | None = None,
    ) -> bool:
        """使用 Agnes 多模态判断图片是否匹配提示词且符合内容规则。

        返回 True=通过, False=明确不通过（触发生成重试）。
        接口故障或答案不完整抛出质检未完成异常，保留现有图片。
        看图一律提交本地图的 base64，不把 CDN URL 交给上游去拉。
        """
        if not image_path.exists():
            raise AgnesImageVerificationUnavailable("图片质检未完成：图片不存在")

        try:
            settings = get_settings()

            image_url = AgnesImageProvider._encode_verify_image_data_url(image_path)

            items, user, cast_max = AgnesImageProvider._build_verify_checklist(
                prompt=prompt,
                expected_speakers=expected_speakers,
                content_style=content_style,
            )
            check_ids = [cid for cid, _ in items]

            keys = agnes_api_keys(settings)
            if not keys:
                raise AgnesImageVerificationUnavailable("图片质检未完成：未配置质检接口")

            log_tag = f"[out={image_path.name}]"
            last_incomplete: AgnesImageVerificationUnavailable | None = None
            for retry in range(_VERIFY_RETRY_COUNT + 1):
                self._raise_if_job_cancelled()
                for api_key in keys:
                    self._raise_if_job_cancelled()
                    content = ""
                    finish_reason = None
                    phase = "main"
                    message: Any = None
                    try:
                        headers = agnes_auth_header(api_key.value)
                        verify_url = (  # type: ignore[var-annotated]
                            f"{agnes_key_base_url(api_key, settings)}/chat/completions"
                        )
                        url = verify_url  # type: ignore[var-annotated]
                        host_failover_tried: set[str] = set()  # type: ignore[var-annotated]
                        payload = {
                            "model": settings.agnes_vl_model,
                            "messages": [
                                {
                                    "role": "system",
                                    "content": AgnesImageProvider._VERIFY_SYSTEM_PROMPT,
                                },
                                {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": user},
                                        {
                                            "type": "image_url",
                                            "image_url": {"url": image_url},
                                        },
                                    ],
                                },
                            ],
                            # agnes VL 强制思考且关不掉，预算须容纳思考链，
                            # 否则正文为空 → 全项 unknown → 质检形同虚设
                            "max_tokens": 16384,
                        }

                        def _post_verify() -> requests.Response:
                            nonlocal url, verify_url  # type: ignore[var-annotated]
                            try:
                                resp = llm_http_post(
                                    url, provider="agnes", operation="image_verify", key_label=api_key.label, job_id=self._active_job_id, resource=str(image_path), attempt=retry + 1, retry_reason="verification_retry" if retry else None, headers=headers, json=payload, timeout=300
                                )
                            except requests.Timeout:
                                alt = agnes_apply_host_failover(
                                    url, host_failover_tried, reason="timeout", tag=f"{log_tag} verify",
                                )
                                if not alt:
                                    raise
                                self._raise_if_job_cancelled()
                                verify_url = url = alt
                                resp = llm_http_post(url, provider="agnes", operation="image_verify", key_label=api_key.label, job_id=self._active_job_id, resource=str(image_path), attempt=retry + 1, retry_reason="host_failover", headers=headers, json=payload, timeout=300)
                            if resp.status_code == 503:  # type: ignore[attr-defined,assignment]
                                alt = agnes_apply_host_failover(
                                    url,
                                    host_failover_tried,  # type: ignore[var-annotated]
                                    reason="503",
                                    tag=f"{log_tag} verify",
                                )
                                if alt:
                                    self._raise_if_job_cancelled()
                                    verify_url = alt  # type: ignore[var-annotated]
                                    url = alt
                                    resp = llm_http_post(
                                        url, provider="agnes", operation="image_verify", key_label=api_key.label, job_id=self._active_job_id, resource=str(image_path), attempt=retry + 1, retry_reason="host_failover", headers=headers, json=payload, timeout=300
                                    )
                            return resp

                        resp = cast(requests.Response, self._run_blocking_cancellable(_post_verify))
                        if resp.status_code == 503:  # type: ignore[attr-defined,assignment]
                            break
                        if resp.ok:  # type: ignore[attr-defined,assignment]
                            try:
                                choice = resp.json().get("choices", [{}])[0]
                                finish_reason = choice.get("finish_reason")
                                msg = choice.get("message") or {}
                                message = msg
                                content = AgnesImageProvider._vl_message_text(msg)
                            except (ValueError, TypeError, IndexError, AttributeError) as exc:
                                content = resp.text
                                raise AgnesImageVerificationUnavailable("图片质检未完成：响应格式无法解析") from exc
                            if finish_reason not in (None, "stop"):
                                raise AgnesImageVerificationUnavailable("图片质检未完成：接口回答未正常结束")
                            ok = AgnesImageProvider._evaluate_verify_response(
                                content, check_ids, cast_max=cast_max
                            )
                            independently_checked = False
                            if ok is None:
                                reviewed = self._recheck_image(user, image_url, check_ids, image_path)
                                independent_ok = self._evaluate_verify_response(reviewed, check_ids, cast_max=cast_max) if reviewed else None
                                if independent_ok is None:
                                    raise AgnesImageVerificationUnavailable("图片质检未完成：主检及独立复核证据仍不完整")
                                self._record_verify_failure(
                                    image_path, reason="主检有无法判断项或响应不完整，尝试独立复核",
                                    content=content, check_ids=check_ids, finish_reason=finish_reason,
                                    retry=retry, key_label=api_key.label, phase=phase, message=message,
                                )
                                ok = independent_ok
                                content = reviewed or ""
                                independently_checked = True
                                logger.info("%s incomplete main verification resolved independently: ok=%s", log_tag, ok)
                            logger.info(
                                "%s agnes verify (%s key, retry=%s/%s): ok=%s %s",
                                log_tag,
                                api_key.label,
                                retry,
                                _VERIFY_RETRY_COUNT,
                                ok,
                                AgnesImageProvider._format_verify_reply(
                                    content, check_ids
                                ),
                            )
                            if not ok and not independently_checked:
                                phase = "recheck"
                                reviewed = self._recheck_image(user, image_url, check_ids, image_path)
                                ok = self._evaluate_verify_response(reviewed, check_ids, cast_max=cast_max) if reviewed else None
                                if ok is None:
                                    raise AgnesImageVerificationUnavailable("图片复检未完成：独立证据不足，保留图片待处理")
                                content = reviewed or ""
                                logger.info("%s image recheck opencode: ok=%s", log_tag, ok)
                            if ok and content_style == CONTENT_STYLE_DAILY_STORY:
                                phase = "limbs"
                                ok = self._verify_hardfail_limbs(
                                    image_path,
                                    expected_speakers=expected_speakers,
                                    content_style=content_style,
                                )
                                if not ok and feedback is not None:
                                    feedback.append("最后一张图的肢体复检未通过。")
                            elif not ok and feedback is not None:
                                observations = AgnesImageProvider._verify_feedback_observations(content, check_ids)
                                if observations:
                                    feedback.append(json.dumps({
                                        "expected_roles": expected_speakers,
                                        "role_ids": {role: name for name, (role, _) in _ROLE_VERIFY.items()},
                                        "observations": observations,
                                    }, ensure_ascii=False))
                            return ok
                        logger.warning(
                            "%s agnes verify_image http %s (%s key, retry=%s/%s), body=%s",
                            log_tag,
                            resp.status_code,  # type: ignore[attr-defined,assignment]
                            api_key.label,
                            retry,
                            _VERIFY_RETRY_COUNT,
                            _resp_body_summary(resp),  # type: ignore[arg-type]
                        )
                        break
                    except JobCancelledError:
                        raise
                    except AgnesImageVerificationUnavailable as exc:
                        if phase in {"recheck", "limbs"}:
                            raise
                        last_incomplete = exc
                        if phase == "main":
                            self._record_verify_failure(
                                image_path, reason=str(exc), content=content, check_ids=check_ids,
                                finish_reason=finish_reason, retry=retry, key_label=api_key.label, phase=phase,
                                message=message,
                            )
                        logger.warning("%s verification incomplete (%s key, retry=%s/%s): %s",
                                       log_tag, api_key.label, retry, _VERIFY_RETRY_COUNT, exc)
                        # 答复格式与 Key 无关，保留此图、沿用原 Key 重试，不能当成图片不合格重画。
                        break
                    except requests.Timeout as exc:
                        self._raise_if_job_cancelled()
                        logger.warning(
                            "%s agnes verify_image timeout (%s key, retry=%s/%s): %s",
                            log_tag,
                            api_key.label,
                            retry,
                            _VERIFY_RETRY_COUNT,
                            exc,
                        )
                    except Exception as exc:
                        self._raise_if_job_cancelled()
                        logger.warning(
                            "%s agnes verify_image call failed (%s key, retry=%s/%s): %s",
                            log_tag,
                            api_key.label,
                            retry,
                            _VERIFY_RETRY_COUNT,
                            exc,
                        )
                if retry < _VERIFY_RETRY_COUNT:
                    logger.info(
                        "%s agnes verify retrying in %ss (retry=%s/%s)",
                        log_tag,
                        _VERIFY_RETRY_DELAY,
                        retry + 1,
                        _VERIFY_RETRY_COUNT,
                    )
                    self._sleep_cancellable(_VERIFY_RETRY_DELAY)
            logger.warning(
                "%s agnes verify exhausted (all keys failed after %s retries)",
                log_tag,
                _VERIFY_RETRY_COUNT + 1,
            )
            detail = f"；最近一次质检问题：{last_incomplete}" if last_incomplete else ""
            raise AgnesImageVerificationUnavailable("图片质检未完成：接口重试后仍不可用" + detail)
        except (AgnesImageVerificationUnavailable, JobCancelledError):
            raise
        except Exception as exc:
            logger.warning(
                "agnes verify_image error [out=%s]: %s", image_path.name, exc
            )
            raise AgnesImageVerificationUnavailable("图片质检未完成：读取图片或解析响应失败") from exc

    # ── 多手硬卡：裁剪放大数手 ────────────────────────────────

    @staticmethod
    def _crop_person_data_url(
        image_path: Path, bounds: tuple[float, float, float, float], *, zoom: int = _HARD_FAIL_ZOOM,
    ) -> str:
        """按当前图的角色完整肢体边界裁剪，稍留边缘，不再按姓名假定位置。"""
        img = PILImage.open(image_path)
        w, h = img.size
        x1, y1, x2, y2 = bounds
        box = (max(0, int((x1 - .03) * w)), max(0, int((y1 - .03) * h)),
               min(w, int((x2 + .03) * w + .5)), min(h, int((y2 + .03) * h + .5)))
        crop = img.crop(box)
        crop = crop.resize(
            (crop.size[0] * zoom, crop.size[1] * zoom), PILImage.LANCZOS  # type: ignore[attr-defined]
        )
        max_dim = 1024
        if max(crop.size) > max_dim:
            ratio = max_dim / max(crop.size)
            crop = crop.resize(
                (int(crop.size[0] * ratio), int(crop.size[1] * ratio)),
                PILImage.LANCZOS,  # type: ignore[attr-defined]
            )
        buf = io.BytesIO()
        crop.convert("RGB").save(buf, format="JPEG", quality=92)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    @staticmethod
    def _parse_limb_boxes(answer: str | None, roles: list[str]) -> dict[str, tuple[float, float, float, float]]:
        """只转换明确声明的坐标单位；兼容旧版0至1，绝不猜测像素/千分坐标。"""
        body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", (answer or "").strip()))
        if not isinstance(body, dict) or body.get("complete") is not True or not isinstance(body.get("people"), list):
            raise ValueError("incomplete")
        unit = body.get("coordinate_system", "normalized_1")
        if unit not in ("normalized_1", "normalized_1000"):
            raise ValueError("unknown coordinate system")
        scale = 1000.0 if unit == "normalized_1000" else 1.0
        boxes: dict[str, tuple[float, float, float, float]] = {}
        for person in body["people"]:
            if not isinstance(person, dict):
                raise ValueError("invalid person")
            name, box = person.get("role"), person.get("box")
            if not isinstance(name, str) or name not in roles or name in boxes or not isinstance(box, list) or len(box) != 4:
                raise ValueError("invalid identity or box")
            if any(type(v) not in (int, float) or not 0 <= v <= scale for v in box) or not box[0] < box[2] or not box[1] < box[3]:
                raise ValueError("invalid bounds or coordinate units")
            if not isinstance(person.get("evidence"), str) or not person["evidence"].strip():
                raise ValueError("missing evidence")
            boxes[name] = (box[0] / scale, box[1] / scale, box[2] / scale, box[3] / scale)
        if set(boxes) != set(roles):
            raise ValueError("missing person")
        return boxes

    def _locate_limb_boxes(self, image_path: Path, roles: list[str], settings, keys: list) -> dict[str, tuple[float, float, float, float]]:
        question = (
            "定位当前图中每个指定角色完整可见身体的包围框，包含所有与该角色相连的手脚，"
            "尤其侧向伸出的手和手持物旁的手，不能只框人脸；不要假定角色在左中右。"
            f"角色外貌：{json.dumps({name: _ROLE_VERIFY[name][1] for name in roles}, ensure_ascii=False)}。"
            '只输出JSON：{"complete":true,"coordinate_system":"normalized_1000",'
            '"people":[{"role":"角色名","box":[x1,y1,x2,y2],"evidence":"定位依据"}]}。'
            "使用0至1000的归一化坐标，整图左上角为[0,0]、右下角为[1000,1000]，不是像素坐标；"
            "coordinate_system必须与实际坐标单位一致。每个指定角色必须恰好一个框，"
            "身份或可见肢体归属不确定用complete=false。只框实际可见部分，不推测被遮挡的身体。"
        )
        image_url = self._encode_verify_image_data_url(image_path)
        answer = self._ask_hardfail_vl(settings, keys, image_url, question,
                                       f"[out={image_path.name}]", image_path=image_path, locate=True)
        for provider in ("agnes", "opencode_go"):
            if provider == "opencode_go":
                self._raise_if_job_cancelled()
                answer = self._run_blocking_cancellable(lambda: opencode_visual_review(
                    system="只依据图片独立定位指定人物可见身体，严格返回带坐标单位的JSON，不判断图片合格与否。",
                    question=question, frames=[image_url], operation="limbs_locate_recheck",
                    job_id=self._active_job_id, resource=str(image_path),
                ))
                self._raise_if_job_cancelled()
            logger.info("[out=%s] limbs locate %s evidence: %s", image_path.name, provider, answer)
            try:
                return self._parse_limb_boxes(answer, roles)
            except (ValueError, TypeError) as exc:
                reason = f"人物定位结果无效：{exc}"
                self._record_verify_failure(
                    image_path, reason=reason, content=answer or "", check_ids=[],
                    finish_reason=None, retry=0, key_label=provider,
                    phase="limbs_locate" if provider == "agnes" else "limbs_locate_recheck", message=None,
                )
                logger.warning("[out=%s] %s: %s", image_path.name, provider, reason)
        raise AgnesImageVerificationUnavailable("肢体质检未完成：人物定位不确定，保留图片待处理")

    def _verify_hardfail_limbs(
        self,
        image_path: Path,
        *,
        expected_speakers: list[str] | None,
        content_style: str | None,
    ) -> bool:
        """多手硬卡：对出镜角色裁剪放大后数手，任何角色 >2 手即失败。

        明确多手返回 False 触发重生成；无法完成复核则抛出不可用异常，
        不把接口故障当成图片通过或图片不合格。
        """
        if content_style != CONTENT_STYLE_DAILY_STORY:
            return True
        if not image_path.exists():
            raise AgnesImageVerificationUnavailable("肢体质检未完成：图片不存在")
        settings = get_settings()
        keys = agnes_api_keys(settings)
        if not keys:
            raise AgnesImageVerificationUnavailable("肢体质检未完成：未配置质检接口")
        speakers = [str(s).strip() for s in (expected_speakers or []) if str(s).strip()]
        allowed = AgnesImageProvider._allowed_cast_for_verify(
            speakers=speakers,
            content_style=content_style,
        )
        roles = [name for name in allowed if name in _ROLE_VERIFY]
        if not roles:
            return True

        boxes = self._locate_limb_boxes(image_path, roles, settings, keys)
        log_tag = f"[out={image_path.name}]"
        for name in roles:
            self._raise_if_job_cancelled()
            try:
                data_url = AgnesImageProvider._crop_person_data_url(image_path, boxes[name])
            except Exception as exc:
                logger.warning(
                    "%s agnes hardfail crop %s error: %s", log_tag, name, exc
                )
                raise AgnesImageVerificationUnavailable(f"肢体质检未完成：{name}图片裁剪失败") from exc
            look = _DAILY_LOOK.get(name, name)
            question = (
                _HARD_FAIL_ARM_Q1.format(look=look)
                + "\n"
                + _HARD_FAIL_ARM_Q2.format(look=look)
            )
            answer = self._ask_hardfail_vl(settings, keys, data_url, question, log_tag,
                                           image_path=image_path, role=name)
            if answer is None:
                raise AgnesImageVerificationUnavailable(f"肢体质检未完成：{name}复核接口不可用，请稍后重试")
            count, extra = AgnesImageProvider._parse_hardfail_arm_answer(answer)
            hit = (count is not None and count > _MAX_ARMS_PER_PERSON) or (
                extra is True
            )
            logger.info(
                "%s agnes hardfail limbs %s: count=%s extra=%s hit=%s",
                log_tag,
                name,
                count,
                extra,
                hit,
            )
            if hit:
                review_question = question.replace("只回答阿拉伯数字", "将数字写入count字段").replace(
                    "是则回答「是」，否则回答「否」。", "将判断写入extra布尔字段。"
                ) + "\n统一输出complete、count、extra、evidence四个字段的JSON对象，不输出逐行答案。"
                reviewed = self._run_blocking_cancellable(lambda: opencode_visual_review(
                    system=("只根据图片检查指定人物实际手臂数量，不知道其他审核结果。只输出JSON："
                            '{"complete":true,"count":2,"extra":false,"evidence":"逐个手臂的可见位置"}。'
                            "看不清或不能确定归属时complete=false。"),
                    question=review_question, frames=[data_url], operation="limbs_recheck",
                    job_id=self._active_job_id, resource=str(image_path),
                ))
                self._raise_if_job_cancelled()
                try:
                    body = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", str(reviewed or "").strip()))
                    if (not isinstance(body, dict) or body.get("complete") is not True
                            or type(body.get("count")) is not int or body["count"] < 0
                            or type(body.get("extra")) is not bool or body["extra"] != (body["count"] > 2)
                            or not isinstance(body.get("evidence"), str) or not body["evidence"].strip()):
                        raise ValueError("incomplete")
                except (ValueError, TypeError):
                    raise AgnesImageVerificationUnavailable("肢体复检未完成：独立证据不足，保留图片待处理") from None
                logger.info("%s limbs recheck %s evidence: %s", log_tag, name, reviewed)
                if body["extra"]:
                    return False
                continue
            if count is None or extra is None:
                raise AgnesImageVerificationUnavailable(f"肢体质检未完成：{name}复核结果缺项或无法解析")
        return True

    def _ask_hardfail_vl(
        self,
        settings,
        keys: list,
        data_url: str,
        question: str,
        log_tag: str,
        *,
        image_path: Path | None = None,
        role: str = "",
        locate: bool = False,
    ) -> str | None:
        """裁剪图数手 VL 调用；网络失败返回 None，由调用方报告质检未完成。"""
        for api_key in keys:
            self._raise_if_job_cancelled()
            content = ""
            message: Any = None
            finish_reason = None
            try:
                headers = agnes_auth_header(api_key.value)
                url = f"{agnes_key_base_url(api_key, settings)}/chat/completions"
                payload = {
                    "model": settings.agnes_vl_model,
                    "messages": [
                        {
                            "role": "system",
                            "content": "只根据图片定位人物可见身体，按用户指定坐标单位返回JSON。" if locate else _HARD_FAIL_ARM_SYSTEM_PROMPT,
                        },
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": question},
                                {"type": "image_url", "image_url": {"url": data_url}},
                            ],
                        },
                    ],
                    "max_tokens": 16384,
                }

                def _post() -> requests.Response:
                    return llm_http_post(
                        url, provider="agnes", operation="limbs_locate" if locate else "limbs_verify", key_label=api_key.label, job_id=self._active_job_id, resource=str(image_path) if image_path else None, headers=headers, json=payload, timeout=300
                    )

                resp = cast(requests.Response, self._run_blocking_cancellable(_post))
                if resp.ok:  # type: ignore[attr-defined,assignment]
                    try:
                        choice = resp.json().get("choices", [{}])[0]
                        finish_reason = choice.get("finish_reason")
                        message = choice.get("message") or {}
                        content = AgnesImageProvider._vl_message_text(message)
                    except (ValueError, TypeError, IndexError, AttributeError):
                        content = resp.text
                        if image_path is not None:
                            self._record_verify_failure(
                                image_path, reason="肢体质检响应格式无法解析", content=content,
                                check_ids=["arm_count", "extra_limbs"], finish_reason=finish_reason,
                                retry=0, key_label=api_key.label, phase=f"limbs:{role}", message=message,
                            )
                        return None
                    if finish_reason not in (None, "stop"):
                        if image_path is not None:
                            self._record_verify_failure(
                                image_path, reason="肢体质检回答未正常结束", content=content,
                                check_ids=["arm_count", "extra_limbs"], finish_reason=finish_reason,
                                retry=0, key_label=api_key.label, phase=f"limbs:{role}", message=message,
                            )
                        return None
                    if locate:
                        return content
                    count, extra = self._parse_hardfail_arm_answer(content)
                    if (image_path is not None and (count is None or extra is None)
                            and not ((count is not None and count > _MAX_ARMS_PER_PERSON) or extra is True)):
                        self._record_verify_failure(
                            image_path, reason="肢体质检结果缺项或无法解析", content=content,
                            check_ids=["arm_count", "extra_limbs"], finish_reason=finish_reason,
                            retry=0, key_label=api_key.label, phase=f"limbs:{role}", message=message,
                        )
                    return content
                logger.warning(
                    "%s agnes hardfail http %s (%s key): %s",
                    log_tag,
                    resp.status_code,  # type: ignore[attr-defined,assignment]
                    api_key.label,
                    _resp_body_summary(resp),  # type: ignore[arg-type]
                )
            except JobCancelledError:
                raise
            except Exception as exc:
                self._raise_if_job_cancelled()
                logger.warning(
                    "%s agnes hardfail call failed (%s key): %s",
                    log_tag,
                    api_key.label,
                    exc,
                )
        return None

    @staticmethod
    def _parse_hardfail_arm_answer(body: str) -> tuple[int | None, bool | None]:
        """解析硬卡两问回答，返回 (count, extra)。

        项1 数字为手臂条数；项2 是/否为多手确认。
        解析失败返回 None，由调用方区分无法复核与实际多手。
        """
        count: int | None = None
        extra: bool | None = None
        seen: set[int] = set()
        for raw in (body or "").split("\n"):
            line = raw.strip()
            if not line:
                continue
            m = _ITEM_LINE_RE.match(line)
            if not m:
                return None, None
            num = int(m.group(1))
            if num in seen or num not in {1, 2}:
                return None, None
            seen.add(num)
            text = m.group(2)
            if num == 1:
                count = AgnesImageProvider._parse_person_count(text)
            elif num == 2:
                verdict = AgnesImageProvider._parse_item_answer(text)
                if verdict == "yes":
                    extra = True
                elif verdict == "no":
                    extra = False
        return count, extra
