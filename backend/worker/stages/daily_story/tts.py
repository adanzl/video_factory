"""日常故事（对话）多角色 TTS 阶段。"""
from __future__ import annotations
import logging
import time
from dataclasses import dataclass
from pathlib import Path
import gevent
import gevent.pool
from app.config import get_settings
from app.quality.quality_mgr import apply_quality_checks, check_tts_audio
from app.quality.source_duration import source_audio_min_duration, source_cues_complete
from app.quality.models import QualityReport
from app.repositories import repo_job_log, repo_job, repo_segment
from app.services.tts.audio_analysis import analyze_loudness, analyze_silence, normalize_loudness
from app.services.tts.tts_mgr import tts_mgr, SubtitleCue
from app.services.media.ffmpeg_utils import build_srt_from_cues, concat_clips, generate_silent_mp3, probe_duration, run_ffmpeg
from app.utils.job_info import parse_job_info
from app.services.media.media_mgr import inject_speaking_times_into_motion_prompts
from app.services.tts.audio_timeline import (
    resolve_segment_timeline_durations,
    save_audio_timeline_manifest,
)
from worker.context import JobContext
from worker.stages.base import StageExecutor
from app.repositories.sql_exec import atomic
logger = logging.getLogger(__name__)
DEFAULT_DAILY_SPEAKER_CONFIGS: dict[str, dict] = {
    "昭昭": {
        "voice_id": "cosyvoice-v3.5-flash-leo-f9d115bfdf2346edbeb9d21ecd4f9ce9",
        "speech_rate": 1.15,
    },
    "灿灿": {
        "voice_id": "cosyvoice-v3.5-flash-leo-40c4359c732f4b459a40f3408e1186ed",
        "speech_rate": 1.3,
    },
    "妈妈": {"voice_id": "longwan_v3", "speech_rate": 1.2},
    "爸爸": {
        "voice_id": "cosyvoice-v3.5-flash-dad2-6c9e71c5b4cd4c44838b650d91ba47d4",
        "speech_rate": 1.15,
    },
}
_DEFAULT_SPEAKER_CONFIGS = DEFAULT_DAILY_SPEAKER_CONFIGS
_DEFAULT_PHRASE_GAP_SEC = 0.2
_TTS_MAX_RETRIES = 3
_TTS_RETRY_BASE_DELAY = 2.0

@dataclass(frozen=True)
class _SegResult:
    """单个分镜的合成结果。"""
    seg_index: int
    clip_path: Path
    cues: list[SubtitleCue]
    duration: float
    chars: int

def _tts_with_retry(text: str, *, word_timestamps: bool, rate: float, voice: str):
    """带重试的 TTS 调用，指数退避。"""
    from app.services.tts.tts_ali import _run_tts_task
    last_err: Exception | None = None
    for attempt in range(1, _TTS_MAX_RETRIES + 1):
        try:
            return _run_tts_task(text, word_timestamps=word_timestamps, rate=rate, voice=voice)
        except Exception as exc:
            last_err = exc
            if attempt < _TTS_MAX_RETRIES:
                delay = _TTS_RETRY_BASE_DELAY * 2 ** (attempt - 1)
                logger.warning('tts attempt %d/%d failed (voice=%s): %s — retrying in %.1fs', attempt, _TTS_MAX_RETRIES, voice, exc, delay)
                time.sleep(delay)
            else:
                logger.error('tts all %d attempts failed (voice=%s): %s', _TTS_MAX_RETRIES, voice, exc)
    raise last_err  # type: ignore[arg-type,assignment]

