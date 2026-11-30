"""Fun-ASR 文件识别：本地持久化云端任务与结果，中断后继续查询。"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from app.config import Config

_BASE = "https://dashscope.aliyuncs.com/api/v1"
_MODEL = "fun-asr"
_PARAMETERS = {"channel_id": [0], "disfluency_removal_enabled": False}

TEXT_FORMAT_VERSION = "sentence_segments_v2"


def format_asr_text(text: str, *, segments: list[dict[str, Any]] | None = None) -> str:
    """优先复用真实句级边界；仅当全部字词标点一致时重排换行。"""
    original = str(text or "").strip()
    sentences = [str(row.get("text") or "") for row in (segments or []) if isinstance(row, dict)]
    joined = "\n".join(sentences).strip()
    if joined and re.sub(r"\s+", "", joined) == re.sub(r"\s+", "", original):
        original = joined
    return re.sub(r"(?<=[。！？!?；;])(?=[^\n])", "\n", original)


class NoSpeechError(ValueError):
    """云端成功处理，但未识别到可用语音。"""


def _request(method: str, url: str, **kwargs: Any) -> requests.Response:
    try:
        response = requests.request(method, url, timeout=(10, 45), **kwargs)
    except requests.Timeout:
        raise requests.Timeout("Fun-ASR 请求超时") from None
    except requests.RequestException:
        raise requests.ConnectionError("Fun-ASR 网络请求失败") from None
    if not response.ok:
        # 不把带签名的文件URL、上传凭据或响应体写入业务日志。
        raise requests.HTTPError(f"Fun-ASR HTTP {response.status_code}", response=response)
    return response


def cache_path(audio_path: Path, config: Config, *, speaker_diarization: bool = False) -> Path:
    digest = hashlib.sha256()
    with audio_path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    key = config.dashscope_api_key or config.tts_api_key or ""
    parameters = {**_PARAMETERS, **({"diarization_enabled": True} if speaker_diarization else {})}
    identity = [_MODEL, parameters, digest.hexdigest(), hashlib.sha256(key.encode()).hexdigest()]
    signature = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return config.gold_story_media_workspace / "metadata" / "fun-asr" / (signature + ".json")


def _save(path: Path, state: dict[str, Any]) -> None:
    temporary = path.with_suffix(".writing")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _result(payload: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    segments = [
        {"start": row["begin_time"] / 1000, "end": row["end_time"] / 1000, "text": row["text"],
         **({"speaker_id": row["speaker_id"]} if type(row.get("speaker_id")) is int and row["speaker_id"] >= 0 else {})}
        for track in payload.get("transcripts", []) for row in track.get("sentences", [])
    ]
    text = "\n".join(str(track.get("text") or "").strip() for track in payload.get("transcripts", [])).strip()
    text = format_asr_text(text, segments=segments)
    if not text:
        raise NoSpeechError("Fun-ASR 未识别到可用语音")
    return {"text": text, "segments": segments, "engine": "aliyun-fun-asr", "model": _MODEL,
            "diagnostics": {"task_id": state.get("task_id"), "usage": state.get("usage"),
                            "properties": payload.get("properties"), "provider": "fun-asr", "text_format": TEXT_FORMAT_VERSION,
                            "speaker_diarization_requested": state.get("speaker_diarization", False),
                            "speaker_ids_available": any("speaker_id" in row for row in segments)}}


def transcribe_audio(audio_path: Path, config: Config, *, speaker_diarization: bool = False) -> dict[str, Any]:
    """只使用阿里云北京地域，不自动回退Whisper；锁在进程退出时自动释放。"""
    import fcntl

    key = config.dashscope_api_key or config.tts_api_key
    if not key:
        raise RuntimeError("Fun-ASR 需要 DASHSCOPE_API_KEY 或 TTS_API_KEY")
    parameters = {**_PARAMETERS, **({"diarization_enabled": True} if speaker_diarization else {})}
    path = cache_path(audio_path, config, speaker_diarization=speaker_diarization)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + config.gold_story_asr_timeout_sec
    with path.with_suffix(".lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Fun-ASR 相同音轨正在处理")
                time.sleep(.2)
        state = json.loads(path.read_text()) if path.exists() else {}
        state["speaker_diarization"] = speaker_diarization
        if state.get("result") is not None:
            return _result(state["result"], state)
        if state.get("status") in {"FAILED", "CANCELED"}:
            if state.get("code") == "ASR_RESPONSE_HAVE_NO_WORDS":
                raise NoSpeechError("Fun-ASR 未识别到可用语音")
            raise RuntimeError("Fun-ASR 任务已失败：" + str(state.get("code") or state["status"]))
        if state.get("status") == "SUBMITTING" and not state.get("task_id"):
            raise RuntimeError("Fun-ASR 上次提交结果未知，需核对云端任务，禁止自动重复付费提交")
        headers = {"Authorization": "Bearer " + key}
        if not state.get("task_id"):
            policy = _request("GET", _BASE + "/uploads", headers=headers,
                              params={"action": "getPolicy", "model": _MODEL}).json()["data"]
            object_key = policy["upload_dir"] + "/" + audio_path.name
            fields = {"OSSAccessKeyId": policy["oss_access_key_id"], "Signature": policy["signature"],
                      "policy": policy["policy"], "x-oss-object-acl": policy["x_oss_object_acl"],
                      "x-oss-forbid-overwrite": policy["x_oss_forbid_overwrite"], "key": object_key,
                      "success_action_status": "200"}
            host = urlparse(policy["upload_host"])
            if host.scheme != "https" or not (host.hostname or "").endswith(".aliyuncs.com"):
                raise RuntimeError("Fun-ASR 返回了非阿里云上传地址")
            with audio_path.open("rb") as handle:
                _request("POST", policy["upload_host"], data=fields,
                         files={"file": (audio_path.name, handle, "audio/wav")})
            state = {"model": _MODEL, "status": "SUBMITTING", "submitted_at": time.time(),
                     "speaker_diarization": speaker_diarization}
            _save(path, state)
            try:
                response = _request("POST", _BASE + "/services/audio/asr/transcription",
                    headers={**headers, "X-DashScope-Async": "enable", "X-DashScope-OssResourceResolve": "enable"},
                    json={"model": _MODEL, "input": {"file_urls": ["oss://" + object_key]}, "parameters": parameters})
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else 0
                if 400 <= status < 500 and status != 408:
                    # 明确拒绝受理，不会生成任务；429可由队列有限重试。
                    _save(path, {})
                raise
            task = response.json()["output"]
            state.update(task_id=task["task_id"], status=task["task_status"])
            _save(path, state)
        while time.monotonic() < deadline:
            response = _request("GET", _BASE + "/tasks/" + state["task_id"], headers=headers).json()
            task = response["output"]
            state.update(status=task["task_status"], usage=response.get("usage"), code=task.get("code"))
            _save(path, state)
            if state["status"] == "SUCCEEDED":
                results = task.get("results") or []
                if len(results) != 1 or results[0].get("subtask_status") != "SUCCEEDED":
                    raise RuntimeError("Fun-ASR 文件子任务失败或结果数量不符")
                url = results[0]["transcription_url"]
                parsed = urlparse(url)
                if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".aliyuncs.com"):
                    raise RuntimeError("Fun-ASR 返回了非阿里云结果地址")
                state["result"] = _request("GET", url).json()
                _save(path, state)
                return _result(state["result"], state)
            if state["status"] in {"FAILED", "CANCELED"}:
                if state.get("code") == "ASR_RESPONSE_HAVE_NO_WORDS":
                    raise NoSpeechError("Fun-ASR 未识别到可用语音")
                raise RuntimeError("Fun-ASR 识别失败：" + str(state.get("code") or state["status"]))
            time.sleep(2)
        raise TimeoutError("Fun-ASR 等待超时，已保存任务ID，下次继续查询")


def cached_speaker_evidence(audio_path: Path, config: Config) -> dict[str, Any] | None:
    """仅读取同一音轨已完成的缓存；不上传、不提交，也不把声线簇当角色真值。"""
    if not audio_path.is_file():
        return None
    for requested in (True, False):
        path = cache_path(audio_path, config, speaker_diarization=requested)
        if not path.is_file():
            continue
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state.get("result"), dict):
            continue
        result = _result(state["result"], {**state, "speaker_diarization": requested})
        if not result["diagnostics"]["speaker_ids_available"]:
            continue
        return {"version": "fun_asr_speaker_hints_v1", "use": "auxiliary_only_not_verified_role_identity",
                "audio_sha256": hashlib.sha256(audio_path.read_bytes()).hexdigest(),
                "task_id": state.get("task_id"), "diarization_requested": requested,
                "segments": result["segments"]}
    return None
