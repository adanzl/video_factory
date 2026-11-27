"""N 类好笑维：设问、荒诞自洽、愣住。"""

from __future__ import annotations

from app.services.daily_story.story_types.n.validate import (
    n_structure_hits,
    source_question_chain_stages,
    stun_close_hit,
)


def collect_n_humor_issues(
    lines: list[str],
    speakers: list[str] | None = None,
    *, story: dict | None = None,
) -> list[str]:
    del speakers
    issues: list[str] = []
    if len(lines) < 6 or (isinstance(story, dict) and source_question_chain_stages(story)):
        return issues
    challenge, followup, reason = n_structure_hits(lines, story)
    if not challenge:
        issues.append("N缺设问/考验")
    if not followup:
        issues.append("N缺追问")
    if not reason:
        issues.append("N缺一本正经自洽")
    if not stun_close_hit(lines):
        issues.append("N缺愣住收束")
    return issues


def score_funniness_tail(
    lines: list[str],
    speakers: list[str] | None = None,
    *, story: dict | None = None,
) -> tuple[int, list[str]]:
    """N 好笑维：离谱答被追问后一本正经自洽噎住。"""
    del speakers
    if len(lines) < 6:
        return 0, []
    pts = 0
    pros: list[str] = []
    challenge, followup, reason = n_structure_hits(lines, story)

    if challenge and followup:
        pts += 3
        pros.append("设问追问链")
    elif followup:
        pts += 1
        pros.append("有追问")

    if reason:
        pts += 4
        pros.append("一本正经自洽")

    if stun_close_hit(lines):
        pts += 3
        pros.append("愣住收束")

    return min(pts, 10), pros