def _synthesize_segment_dialogue(seg: dict, clips_dir: Path, ext: str, speaker_configs: dict[str, dict], phrase_gap_sec: float, *, job_id: int | None=None) -> _SegResult:
    """合成单个分镜的多角色对话，返回结果。可在线程池中并发执行。"""
    from app.services.tts.tts_ali import _run_tts_task
    from app.services.tts.phrase_timing import normalize_word_timestamps
    from app.services.tts.segment_trim import apply_tts_segment_trim
    from app.services.tts.tts_leadin import prepare_lead_in, strip_tts_lead_in
    seg_index = seg['segment_index']
    dialogue = seg.get('dialogue') or []
    if not dialogue:
        seg_clip = clips_dir / f'{seg_index}{ext}'
        seg_clip.write_bytes(b'')
        return _SegResult(seg_index=seg_index, clip_path=seg_clip, cues=[], duration=0.0, chars=0)
    seg_clips: list[Path] = []
    seg_cues: list[SubtitleCue] = []
    gap_clips: list[Path] = []
    total_chars = 0
    for line_idx, line in enumerate(dialogue):
        speaker = line.get('speaker', '')
        text = (line.get('text') or '').strip()
        if not text:
            continue
        config = speaker_configs.get(speaker) or {}
        defaults = _DEFAULT_SPEAKER_CONFIGS.get(speaker) or {}
        voice = config.get('voice_id') or defaults.get('voice_id') or ''
        rate = config.get('speech_rate')
        if rate is None:
            rate = float(defaults.get('speech_rate', 1.0))
        logger.info('tts segment %d line %d speaker=%s voice=%s rate=%.2f text_chars=%d text=%s', seg_index, line_idx, speaker, voice, rate, len(text), text)
        tts_text, lead_in = prepare_lead_in(text, voice=voice)
        result = _tts_with_retry(tts_text, word_timestamps=True, rate=rate, voice=voice)
        wav_clip = clips_dir / f'{seg_index}_{line_idx}.wav'
        wav_clip.write_bytes(result.audio)
        words = normalize_word_timestamps(result.words)
        if lead_in:
            words = strip_tts_lead_in(wav_clip, words, lead_in, rate=rate)
        if words:
            words = apply_tts_segment_trim(wav_clip, words)
        line_clip = clips_dir / f'{seg_index}_{line_idx}.mp3'
        run_ffmpeg(['ffmpeg', '-y', '-hide_banner', '-i', str(wav_clip), '-c:a', 'libmp3lame', '-q:a', '2', str(line_clip)])
        wav_clip.unlink(missing_ok=True)
        line_duration = probe_duration(line_clip)
        seg_cues.append(SubtitleCue(segment_index=seg_index, text=text, duration_sec=line_duration))
        if seg_clips and phrase_gap_sec > 0:
            gap_path = clips_dir / f'{seg_index}_gap_{line_idx}{ext}'
            generate_silent_mp3(gap_path, phrase_gap_sec)
            gap_clips.append(gap_path)
        seg_clips.append(line_clip)
        if result.usage:
            total_chars += int(result.usage.get('characters') or 0)
    if len(seg_cues) > 1 and phrase_gap_sec > 0:
        for cue in seg_cues[:-1]:
            cue.duration_sec += phrase_gap_sec
    seg_clip = clips_dir / f'{seg_index}{ext}'
    interleaved: list[Path] = []
    for i, clip in enumerate(seg_clips):
        if i > 0 and gap_clips:
            interleaved.append(gap_clips[i - 1])
        interleaved.append(clip)
    if len(interleaved) == 1:
        interleaved[0].rename(seg_clip)
    elif interleaved:
        concat_clips(interleaved, seg_clip)
    else:
        seg_clip.write_bytes(b'')
    seg_duration = probe_duration(seg_clip)
    cue_total = sum((c.duration_sec for c in seg_cues))
    if cue_total > 0 and abs(cue_total - seg_duration) > 0.01:
        scale = seg_duration / cue_total
        for cue in seg_cues:
            cue.duration_sec *= scale
        logger.debug('tts segment %d cue scale=%.6f (sum=%.3f -> actual=%.3f)', seg_index, scale, cue_total, seg_duration)
    logger.info('tts segment %d done duration=%.2fs cues=%d', seg_index, seg_duration, len(seg_cues))
    return _SegResult(seg_index=seg_index, clip_path=seg_clip, cues=seg_cues, duration=seg_duration, chars=total_chars)

