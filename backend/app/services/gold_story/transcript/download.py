"""H0b 媒体下载：按 source 分支，v0 仅 bili，预留 douyin。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import Config
from app.utils.async_util import run_subprocess_cmd

_BV_PATTERN = re.compile(r"(BV[0-9A-Za-z]{10})")
# 抖音 aweme_id（19 位数字）；后续 H0 接入时复用
_DOUYIN_ID_PATTERN = re.compile(r"(?:video/|modal/id=|/)(\d{15,22})")
_SUPPORTED_SOURCES = frozenset({"bili", "douyin"})


@dataclass(frozen=True, slots=True)
class MediaRef:
    source: str
    source_id: str
    url: str
    display_name: str


@dataclass(frozen=True, slots=True)
class DownloadResult:
    ref: MediaRef
    video_path: Path
    metadata: dict[str, Any]


class VideoTooLongError(ValueError):
    """站外视频超出时长上限（GOLD_STORY_MAX_DURATION_SEC）。"""


def normalize_bv(source: str) -> str:
    return parse_media_ref(source, platform="bili").source_id


def parse_media_ref(raw: str, *, platform: str = "bili") -> MediaRef:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("empty source")
    platform = platform.strip().lower()
    if platform not in _SUPPORTED_SOURCES:
        raise ValueError(f"unsupported platform: {platform}")

    if platform == "bili":
        match = _BV_PATTERN.search(value)
        if not match:
            raise ValueError(f"not a BV id or URL: {value}")
        bv = match.group(1)
        url = value if _looks_like_url(value) else f"https://www.bilibili.com/video/{bv}"
        return MediaRef(source="bili", source_id=bv, url=url, display_name=bv)

    match = _DOUYIN_ID_PATTERN.search(value)
    if not match:
        raise ValueError(f"not a douyin id or URL: {value}")
    aweme_id = match.group(1)
    url = value if _looks_like_url(value) else f"https://www.douyin.com/video/{aweme_id}"
    return MediaRef(
        source="douyin",
        source_id=aweme_id,
        url=url,
        display_name=aweme_id,
    )


def download_media(ref: MediaRef, config: Config) -> DownloadResult:
    max_duration_sec = int(getattr(config, "gold_story_max_duration_sec", 0) or 0)
    if ref.source == "bili":
        return _download_with_ytdlp(
            ref,
            config,
            cookie_path=config.bili_cookie_path,
            max_duration_sec=max_duration_sec,
        )
    if ref.source == "douyin":
        cookie_path = config.douyin_cookie_path
        if cookie_path is None or not cookie_path.exists():
            raise RuntimeError(
                "douyin download requires DOUYIN_COOKIE_PATH; not configured yet"
            )
        return _download_with_ytdlp(
            ref,
            config,
            cookie_path=cookie_path,
            max_duration_sec=max_duration_sec,
        )
    raise ValueError(f"unsupported source: {ref.source}")


def extract_audio_wav(video_path: Path, *, audio_dir: Path, stem: str) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required but was not found on PATH")

    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / f"{stem}.wav"
    _, _, stderr = run_subprocess_cmd(
        [
            ffmpeg,
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(audio_path),
        ],
        check=True,
    )
    _ = stderr
    return audio_path


def write_metadata(
    *,
    ref: MediaRef,
    metadata_dir: Path,
    payload: dict[str, Any],
) -> Path:
    metadata_dir.mkdir(parents=True, exist_ok=True)
    path = metadata_dir / f"{ref.source_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _playwright_cookies_to_netscape(cookie_path: Path, workspace: Path) -> Path:
    """Playwright storage_state JSON → yt-dlp Netscape cookie 文件。"""
    payload = json.loads(cookie_path.read_text(encoding="utf-8"))
    cookies = payload.get("cookies") if isinstance(payload, dict) else payload
    if not isinstance(cookies, list):
        raise ValueError(f"unsupported cookie format: {cookie_path}")
    out_dir = workspace / "cookies"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "bili_ytdlp_cookies.txt"
    lines = ["# Netscape HTTP Cookie File", "# generated from Playwright storage_state"]
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "")
        if "bilibili" not in domain:
            continue
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if not name:
            continue
        path = str(item.get("path") or "/")
        secure = "TRUE" if item.get("secure") else "FALSE"
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        expires = int(float(item.get("expires") or 0))
        if expires <= 0:
            expires = int(datetime.now(timezone.utc).timestamp()) + 86400 * 30
        lines.append(
            "\t".join([domain, include_sub, path, secure, str(expires), name, value])
        )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _ytdlp_cookie_path(cookie_path: Path | None, workspace: Path) -> str | None:
    if cookie_path is None or not cookie_path.exists():
        return None
    head = cookie_path.read_text(encoding="utf-8").lstrip()[:1]
    if head in "{[":
        return str(_playwright_cookies_to_netscape(cookie_path, workspace))
    return str(cookie_path)


def _download_with_ytdlp(
    ref: MediaRef,
    config: Config,
    *,
    cookie_path: Path | None,
    max_duration_sec: int = 0,
) -> DownloadResult:
    """用 yt-dlp CLI 下载；避免 Python API 在 gevent 下 spawn ffmpeg 变僵尸。"""
    workspace = config.gold_story_media_workspace
    downloads_dir = workspace / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    outtmpl = str(downloads_dir / f"{ref.source_id}.%(ext)s")
    cmd: list[str] = [
        sys.executable,
        "-m",
        "yt_dlp",
        "-f",
        "bv*+ba/b",
        "--merge-output-format",
        "mp4",
        "--no-playlist",
        "--no-progress",
        "--retries",
        "2",
        "--socket-timeout",
        "15",
        "--no-warnings",
        "--write-info-json",
        "-o",
        outtmpl,
    ]
    if max_duration_sec > 0:
        # yt-dlp 在下载前按元数据比对，7 小时合集不会再拉几个 G 下来
        cmd.extend(["--match-filter", f"duration <= {max_duration_sec}"])
    if cookie_path and cookie_path.exists():
        resolved = _ytdlp_cookie_path(cookie_path, workspace)
        if resolved:
            cmd.extend(["--cookies", resolved])
    if not config.gold_story_use_proxy:
        cmd.extend(["--proxy", ""])
    cmd.append(ref.url)

    # 只刷新元数据；保留完整分轨和 .part，yt-dlp 可复用/续传。
    for old in downloads_dir.glob(f"{ref.source_id}*.info.json"):
        old.unlink(missing_ok=True)

    code, stdout, stderr = run_subprocess_cmd(cmd, timeout=900.0, check=False)
    output = f"{stdout}\n{stderr}"
    if code != 0 and ref.source == "bili" and _transient_download_failure(output):
        # 刷新播放地址，并优先绕过失败的 P2P mcdn；仅重取一次。
        retry_cmd = list(cmd)
        runner = ("import sys;sys.path.insert(0," + repr(str(Path(__file__).resolve().parents[4]))
                  + ");from app.services.gold_story.transcript.ytdlp_fallback import main;main()")
        retry_cmd[1:3] = ["-c", runner]
        retry_cmd[retry_cmd.index("-f") + 1] = (
            "bv*[url!*=mcdn.bilivideo]+ba[url!*=mcdn.bilivideo]/"
            "b[url!*=mcdn.bilivideo]/bv*+ba/b"
        )
        code, stdout, stderr = run_subprocess_cmd(retry_cmd, timeout=900.0, check=False)
        output = f"{stdout}\n{stderr}"
    filter_note = f" (yt-dlp: {output.strip()[:200]})" if output.strip() else ""

    video_path = _resolve_downloaded_video(downloads_dir, ref.source_id)
    if code != 0:
        if max_duration_sec > 0 and "does not pass filter" in output:
            raise VideoTooLongError(
                f"{ref.source_id} skipped by yt-dlp: duration > {max_duration_sec}s"
            )
        detail = output.strip() or f"exit {code}"
        if _transient_download_failure(output):
            raise ConnectionError(f"media download temporarily unavailable: {detail}")
        raise RuntimeError(f"command failed: {detail}")
    if not video_path.exists():
        # 带时长过滤时，yt-dlp 命中过滤是「正常退出 + 不产出文件」；
        # 这是长合集最常见的落点，直接判 too_long 而不是笼统的下载失败
        if max_duration_sec > 0:
            raise VideoTooLongError(
                f"{ref.source_id} not downloaded: duration > {max_duration_sec}s"
                f"{filter_note}"
            )
        raise RuntimeError(f"download finished but file missing: {video_path}")

    info = _read_info_json(downloads_dir, ref.source_id)
    duration_sec = info.get("duration")
    if (
        max_duration_sec > 0
        and isinstance(duration_sec, (int, float))
        and duration_sec > max_duration_sec
    ):
        _cleanup_downloads(downloads_dir, ref.source_id)
        raise VideoTooLongError(
            f"{ref.source_id} duration {float(duration_sec):.0f}s > {max_duration_sec}s"
        )

    metadata = {
        "source": ref.source,
        "source_id": ref.source_id,
        "url": ref.url,
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "duration": info.get("duration"),
        "webpage_url": info.get("webpage_url") or ref.url,
        "downloaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return DownloadResult(ref=ref, video_path=video_path, metadata=metadata)


def _transient_download_failure(output: str) -> bool:
    text = output.lower()
    return any(marker in text for marker in (
        "connection reset", "connection refused", "connection aborted", "timed out",
        "temporary failure in name resolution", "http error 429", "http error 500",
        "http error 502", "http error 503", "http error 504",
    ))


def _cleanup_downloads(downloads_dir: Path, source_id: str) -> None:
    for old in downloads_dir.glob(f"{source_id}.*"):
        try:
            old.unlink()
        except OSError:
            pass


def _resolve_downloaded_video(downloads_dir: Path, source_id: str) -> Path:
    preferred = downloads_dir / f"{source_id}.mp4"
    if preferred.exists():
        return preferred
    for path in sorted(downloads_dir.glob(f"{source_id}.*")):
        if path.suffix.lower() in {".mp4", ".mkv", ".webm", ".flv"}:
            return path
    return preferred


def _read_info_json(downloads_dir: Path, source_id: str) -> dict[str, Any]:
    candidates = [
        downloads_dir / f"{source_id}.info.json",
        *sorted(downloads_dir.glob(f"{source_id}*.info.json")),
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            return payload
    return {}


def _looks_like_url(value: str) -> bool:
    lowered = value.lower()
    return lowered.startswith("http://") or lowered.startswith("https://")
