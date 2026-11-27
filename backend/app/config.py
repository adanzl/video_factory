"""统一配置：环境变量、路径、服务参数。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")


def _bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _opt(key: str) -> str | None:
    return os.getenv(key) or None


DEFAULT_OPENCODE_GO_BASE_URL = "https://opencode.ai/inference/go/openai/v1"


def normalize_opencode_go_base_url(value: str) -> str:
    """迁移已停用的官方 Zen 地址，保留用户自定义代理。"""
    base_url = value.strip().rstrip("/")
    if not base_url or base_url == "https://opencode.ai/zen/go/v1":
        return DEFAULT_OPENCODE_GO_BASE_URL
    return base_url


def gold_chat_perbeat_enabled() -> bool:
    """生成、补丁和篇幅处理共用同一模式，默认启用逐拍。"""
    return str(os.getenv("GOLD_CHAT_PERBEAT") or "").strip().lower() not in {
        "0", "off", "false", "no", "legacy",
    }


def _first(*keys: str, default: str = "") -> str:
    for key in keys:
        val = os.getenv(key)
        if val:
            return val
    return default


def _path(key: str, default: Path, *, root: Path = ROOT_DIR) -> Path:
    val = Path(os.getenv(key, str(default)))
    return val if val.is_absolute() else (root / val).resolve()


def _parse_size(value: str) -> tuple[int, int]:
    normalized = value.strip().lower().replace("x", "*")
    width, height = normalized.split("*", 1)
    return int(width.strip()), int(height.strip())


def _size(prefix: str, default_w: int, default_h: int) -> tuple[int, int]:
    combined = os.getenv(f"{prefix}_SIZE")
    if combined:
        return _parse_size(combined)
    return int(os.getenv(f"{prefix}_WIDTH", str(default_w))), int(
        os.getenv(f"{prefix}_HEIGHT", str(default_h))
    )


def _size_str(width: int, height: int) -> str:
    return f"{width}*{height}"


_DEFAULT_TTS_VOICE = "cosyvoice-v3.5-flash-leo-40c4359c732f4b459a40f3408e1186ed"  # cSpell: disable-line


class Config:
    """应用配置。"""

    def __init__(self) -> None:
        self.reload()

    def reload(self) -> None:
        load_dotenv(ROOT_DIR / ".env", override=True)

        res_dir = _path("RES_DIR", BACKEND_DIR / "res")
        video_w, video_h = _size("VIDEO", 1080, 1920)
        cover_w, cover_h = _size("COVER", 1280, 720)
        wan_image_size = os.getenv("WAN_IMAGE_SIZE", "720*1280")
        deepseek_key = _opt("DEEPSEEK_API_KEY")
        opencode_go_key = _opt("OPENCODE_GO_API_KEY")
        dashscope_key = _opt("DASHSCOPE_API_KEY")
        tts_key = dashscope_key or _opt("TTS_API_KEY")
        final_strict = _bool("FINAL_DURATION_STRICT")
        ffmpeg_crf = int(os.getenv("FFMPEG_CRF", "20"))
        ffmpeg_subtitle_crf_raw = os.getenv("FFMPEG_SUBTITLE_CRF")

        self.env: str = os.getenv("ENV", "development").strip().lower()
        self.is_production: bool = self.env == "production"
        self.host: str = os.getenv("HOST", "0.0.0.0")
        self.port: int = int(os.getenv("PORT", "9002"))
        self.cors_origins: str = os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5175,http://127.0.0.1:5175",
        )

        self.root_dir: Path = ROOT_DIR
        self.res_dir: Path = res_dir
        self.font_path: Path = _path("FONT_PATH", res_dir / "font/SourceHanSansCN-Medium.otf")
        self.intro_bg_path: Path = _path("INTRO_BG_PATH", res_dir / "bg/bg1.png")
        self.sqlite_path: Path = _path("SQLITE_PATH", ROOT_DIR / "data/data.db")
        self.video_data_dir: Path = _path("VIDEO_DATA_DIR", ROOT_DIR / "data/media")
        self.material_data_dir: Path = _path("MATERIAL_DATA_DIR", ROOT_DIR / "data/materials")
        self.audio_data_dir: Path = _path("AUDIO_DATA_DIR", ROOT_DIR / "data/audio")
        self.allowed_dir: str = os.getenv("ALLOWED_DIR", "/mnt").strip()
        self.log_dir: Path = _path("LOG_DIR", ROOT_DIR / "logs")
        self.log_retention_days: int = int(os.getenv("LOG_RETENTION_DAYS", "3"))

        # 每日签到：.env 里只留 DC_DIR（为空即整个功能关闭），
        # 其余运行参数（脚本名、超时、定时）存在 Redis 的
        # `video_factory:auto_checkin_setting`，见 checkin_mgr.setting()
        self.dc_enabled: bool = bool(_opt("DC_DIR"))
        self.dc_dir: Path | None = (
            _path("DC_DIR", Path("/mnt/data/project/daily-check-in-script"))
            if self.dc_enabled
            else None
        )
        self.host_intro_path: Path = _path("HOST_INTRO_PATH", res_dir / "host/default/intro.png")
        self.host_boy_path: Path = _path("HOST_BOY_PATH", res_dir / "host/default/boy.png")
        self.host_girl_path: Path = _path("HOST_GIRL_PATH", res_dir / "host/default/girl.png")
        self.intro_moon_path: Path = _path("INTRO_MOON_PATH", res_dir / "host/default/moon.png")
        self.intro_shout_path: Path = _path("INTRO_SHOUT_PATH", res_dir / "audio/intro_shout.mp3")
        self.intro_shout_daily_path: Path = _path(
            "INTRO_SHOUT_DAILY_PATH", res_dir / "audio/intro_shout_daily.mp3"
        )
        self.host_intro_crayon_path: Path = _path(
            "HOST_INTRO_CRAYON_PATH", res_dir / "host/crayon/intro.png"
        )
        self.intro_sun_crayon_path: Path = _path(
            "INTRO_SUN_CRAYON_PATH", res_dir / "host/crayon/sun.png"
        )
        self.intro_crayon_bg_path: Path = _path(
            "INTRO_CRAYON_BG_PATH", res_dir / "host/crayon/bg.jpg"
        )

        self.end_card_audio_path: Path = _path(
            "END_CARD_AUDIO_PATH", res_dir / "audio/end_daily.mp3"
        )

        self.redis_url: str | None = _opt("REDIS_URL")
        # 仅显式 MOCK_MODE=true；缺 Key 不再静默强制 mock
        self.mock_mode: bool = _bool("MOCK_MODE")
        self.skip_publish_default: bool = _bool("SKIP_PUBLISH_DEFAULT", True)
        self.skip_script_quality_check: bool = _bool("SKIP_SCRIPT_QUALITY_CHECK", False)
        self.script_qa_max_attempts: int = int(os.getenv("SCRIPT_QA_MAX_ATTEMPTS", "2"))
        # 文生图提示词 L2 语义审核（LLM reviewer）：off / on_l1_hit / sample / full
        self.image_prompt_l2_mode: str = os.getenv("IMAGE_PROMPT_L2_MODE", "off").strip().lower()
        self.image_prompt_l2_sample_ratio: float = float(
            os.getenv("IMAGE_PROMPT_L2_SAMPLE_RATIO", "0.3")
        )
        self.host_enabled: bool = _bool("HOST_ENABLED")
        self.kling_upgrade_enabled: bool = _bool("KLING_UPGRADE_ENABLED")
        self.enable_scheduler: bool = _bool("ENABLE_SCHEDULER")
        self.brand_name: str = os.getenv("BRAND_NAME", "昭墨百科")

        self.video_width: int = video_w
        self.video_height: int = video_h
        self.cover_width: int = cover_w
        self.cover_height: int = cover_h
        self.motion_preset: str = os.getenv("MOTION_PRESET", "ken_burns_slow")
        self.clip_fps: int = int(os.getenv("CLIP_FPS", "25"))
        self.segment_xfade_duration_sec: float = float(
            os.getenv("SEGMENT_XFADE_DURATION_SEC", "0.2")
        )
        self.segment_xfade_transition: str = os.getenv(
            "SEGMENT_XFADE_TRANSITION", "fade"
        ).strip().lower()
        self.clip_provider: str = os.getenv("CLIP_PROVIDER", "ffmpeg")
        self.ffmpeg_preset: str = os.getenv("FFMPEG_PRESET", "veryfast")
        self.ffmpeg_crf: int = ffmpeg_crf
        self.ffmpeg_subtitle_crf: int = (
            int(ffmpeg_subtitle_crf_raw) if ffmpeg_subtitle_crf_raw else ffmpeg_crf
        )
        self.ffmpeg_hwaccel: str = os.getenv("FFMPEG_HWACCEL", "none").strip().lower()
        self.ffmpeg_vaapi_device: str = os.getenv("FFMPEG_VAAPI_DEVICE", "/dev/dri/renderD128")
        self.ffmpeg_vaapi_codec: str = os.getenv("FFMPEG_VAAPI_CODEC", "h264_vaapi")
        self.video_max_workers: int = int(os.getenv("VIDEO_MAX_WORKERS", "1"))
        self.clip_submit_interval_sec: float = float(
            os.getenv("CLIP_SUBMIT_INTERVAL_SEC", os.getenv("IMAGE_SUBMIT_INTERVAL_SEC", "3"))
        )
        # Agnes 视频 RPM（wiki.agnes-ai.com/zh-Hans/docs/tokenplan）：
        # TokenPlan 实际 5 RPM → 12s；企业认证 2 RPM；免费/默认 1 RPM → 60s。
        # 限制池按「密钥类型 × 站点」分池：付费/免费 × 国际/国内，共 4 池，
        # 同池内多把 key 共享额度，跨池额度与队列互不影响（故可轮换）。
        self.agnes_submit_interval_sec: float = float(os.getenv("AGNES_SUBMIT_INTERVAL_SEC", "12"))
        # Free / default Key：视频有效 RPM=1 → 默认 60s
        self.agnes_free_submit_interval_sec: float = float(
            os.getenv("AGNES_FREE_SUBMIT_INTERVAL_SEC", "60")
        )
        # 同站点内多把免费 key 是否同一账号（同池）；跨站点始终分池
        self.agnes_free_pool_shared: bool = _bool("AGNES_FREE_POOL_SHARED", True)
        # 429 后该池冷却时长（一个 RPM 窗口）
        self.agnes_video_rate_limit_cooldown_sec: float = float(
            os.getenv("AGNES_VIDEO_RATE_LIMIT_COOLDOWN_SEC", "60")
        )
        # 所有池都冷却时，单次调用最多等待多久再放弃（秒）
        self.agnes_video_key_wait_budget_sec: float = float(
            os.getenv("AGNES_VIDEO_KEY_WAIT_BUDGET_SEC", "300")
        )
        # 上游 5xx（网关 503 等）：全局冷却指数退避 + 有界等待，
        # 与密钥无关，故不换 key、不消耗密钥预算。
        self.agnes_video_upstream_wait_budget_sec: float = float(
            os.getenv("AGNES_VIDEO_UPSTREAM_WAIT_BUDGET_SEC", "3600")
        )
        self.agnes_video_upstream_cooldown_base_sec: float = float(
            os.getenv("AGNES_VIDEO_UPSTREAM_COOLDOWN_BASE_SEC", "20")
        )
        self.agnes_video_upstream_cooldown_max_sec: float = float(
            os.getenv("AGNES_VIDEO_UPSTREAM_COOLDOWN_MAX_SEC", "300")
        )
        # 视频队列满（503 video_queue_full）：按池判定并冻结该池，先换下一池；
        # 四池皆满才进全局冷却（基准更长，排空是分钟级）。
        self.agnes_video_queue_full_cooldown_base_sec: float = float(
            os.getenv("AGNES_VIDEO_QUEUE_FULL_COOLDOWN_BASE_SEC", "120")
        )
        self.wan_i2v_model: str = os.getenv("WAN_I2V_MODEL", "wanx2.1-i2v-turbo")  # cSpell: disable-line
        self.wan_i2v_resolution: str = os.getenv("WAN_I2V_RESOLUTION", "720P")
        self.wan_i2v_prompt_extend: bool = _bool("WAN_I2V_PROMPT_EXTEND", True)
        self.dashscope_http_max_retries: int = int(os.getenv("DASHSCOPE_HTTP_MAX_RETRIES", "2"))
        self.wan_i2v_task_max_retries: int = int(os.getenv("WAN_I2V_TASK_MAX_RETRIES", "1"))
        self.wan_i2v_poll_max_attempts: int = int(os.getenv("WAN_I2V_POLL_MAX_ATTEMPTS", "60"))
        self.wan_t2i_poll_max_attempts: int = int(os.getenv("WAN_T2I_POLL_MAX_ATTEMPTS", "45"))
        self.max_title_length: int = int(os.getenv("MAX_TITLE_LENGTH", "16"))
        self.segment_target_sec: float = float(os.getenv("SEGMENT_TARGET_SEC", "16"))
        self.final_min_duration_sec: float = float(
            os.getenv("FINAL_MIN_DURATION_SEC", str(55 if final_strict else 55))
        )
        self.final_max_duration_sec: float = float(
            os.getenv("FINAL_MAX_DURATION_SEC", str(130 if final_strict else 900))
        )

        self.image_provider: str = os.getenv("IMAGE_PROVIDER", "agnes_t2i")
        self.image_max_workers: int = int(os.getenv("IMAGE_MAX_WORKERS", "3"))
        self.image_submit_interval_sec: float = float(os.getenv("IMAGE_SUBMIT_INTERVAL_SEC", "20"))
        # Agnes 图片 RPM 按分辨率与密钥类型分档（官方 wiki，1K 档）：
        # TokenPlan 实际 100 RPM → 1s；免费/默认 10 RPM → 6s。
        # 限制池按「密钥类型」共享，同类型多把 key 共用一个池。
        self.agnes_image_submit_interval_sec: float = float(
            os.getenv("AGNES_IMAGE_SUBMIT_INTERVAL_SEC", "1")
        )
        self.agnes_free_image_submit_interval_sec: float = float(
            os.getenv("AGNES_FREE_IMAGE_SUBMIT_INTERVAL_SEC", "6")
        )
        self.wan_model: str = os.getenv("WAN_MODEL", "wanx2.1-t2i-turbo")  # cSpell: disable-line
        self.wan_image_size: str = wan_image_size
        self.wan_cover_size: str = os.getenv("WAN_COVER_SIZE", _size_str(cover_w, cover_h))
        self.wan_prompt_extend: bool = _bool("WAN_PROMPT_EXTEND")
        self.z_image_model: str = os.getenv("Z_IMAGE_MODEL", "z-image-turbo")
        self.z_image_size: str = os.getenv("Z_IMAGE_SIZE", wan_image_size)
        self.z_image_prompt_extend: bool = _bool("Z_IMAGE_PROMPT_EXTEND")
        self.agnes_api_key: str | None = _opt("AGNES_API_KEY")
        # 兼容遗留配置；国内付费 Key 已退出调用链和配置就绪判断。
        self.agnes_cn_api_key: str | None = _opt("AGNES_CN_API_KEY")
        self.agnes_free_api_key: str | None = _opt("AGNES_FREE_API_KEY")
        self.agnes_cn_free_api_key: str | None = _opt("AGNES_CN_FREE_API_KEY")
        self.agnes_api_base_url: str = os.getenv("AGNES_API_BASE_URL", "https://apihub.agnes-ai.com/v1")
        self.agnes_api_base_url_cn: str = os.getenv("AGNES_API_BASE_URL_CN", "https://api.agnes-ai.cn/v1")
        self.agnes_image_model: str = os.getenv("AGNES_IMAGE_MODEL", "agnes-image-2.5-flash")
        self.agnes_image_size: str = os.getenv("AGNES_IMAGE_SIZE", "1K")
        self.agnes_image_ratio: str = os.getenv("AGNES_IMAGE_RATIO", "")
        self.agnes_image_verify: bool = _bool("AGNES_IMAGE_VERIFY", True)
        self.agnes_image_timeout_sec: float = float(
            os.getenv("AGNES_IMAGE_TIMEOUT_SEC", "360")
        )
        self.agnes_http_max_retries: int = int(os.getenv("AGNES_HTTP_MAX_RETRIES", "5"))
        self.agnes_http_connect_timeout_sec: float = float(
            os.getenv("AGNES_HTTP_CONNECT_TIMEOUT_SEC", "15")
        )
        self.agnes_http_submit_read_timeout_sec: float = float(
            os.getenv("AGNES_HTTP_SUBMIT_READ_TIMEOUT_SEC", "120")
        )
        self.agnes_http_poll_read_timeout_sec: float = float(
            os.getenv("AGNES_HTTP_POLL_READ_TIMEOUT_SEC", "30")
        )
        self.agnes_video_download_timeout_sec: float = float(
            os.getenv("AGNES_VIDEO_DOWNLOAD_TIMEOUT_SEC", "300")
        )
        self.agnes_video_model: str = os.getenv(
            "AGNES_VIDEO_MODEL", "agnes-video-2.5-flash"
        )
        # Flash 合法值：21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16；auto=按任务画布推算
        self.agnes_video_aspect_ratio: str = os.getenv(
            "AGNES_VIDEO_ASPECT_RATIO", "auto"
        ).strip() or "auto"
        self.agnes_video_poll_interval_sec: float = float(
            os.getenv("AGNES_VIDEO_POLL_INTERVAL_SEC", "3")
        )
        self.agnes_video_poll_max_attempts: int = int(os.getenv("AGNES_VIDEO_POLL_MAX_ATTEMPTS", "120"))
        self.agnes_video_task_max_retries: int = int(os.getenv("AGNES_VIDEO_TASK_MAX_RETRIES", "2"))
        self.agnes_video_submit_max_retries: int = int(
            os.getenv("AGNES_VIDEO_SUBMIT_MAX_RETRIES", "2")
        )
        self.agnes_video_mouth_verify: bool = _bool(
            "AGNES_VIDEO_MOUTH_VERIFY", default=True
        )
        self.agnes_video_mouth_verify_attempts: int = int(
            os.getenv("AGNES_VIDEO_MOUTH_VERIFY_ATTEMPTS", "2")
        )
        self.media_public_base_url: str | None = _opt("MEDIA_PUBLIC_BASE_URL")
        self.sd_api_url: str = os.getenv("SD_API_URL", "http://127.0.0.1:9101").rstrip("/")
        self.sd_business: str | None = _opt("SD_BUSINESS")
        self.sd_image_size: str = os.getenv("SD_IMAGE_SIZE", "360*640")
        self.sd_timeout_sec: float = float(os.getenv("SD_TIMEOUT_SEC", "600"))

        self.llm_provider: str = os.getenv("LLM_PROVIDER", "deepseek").strip().lower()
        self.deepseek_api_key: str | None = deepseek_key
        self.deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-v4.1-flash")
        # 保留旧配置名；规划/重试默认跟随主模型，避免隐式切换到 Pro。
        self.deepseek_pro_model: str = os.getenv("DEEPSEEK_PRO_MODEL") or self.deepseek_model
        self.deepseek_max_tokens: int = int(os.getenv("DEEPSEEK_MAX_TOKENS", "32768"))
        self.deepseek_thinking_enabled: bool = _bool("DEEPSEEK_THINKING", default=True)
        self.opencode_go_api_key: str | None = opencode_go_key
        self.opencode_go_base_url: str = normalize_opencode_go_base_url(
            os.getenv("OPENCODE_GO_BASE_URL", DEFAULT_OPENCODE_GO_BASE_URL)
        )
        self.opencode_go_user_agent: str = os.getenv(
            "OPENCODE_GO_USER_AGENT",
            "video-factory/1.0",
        ).strip() or "video-factory/1.0"
        self.agnes_llm_model: str = os.getenv("AGNES_LLM_MODEL", "agnes-3.0-flash")
        self.agnes_llm_max_tokens: int = int(os.getenv("AGNES_LLM_MAX_TOKENS", "32768"))
        self.agnes_vl_model: str = os.getenv("AGNES_VL_MODEL", "agnes-3.0-flash")
        self.llm_image_prompt_batch_size: int = int(os.getenv("LLM_IMAGE_PROMPT_BATCH_SIZE", "4"))

        self.dashscope_api_key: str | None = dashscope_key
        self.tts_api_key: str | None = tts_key
        self.tts_base_url: str | None = _opt("TTS_BASE_URL")
        self.dashscope_ws_uri: str = os.getenv(
            "DASHSCOPE_WS_URI",
            "wss://dashscope.aliyuncs.com/api-ws/v1/inference/",  # cSpell: disable-line
        )
        self.tts_voice: str = _first("TTS_VOICE", "COSYVOICE_VOICE", default=_DEFAULT_TTS_VOICE)  # cSpell: disable-line
        self.tts_model: str | None = _first("TTS_MODEL", "COSYVOICE_MODEL") or None
        self.tts_speech_rate: float = float(
            _first("TTS_SPEECH_RATE", "COSYVOICE_SPEECH_RATE", default="1.20")
        )
        self.tts_volume: int = int(_first("TTS_VOLUME", "COSYVOICE_VOLUME", default="50"))
        self.tts_instruction: str | None = _opt("TTS_INSTRUCTION")
        self.tts_instruct_preset: str | None = _opt("TTS_INSTRUCT_PRESET")
        self.tts_max_workers: int = int(os.getenv("TTS_MAX_WORKERS", "5"))
        self.tts_trim_edges: bool = _bool("TTS_TRIM_EDGES", default=True)
        self.tts_audio_format: str = os.getenv("TTS_AUDIO_FORMAT", "mp3").strip().lower()

        self.audio_target_lufs: float = float(os.getenv("AUDIO_TARGET_LUFS", "-16"))
        self.audio_true_peak: float = float(os.getenv("AUDIO_TRUE_PEAK", "-1.5"))
        self.audio_silence_noise_db: float = float(os.getenv("AUDIO_SILENCE_NOISE_DB", "-40"))
        self.audio_max_silence_gap_sec: float = float(os.getenv("AUDIO_MAX_SILENCE_GAP_SEC", "2.0"))
        self.audio_max_edge_silence_sec: float = float(os.getenv("AUDIO_MAX_EDGE_SILENCE_SEC", "0.8"))
        self.tts_cue_duration_tolerance_sec: float = float(
            os.getenv("TTS_CUE_DURATION_TOLERANCE_SEC", "0.8")
        )
        self.audio_loudness_tolerance_lu: float = float(os.getenv("AUDIO_LOUDNESS_TOLERANCE_LU", "2.5"))

        self.intro_moon_tint: str = os.getenv("INTRO_MOON_TINT", "natural").strip().lower()
        self.intro_tts_rate: float = float(os.getenv("INTRO_TTS_RATE", "1.25"))
        self.intro_tts_pitch: float = float(os.getenv("INTRO_TTS_PITCH", "1.15"))

        self.bili_cookie_path: Path = _path(
            "BILI_COOKIE_PATH", ROOT_DIR / "data/secrets/bilibili/cookies.json"
        )
        self.bili_browser_headless: bool = _bool("BILI_BROWSER_HEADLESS", False)
        self.bili_browser_timeout_sec: int = int(os.getenv("BILI_BROWSER_TIMEOUT_SEC", "180"))

        # 老部署保留显式兼容入口，正式服务使用 fun-asr。
        self.gold_story_asr_provider: str = os.getenv("GOLD_STORY_ASR_PROVIDER", "whisper").strip().lower()
        self.gold_story_asr_timeout_sec: int = int(os.getenv("GOLD_STORY_ASR_TIMEOUT_SEC", "120"))
        # 金故事 H0b 逐字稿
        self.whisper_model_dir: Path = _path(
            "WHISPER_MODEL_DIR", Path("/mnt/data/whisper")
        )
        self.gold_story_whisper_model: str = os.getenv(
            "GOLD_STORY_WHISPER_MODEL", "base"
        ).strip()
        self.gold_story_whisper_device: str = os.getenv(
            "GOLD_STORY_WHISPER_DEVICE", "cpu"
        ).strip()
        self.gold_story_whisper_compute_type: str = os.getenv(
            "GOLD_STORY_WHISPER_COMPUTE_TYPE", "int8"
        ).strip()
        self.gold_story_whisper_vad_filter: bool = _bool(
            "GOLD_STORY_WHISPER_VAD_FILTER", True
        )
        # 金故事 H0b 烧录字幕 OCR（RapidOCR + PP-OCRv4 mobile）
        self.ocr_model_dir: Path = _path(
            "OCR_MODEL_DIR", Path("/mnt/data/ocr/models")
        )
        self.gold_story_ocr_enabled: bool = _bool("GOLD_STORY_OCR_ENABLED", True)
        self.gold_story_ocr_fps: float = float(
            os.getenv("GOLD_STORY_OCR_FPS", "2")
        )
        # 保留旧环境变量名：现在是每批任务数，不再丢弃整片变化字幕。
        self.gold_story_ocr_max_frames: int = int(
            os.getenv("GOLD_STORY_OCR_MAX_FRAMES", "80")
        )
        self.gold_story_ocr_frame_workers: int = int(
            os.getenv("GOLD_STORY_OCR_FRAME_WORKERS", "4")
        )
        self.gold_story_ocr_quality_min: float = float(
            os.getenv("GOLD_STORY_OCR_QUALITY_MIN", "0.55")
        )
        self.gold_story_ocr_skip_asr_min: float = float(
            os.getenv("GOLD_STORY_OCR_SKIP_ASR_MIN", "0.55")
        )
        # 两路转写交叉验证：OCR 与 ASR 都跑一遍并比对整体相似度。
        # 单路无法发现自己「系统性形近误认」（实测 #138：找←我、暴踩←暴躁），
        # 脏稿抽出的 seed 会把乱码当台词写进对白。开启后即使 OCR 质量达标
        # 也会跑 ASR 做印证；一致度低于阈值时打 warn 供人工判断。
        self.gold_story_transcript_cross_check: bool = _bool(
            "GOLD_STORY_TRANSCRIPT_CROSS_CHECK", True
        )
        self.gold_story_transcript_cross_check_min_agreement: float = float(
            os.getenv("GOLD_STORY_TRANSCRIPT_CROSS_CHECK_MIN_AGREEMENT", "0.55")
        )
        self.gold_story_ocr_region_detect: bool = _bool(
            "GOLD_STORY_OCR_REGION_DETECT", True
        )
        self.gold_story_ocr_crop_bottom_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_CROP_BOTTOM_RATIO", "0.28")
        )
        # 字幕带高度封顶（动态观测后再 clamp；不是目标带宽）
        self.gold_story_ocr_region_max_h_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_MAX_H_RATIO", "0.22")
        )
        self.gold_story_ocr_region_min_y_center: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_MIN_Y_CENTER", "0.84")
        )
        self.gold_story_ocr_min_box_height_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_MIN_BOX_HEIGHT_RATIO", "0.65")
        )
        self.gold_story_ocr_min_dialogue_box_px: float = float(
            os.getenv("GOLD_STORY_OCR_MIN_DIALOGUE_BOX_PX", "22")
        )
        # 白底气泡判定阈值；过滤时按帧自动适配（有白底才门控）
        self.gold_story_ocr_min_white_bg_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_MIN_WHITE_BG_RATIO", "0.42")
        )
        self.gold_story_ocr_region_min_h_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_MIN_H_RATIO", "0.025")
        )
        # 定带后 OCR 裁切高度下限（全帧比例）；过薄时向上扩高
        self.gold_story_ocr_region_ocr_floor_h_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_OCR_FLOOR_H_RATIO", "0.07")
        )
        # 送入 RapidOCR 前，裁切图高度不足则放大到此像素
        self.gold_story_ocr_preprocess_min_height_px: int = int(
            os.getenv("GOLD_STORY_OCR_PREPROCESS_MIN_HEIGHT_PX", "72")
        )
        self.gold_story_ocr_region_search_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_SEARCH_RATIO", "0.50")
        )
        self.gold_story_ocr_region_cluster_tol: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_CLUSTER_TOL", "0.025")
        )
        self.gold_story_ocr_region_min_hit_ratio: float = float(
            os.getenv("GOLD_STORY_OCR_REGION_MIN_HIT_RATIO", "0.2")
        )
        self.gold_story_transcript_repair: bool = _bool(
            "GOLD_STORY_TRANSCRIPT_REPAIR", True
        )
        self.gold_story_transcript_repair_model: str | None = _opt(
            "GOLD_STORY_TRANSCRIPT_REPAIR_MODEL"
        )
        # 控制四维适配评分；来源与映射角色的年龄兼容审核始终执行。
        self.gold_story_audit_enabled: bool = _bool("GOLD_STORY_AUDIT_ENABLED", True)
        self.gold_story_audit_min_story_raw_chars: int = int(
            os.getenv("GOLD_STORY_AUDIT_MIN_STORY_RAW_CHARS", "100")
        )
        self.gold_story_audit_min_sibling_fit: float = float(
            os.getenv("GOLD_STORY_AUDIT_MIN_SIBLING_FIT", "0.55")
        )
        self.gold_story_audit_min_age_fit: float = float(
            os.getenv("GOLD_STORY_AUDIT_MIN_AGE_FIT", "0.55")
        )
        self.gold_story_audit_min_conflict_usable: float = float(
            os.getenv("GOLD_STORY_AUDIT_MIN_CONFLICT_USABLE", "0.55")
        )
        self.gold_story_audit_min_mapping_fit: float = float(
            os.getenv("GOLD_STORY_AUDIT_MIN_MAPPING_FIT", "0.55")
        )
        self.gold_story_transcript_dir: Path = _path(
            "GOLD_STORY_TRANSCRIPT_DIR",
            ROOT_DIR / "data/gold_story/transcripts",
        )
        self.gold_story_media_workspace: Path = _path(
            "GOLD_STORY_MEDIA_WORKSPACE",
            ROOT_DIR / "data/gold_story/media_workspace",
        )
        self.gold_story_use_proxy: bool = _bool("GOLD_STORY_USE_PROXY", False)
        self.gold_story_enabled: bool = _bool("GOLD_STORY_ENABLED", False)
        self.gold_story_cron_max: int = int(os.getenv("GOLD_STORY_CRON_MAX", "10"))
        self.gold_story_search_max_page: int = max(1, min(50, int(
            os.getenv("GOLD_STORY_SEARCH_MAX_PAGE", "10")
        )))
        self.gold_story_min_view: int = int(os.getenv("GOLD_STORY_MIN_VIEW", "100000"))
        self.gold_story_min_reply: int = int(os.getenv("GOLD_STORY_MIN_REPLY", "50"))
        # 自动搜索/普通转写时长门槛；手动长素材走合集选段，<=0 关闭门控
        self.gold_story_max_duration_sec: int = int(
            os.getenv("GOLD_STORY_MAX_DURATION_SEC", "600")
        )
        # 仅手动 BV 导入允许按片段采集长素材；不改变自动搜索上限。
        self.gold_story_collection_max_duration_sec: int = int(
            os.getenv("GOLD_STORY_COLLECTION_MAX_DURATION_SEC", "1800")
        )
        self.gold_story_candidates_file: Path = _path(
            "GOLD_STORY_CANDIDATES_FILE",
            ROOT_DIR / "data/gold_story/_candidates_bv.txt",
        )
        self.gold_story_search_keywords: str = os.getenv(
            "GOLD_STORY_SEARCH_KEYWORDS", ""
        ).strip()
        douyin_cookie = _opt("DOUYIN_COOKIE_PATH")
        self.douyin_cookie_path: Path | None = (
            _path(
                "DOUYIN_COOKIE_PATH",
                ROOT_DIR / "data/secrets/douyin/cookies.txt",
            )
            if douyin_cookie
            else None
        )
        self.bili_tid: int = int(os.getenv("BILI_TID", "201"))
        # 旧 tid 占位；164=健身（勿用）。chat 展示分区靠 bili_human_type2_chat。
        self.bili_tid_chat: int = int(os.getenv("BILI_TID_CHAT", "201"))
        self.bili_human_type2_chat: int = int(os.getenv("BILI_HUMAN_TYPE2_CHAT", "1025"))
        self.bili_activity_tag: str = os.getenv(
            "BILI_ACTIVITY_TAG", "闪闪发光的家庭日"
        ).strip()

        self.pexels_api_key: str | None = _opt("PEXELS_API_KEY")
        self.pixabay_api_key: str | None = _opt("PIXABAY_API_KEY")
        self.clip_search_timeout_sec: float = float(os.getenv("CLIP_SEARCH_TIMEOUT_SEC", "12"))

    def get_host_intro_path(self, pipeline: str | None = None) -> Path:
        """根据 pipeline 返回对应的片头讲解人素材路径。chat 流程使用 crayon 风格。"""
        if pipeline == "chat":
            return self.host_intro_crayon_path
        return self.host_intro_path

    def get_moon_path(self, pipeline: str | None = None) -> Path:
        """chat 流程使用 crayon sun.png，其余使用 default moon.png。"""
        if pipeline == "chat":
            return self.intro_sun_crayon_path
        return self.intro_moon_path

    def get_intro_bg_path(self, pipeline: str | None = None) -> Path:
        """chat 流程使用 crayon bg.jpg，其余使用全局 intro_bg_path。"""
        if pipeline == "chat":
            return self.intro_crayon_bg_path
        return self.intro_bg_path

    def get_intro_shout_path(self, pipeline: str | None = None) -> Path:
        """chat 流程使用 intro_shout_daily.mp3，其余使用 intro_shout.mp3。"""
        if pipeline == "chat":
            return self.intro_shout_daily_path
        return self.intro_shout_path

    def video_size(self) -> str:
        return _size_str(self.video_width, self.video_height)

    def cover_size(self) -> str:
        return _size_str(self.cover_width, self.cover_height)

    def get_cors_origins(self) -> list[str]:
        if self.cors_origins.strip() == "*":
            return ["*"]
        return [origin.strip() for origin in self.cors_origins.split(",")]

    def text_llm_configured(self) -> bool:
        """当前 LLM_PROVIDER 是否已配置可用 Key（mock 视为已配置）。"""
        if self.mock_mode:
            return True
        provider = self.llm_provider
        if provider == "deepseek":
            return bool(self.deepseek_api_key)
        if provider == "agnes":
            return bool(
                self.agnes_api_key
                or self.agnes_free_api_key
                or self.agnes_cn_free_api_key
            )
        if provider == "opencode_go":
            return bool(self.opencode_go_api_key)
        return False

    def missing_provider_keys(self) -> list[str]:
        """非 mock 时可能影响流水线的常见 Key（仅提示，不强制）。"""
        missing: list[str] = []
        if self.mock_mode:
            return missing
        provider = self.llm_provider
        if provider == "deepseek" and not self.deepseek_api_key:
            missing.append("DEEPSEEK_API_KEY")
        elif provider == "agnes" and not (
            self.agnes_api_key
            or self.agnes_free_api_key
            or self.agnes_cn_free_api_key
        ):
            missing.append(
                "AGNES_API_KEY / AGNES_FREE_API_KEY / "
                "AGNES_CN_FREE_API_KEY"
            )
        elif provider == "opencode_go" and not self.opencode_go_api_key:
            missing.append("OPENCODE_GO_API_KEY")
        elif provider not in ("deepseek", "agnes", "opencode_go"):
            missing.append(f"未知 LLM_PROVIDER: {provider!r}")
        if not self.dashscope_api_key and not self.tts_api_key:
            missing.append("DASHSCOPE_API_KEY 或 TTS_API_KEY")
        return missing


config = Config()
Settings = Config  # 兼容旧类型名


def get_settings() -> Config:
    return config