class DailyTtsStage(StageExecutor):
    """日常对话多角色 TTS。

    每个 segment 的 dialogue 数组含 speaker/text，按角色分别合成后拼接。
    """
    name = 'tts'
    _job_id: int | None = None

    def run(self, ctx: JobContext) -> None:
        settings = get_settings()
        if ctx.fill_missing:
            from app.services.job.job_fill import clear_downstream_media, skip_complete_tts, take_script_rebuilt
            if take_script_rebuilt(ctx):
                clear_downstream_media(ctx.media_dir)
            else:
                with atomic():
                    kept_job = repo_job.get_job(ctx.job['id'])
                    kept_segments = repo_segment.list_segments(ctx.job['id'])
                # Recheck source cues and quality while reusing the existing clips.
                if source_audio_min_duration(kept_job, kept_segments) is None and skip_complete_tts(ctx, self.name):
                    return
        with atomic():
            job = repo_job.get_job(ctx.job['id'])
            segments = repo_segment.list_segments(ctx.job['id'])
        info = parse_job_info(job.get('info'))
        raw_configs = ctx.tts_speaker_configs or info.get('tts', {}).get('speaker_configs') or _DEFAULT_SPEAKER_CONFIGS
        phrase_gap_sec = raw_configs.get('phrase_gap_sec', _DEFAULT_PHRASE_GAP_SEC)
        speaker_configs = {k: v for k, v in raw_configs.items() if k != 'phrase_gap_sec'}
        persist_configs = {**speaker_configs, 'phrase_gap_sec': phrase_gap_sec}
        self._persist_speaker_configs(job['id'], persist_configs)
        self._job_id = ctx.job['id']
        result = self._synthesize_multi_speaker(segments, ctx.media_dir / 'audio', speaker_configs, phrase_gap_sec, reuse_existing=ctx.fill_missing)  # type: ignore[arg-type,assignment]
        if ctx.fill_missing:
            ctx.note_filled()
        normalize_loudness(result['audio_path'], target_lufs=settings.audio_target_lufs, true_peak=settings.audio_true_peak)
        final_duration = probe_duration(result['audio_path'])
        cue_total = sum((c.duration_sec for c in result['subtitle_cues']))
        if cue_total > 0 and abs(cue_total - final_duration) > 0.01:
            scale = final_duration / cue_total
            for cue in result['subtitle_cues']:
                cue.duration_sec *= scale
            logger.info('tts post-norm cue scale=%.6f (%.3fs -> %.3fs)', scale, cue_total, final_duration)
            result['subtitle_path'].write_text(build_srt_from_cues(result['subtitle_cues']), encoding='utf-8')
        result['duration_sec'] = final_duration
        loudness = analyze_loudness(result['audio_path'])
        silence = analyze_silence(result['audio_path'], noise_db=settings.audio_silence_noise_db)
        audio_dir = ctx.media_dir / 'audio'
        timeline_durations = resolve_segment_timeline_durations(
            audio_dir=audio_dir,
            narration_path=result['audio_path'],
            segments=segments,
            segment_durations=result['segment_durations'],
        )
        save_audio_timeline_manifest(
            audio_dir,
            segments,
            timeline_durations,
            result['audio_path'],
        )
        script = dict(job.get('script_json') or {})
        script_segments = script.get('segments')
        if isinstance(script_segments, list):
            script['segments'] = [dict(s) if isinstance(s, dict) else s for s in script_segments]
        else:
            script['segments'] = []
        n_motion = inject_speaking_times_into_motion_prompts(
            segments,
            result['subtitle_cues'],
            script_segments=script['segments'],
        )
        min_audio_duration = source_audio_min_duration(job, segments)
        quality_segments = [{**seg, 'duration_sec': duration} for seg, duration in zip(segments, timeline_durations, strict=True)]
        tts_report = check_tts_audio(result['audio_path'], sum(timeline_durations), subtitle_cues=result['subtitle_cues'], segments=quality_segments, loudness=loudness, silence=silence, min_duration_sec=min_audio_duration)
        if min_audio_duration is not None and not source_cues_complete(segments, result['subtitle_cues']):
            tts_report = QualityReport(level='major', step='tts', fail_stage='tts', details={'reason': 'source dialogue subtitle cues incomplete'})
        with atomic():
            for seg, duration in zip(segments, timeline_durations, strict=True):
                patch: dict = {'duration_sec': duration}
                if seg.get('motion_prompt'):
                    patch['motion_prompt'] = seg['motion_prompt']
                repo_segment.update_segment(seg['id'], **patch)
                seg['duration_sec'] = duration
            job_updates: dict = {
                'audio_path': str(result['audio_path'].resolve()),
                'subtitle_path': str(result['subtitle_path'].resolve()),
                'tts_usage_json': result.get('usage_summary'),
                'audio_version': (job.get('audio_version') or 0) + 1,
            }
            if n_motion:
                job_updates['script_json'] = script
            repo_job.update_job(ctx.job['id'], **job_updates)
            repo_job_log.append_log(
                ctx.job['id'],
                self.name,
                f"audio {sum(timeline_durations):.1f}s, segments={len(timeline_durations)}, "
                f"cues={len(result['subtitle_cues'])}, motion_timing={n_motion}, "
                f"lufs={loudness.integrated_lufs}, max_silence={silence.max_gap_sec:.2f}s",
            )
            apply_quality_checks(ctx.job['id'], self.name, {'tts': tts_report}, existing_report=job.get('quality_report'))

    def _persist_speaker_configs(self, job_id: int, configs: dict) -> None:
        with atomic():
            job = repo_job.get_job(job_id)
            info = parse_job_info(job.get('info'))
            info.setdefault('tts', {})['speaker_configs'] = configs
            repo_job.update_job(job_id, info=info)

    def _synthesize_multi_speaker(self, segments: list[dict], output_dir: Path, speaker_configs: dict[str, dict], phrase_gap_sec: float=_DEFAULT_PHRASE_GAP_SEC, *, reuse_existing: bool=False) -> dict:
        """按角色分别合成每个分镜的对话，分镜间并发，然后拼接。"""
        from app.services.tts.tts_ali import _audio_extension
        output_dir.mkdir(parents=True, exist_ok=True)
        clips_dir = output_dir / 'clips'
        clips_dir.mkdir(parents=True, exist_ok=True)
        ext = _audio_extension()
        has_dialogue = any((seg.get('dialogue') for seg in segments))
        if not has_dialogue:
            return self._fallback_single_voice(segments[0], segments, output_dir, speaker_configs)
        settings = get_settings()
        max_workers = min(len(segments), max(1, settings.tts_max_workers))
        logger.info('tts start: segments=%d phrase_gap=%.2fs speakers=%s max_workers=%d', len(segments), phrase_gap_sec, list(speaker_configs.keys()), max_workers)

        existing_cues: list[SubtitleCue] = []
        if reuse_existing:
            cues_path = tts_mgr.subtitle_cues_path_for(output_dir)
            if cues_path.is_file():
                existing_cues = tts_mgr.load_subtitle_cues(cues_path)

        def _run_seg(seg: dict) -> _SegResult:
            if reuse_existing:
                from app.services.job.job_fill import audio_clip_file
                from app.services.media.ffmpeg_utils import probe_duration
                kept = audio_clip_file(output_dir, int(seg['segment_index']))
                if kept is not None:
                    duration = probe_duration(kept)
                    index = int(seg['segment_index'])
                    cues = [cue for cue in existing_cues if cue.segment_index == index]
                    if not cues:
                        text = str(seg.get('text') or '').strip()
                        cues = [SubtitleCue(segment_index=index, text=text, duration_sec=duration)]
                    logger.info('tts segment %s clip already exists, skipping', index)
                    return _SegResult(seg_index=index, clip_path=kept, cues=cues, duration=duration, chars=0)
            return _synthesize_segment_dialogue(seg, clips_dir, ext, speaker_configs, phrase_gap_sec, job_id=self._job_id)
        seg_results: list[_SegResult] = []
        pool = gevent.pool.Pool(size=max_workers)
        green_lets = [pool.spawn(_run_seg, seg) for seg in segments]
        gevent.joinall(green_lets, raise_error=True)
        seg_results = [g.value for g in green_lets]  # type: ignore[arg-type,assignment]
        seg_results.sort(key=lambda r: r.seg_index)
        clip_paths = [r.clip_path for r in seg_results]
        all_subtitle_cues: list[SubtitleCue] = []
        segment_durations: list[float] = []
        total_chars = 0
        for r in seg_results:
            all_subtitle_cues.extend(r.cues)
            segment_durations.append(r.duration)
            total_chars += r.chars
        audio_path = output_dir / f'narration{ext}'
        if phrase_gap_sec > 0 and len(clip_paths) > 1:
            final_clips: list[Path] = []
            for i, clip in enumerate(clip_paths):
                if i > 0:
                    gap_path = clips_dir / f'seg_gap_{i}{ext}'
                    generate_silent_mp3(gap_path, phrase_gap_sec)
                    final_clips.append(gap_path)
                final_clips.append(clip)
            for seg_result in seg_results[:-1]:
                if seg_result.cues:
                    seg_result.cues[-1].duration_sec += phrase_gap_sec
            for i in range(len(seg_results) - 1):
                segment_durations[i] += phrase_gap_sec
            concat_clips(final_clips, audio_path)
        else:
            concat_clips(clip_paths, audio_path)
        total_duration = probe_duration(audio_path)
        cue_total = sum((c.duration_sec for c in all_subtitle_cues))
        if cue_total > 0 and abs(cue_total - total_duration) > 0.01:
            scale = total_duration / cue_total
            for cue in all_subtitle_cues:
                cue.duration_sec *= scale
            logger.info('tts final cue scale=%.6f (%.3fs -> %.3fs)', scale, cue_total, total_duration)
        cues_path = tts_mgr.subtitle_cues_path_for(output_dir)
        tts_mgr.save_subtitle_cues(cues_path, all_subtitle_cues)
        subtitle_path = output_dir / 'subtitles.srt'
        subtitle_path.write_text(build_srt_from_cues(all_subtitle_cues), encoding='utf-8')
        logger.info('daily tts done duration=%.2fs cues=%s billing_chars=%s', total_duration, len(all_subtitle_cues), total_chars)
        return {'audio_path': audio_path, 'subtitle_path': subtitle_path, 'subtitle_cues_path': cues_path, 'duration_sec': total_duration, 'segment_durations': segment_durations, 'subtitle_cues': all_subtitle_cues, 'usage_summary': {'total_characters': total_chars}}

    def _fallback_single_voice(self, first_seg: dict, all_segments: list[dict], output_dir: Path, speaker_configs: dict) -> dict:
        """回退到单角色合成（使用灿灿的声音）。"""
        from app.services.tts.tts_ali import AliTTSClient
        can_config = speaker_configs.get('灿灿', _DEFAULT_SPEAKER_CONFIGS['灿灿'])
        client = AliTTSClient()
        narration = ''
        result = client.synthesize(narration, all_segments, output_dir, voice=can_config.get('voice_id'), speech_rate=can_config.get('speech_rate'))
        return {'audio_path': result.audio_path, 'subtitle_path': result.subtitle_path, 'subtitle_cues_path': result.subtitle_cues_path, 'duration_sec': result.duration_sec, 'segment_durations': result.segment_durations, 'subtitle_cues': result.subtitle_cues, 'usage_summary': result.usage_summary()}
