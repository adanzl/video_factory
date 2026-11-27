"""H0b ASR：faster-whisper，读本地 WHISPER_MODEL_DIR。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.config import Config

logger = logging.getLogger(__name__)


class WhisperTranscriptionError(RuntimeError):
    """完整证据留给上游持久化，异常文本只包含简短原因。"""

    def __init__(self, reason: str, result: dict[str, Any]) -> None:
        self.result = result
        super().__init__(reason)


def join_segment_texts(parts: list[str]) -> str:
    """Whisper 分段合并：每段一行，便于阅读与下游 LLM。"""
    lines: list[str] = []
    for raw in parts:
        line = str(raw or "").strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def transcribe_audio(
    audio_path: Path,
    config: Config,
    *,
    prompt: str | None = None,
) -> dict[str, Any]:
    model_path = config.whisper_model_dir / config.gold_story_whisper_model
    if not model_path.is_dir():
        raise RuntimeError(
            f"faster-whisper model not found: {model_path} "
            "(set WHISPER_MODEL_DIR and GOLD_STORY_WHISPER_MODEL)"
        )
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("faster-whisper is not installed") from exc

    model = WhisperModel(
        str(model_path),
        device=config.gold_story_whisper_device,
        compute_type=config.gold_story_whisper_compute_type,
    )
    transcribe_kwargs: dict[str, Any] = {
        "language": "zh",
        "initial_prompt": prompt or None,
        "vad_filter": config.gold_story_whisper_vad_filter,
        "condition_on_previous_text": False,
        # 静音防幻觉依赖词级对齐；关闭升温重试，避免低置信片段越猜越多。
        "word_timestamps": True,
        "hallucination_silence_threshold": 2.0,
        "temperature": 0.0,
        "log_prob_threshold": -1.0,
        "no_speech_threshold": 0.6,
        "compression_ratio_threshold": 2.2,
    }
    if not config.gold_story_whisper_vad_filter:
        logger.warning("gold_story ASR VAD disabled: non-speech/music may still hallucinate")
    segments_iter, info = model.transcribe(str(audio_path), **transcribe_kwargs)
    no_speech_after_vad = (
        config.gold_story_whisper_vad_filter
        and getattr(info, "duration_after_vad", None) == 0
    )
    segment_rows: list[dict[str, Any]] = []
    text_parts: list[str] = []
    # transcribe 返回惰性迭代器；VAD 已确认空结果时，不启动后续解码。
    for segment in (() if no_speech_after_vad else segments_iter):
        segment_rows.append(
            {
                "start": segment.start,
                "end": segment.end,
                "text": segment.text,
                "avg_logprob": segment.avg_logprob,
                "no_speech_prob": segment.no_speech_prob,
                "compression_ratio": segment.compression_ratio,
                "temperature": segment.temperature,
                "words": [
                    {
                        "start": word.start,
                        "end": word.end,
                        "word": word.word,
                        "probability": word.probability,
                    }
                    for word in segment.words or []
                ],
            }
        )
        text_parts.append(segment.text)

    text = join_segment_texts(text_parts)
    # 压缩率阈值在库内只是重试条件，不是最终拒绝条件。联合低置信度拒绝
    # 整稿，不按字词/罕字/重复对白删片段，也不将剩下的片段冒充完整证据。
    unreliable_segments = [
        index
        for index, row in enumerate(segment_rows)
        if row["avg_logprob"] < transcribe_kwargs["log_prob_threshold"]
        and (
            row["compression_ratio"] > transcribe_kwargs["compression_ratio_threshold"]
            or row["no_speech_prob"] > transcribe_kwargs["no_speech_threshold"]
        )
    ]
    result = {
        "text": text,
        "segments": segment_rows,
        "language": getattr(info, "language", None),
        "engine": "faster-whisper",
        "model": config.gold_story_whisper_model,
        "model_path": str(model_path),
        "device": config.gold_story_whisper_device,
        "compute_type": config.gold_story_whisper_compute_type,
        "diagnostics": {
            "audio_path": str(audio_path),
            "duration": getattr(info, "duration", None),
            "duration_after_vad": getattr(info, "duration_after_vad", None),
            "decode_options": transcribe_kwargs,
            "decode_skipped_no_speech": no_speech_after_vad,
            "unreliable_segments": unreliable_segments,
            "warnings": [] if config.gold_story_whisper_vad_filter else ["vad_disabled"],
        },
    }
    if no_speech_after_vad:
        raise WhisperTranscriptionError("faster-whisper detected no speech after VAD", result)
    if not text:
        # VAD 未检出语音/解码为空均是缺证据，不能用整段无 VAD 重试造出对白。
        raise WhisperTranscriptionError("faster-whisper returned empty transcript", result)
    if unreliable_segments:
        raise WhisperTranscriptionError("faster-whisper returned unreliable transcript", result)
    return result
