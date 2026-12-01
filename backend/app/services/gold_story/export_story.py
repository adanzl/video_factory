"""入库后导出可读 story 文件到 data/gold_story/stories/。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, cast

from app.config import Config
from app.services.gold_story.transcript import format_transcript_display
from app.services.gold_story.scene import format_scene_block
from app.services.gold_story.review_outcome import review_outcome, current_content_review


def story_export_dir(config: Config | None = None) -> Path:
    cfg = config or Config()
    return cfg.gold_story_transcript_dir.parent / "stories"


def _read_transcript_file(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _load_transcript_text(
    *,
    source_id: str,
    row: dict[str, Any],
    config: Config | None = None,
) -> str:
    cfg = config or Config()
    raw_path = str(row.get("transcript_path") or "").strip()
    path = Path(raw_path) if raw_path else cfg.gold_story_transcript_dir / f"{source_id}.txt"
    return _read_transcript_file(path)


def _load_repaired_transcript_text(
    *,
    source_id: str,
    row: dict[str, Any],
    config: Config | None = None,
) -> str:
    cfg = config or Config()
    payload = cast(dict[str, Any], row.get("payload") or {})
    if payload.get("source_flow_version") == "source_facts_v1":
        return ""
    if payload.get("transcript_status") == "unusable":
        return ""
    if "transcript_repaired_path" in payload and not payload["transcript_repaired_path"]:
        return ""
    raw_path = str(payload.get("transcript_repaired_path") or "").strip()
    path = (
        Path(raw_path)
        if raw_path
        else cfg.gold_story_transcript_dir / f"{source_id}.repaired.txt"
    )
    return _read_transcript_file(path)


def _source_record_text(payload: dict[str, Any]) -> str:
    if payload.get("source_flow_version") != "source_facts_v1":
        return ""
    from app.services.gold_story.collect.source_record import format_source
    record = payload.get("source_fact_record")
    if not isinstance(record, dict):
        return ""
    try:
        return format_source(record)
    except (KeyError, TypeError, ValueError):
        # Failed extraction is diagnostic data, not a readable current source.
        return ""


def _main_source_text(payload: dict[str, Any], repaired: str, raw: str) -> str:
    if payload.get("transcript_status") == "unusable":
        return ""
    if payload.get("source_flow_version") == "source_facts_v1":
        return _source_record_text(payload)
    return repaired or raw


def load_transcript_for_row(
    row: dict[str, Any],
    *,
    config: Config | None = None,
) -> dict[str, Any]:
    """读取金故事 ASR / 修复逐字稿（磁盘文件）。"""
    cfg = config or Config()
    sid = str(row.get("source_id") or "").strip()
    payload = cast(dict[str, Any], row.get("payload") or {})
    transcript_raw = _load_transcript_text(source_id=sid, row=row, config=cfg)
    transcript_repaired = _load_repaired_transcript_text(
        source_id=sid,
        row=row,
        config=cfg,
    )
    transcript_main = _main_source_text(payload, transcript_repaired, transcript_raw)

    raw_path = str(row.get("transcript_path") or "").strip()
    default_raw = cfg.gold_story_transcript_dir / f"{sid}.txt"
    if not raw_path and default_raw.is_file():
        raw_path = str(default_raw)

    repaired_path = str(payload.get("transcript_repaired_path") or "").strip()
    default_rep = cfg.gold_story_transcript_dir / f"{sid}.repaired.txt"
    if not repaired_path and transcript_repaired and default_rep.is_file():
        repaired_path = str(default_rep)
    if not transcript_repaired:
        repaired_path = ""

    raw_display = format_transcript_display(transcript_raw)
    repaired_display = format_transcript_display(transcript_repaired)
    main_display = format_transcript_display(transcript_main)

    return {
        "id": row.get("id"),
        "source_id": sid,
        "title": row.get("title"),
        "url": payload.get("bili_url") or row.get("url"),
        "transcript_backend": row.get("transcript_backend"),
        "transcript_path": raw_path or None,
        "transcript_repaired_path": repaired_path or None,
        "transcript_repair_confidence": payload.get("transcript_repair_confidence"),
        "transcript_speakers": payload.get("transcript_speakers"),
        "transcript_repair_notes": payload.get("transcript_repair_notes"),
        "source_clip": payload.get("source_clip"),
        "transcript_repair_lines": payload.get("transcript_repair_lines"),
        "transcript_repair_audit": payload.get("transcript_repair_audit"),
        "transcript_status": payload.get("transcript_status"),
        "transcript_failure_reason": payload.get("transcript_failure_reason"),
        "source_inputs": payload.get("source_inputs"),
        "source_flow_version": payload.get("source_flow_version"),
        "source_fact_record": payload.get("source_fact_record"),
        "candidate_generation_state": payload.get("candidate_generation_state"),
        "collect_failure": payload.get("collect_failure"),
        "has_transcript": bool(transcript_main or transcript_raw or transcript_repaired),
        "has_repaired": bool(transcript_repaired),
        "transcript_raw": raw_display,
        "transcript_repaired": repaired_display,
        "transcript": main_display,
        "transcript_raw_chars": len(transcript_raw.replace("\n", "")),
        "transcript_repaired_chars": len(transcript_repaired.replace("\n", "")),
        "transcript_chars": len(transcript_main.replace("\n", "")),
    }


def export_story_files(
    *,
    source_id: str,
    row: dict[str, Any],
    config: Config | None = None,
) -> dict[str, str]:
    payload = cast(dict[str, Any], row.get("payload") or {})
    sid = str(source_id or row.get("source_id") or row.get("id"))
    transcript_raw = _load_transcript_text(source_id=sid, row=row, config=config)
    transcript_repaired = _load_repaired_transcript_text(
        source_id=sid,
        row=row,
        config=config,
    )
    transcript_main = _main_source_text(payload, transcript_repaired, transcript_raw)
    transcript_raw_display = format_transcript_display(transcript_raw)
    transcript_main_display = format_transcript_display(transcript_main)
    export = {
        "id": row.get("id"),
        "source": row.get("source"),
        "source_id": row.get("source_id"),
        "url": row.get("url"),
        "title": row.get("title"),
        "mechanism": row.get("mechanism"),
        "structure_type": row.get("structure_type"),
        "theme_family": row.get("theme_family"),
        "conflict_core": row.get("conflict_core"),
        "auto_score": row.get("auto_score"),
        "story_raw": payload.get("story_raw") or row.get("story_raw") or "",
        "source_type": payload.get("source_type"),
        "source_flow_version": payload.get("source_flow_version"),
        "source_fact_record": payload.get("source_fact_record"),
        "candidate_generation_state": payload.get("candidate_generation_state"),
        "collect_failure": payload.get("collect_failure"),
        "source_clip": payload.get("source_clip"),
        "transcript_repair_lines": payload.get("transcript_repair_lines"),
        "transcript_repair_audit": payload.get("transcript_repair_audit"),
        "funny_signal": payload.get("funny_signal"),
        "danmaku_laugh_ratio": payload.get("danmaku_laugh_ratio"),
        "comment_laugh_ratio": payload.get("comment_laugh_ratio"),
        "cute_not_funny": payload.get("cute_not_funny"),
        "scene_contract": payload.get("scene_contract"),
        "contract_confidence": payload.get("contract_confidence"),
        "transcript": transcript_main,
        "transcript_raw": transcript_raw,
        "transcript_repaired": transcript_repaired,
        "transcript_backend": row.get("transcript_backend"),
        "transcript_path": row.get("transcript_path"),
        "transcript_repaired_path": payload.get("transcript_repaired_path") if transcript_repaired else None,
        "transcript_repair_confidence": payload.get("transcript_repair_confidence"),
        "transcript_speakers": payload.get("transcript_speakers"),
        "transcript_repair_notes": payload.get("transcript_repair_notes"),
        "transcript_status": payload.get("transcript_status"),
        "transcript_failure_reason": payload.get("transcript_failure_reason"),
        "source_inputs": payload.get("source_inputs"),
        "beat": payload.get("beat"),
        "dialogue_seed": payload.get("dialogue_seed"),
        "closing_intent": payload.get("closing_intent"),
        "banned_literals": payload.get("banned_literals"),
        "funny_why": payload.get("funny_why"),
        "speaker_map_note": payload.get("speaker_map_note"),
        "extract_confidence": payload.get("extract_confidence"),
        "structure_confidence": payload.get("structure_confidence"),
        "structure_review_required": payload.get("structure_review_required", False),
        "dialogue_confidence": payload.get("dialogue_confidence"),
        "status": row.get("status"),
        "audit": payload.get("audit"),
        "review_outcome": review_outcome(payload) if row.get("status") == "rejected" else None,
        "content_review": current_content_review(payload),
    }
    out_dir = story_export_dir(config)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{sid}.json"
    md_path = out_dir / f"{sid}.md"
    json_path.write_text(
        json.dumps(export, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _tmp = export.get("audit"); audit = cast(dict[str, Any], _tmp) if isinstance(_tmp, dict) else {}
    md_lines = [
        f"# {export.get('title') or '金故事'}",
        "",
        f"- BV: {export.get('source_id')}",
        f"- URL: {export.get('url')}",
        f"- 机制: {export.get('mechanism')} / 结构: {export.get('structure_type')}",
        f"- auto_score: {export.get('auto_score')}",
        f"- status: {export.get('status') or 'active'}",
        f"- story_raw 字数: {len(str(export.get('story_raw') or ''))}",
        f"- 逐字稿字数: {len(transcript_main.replace(chr(10), ''))}",
        f"- 本轮提炼输入: {'、'.join(payload.get('source_inputs') or []) or '未记录'}",
        f"- 转写状态: {payload.get('transcript_status') or '未记录'}",
        f"- 转写失败原因: {payload.get('transcript_failure_reason') or '无'}",
        f"- funny_signal: {export.get('funny_signal')}",
        f"- 弹幕笑密度: {export.get('danmaku_laugh_ratio')}",
        f"- 热评笑反应: {export.get('comment_laugh_ratio')}",
    ]
    outcome = export.get("review_outcome")
    if isinstance(outcome, dict):
        md_lines.append("- 未入选类型: " + str(outcome.get("label") or "审核未通过"))
    content_review = export.get("content_review")
    if isinstance(content_review, dict):
        md_lines.extend(["", "## 内容复核", str(content_review.get("assessment") or ""),
                         "下一步：" + str(content_review.get("next_action") or ""),
                         "复核仅用于区分来源与候选问题，不自动改变机审分数或判为通过。", ""])
    generation_state = payload.get("candidate_generation_state")
    if generation_state in {"previous_attempt", "not_generated"}:
        md_lines.append("- 候选稿：本轮未生成新候选；已有结构和种子仅作历史参考。")
    failure = payload.get("collect_failure")
    if isinstance(failure, dict):
        md_lines.extend(["", "## 执行错误", str(failure.get("error") or failure.get("reason") or "未知错误")])
    audit_pass = audit.get("pass")
    if audit_pass is not None:
        md_lines.append(f"- 机审: {'通过' if audit_pass else '未通过'}")
    md_lines.extend(["", "## 机审"])
    if audit:
        md_lines.append(f"阶段: {audit.get('stage') or ''}")
        reasons = audit.get("reject_reasons") or audit.get("rule_reasons") or []
        if reasons:
            md_lines.append(f"原因: {'；'.join(str(r) for r in reasons)}")
        llm = audit.get("llm")
        if isinstance(llm, dict):
            md_lines.append(
                "LLM: "
                f"sibling={llm.get('sibling_fit')} "
                f"age={llm.get('age_fit')} "
                f"conflict={llm.get('conflict_usable')} "
                f"mapping={llm.get('mapping_fit')}"
            )
            note = str(llm.get("audit_notes") or "").strip()
            if note:
                md_lines.append(f"备注: {note}")
    else:
        md_lines.append("（无机审记录）")
    md_lines.extend(
        [
            "",
            "## 冲突核",
            str(export.get("conflict_core") or ""),
            "",
            "## 逐字稿（修复 + 说话人）",
            transcript_main_display or "（无）",
            "",
            "## ASR 原文",
            transcript_raw_display or "（无）",
            "",
            "## story_raw",
            str(export.get("story_raw") or "（空）"),
            "",
            "## scene_contract",
            format_scene_block(export.get("scene_contract") or {}),
            "",
            "## beat",
        ]
    )
    for i, beat in enumerate(export.get("beat") or [], 1):
        md_lines.append(f"{i}. {beat}")
    md_lines.extend(["", "## dialogue_seed"])
    for item in export.get("dialogue_seed") or []:
        md_lines.append(f"- {item.get('speaker')}: {item.get('intent')}")
    md_lines.extend(
        [
            "",
            "## 收束 / 禁词",
            f"收束: {export.get('closing_intent') or ''}",
            f"禁词: {'、'.join(export.get('banned_literals') or [])}",
            "",
            f"funny_why: {export.get('funny_why') or ''}",
            f"speaker_map_note: {export.get('speaker_map_note') or ''}",
        ]
    )
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def cleanup_gold_story_files(source_id: str, *, config: Config | None = None) -> list[str]:
    """删除金故事关联的逐字稿 / 导出 / 媒体缓存文件。"""
    cfg = config or Config()
    sid = str(source_id or "").strip()
    if not sid:
        return []
    base = cfg.gold_story_transcript_dir.parent
    ws = cfg.gold_story_media_workspace
    candidates = [
        cfg.gold_story_transcript_dir / f"{sid}.txt",
        cfg.gold_story_transcript_dir / f"{sid}.repaired.txt",
        base / "stories" / f"{sid}.json",
        base / "stories" / f"{sid}.md",
        base / "gold_chat" / f"{sid}.json",
        base / "gold_chat" / f"{sid}.md",
        base / "gold_chat" / f".{sid}.current",
        ws / "downloads" / f"{sid}.mp4",
        ws / "metadata" / f"{sid}.json",
        ws / "audio" / f"{sid}.wav",
    ]
    removed: list[str] = []
    for path in candidates:
        try:
            if path.is_file() or path.is_symlink():
                path.unlink()
                removed.append(str(path))
        except OSError:
            continue
    versions = base / "gold_chat" / ".versions" / sid
    if versions.is_dir():
        shutil.rmtree(versions)
        removed.append(str(versions))
    return removed
