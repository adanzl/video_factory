"""Job 业务管理：CRUD、状态流转、stage 动作提交。"""
from __future__ import annotations
import logging
import json
import re
import shutil
import threading
import time
from contextvars import ContextVar
from functools import wraps
from collections.abc import Callable
from pathlib import Path
from app.exceptions import is_expected_job_failure
from app.utils.job_cancel import JobCancelledError, job_cancel
from app.services.job.job_reset import prepare_rerun as prepare_rerun_artifacts
from app.repositories import repo_job_log, repo_job, repo_segment
from app.utils.async_util import run_in_background
from app.utils.job_info import default_orientation_for_pipeline, job_abort_hold, merge_job_info, merge_job_script_params, orientation_for_resolve, resolve_image_provider, resolve_include_sd15_prompt
from app.repositories.sql_exec import atomic
from app.repositories import sql_exec
from app.utils.job_info import parse_job_info
logger = logging.getLogger(__name__)
_API_UPDATABLE = frozenset({'title', 'skip_publish', 'publish', 'status', 'stage'})
_VALID_STATUSES = frozenset({'pending', 'running', 'done', 'failed'})
_queue_job: ContextVar[int | None] = ContextVar('pipeline_queue_job', default=None)
_queue_resume: ContextVar[bool] = ContextVar('pipeline_queue_resume', default=False)
_QUEUE_STAGES = {
    'run_script': 'script', 'run_intro': 'intro', 'run_tts': 'tts',
    'run_segment_all': 'segment', 'run_segment_images': 'segment',
    'run_segment_clips': 'segment', 'run_merge': 'merge', 'run_prepare': 'prepare',
    'continue_job': None, 'resume_job': None,
}
# 成片队列同时执行的任务数。单阶段操作占着锁或 status=running 时同样占槽。
PIPELINE_QUEUE_SLOTS = 2


def _queue_full_pipeline(method: Callable[..., dict]) -> Callable[..., dict]:
    """保存完整的全流程请求；出队后用原参数同步执行，避免只排 HTTP 请求。"""
    @wraps(method)
    def wrapped(self, job_id: int, **kwargs) -> dict:
        if _queue_job.get() != job_id:
            if kwargs.get('to_end') and kwargs.get('fill'):
                raise ValueError('to_end 与 fill 不能同时使用')
            resume = method.__name__ in {'continue_job', 'resume_job'}
            should_queue = bool(kwargs.get('to_end')) or bool(kwargs.get('fill')) or (
                resume and not kwargs.get('sync', method.__name__ == 'continue_job')
            )
            if should_queue:
                return self.enqueue_pipeline(job_id, method.__name__, kwargs)
            if self.get_job(job_id).get('status') == 'queued':
                raise JobBusyError(f'job {job_id} is queued')
        return method(self, job_id, **kwargs)
    return wrapped

def _pending_chat_info(job: dict) -> str | None:
    """chat 任务回 pending 时保留矛盾类型，不留 SUCCESS。"""
    from app.services.daily_story.story_types import job_chat_type_info
    return job_chat_type_info(job, success=False)

def _script_action_detail(*, job: dict, to_end: bool, title: str | None, segment_target_sec: float | None, max_title_length: int | None, estimated_duration_min: float | None, narration_target_words: int | None, speech_chars_per_sec: float | None, skip_title_optimize: bool, generate_image_prompts: bool, supplementary_info: str | None, video_timeline: str | None, orientation: str | None, content_style: str | None) -> str:
    from app.utils.job_info import content_style_from_job, orientation_for_resolve
    effective_title = (title or job.get('title') or '').strip()
    parts = [f'to_end={to_end}', f'title={effective_title!r}']
    if segment_target_sec is not None:
        parts.append(f'segment_target_sec={segment_target_sec}')
    if max_title_length is not None:
        parts.append(f'max_title_length={max_title_length}')
    if estimated_duration_min is not None:
        parts.append(f'estimated_duration_min={estimated_duration_min}')
    if narration_target_words is not None:
        parts.append(f'narration_target_words={narration_target_words}')
    if speech_chars_per_sec is not None:
        parts.append(f'speech_chars_per_sec={speech_chars_per_sec}')
    if skip_title_optimize:
        parts.append('skip_title_optimize=True')
    if generate_image_prompts:
        parts.append('generate_image_prompts=True')
        provider = resolve_image_provider(job)
        parts.append(f'image_provider={provider}')
        parts.append(f'include_sd15_prompt={resolve_include_sd15_prompt(job)}')
    orient = orientation or orientation_for_resolve(job) or 'portrait'
    style = content_style or content_style_from_job(job)
    parts.append(f'orientation={orient}')
    parts.append(f'content_style={style}')
    extra = (supplementary_info or '').strip()
    if extra:
        parts.append(f'supplementary_info=[{len(extra)}]')
    timeline = (video_timeline or '').strip()
    if timeline:
        parts.append(f'video_timeline=[{len(timeline)}]')
    return ', '.join(parts)

def _image_prompts_action_detail(job: dict, *, segment_indices: list[int] | None=None) -> str:
    script = job.get('script_json') or {}
    segments = script.get('segments') or []
    provider = resolve_image_provider(job)
    scope = f'segment_indices={segment_indices}' if segment_indices else f'segments={len(segments)}'
    return f'{scope}, image_provider={provider}, include_sd15_prompt={resolve_include_sd15_prompt(job)}'


def _load_script_meta(job_id: int) -> tuple[dict, dict]:
    """读 job 与 script_json（校验），返回 (job, script 浅拷贝)。"""
    with atomic():
        job = repo_job.get_job(job_id)
        script = job.get('script_json')
        if not isinstance(script, dict):
            raise ValueError('script not ready')
        return job, dict(script)


def _persist_script(job_id: int, script: dict, *, log_msg: str, title: str | None=None) -> dict:
    """写回 script_json（可选同步 job.title）并追加脚本阶段日志。"""
    with atomic():
        kwargs: dict = {'script_json': script}
        if title is not None:
            kwargs['title'] = title
        job = repo_job.update_job(job_id, **kwargs)
        repo_job_log.append_log(job_id, 'script', log_msg)
        return job


def _optimize_daily_story_title(draft: str, story_content: dict, *, max_len: int, avoid_titles: list[str] | None=None) -> str:
    """chat 流水线标题优化：多候选生成 → 钩子分选择 → 退化保护 + 长度硬截断。

    avoid_titles：已用过的标题，让模型换角度写、选择时降权，避免手动重跑时每次输出同一个。
    """
    from app.services.llm.llm_mgr import llm_mgr
    from app.services.script.optimize_title import (
        build_chat_title_prompts,
        ensure_chat_title_candidates,
        extract_core_anchor_words,
        extract_hard_anchor_words,
        extract_theme_action_phrase,
        maybe_keep_cover_draft,
        parse_chat_title_candidates_payload,
        pick_best_chat_title,
        polish_chat_title,
    )
    kept = maybe_keep_cover_draft(
        draft, story_content, max_len=max_len, avoid_titles=avoid_titles,
    )
    if kept:
        return kept
    prompts = build_chat_title_prompts(draft, story_content, max_title_length=max_len, avoid_titles=avoid_titles)
    client = llm_mgr._get_client()
    raw, _ = client._chat_json(prompts['system'], prompts['user'], thinking_enabled=False, temperature=1.0)  # type: ignore[attr-defined]
    candidates = parse_chat_title_candidates_payload(raw, max_title_len=max_len)
    anchors = extract_hard_anchor_words(draft, story_content)
    soft_anchors = [
        w for w in extract_core_anchor_words(draft, story_content) if w not in anchors
    ]
    phrase = extract_theme_action_phrase(draft, story_content)
    # 主题短语并入锚词池（只作加分，不再要求标题必须含）
    if phrase and phrase not in anchors:
        anchors = [phrase, *anchors]
    candidates = ensure_chat_title_candidates(
        candidates,
        fetch_candidates=lambda: parse_chat_title_candidates_payload(
            client._chat_json(prompts['system'], prompts['user'], thinking_enabled=False, temperature=1.0)[0],  # type: ignore[attr-defined]
            max_title_len=max_len,
        ),
        story_content=story_content,
    )
    final_title = pick_best_chat_title(
        draft, candidates,
        max_len=max_len, avoid_titles=avoid_titles, anchor_words=anchors,
        soft_anchor_words=soft_anchors,
        story_type=story_content.get('story_type'),
        story_content=story_content,
    )
    return polish_chat_title(
        final_title,
        draft,
        story_content,
        max_len=max_len,
        fetch_json=lambda p: client._chat_json(  # type: ignore[attr-defined]
            p['system'], p['user'], thinking_enabled=False, temperature=0.3
        )[0],
        check_json=lambda p: client._chat_json(  # type: ignore[attr-defined]
            p['system'], p['user'], thinking_enabled=False, temperature=0.3
        )[0],
    )


def _optimize_standard_title(draft: str, narration: str, *, max_len: int) -> str:
    """standard 流水线标题优化：走 llm_mgr + 退化保护 + 长度硬截断。"""
    from app.services.llm.llm_mgr import llm_mgr
    from app.utils.title_text import select_optimized_title
    optimized = llm_mgr.optimize_script_title(draft, narration, max_title_length=max_len)
    return select_optimized_title(draft, optimized, max_len=max_len)


class JobBusyError(Exception):
    """Job 正在执行，拒绝并发动作。"""

class JobMgr:
    """Job 管理器。"""

    def __init__(self) -> None:
        self._locks: dict[int, threading.Lock] = {}
        self._lock_guard = threading.Lock()
        self._queue_draining = False
        self._queue_guard = threading.Lock()

    def enqueue_pipeline(self, job_id: int, method: str, kwargs: dict) -> dict:
        if method not in _QUEUE_STAGES:
            raise ValueError('unsupported queued action')
        # JSON 往返冻结参数，后续页面修改不能改变已提交的请求。
        request = json.loads(json.dumps({
            'method': method, 'kwargs': kwargs, 'enqueued_at': time.time_ns(),
        }, ensure_ascii=False))
        lock = self._job_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError(f'job {job_id} is running')
        try:
            with atomic():
                job = repo_job.get_job(job_id)
                if job['status'] in {'running', 'queued'}:
                    raise JobBusyError(f'job {job_id} is {job["status"]}')
                explicit_resume = method == 'resume_job' and kwargs.get('resume_after_abort') is True
                if method in {'continue_job', 'resume_job'} and job_abort_hold(job) and not explicit_resume:
                    return job
                from app.core.pipelines import stages_for
                stage = _QUEUE_STAGES[method] or job['stage']
                if stage not in stages_for(job) or stage == 'done':
                    raise ValueError(f'invalid queued stage: {stage}')
                job_cancel.clear(job_id)
                job = repo_job.update_job(
                    job_id, status='queued', fail_stage=None, error_message=_pending_chat_info(job),
                    info=merge_job_info(job.get('info'), pipeline_queue=request, abort_hold=None),
                )
                repo_job_log.append_log(job_id, 'api', '已加入成片队列，等待执行')
        finally:
            lock.release()
        self.start_pipeline_queue()
        return job

    def start_pipeline_queue(self) -> None:
        """单 gevent 进程里一个调度循环，最多同时跑 PIPELINE_QUEUE_SLOTS 条流水线。"""
        # start_pipeline_queue may be called concurrently by API requests and startup recovery.
        # Serialize the check-and-set so only one drain loop can own the queue.
        with self._queue_guard:
            if self._queue_draining:
                return
            self._queue_draining = True
        try:
            run_in_background(self._drain_pipeline_queue)
        except Exception:
            with self._queue_guard:
                self._queue_draining = False
            raise

    def _occupied_pipeline_ids(self, inflight: set[int]) -> set[int]:
        """正在执行的任务：running、持锁的单阶段，以及本轮已领出但尚未落 running 的 id。"""
        with atomic():
            rows = sql_exec.fetchall(
                "SELECT id FROM video_job WHERE status = 'running'"
            )
        running = {int(row['id']) for row in rows}
        locked = {job_id for job_id, lock in self._locks.items() if lock.locked()}
        return running | locked | inflight

    def _execute_queued_job(self, job_id: int) -> None:
        """在独立 app context 里执行一条已入队流水线，避免和调度循环共用 session。"""
        from app.repositories.database import get_app

        with get_app().app_context():
            job = self.get_job(job_id)
            if job['status'] != 'queued':
                return
            request = parse_job_info(job.get('info')).get('pipeline_queue') or {}
            token = _queue_job.set(job_id)
            resume_token = _queue_resume.set(bool(request.get('resume')))
            try:
                if job_abort_hold(job):
                    self.abort_job(job_id)
                    return
                method = request.get('method')
                if method not in _QUEUE_STAGES:
                    raise ValueError('invalid queued action')
                kwargs = dict(request.get('kwargs') or {})
                if request.get('resume') and _QUEUE_STAGES[method] != job['stage']:
                    self.continue_job(job_id, sync=True)
                else:
                    if method in {'continue_job', 'resume_job'}:
                        kwargs['sync'] = True
                        kwargs.pop('allow_running', None)
                    getattr(self, method)(job_id, **kwargs)
            except Exception as exc:
                logger.error('queued job %s failed: %s', job_id, exc)
                self.mark_failed(job_id, job.get('stage') or 'script', str(exc))
            finally:
                _queue_resume.reset(resume_token)
                _queue_job.reset(token)
                try:
                    with atomic():
                        current = repo_job.get_job(job_id)
                        repo_job.update_job(job_id, info=merge_job_info(
                            current.get('info'), pipeline_queue=None,
                        ))
                except KeyError:
                    pass

    def _drain_pipeline_queue(self) -> None:
        from app.repositories.database import get_app
        from gevent import sleep, spawn

        inflight: dict[int, object] = {}
        try:
            with get_app().app_context():
                while True:
                    for job_id, greenlet in list(inflight.items()):
                        if getattr(greenlet, 'dead', False):
                            inflight.pop(job_id, None)
                    with atomic():
                        rows = sql_exec.fetchall(
                            "SELECT id FROM video_job WHERE status = 'queued' "
                            "ORDER BY json_extract(info, '$.pipeline_queue.enqueued_at'), id "
                            "LIMIT 50"
                        )
                    if not rows and not inflight:
                        return
                    occupied = self._occupied_pipeline_ids(set(inflight))
                    free = PIPELINE_QUEUE_SLOTS - len(occupied)
                    started = False
                    if free > 0:
                        for row in rows:
                            if free <= 0:
                                break
                            job_id = int(row['id'])
                            if job_id in occupied:
                                continue
                            inflight[job_id] = spawn(self._execute_queued_job, job_id)
                            occupied.add(job_id)
                            free -= 1
                            started = True
                    # 槽满或这一轮没有可领的任务时让出，等正在跑的流水线结束。
                    sleep(0 if started else 0.2)
        finally:
            with self._queue_guard:
                self._queue_draining = False

    def recover_pipeline_queue(self) -> None:
        """仅启动时调用：恢复持久化请求，运行中断的任务从当前阶段继续。"""
        with atomic():
            rows = sql_exec.fetchall(
                "SELECT id FROM video_job WHERE status IN ('queued', 'running', 'pending') "
                "AND json_extract(info, '$.pipeline_queue') IS NOT NULL"
            )
            for row in rows:
                job_id = int(row['id'])
                job = repo_job.get_job(job_id)
                if job.get('status') == 'running' and self.is_worker_active(job_id):
                    logger.info('recovery skipped active job %s: worker lock is held', job_id)
                    continue
                request = parse_job_info(job.get('info'))['pipeline_queue']
                completed = request.get('started') and job['stage'] in {'publish', 'done'}
                if job_abort_hold(job) or completed:
                    repo_job.update_job(job['id'], status='pending' if job_abort_hold(job) else job['status'], info=merge_job_info(
                        job.get('info'), pipeline_queue=None,
                    ))
                    continue
                if job['status'] == 'running' or request.get('started'):
                    request['resume'] = True
                repo_job.update_job(job['id'], status='queued', info=merge_job_info(
                    job.get('info'), pipeline_queue=request,
                ))
        if rows:
            self.start_pipeline_queue()

    def _job_lock(self, job_id: int) -> threading.Lock:
        with self._lock_guard:
            lock = self._locks.get(job_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[job_id] = lock
            return lock

    def is_worker_active(self, job_id: int) -> bool:
        """后台 worker 是否仍持锁（含中止后等待当前步骤结束）。"""
        lock = self._job_lock(job_id)
        if lock.acquire(blocking=False):
            lock.release()
            return False
        return True

    def _persist_abort_hold(self, job_id: int, *, hold: bool) -> None:
        with atomic():
            job = repo_job.get_job(job_id)
            repo_job.update_job(
                job_id,
                info=merge_job_info(job.get("info"), abort_hold=True if hold else None),
                fetch=False,
            )

    def list_jobs(self, *, condition: dict | None=None, limit: int=50, offset: int=0) -> dict:
        """返回 {items: [...], total: N}。"""
        from app.services.daily_story.story_types.model import job_list_info_message

        with atomic():
            items = repo_job.list_jobs(condition=condition, limit=limit, offset=offset)
            total = repo_job.count_jobs(condition=condition)
            for item in items:
                item['info_message'] = job_list_info_message(item)
            return {'items': items, 'total': total}

    def get_job(self, job_id: int) -> dict:
        with atomic():
            job = repo_job.get_job(job_id)
        audio_path = job.get('audio_path')
        if audio_path:
            clips_dir = Path(audio_path).parent / 'clips'
            if clips_dir.is_dir():
                clips = sorted((p.name for p in clips_dir.glob('*.mp3') if re.fullmatch('\\d+', p.stem)))
                job['tts_clips'] = [str(clips_dir / name) for name in clips]
            else:
                job['tts_clips'] = []
        else:
            job['tts_clips'] = []
        job['worker_busy'] = self.is_worker_active(job_id)
        return job

    def get_segments(self, job_id: int) -> list[dict]:
        from pathlib import Path
        from app.services.tts.tts_mgr import tts_mgr
        from app.utils.media import resolve_segment_duration_sec, script_segment_duration_sec
        with atomic():
            job = repo_job.get_job(job_id)
            segments = repo_segment.list_segments(job_id)
        script = job.get('script_json') or {}
        script_by_index: dict[int, dict] = {}
        for item in script.get('segments') or []:
            if isinstance(item, dict) and item.get('segment_index') is not None:
                script_by_index[int(item['segment_index'])] = item
        tts_by_index: dict[int, float] = {}
        audio_path = job.get('audio_path')
        if audio_path:
            cues_path = tts_mgr.subtitle_cues_path_for(Path(audio_path).parent)
            if cues_path.is_file():
                tts_by_index = tts_mgr.segment_durations_from_cues(tts_mgr.load_subtitle_cues(cues_path))
        for segment in segments:
            index = int(segment['segment_index'])
            script_seg = script_by_index.get(index)
            script_dur = script_segment_duration_sec(script_seg)
            if script_dur is not None:
                segment['script_duration_sec'] = script_dur
            tts_dur = tts_by_index.get(index)
            if tts_dur is not None:
                segment['tts_duration_sec'] = tts_dur
            db_dur = segment.get('duration_sec')
            if db_dur is not None and float(db_dur) > 0:
                continue
            if tts_dur is not None:
                segment['duration_sec'] = tts_dur
                continue
            resolved = resolve_segment_duration_sec(segment, script_seg=script_seg)
            if resolved is not None:
                segment['duration_sec'] = resolved
        return segments

    def update_segment_text(self, job_id: int, segment_index: int, text: str) -> dict:
        """修改分镜文案，同步更新 video_segment 表与 script_json。"""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError('text is empty')
        with atomic():
            job = repo_job.get_job(job_id)
            segments = repo_segment.list_segments(job_id)
            target = next((s for s in segments if int(s['segment_index']) == segment_index), None)
            if target is None:
                raise KeyError(f'segment {segment_index} not found')
            repo_segment.update_segment(int(target['id']), text=cleaned)
            script = dict(job.get('script_json') or {})
            script_segments = list(script.get('segments') or [])
            narration_parts: list[str] = []
            found = False
            for i, seg in enumerate(script_segments):
                if int(seg.get('segment_index', 0)) == segment_index:
                    seg = dict(seg)
                    seg['text'] = cleaned
                    script_segments[i] = seg
                    found = True
                narration_parts.append(str(seg.get('text') or ''))
            if not found:
                raise KeyError(f'segment {segment_index} not found in script_json')
            script['segments'] = script_segments
            script['narration'] = ''.join(narration_parts)
            script['word_count'] = sum((len(p) for p in narration_parts))
            repo_job.update_job(job_id, script_json=script)
            repo_job_log.append_log(job_id, 'segment', f'segment #{segment_index} text updated ({len(cleaned)} chars)')
            return repo_job.get_job(job_id)

    def update_segment_info(self, job_id: int, segment_index: int, *, video_provider: str | None, clear_video_provider: bool=False) -> dict:
        """更新分镜 info（当前仅 video_provider）；同步 script_json.segments[].info。

        取消时写入空串 ``video_provider=""``（保留键），以便后续
        ``apply_keyframe_video_providers`` 不把特写再次刷成 I2V。
        """
        from app.utils.job_info import merge_job_info, normalize_video_provider, parse_job_info
        if clear_video_provider:
            # 空串 = 显式取消（回落任务默认）；勿 pop 键
            provider_value: str | None = ''
        else:
            provider_value = normalize_video_provider(video_provider)
            if provider_value is None:
                raise ValueError('video_provider must be ffmpeg, wan_i2v, or agnes_i2v')
        with atomic():
            job = repo_job.get_job(job_id)
            segments = repo_segment.list_segments(job_id)
            target = next((s for s in segments if int(s['segment_index']) == segment_index), None)
            if target is None:
                raise KeyError(f'segment {segment_index} not found')
            if clear_video_provider:
                info = parse_job_info(target.get('info'))
                info['video_provider'] = ''
            else:
                info = merge_job_info(target.get('info'), video_provider=provider_value)
            repo_segment.update_segment(int(target['id']), info=info or None)
            script = dict(job.get('script_json') or {})
            script_segments = list(script.get('segments') or [])
            found = False
            for i, seg in enumerate(script_segments):
                if int(seg.get('segment_index', 0)) != segment_index:
                    continue
                seg = dict(seg)
                if clear_video_provider:
                    seg_info = parse_job_info(seg.get('info'))
                    seg_info['video_provider'] = ''
                else:
                    seg_info = merge_job_info(seg.get('info'), video_provider=provider_value)
                if seg_info:
                    seg['info'] = seg_info
                else:
                    seg.pop('info', None)
                script_segments[i] = seg
                found = True
                break
            if found:
                script['segments'] = script_segments
                repo_job.update_job(job_id, script_json=script)
            label = 'cleared' if clear_video_provider else provider_value
            repo_job_log.append_log(job_id, 'segment', f'segment #{segment_index} info.video_provider={label!r}')
            return repo_job.get_job(job_id)

    def get_logs(self, job_id: int) -> list[dict]:
        with atomic():
            repo_job.get_job(job_id)
            return repo_job_log.list_logs(job_id)

    def clear_logs(self, job_id: int) -> dict:
        with atomic():
            count = repo_job_log.delete_logs(job_id)
        return {'id': job_id, 'cleared': True, 'deleted_count': count}

    def create_from_title(self, title: str, *, skip_publish: bool=True) -> dict:
        cleaned = title.strip()
        if not cleaned:
            raise ValueError('title is empty')
        with atomic():
            job = repo_job.create_job(cleaned, skip_publish=skip_publish, stage='script', status='pending', pipeline='standard', info=merge_job_info(None, orientation=default_orientation_for_pipeline('standard')))
            repo_job_log.append_log(job['id'], 'title', f'created job: {cleaned}')
            return job

    def update_job_info(self, job_id: int, *, orientation: str | None=None, content_style: str | None=None, intro_category: str | None=None, image_provider: str | None=None, video_provider: str | None=None) -> dict:
        from app.utils.job_info import normalize_content_style, normalize_image_provider, normalize_intro_category, normalize_orientation, normalize_video_provider
        patch: dict[str, str] = {}
        if orientation is not None:
            normalized = normalize_orientation(orientation)
            if normalized not in {'portrait', 'landscape'}:
                raise ValueError('orientation must be portrait or landscape')
            patch['orientation'] = normalized
        if content_style is not None:
            normalized = normalize_content_style(content_style)
            if normalized is None:
                raise ValueError('content_style must be science_child, life_experience or history_mystery')
            patch['content_style'] = normalized
        if intro_category is not None:
            normalized = normalize_intro_category(intro_category)
            if normalized is None:
                raise ValueError('intro_category must be 百科, 童趣日常 or 历史悬案')
            patch['intro_category'] = normalized
        if image_provider is not None:
            normalized = normalize_image_provider(image_provider)
            if normalized is None:
                raise ValueError('image_provider must be z_image_t2i, wan_t2i, sd15_t2i, or agnes_t2i')
            patch['image_provider'] = normalized
        if video_provider is not None:
            normalized = normalize_video_provider(video_provider)
            if normalized is None:
                raise ValueError('video_provider must be ffmpeg, wan_i2v, or agnes_i2v')
            patch['video_provider'] = normalized
        if not patch:
            raise ValueError('no updatable info fields provided')
        with atomic():
            job = repo_job.get_job(job_id)
            job = repo_job.update_job(job_id, info=merge_job_info(job.get('info'), **patch))
            repo_job_log.append_log(job_id, 'api', f"updated info: {', '.join((f'{k}={v!r}' for k, v in patch.items()))}")
            return job

    def update_job(self, job_id: int, **fields: object) -> dict:
        updates = {k: v for k, v in fields.items() if k in _API_UPDATABLE}
        if not updates:
            raise ValueError('no updatable fields provided')
        if 'title' in updates:
            title = updates['title']
            if not isinstance(title, str) or not title.strip():
                raise ValueError('title is empty')
            updates['title'] = title.strip()
        if 'skip_publish' in updates and (not isinstance(updates['skip_publish'], bool)):
            raise ValueError('skip_publish must be boolean')
        if 'publish' in updates and (not isinstance(updates['publish'], bool)):
            raise ValueError('publish must be boolean')
        if 'status' in updates and updates['status'] not in _VALID_STATUSES:
            raise ValueError(f"status must be one of: {', '.join(sorted(_VALID_STATUSES))}")
        with atomic():
            job = repo_job.get_job(job_id)
            if 'title' in updates:
                script = job.get('script_json')
                if isinstance(script, dict):
                    synced = dict(script)
                    synced['title'] = re.sub('\\s+', '', str(updates['title']).strip())
                    updates['script_json'] = synced
            if job.get('status') == 'queued' and ('status' in updates or 'stage' in updates):
                raise JobBusyError(f'job {job_id} is queued; abort it first')
            if updates.get('publish') is True and job.get('status') not in {'running', 'queued'}:
                updates['stage'] = 'done'
                updates['status'] = 'done'
                from app.services.daily_story.story_types import job_chat_type_info
                type_info = job_chat_type_info(job, success=True)
                if type_info:
                    updates['error_message'] = type_info
            job = repo_job.update_job(job_id, **updates)  # type: ignore[arg-type]
            repo_job_log.append_log(job_id, 'api', f"updated fields: {', '.join(updates)}")
            return job

    def abort_job(self, job_id: int) -> dict:
        """请求中止。

        - 后台 worker 持锁时（含 DB 已 pending 但 worker_busy 的中间态），
          必须挂 cancel 并保留至 worker 退出，禁止误清 cancel 导致继续跑。
        - 无活跃 worker 且 status 非 running 时，仅重置 pending。
        - 僵尸 running（无锁）时，清 cancel 并落 pending。
        """
        job = self.get_job(job_id)
        worker_active = self.is_worker_active(job_id)
        if not worker_active and job['status'] != 'running':
            job_cancel.clear(job_id)
            with atomic():
                job = repo_job.update_job(
                    job_id,
                    status='pending',
                    fail_stage=None,
                    error_message=_pending_chat_info(job),
                    info=merge_job_info(job.get('info'), abort_hold=True, pipeline_queue=None),
                )
                repo_job_log.append_log(job_id, 'api', 'job aborted to pending')
                return job
        job_cancel.request(job_id)
        lock = self._job_lock(job_id)
        if lock.acquire(blocking=False):
            try:
                job_cancel.clear(job_id)
                with atomic():
                    job = repo_job.update_job(
                        job_id,
                        status='pending',
                        fail_stage=None,
                        error_message=_pending_chat_info(job),
                        info=merge_job_info(job.get('info'), abort_hold=True, pipeline_queue=None),
                    )
                    repo_job_log.append_log(job_id, 'api', 'abort: no active worker, reset to pending')
                    return job
            finally:
                lock.release()
        with atomic():
            job = repo_job.get_job(job_id)
            repo_job.update_job(
                job_id,
                status='pending',
                fail_stage=None,
                error_message=_pending_chat_info(job),
                info=merge_job_info(job.get('info'), abort_hold=True, pipeline_queue=None),
                fetch=False,
            )
            repo_job_log.append_log(job_id, 'api', 'abort requested; reset to pending and waiting for worker to stop')
            return repo_job.get_job(job_id)

    def _skip_if_aborted(self, job_id: int) -> dict | None:
        if job_cancel.is_cancelled(job_id):
            return self.get_job(job_id)
        return None

    def mark_running(self, job_id: int) -> dict:
        skipped = self._skip_if_aborted(job_id)
        if skipped is not None:
            return skipped
        job = self.get_job(job_id)
        return repo_job.update_job(job_id, status='running', fail_stage=None,
                                   error_message=_pending_chat_info(job))

    def mark_done(self, job_id: int) -> dict:
        if job_cancel.is_cancelled(job_id):
            job = self.get_job(job_id)
            return self.mark_aborted(job_id, job.get('stage') or 'done')
        job = self.get_job(job_id)
        extras: dict = {}
        from app.services.daily_story.story_types import job_chat_type_info
        type_info = job_chat_type_info(job, success=True)
        if type_info:
            extras['error_message'] = type_info
        return repo_job.update_job(job_id, stage='done', status='done', **extras)

    def mark_failed(self, job_id: int, stage: str, message: str) -> dict:
        if job_cancel.is_cancelled(job_id):
            return self.mark_aborted(job_id, stage)
        with atomic():
            repo_job_log.append_log(job_id, stage, message, level='error')
            return repo_job.update_job(job_id, status='failed', error_message=message)

    def mark_aborted(self, job_id: int, stage: str) -> dict:
        job_cancel.clear(job_id)
        with atomic():
            job = self.get_job(job_id)
            repo_job_log.append_log(job_id, stage, '任务已中止', level='warning')
            return repo_job.update_job(
                job_id,
                status='pending',
                fail_stage=None,
                error_message=_pending_chat_info(job),
                info=merge_job_info(job.get('info'), abort_hold=True, pipeline_queue=None),
            )

    def delete_job(self, job_id: int, *, delete_files: bool = False) -> None:
        from app.repositories import repo_daily_story, repo_title

        def _unbind_and_delete() -> None:
            repo_daily_story.clear_job_id_by_job(job_id)
            repo_title.clear_job_id_by_job(job_id)
            repo_job.delete_job(job_id)

        lock = self._job_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError(f'job {job_id} is running')
        try:
            job = self.get_job(job_id)
            if job['status'] == 'running':
                raise JobBusyError(f'job {job_id} is running')
            from app.config import get_settings
            media_dir: Path = get_settings().video_data_dir / str(job_id)
            with atomic():
                _unbind_and_delete()
            if delete_files and media_dir.exists():
                shutil.rmtree(media_dir)
        finally:
            lock.release()

    def clean_job_files(self, job_id: int) -> dict:
        """删除任务本地媒体文件，保留数据库记录。"""
        lock = self._job_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError(f'job {job_id} is running')
        try:
            job = self.get_job(job_id)
            if job['status'] in {'running', 'queued'}:
                raise JobBusyError(f'job {job_id} is running')
            from app.config import get_settings
            media_dir: Path = get_settings().video_data_dir / str(job_id)
            cleaned = False
            if media_dir.exists():
                shutil.rmtree(media_dir)
                cleaned = True
            with atomic():
                repo_job_log.append_log(job_id, 'api', 'cleaned local media files')
            return {'id': job_id, 'cleaned': cleaned, 'media_dir': str(media_dir)}
        finally:
            lock.release()

    def run_if_idle(
        self,
        job_id: int,
        operation: Callable[[dict], dict],
    ) -> dict:
        """持有任务锁执行变更；有活跃 worker 或 running 状态时拒绝。"""
        lock = self._job_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError(f'job {job_id} is running')
        try:
            job = self.get_job(job_id)
            if job.get('status') in {'running', 'queued'}:
                raise JobBusyError(f'job {job_id} is running')
            return operation(job)
        finally:
            lock.release()

    def submit_action(
        self,
        job_id: int,
        action: str,
        run: Callable[[], None],
        *,
        prepare: bool = True,
        segment_indices: list[int] | None = None,
        action_detail: str | None = None,
        sync: bool = False,
        allow_running: bool = False,
        prepare_mode: str = 'from',
        resume_after_abort: bool = True,
    ) -> dict:
        """统一提交：锁 · prepare · cancel · mark_running · sync|async。

        API 默认 ``sync=False``（后台）；CLI 用 ``sync=True``。
        drain（已 claim 为 running）用 ``prepare=False, allow_running=True``。
        recovery / 续跑用 ``prepare=False``、``resume_after_abort=False``。
        """
        if _queue_job.get() == job_id:
            sync = True
            if _queue_resume.get():
                prepare = False
        lock = self._job_lock(job_id)
        if not lock.acquire(blocking=False):
            raise JobBusyError(f'job {job_id} is running')
        lock_held = True

        def _release_lock() -> None:
            nonlocal lock_held
            if lock_held:
                lock_held = False
                lock.release()
        try:
            job = self.get_job(job_id)
            if job_abort_hold(job):
                if not resume_after_abort:
                    logger.warning(
                        'job %s action %s skipped: abort_hold',
                        job_id,
                        action,
                    )
                    _release_lock()
                    return job
                self._persist_abort_hold(job_id, hold=False)
                job = self.get_job(job_id)
            if job['status'] == 'queued' and _queue_job.get() != job_id:
                raise JobBusyError(f'job {job_id} is queued')
            if job['status'] == 'running' and (not allow_running):
                raise JobBusyError(f'job {job_id} is running')
            if prepare:
                prepare_rerun_artifacts(job_id, action, segment_indices=segment_indices, mode=prepare_mode)
            job = self.get_job(job_id)
            if job_cancel.is_cancelled(job_id) or job_abort_hold(job):
                logger.info(
                    'job %s action %s skipped before start: %s',
                    job_id,
                    action,
                    'abort_hold' if job_abort_hold(job) else 'cancelled',
                )
                _release_lock()
                return job
            job_cancel.clear(job_id)
            if _queue_job.get() == job_id:
                with atomic():
                    current = repo_job.get_job(job_id)
                    request = parse_job_info(current.get('info')).get('pipeline_queue')
                    if request:
                        request['started'] = True
                        repo_job.update_job(job_id, info=merge_job_info(
                            current.get('info'), pipeline_queue=request,
                        ))
            if job['status'] != 'running':
                self.mark_running(job_id)
            fail_stage = action.split('/')[0]
            started = self.get_job(job_id)
            if started.get('status') != 'running' or job_cancel.is_cancelled(job_id):
                if job_cancel.is_cancelled(job_id):
                    job_cancel.clear(job_id)
                _release_lock()
                return started

            def _worker() -> None:
                from app.repositories.database import get_app

                from app.services.llm.llm_mgr import llm_call_context

                with get_app().app_context(), llm_call_context(job_id=job_id, stage=action):
                    try:
                        mode = 'sync' if sync else 'background greenlet'
                        if action_detail:
                            logger.info('job %s action [%s] started (%s): %s', job_id, action, mode, action_detail)
                        else:
                            logger.info('job %s action [%s] started (%s)', job_id, action, mode)
                        try:
                            run()
                        except JobCancelledError:
                            logger.info('job %s action %s aborted', job_id, action)
                            job = self.get_job(job_id)
                            if job['status'] == 'running':
                                self.mark_aborted(job_id, fail_stage)
                        except Exception as exc:
                            if is_expected_job_failure(exc):
                                logger.error('job %s action %s failed: %s', job_id, action, exc)
                            else:
                                logger.exception('job %s action %s failed: %s', job_id, action, exc)
                            job = self.get_job(job_id)
                            if job['status'] == 'running':
                                self.mark_failed(job_id, fail_stage, str(exc))
                    finally:
                        try:
                            if job_cancel.is_cancelled(job_id):
                                job = self.get_job(job_id)
                                if job['status'] == 'running':
                                    self.mark_aborted(job_id, fail_stage)
                                else:
                                    job = self.get_job(job_id)
                                    with atomic():
                                        repo_job_log.append_log(job_id, fail_stage, '任务已中止', level='warning')
                                        if not job_abort_hold(job):
                                            repo_job.update_job(
                                                job_id,
                                                info=merge_job_info(job.get('info'), abort_hold=True, pipeline_queue=None),
                                                fetch=False,
                                            )
                                    job_cancel.clear(job_id)
                        except Exception:
                            logger.exception('job %s abort finalize failed', job_id)
                        _release_lock()
            if sync:
                _worker()
                return self.get_job(job_id)
            run_in_background(_worker)
            return self.get_job(job_id)
        except Exception:
            _release_lock()
            raise

    def _run_in_background(self, job_id: int, action: str, run: Callable[[], None], *, segment_indices: list[int] | None=None, action_detail: str | None=None) -> dict:
        """兼容旧名 → :meth:`submit_action`（异步）。"""
        return self.submit_action(job_id, action, run, segment_indices=segment_indices, action_detail=action_detail, sync=False)

    def _submit_pipeline(self, job_id: int, action: str, run: Callable[[], None], *, fill: bool, segment_indices: list[int] | None=None, action_detail: str | None=None) -> dict:
        """全流程提交。fill 不清理已有产物。"""
        if fill:
            return self.submit_action(job_id, action, run, prepare=False, action_detail=action_detail, sync=False)
        return self._run_in_background(job_id, action, run, segment_indices=segment_indices, action_detail=action_detail)

    def run_job_sync(self, job_id: int, *, from_stage: str | None=None, only_stage: str | None=None, segment_indices: list[int] | None=None) -> dict:
        """CLI 同步入口：持锁 + 可选 prepare，再跑 ``loop.run_job``。"""
        from worker.loop import run_job
        if from_stage and only_stage:
            raise ValueError('--from-stage 与 --only-stage 不能同时使用')
        rerun_stage = only_stage or from_stage
        prepare = rerun_stage is not None
        prepare_mode = 'only' if only_stage else 'from'
        if rerun_stage is None:
            job = self.get_job(job_id)
            action = str(job.get('stage') or 'script')
        else:
            action = rerun_stage
        return self.submit_action(job_id, action, lambda: run_job(job_id, from_stage=from_stage, only_stage=only_stage, segment_indices=segment_indices), prepare=prepare, segment_indices=segment_indices, sync=True, prepare_mode=prepare_mode)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def continue_job(self, job_id: int, *, sync: bool=True, allow_running: bool=False) -> dict:
        """从当前 stage 续跑（不 prepare）。drain / recovery 用。"""
        from worker.loop import run_job
        job = self.get_job(job_id)
        if job_abort_hold(job):
            logger.warning('continue skipped job %s: abort_hold', job_id)
            return job
        action = str(job.get('stage') or 'script')
        return self.submit_action(
            job_id,
            action,
            lambda: run_job(job_id),  # type: ignore[arg-type]
            prepare=False,
            sync=sync,
            allow_running=allow_running,
            resume_after_abort=False,
        )

    @_queue_full_pipeline
    def resume_job(self, job_id: int, *, sync: bool=False, resume_after_abort: bool=False) -> dict:
        """续跑当前 stage 且**不清理**已有产物（只补缺口）。

        与 ``run_segment_*`` 等重跑入口的区别：重跑会 ``prepare``（先清空该
        stage 产物再重建），中途失败续跑时会把已完成的片段一并删掉重做。
        显式操作可设置 resume_after_abort=True 解除暂停；自动恢复默认仍尊重暂停。
        """
        from worker.loop import run_job
        job = self.get_job(job_id)
        if job_abort_hold(job) and not resume_after_abort:
            logger.warning('resume skipped job %s: abort_hold', job_id)
            return job
        return self.submit_action(
            job_id,
            str(job.get('stage') or 'script'),
            lambda: run_job(job_id),  # type: ignore[arg-type]
            prepare=False,
            sync=sync,
            allow_running=False,
            resume_after_abort=resume_after_abort,
        )

    def _persist_image_provider(self, job_id: int, image_provider: str | None) -> None:
        if image_provider is None:
            return
        with atomic():
            job = repo_job.get_job(job_id)
            repo_job.update_job(job_id, info=merge_job_info(job.get('info'), image_provider=image_provider))

    def _persist_video_provider(self, job_id: int, video_provider: str | None) -> None:
        if video_provider is None:
            return
        with atomic():
            job = repo_job.get_job(job_id)
            repo_job.update_job(job_id, info=merge_job_info(job.get('info'), video_provider=video_provider))

    @_queue_full_pipeline
    def run_script(self, job_id: int, *, to_end: bool=False, title: str | None=None, segment_target_sec: float | None=None, max_title_length: int | None=None, estimated_duration_min: float | None=None, narration_target_words: int | None=None, speech_chars_per_sec: float | None=None, skip_title_optimize: bool=False, generate_image_prompts: bool=False, supplementary_info: str | None=None, video_timeline: str | None=None, orientation: str | None=None, content_style: str | None=None, segment_index: int | None=None, fill: bool=False) -> dict:
        """生成文案。实现：worker/loop.run_script → worker/stages/*/script.py"""
        from worker.loop import run_script
        with atomic():
            job = repo_job.get_job(job_id)
            repo_job.update_job(job_id, info=merge_job_script_params(job.get('info'), segment_target_sec=segment_target_sec, max_title_length=max_title_length, estimated_duration_min=estimated_duration_min, narration_target_words=narration_target_words, speech_chars_per_sec=speech_chars_per_sec, skip_title_optimize=skip_title_optimize, generate_image_prompts=generate_image_prompts, supplementary_info=supplementary_info, video_timeline=video_timeline, orientation=orientation, content_style=content_style))
        if title is not None:
            cleaned = title.strip()
            if not cleaned:
                raise ValueError('title is empty')
            job = self.get_job(job_id)
            if cleaned != job['title']:
                self.update_job(job_id, title=cleaned)
        job = self.get_job(job_id)
        detail = _script_action_detail(job=job, to_end=to_end, title=title, segment_target_sec=segment_target_sec, max_title_length=max_title_length, estimated_duration_min=estimated_duration_min, narration_target_words=narration_target_words, speech_chars_per_sec=speech_chars_per_sec, skip_title_optimize=skip_title_optimize, generate_image_prompts=generate_image_prompts, supplementary_info=supplementary_info, video_timeline=video_timeline, orientation=orientation, content_style=content_style)
        if segment_index is not None:
            detail += f', segment_index={segment_index}'
        if fill:
            detail += ', fill=True'
        return self._submit_pipeline(job_id, 'script', lambda: run_script(job_id, to_end=to_end, segment_target_sec=segment_target_sec, max_title_length=max_title_length, narration_target_words=narration_target_words, speech_chars_per_sec=speech_chars_per_sec, skip_title_optimize=skip_title_optimize, generate_image_prompts=generate_image_prompts, supplementary_info=supplementary_info, video_timeline=video_timeline, segment_index=None if fill else segment_index, fill=fill), fill=fill, action_detail=detail)  # type: ignore[arg-type]

    def generate_script(self, job_id: int, *, prompt_type: str='image_prompt', segment_indices: list[int] | None=None) -> dict:
        """生成指定类型的提示词（不重置脚本、不清除产物）。"""
        from worker.loop import run_script_prompts
        job = self.get_job(job_id)
        detail = _image_prompts_action_detail(job, segment_indices=segment_indices)
        return self.submit_action(job_id, 'script', lambda: run_script_prompts(job_id, prompt_type=prompt_type, segment_indices=segment_indices), prepare=False, action_detail=f'prompts/{prompt_type}: {detail}' if detail else f'prompts/{prompt_type}', sync=False)  # type: ignore[arg-type]

    def preview_script_prompts(self, job_id: int, *, title: str | None=None, segment_target_sec: float | None=None, max_title_length: int | None=None, estimated_duration_min: float | None=None, narration_target_words: int | None=None, speech_chars_per_sec: float | None=None, skip_title_optimize: bool=False, supplementary_info: str | None=None, video_timeline: str | None=None, orientation: str | None=None, content_style: str | None=None) -> list[dict[str, str]]:
        from app.services.script.script_mgr import script_mgr
        from app.utils.job_info import parse_job_info
        job = self.get_job(job_id)
        info = parse_job_info(job.get('info'))
        sp = info.get('script') or {}
        if segment_target_sec is None:
            segment_target_sec = sp.get('segment_target_sec')
        if max_title_length is None:
            max_title_length = sp.get('max_title_length')
        if narration_target_words is None:
            narration_target_words = sp.get('narration_target_words')
        if speech_chars_per_sec is None:
            speech_chars_per_sec = sp.get('speech_chars_per_sec')
        if not skip_title_optimize:
            skip_title_optimize = sp.get('skip_title_optimize', False)
        if supplementary_info is None:
            supplementary_info = sp.get('supplementary_info')
        if video_timeline is None:
            video_timeline = sp.get('video_timeline')
        if orientation is None:
            orientation = info.get('orientation')
        if content_style is None:
            content_style = info.get('content_style')
        if orientation is not None or content_style is not None:
            job = dict(job)
            patch: dict[str, str] = {}
            if orientation is not None:
                patch['orientation'] = orientation
            if content_style is not None:
                patch['content_style'] = content_style
            job['info'] = merge_job_info(job.get('info'), **patch)
        source_title = (title or job['title'] or '').strip()
        if not source_title:
            raise ValueError('title is empty')
        script = job.get('script_json')
        if script is not None and (not isinstance(script, dict)):
            script = None
        return script_mgr.collect_prompts(job, source_title, segment_target_sec=segment_target_sec, max_title_length=max_title_length, narration_target_words=narration_target_words, speech_chars_per_sec=speech_chars_per_sec, supplementary_info=supplementary_info, video_timeline=video_timeline, script=script, skip_title_optimize=skip_title_optimize, preview_followups=True)

    def preview_daily_script_prompts(self, job_id: int) -> list[dict[str, str]]:
        from app.repositories import repo_daily_story
        from app.services.daily_story.prompts import build_daily_script_prompts
        from app.utils.job_info import parse_job_info
        job = self.get_job(job_id)
        info = parse_job_info(job.get('info'))
        daily_story_id = info.get('daily_story_id') or job.get('material_id')
        if not daily_story_id:
            raise ValueError('daily_story_id not found in job info')
        with atomic():
            story = repo_daily_story.get_story(daily_story_id)
        story_content = story['story']
        if not isinstance(story_content, dict):
            raise ValueError('故事数据格式异常')
        dialogue = story_content.get('dialogue')
        if not isinstance(dialogue, list):
            raise ValueError('故事数据中缺少 dialogue 字段或格式不正确')
        for i, item in enumerate(dialogue):
            if not isinstance(item, dict) or 'speaker' not in item or 'line' not in item:
                logger.warning('对话第 %d 条数据格式异常: %s', i + 1, item)
        from app.utils.job_info import content_style_from_job, resolve_speech_chars_per_sec, script_params_from_info
        system, user = build_daily_script_prompts(story_content, chars_per_sec=resolve_speech_chars_per_sec(script_params_from_info(job.get('info')), content_style=content_style_from_job(job)))
        return [{'step': 'daily_script', 'system': system, 'user': user}]

    def optimize_script_title(self, job_id: int, *, max_title_length: int | None=None) -> dict:
        """独立重跑标题优化，写回原标题（job.title）并同步 script_json。

        优化结果经 ``select_optimized_title`` 做退化保护与长度硬截断，
        避免「藏玩具同盟→藏玩具」这类越优化越平淡的结果落库。
        片头/封面读 ``job.title``（原标题）。
        """
        from app.core.pipelines import PIPELINE_DAILY_STORY, resolve_pipeline
        from app.utils.job_info import script_params_from_info
        from app.utils.title_text import collapse_title_whitespace
        job, script = _load_script_meta(job_id)
        # 以页面「原标题」为准；无则回退脚本稿
        draft = str(job.get('title') or script.get('draft_title') or script.get('title') or '').strip()
        if not draft:
            raise ValueError('title is empty')
        pipeline = resolve_pipeline(job)
        sp = script_params_from_info(job.get('info'))
        max_len = max_title_length
        if max_len is None:
            saved = sp.get('max_title_length')
            if isinstance(saved, (int, float)) and saved > 0:
                max_len = int(saved)
        if pipeline == PIPELINE_DAILY_STORY:
            from app.repositories import repo_daily_story
            from app.services.script.optimize_title import CHAT_TITLE_MAX_LEN
            from app.utils.job_info import parse_job_info
            max_len = CHAT_TITLE_MAX_LEN if max_len is None else max_len
            info = parse_job_info(job.get('info'))
            daily_story_id = info.get('daily_story_id') or job.get('material_id')
            if not daily_story_id:
                raise ValueError('daily_story_id not found in job info')
            story = repo_daily_story.get_story(daily_story_id)
            story_content = story.get('story')
            if not isinstance(story_content, dict):
                raise ValueError('故事数据格式异常')
            # 主题/类型在 story 顶层列，标题优化需要它们（主题锚定 + 类型骨架）
            if story.get('theme') or story.get('story_type'):
                story_content = dict(story_content)
                if story.get('theme'):
                    story_content['theme'] = story['theme']
                if story.get('story_type'):
                    story_content['story_type'] = story['story_type']
            # 手动重跑优化 = 想换个更好/不同的标题：把当前标题列为已用过，逼模型换角度
            final_title = _optimize_daily_story_title(draft, story_content, max_len=max_len, avoid_titles=[draft])
        else:
            narration = str(script.get('narration') or '').strip()
            if not narration:
                raise ValueError('narration is empty')
            if max_len is None:
                from app.config import get_settings
                max_len = get_settings().max_title_length
            final_title = _optimize_standard_title(draft, narration, max_len=max_len)
        script['draft_title'] = collapse_title_whitespace(draft)
        script['title'] = final_title
        job = _persist_script(
            job_id,
            script,
            title=final_title,
            log_msg=f'title optimized: {draft!r} -> {final_title!r}',
        )
        return {'title': final_title, 'draft_title': script['draft_title'], 'job': job}

    def generate_video_description(self, job_id: int) -> dict:
        from app.services.llm.llm_mgr import llm_mgr
        from app.utils.job_info import content_style_from_job
        job, script = _load_script_meta(job_id)
        title = str(script.get('title') or job.get('title') or '').strip()
        narration = str(script.get('narration') or '').strip()
        if not title:
            raise ValueError('title is empty')
        if not narration:
            raise ValueError('narration is empty')
        content_style = content_style_from_job(job)
        description = llm_mgr.generate_video_description(title, narration, content_style=content_style)
        script['video_description'] = description
        job = _persist_script(job_id, script, log_msg='video description regenerated')
        return {'video_description': description, 'job': job}

    def generate_tags(self, job_id: int) -> dict:
        from app.services.llm.llm_mgr import llm_mgr
        from app.utils.job_info import content_style_from_job
        job, script = _load_script_meta(job_id)
        title = str(script.get('title') or job.get('title') or '').strip()
        narration = str(script.get('narration') or '').strip()
        if not title:
            raise ValueError('title is empty')
        if not narration:
            raise ValueError('narration is empty')
        content_style = content_style_from_job(job)
        tags = llm_mgr.generate_tags(title, narration, content_style=content_style)
        script['tags'] = tags
        job = _persist_script(job_id, script, log_msg='tags regenerated')
        return {'tags': tags, 'job': job}

    @_queue_full_pipeline
    def run_intro(self, job_id: int, *, to_end: bool=False, hold_tail_sec: float | None=None, orientation: str | None=None, orientation_preference: str | None=None, intro_category: str | None=None, fill: bool=False) -> dict:
        """生成片头。实现：worker/loop.run_intro → worker/stages/intro/"""
        from worker.loop import run_intro
        info_patch: dict = {}
        if orientation_preference is not None:
            info_patch['orientation'] = orientation_preference
        if intro_category is not None:
            from app.utils.job_info import normalize_intro_category
            normalized = normalize_intro_category(intro_category)
            if normalized is None:
                raise ValueError('intro_category must be 百科, 童趣日常 or 历史悬案')
            info_patch['intro_category'] = normalized
        if info_patch:
            with atomic():
                job = repo_job.get_job(job_id)
                repo_job.update_job(job_id, info=merge_job_info(job.get('info'), **info_patch))
        return self._submit_pipeline(job_id, 'intro', lambda: run_intro(job_id, to_end=to_end, hold_tail_sec=hold_tail_sec, orientation=orientation, fill=fill), fill=fill)  # type: ignore[arg-type]

    def run_intro_video(self, job_id: int, *, hold_tail_sec: float | None=None, orientation: str | None=None, orientation_preference: str | None=None, intro_category: str | None=None) -> dict:
        """仅重新生成片头视频，不动封面/片尾。"""
        from app.config import get_settings
        from app.services.intro import generate_intro
        from app.services.intro.size import resolve_intro_size
        from app.utils.job_info import intro_generate_category
        from worker.stages.intro.base import resolve_intro_title

        info_patch: dict = {}
        if orientation_preference is not None:
            info_patch['orientation'] = orientation_preference
        if intro_category is not None:
            from app.utils.job_info import normalize_intro_category
            normalized = normalize_intro_category(intro_category)
            if normalized is None:
                raise ValueError('intro_category must be 百科, 童趣日常 or 历史悬案')
            info_patch['intro_category'] = normalized
        if info_patch:
            with atomic():
                job = repo_job.get_job(job_id)
                repo_job.update_job(job_id, info=merge_job_info(job.get('info'), **info_patch))

        def _generate() -> None:
            settings = get_settings()
            with atomic():
                job = repo_job.get_job(job_id)
            title = resolve_intro_title(job)
            media_dir = settings.video_data_dir / str(job_id)
            effective_orientation = orientation
            if effective_orientation is None:
                effective_orientation = orientation_for_resolve(job)
            width, height = resolve_intro_size(
                settings=settings,
                orientation=effective_orientation,
                job=job,
                media_dir=media_dir,
            )
            intro_path = media_dir / 'intro.mp4'
            generate_intro(
                title,
                intro_path,
                category=intro_generate_category(job),
                hold_tail_sec=hold_tail_sec,
                width=width,
                height=height,
                pipeline=job.get('pipeline'),
            )
            with atomic():
                repo_job.update_job(job_id, intro_path=str(intro_path.resolve()))
                repo_job_log.append_log(
                    job_id,
                    'intro',
                    f'intro regenerated: {intro_path} ({width}x{height})',
                )
            self.mark_done(job_id)

        return self._run_in_background(job_id, 'intro_video', _generate)

    def run_cover(self, job_id: int, *, to_end: bool=False) -> dict:
        """仅重新生成封面，不动片头视频。"""
        import tempfile
        from PIL import Image
        from app.config import get_settings
        from app.services.intro.cover_layout import build_cover_image_prompt, compose_cover_image, cover_canvas_size
        from app.services.media.ffmpeg_utils import probe_video_size
        from app.services.segment.image.image_agnes import AgnesImageProvider
        from worker.stages.intro.base import _cover_subject_from_job, resolve_intro_title

        def _generate() -> None:
            with atomic():
                job = repo_job.get_job(job_id)
            settings = get_settings()
            title = resolve_intro_title(job)
            intro_path = job.get('intro_path')
            if intro_path:
                try:
                    width, height = probe_video_size(Path(intro_path))
                except Exception:
                    width, height = (settings.video_width, settings.video_height)
            elif settings.video_width > settings.video_height:
                width, height = (settings.video_width, settings.video_height)
            else:
                width, height = (settings.video_height, settings.video_width)
            cw, ch, _ = cover_canvas_size(width, height)
            media_dir = settings.video_data_dir / str(job_id)
            cover_path = media_dir / 'cover.jpg'
            pipeline = job.get('pipeline')
            host_intro_path = settings.get_host_intro_path(pipeline)
            brand = '昭墨日常' if pipeline == 'chat' else settings.brand_name
            seg1_image: Path | None = None
            with atomic():
                seg_lst = repo_segment.list_segments(job_id)
            for seg in seg_lst:
                if int(seg.get('segment_index', 0)) == 1:
                    raw = seg.get('image_path') or ''
                    if raw:
                        seg1_image = Path(raw)
                    break
            if seg1_image and seg1_image.exists():
                img = Image.open(seg1_image).convert('RGBA')
                img = img.resize((cw, ch), Image.LANCZOS)  # type: ignore[attr-defined]
                composed = compose_cover_image(img, title, brand_name=brand, host_intro_path=host_intro_path)
                composed.convert('RGB').save(cover_path, quality=92)
                logger.info('job %s cover: using seg1 image %s (%sx%s)', job_id, seg1_image, cw, ch)
            else:
                subject = _cover_subject_from_job(job)
                cover_prompt = build_cover_image_prompt(cw=cw, ch=ch, subject=subject)
                with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                try:
                    AgnesImageProvider().generate(cover_prompt, tmp_path, size=f'{cw}x{ch}')
                    img = Image.open(tmp_path)
                    composed = compose_cover_image(img, title, brand_name=brand, host_intro_path=host_intro_path)
                    composed.convert('RGB').save(cover_path, quality=92)
                finally:
                    tmp_path.unlink(missing_ok=True)
                logger.info('job %s cover: generated via Agnes (%sx%s)', job_id, cw, ch)
            with atomic():
                repo_job.update_job(job_id, cover_path=str(cover_path.resolve()))
                repo_job_log.append_log(job_id, 'cover', f'cover regenerated: {cover_path} ({cw}x{ch})')
            self.mark_done(job_id)
        return self._run_in_background(job_id, 'cover', _generate)

    def run_end(self, job_id: int) -> dict:
        """生成片尾视频。只对 chat 流水线有效。"""
        from app.services.end_card import generate_end_card

        def _generate() -> None:
            from app.config import get_settings
            from app.services.intro.size import resolve_intro_size
            settings = get_settings()
            with atomic():
                job = repo_job.get_job(job_id)
            orient = orientation_for_resolve(job)
            width, height = resolve_intro_size(settings=settings, orientation=orient, job=job, media_dir=settings.video_data_dir / str(job_id))
            media_dir = settings.video_data_dir / str(job_id)
            end_path = media_dir / 'end.mp4'
            generate_end_card(end_path, width=width, height=height)
            with atomic():
                repo_job.update_job(job_id, end_path=str(end_path.resolve()))
                repo_job_log.append_log(job_id, 'end', f'end card generated: {end_path} ({width}x{height})')
            self.mark_done(job_id)
        return self._run_in_background(job_id, 'end', _generate)

    @_queue_full_pipeline
    def run_tts(self, job_id: int, *, to_end: bool=False, speech_rate: float | None=None, voice_id: str | None=None, speaker_configs: dict | None=None, fill: bool=False) -> dict:
        """生成配音。实现：worker/loop.run_tts → worker/stages/common/tts.py"""
        from worker.loop import run_tts
        return self._submit_pipeline(job_id, 'tts', lambda: run_tts(job_id, to_end=to_end, speech_rate=speech_rate, voice_id=voice_id, speaker_configs=speaker_configs, fill=fill), fill=fill)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def run_segment_all(self, job_id: int, *, to_end: bool=False, segment_indices: list[int] | None=None, image_provider: str | None=None, video_provider: str | None=None, fill: bool=False) -> dict:
        """重跑分镜静图与图生视频。实现：worker/loop.run_segment_all → worker/stages/standard/segment.py"""
        from worker.loop import run_segment_all
        self._persist_image_provider(job_id, image_provider)
        self._persist_video_provider(job_id, video_provider)
        return self._submit_pipeline(job_id, 'segment/all', lambda: run_segment_all(job_id, to_end=to_end, segment_indices=None if fill else segment_indices, fill=fill), fill=fill, segment_indices=None if fill else segment_indices)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def run_segment_images(self, job_id: int, *, to_end: bool=False, segment_indices: list[int] | None=None, image_provider: str | None=None, fill: bool=False) -> dict:
        """重出分镜静图。实现：worker/loop.run_segment_images → worker/stages/standard/segment.py"""
        from worker.loop import run_segment_images
        self._persist_image_provider(job_id, image_provider)
        return self._submit_pipeline(job_id, 'segment/images', lambda: run_segment_images(job_id, to_end=to_end, segment_indices=None if fill else segment_indices, fill=fill), fill=fill, segment_indices=None if fill else segment_indices)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def run_segment_clips(self, job_id: int, *, to_end: bool=False, segment_indices: list[int] | None=None, video_provider: str | None=None, fill: bool=False) -> dict:
        """重跑图生视频。实现：worker/loop.run_segment_clips → worker/stages/standard/segment.py"""
        from worker.loop import run_segment_clips
        self._persist_video_provider(job_id, video_provider)
        return self._submit_pipeline(job_id, 'segment/clips', lambda: run_segment_clips(job_id, to_end=to_end, segment_indices=None if fill else segment_indices, fill=fill), fill=fill, segment_indices=None if fill else segment_indices)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def run_merge(self, job_id: int, *, to_end: bool=False, bgm: dict | None=None, subtitle: dict | None=None, xfade: dict | None=None, fill: bool=False) -> dict:
        """合成成片。实现：worker/loop.run_merge → merge stage（按 pipeline 分发）"""
        from worker.loop import run_merge
        with atomic():
            updates: dict = {}
            if bgm is not None or subtitle is not None or xfade is not None:
                from app.utils.job_info import merge_job_info, normalize_bgm_payload, normalize_subtitle_payload, normalize_xfade_payload
                job = repo_job.get_job(job_id)
                info = job.get('info')
                if bgm is not None:
                    normalized_bgm = normalize_bgm_payload(bgm)
                    info = merge_job_info(info, bgm=normalized_bgm)
                    repo_job_log.append_log(job_id, 'api', f'merge bgm config: {normalized_bgm}')
                if subtitle is not None:
                    normalized_sub = normalize_subtitle_payload(subtitle)
                    info = merge_job_info(info, subtitle=normalized_sub)
                    repo_job_log.append_log(job_id, 'api', f'merge subtitle config: {normalized_sub}')
                if xfade is not None:
                    normalized_xfade = normalize_xfade_payload(xfade)
                    info = merge_job_info(info, xfade=normalized_xfade)
                    repo_job_log.append_log(job_id, 'api', f'merge xfade config: {normalized_xfade}')
                updates['info'] = info
            repo_job.update_job(job_id, bump_version=True, fetch=False, **updates)  # type: ignore[arg-type]
        return self._submit_pipeline(job_id, 'merge', lambda: run_merge(job_id, to_end=to_end, fill=fill), fill=fill)  # type: ignore[arg-type]

    @_queue_full_pipeline
    def run_prepare(self, job_id: int, *, to_end: bool=False, fill: bool=False) -> dict:
        """素材任务：复制基底视频。实现：worker/loop.run_prepare → worker/stages/material/prepare.py"""
        from worker.loop import run_prepare
        return self._submit_pipeline(job_id, 'prepare', lambda: run_prepare(job_id, to_end=to_end, fill=fill), fill=fill)  # type: ignore[arg-type]

    def generate_publish_meta(self, job_id: int) -> dict:
        from worker.stages.common.publish import ensure_publish_meta

        ensure_publish_meta(job_id)
        return repo_job.get_job(job_id)

    def run_publish(
        self,
        job_id: int,
        *,
        to_end: bool = False,
        publish_schedule: dict | None = None,
    ) -> dict:
        """流水线发布阶段：生成元数据 + 上传。"""
        from worker.loop import run_publish

        if publish_schedule is not None:
            self._save_publish_schedule(job_id, publish_schedule)
        return self._run_in_background(
            job_id,
            "publish",
            lambda: run_publish(job_id, to_end=to_end),  # type: ignore[arg-type]
        )

    def submit_bili_publish(
        self,
        job_id: int,
        *,
        publish_schedule: dict | None = None,
    ) -> dict:
        """仅上传 B 站，不重新生成简介/标签。"""
        from worker.loop import run_publish_upload

        if publish_schedule is not None:
            self._save_publish_schedule(job_id, publish_schedule)
        return self._run_in_background(
            job_id,
            "publish",
            lambda: run_publish_upload(job_id),  # type: ignore[arg-type]
        )

    def _save_publish_schedule(self, job_id: int, publish_schedule: dict) -> None:
        with atomic():
            job = repo_job.get_job(job_id)
            info = merge_job_info(job.get("info"), publish_schedule=publish_schedule)
            repo_job.update_job(job_id, info=info)
            repo_job_log.append_log(
                job_id,
                "api",
                f"publish schedule saved: {publish_schedule}",
            )

    def prepare_rerun(self, job_id: int, stage: str, *, segment_indices: list[int] | None=None, mode: str='from') -> dict:
        return prepare_rerun_artifacts(job_id, stage, segment_indices=segment_indices, mode=mode)
job_mgr = JobMgr()
__all__ = ['JobBusyError', 'JobCancelledError', 'JobMgr', 'job_mgr']
