"""gold_chat 本地补丁（M5/H、M2/C 结构）。"""

from __future__ import annotations

import re
from typing import Any

from app.services.gold_story.gold_chat.validate import (
    RE_AUTH_RULE_SLOT,
    RE_AUTH_VICTIM_DISTRESS,
    RE_AUTH_HIDER_DENY,
    RE_AUTH_HIDER_ACT,
    RE_FIGHT_QUESTION,
    RE_INJURY,
    RE_IODINE_CLOSE,
    RE_IODINE_INVENT,
    RE_M5_APOLOGY,
    RE_M5_AUTHORITY,
    RE_M5_ESCALATE,
    RE_M5_RULE,
    RE_M5_STUBBORN,
    RE_MOM_ASK,
    RE_MOM_BALANCE,
    RE_MOM_SOFT,
    RE_ONE_SIDED,
    _dialogue_rows,
    _iodine_close_line_index,
    _m5_phrase_hits,
    _parse_conflict_victim,
    _parse_fight_question_asker,
    _sibling_partner,
)


def _last_kid_idx_before_mom(
    rows: list[dict[str, Any]],
    first_mom: int,
) -> int:
    for j in range(first_mom - 2, -1, -1):
        if str(rows[j].get("speaker") or "") in {"昭昭", "灿灿"}:
            return j
    return -1


def _pick_m5_bridge_line(
    speaker: str,
    prev_line: str,
    next_line: str,
) -> tuple[str, str]:
    """连说打断只插中性短接话，不按「画/撕」编剧情。"""
    del prev_line, next_line
    alt = "昭昭" if speaker == "灿灿" else "灿灿"
    return alt, "嗯。"


_MAX_M5_CONSECUTIVE_FIXES = 8


def patch_m5_break_sibling_consecutive(
    story: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """M5+H：姐弟同人连说处插短接话，满足观感交替节奏。"""
    import copy

    from app.services.daily_story.dialogue_text import (
        DAILY_STORY_LINE_CHARS_MAX,
        dialogue_char_count,
    )

    rows = _dialogue_rows(story)
    if len(rows) < 2:
        return story, False
    out = copy.deepcopy(story)
    dlg = out.get("dialogue")
    if not isinstance(dlg, list):
        return story, False
    changed = False
    fixes = 0
    i = 1
    while i < len(dlg) and fixes < _MAX_M5_CONSECUTIVE_FIXES:
        a, b = dlg[i - 1], dlg[i]
        if not isinstance(a, dict) or not isinstance(b, dict):
            i += 1
            continue
        sa = str(a.get("speaker") or "").strip()
        sb = str(b.get("speaker") or "").strip()
        if sa not in ("昭昭", "灿灿") or sa != sb:
            i += 1
            continue
        prev_line = str(a.get("line") or "")
        next_line = str(b.get("line") or "")
        bridge_sp, bridge_ln = _pick_m5_bridge_line(sa, prev_line, next_line)
        if dialogue_char_count(bridge_ln) > DAILY_STORY_LINE_CHARS_MAX:
            i += 1
            continue
        dlg.insert(i, {"speaker": bridge_sp, "line": bridge_ln})
        changed = True
        fixes += 1
        i += 2
    return (out, True) if changed else (story, False)


_M5_RULE_AUTHORITY_PREFIX = "家规就是"
_RE_MOM_RULE_REF = re.compile(r"妈妈(?:说过|说|讲|告诉)")


def patch_m5_retaliation_action(
    story: dict[str, Any],
    *,
    conflict_text: str = "",
) -> tuple[dict[str, Any], bool]:
    """互毁缺当场动作：不在本地写死道具/台词，交精修或扩写反馈闭环。"""
    del conflict_text
    return story, False


def patch_m5_soften_premature_push_blame(
    story: dict[str, Any],
    *,
    conflict_text: str = "",
) -> tuple[dict[str, Any], bool]:
    """伤情句前昭昭「你推我」暗示受害方先推人；改为抱怨勿提前写推搡。"""
    import copy
    import re as _re

    victim = _parse_conflict_victim(conflict_text)
    if not victim:
        return story, False
    rows = _dialogue_rows(story)
    if len(rows) < 6:
        return story, False
    lines = [str(r.get("line") or "").strip() for r in rows]
    speakers = [str(r.get("speaker") or "").strip() for r in rows]
    victim_pushed_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp == victim and "推我" in line and RE_INJURY.search(line)
        ),
        next(
            (
                i
                for i, (sp, line) in enumerate(zip(speakers, lines))
                if sp == victim and _re.search(r"哎哟.*推|推.*疼|推.*破", line)
            ),
            -1,
        ),
    )
    if victim_pushed_i <= 0:
        return story, False

    out = copy.deepcopy(story)
    changed = False
    for i in range(victim_pushed_i):
        if speakers[i] != "昭昭":
            continue
        line = lines[i]
        if not _re.search(r"推我|你推", line):
            continue
        new_line = _re.sub(r"你推我干嘛[！!？?]*", "你干嘛凶我！", line)
        new_line = _re.sub(r"你推我[！!？?]*", "你干嘛凶我！", new_line)
        if new_line == line:
            new_line = "我就碰了一下，你干嘛凶我！"
        out["dialogue"][i]["line"] = new_line
        changed = True
    if not changed:
        return story, False
    return out, True


def patch_m5_denial_speaker_swap(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """服软方说了拒和/加码时，改由另一方 speaker（精修本地）。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 8:
        return story, False
    lines = [str(r.get("line") or "").strip() for r in rows]
    speakers = [str(r.get("speaker") or "").strip() for r in rows]
    mom_indices = [i for i, sp in enumerate(speakers, 1) if sp == "妈妈"]
    if not mom_indices:
        return story, False
    pre_mom_end = mom_indices[0]
    apology_speakers: set[str] = set()
    for i in range(1, pre_mom_end):
        sp = speakers[i - 1]
        if sp in {"昭昭", "灿灿"} and RE_M5_APOLOGY.search(lines[i - 1]):
            apology_speakers.add(sp)
    if not apology_speakers:
        return story, False
    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    changed = False
    for i in range(1, pre_mom_end):
        sp = speakers[i - 1]
        line = lines[i - 1]
        if sp not in apology_speakers:
            continue
        if not (RE_M5_STUBBORN.search(line) or RE_M5_ESCALATE.search(line)):
            continue
        dlg[i - 1]["speaker"] = _sibling_partner(sp)
        changed = True
    return out, changed


def patch_m5_rule_authority(
    story: dict[str, Any],
    *,
    max_line_chars: int = 30,
) -> tuple[dict[str, Any], bool]:
    """M5 立规句：仅把「妈妈说过」换成「家规就是」前缀；不整句换成 canonical。"""
    import copy

    rows = _dialogue_rows(story)
    if not rows:
        return story, False

    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    changed = False
    for item in dlg:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        if sp not in {"昭昭", "灿灿"}:
            continue
        line = str(item.get("line") or "").strip()
        if not line:
            continue
        if _RE_MOM_RULE_REF.search(line) and RE_M5_RULE.search(line):
            new_line = _RE_MOM_RULE_REF.sub(_M5_RULE_AUTHORITY_PREFIX, line)
            if new_line != line and len(new_line) <= max_line_chars:
                item["line"] = new_line
                changed = True
            continue
        if not RE_M5_RULE.search(line):
            continue
        if RE_M5_AUTHORITY.search(line):
            continue
        if line.startswith(_M5_RULE_AUTHORITY_PREFIX):
            continue
        candidate = f"{_M5_RULE_AUTHORITY_PREFIX}{line}"
        if len(candidate) <= max_line_chars:
            item["line"] = candidate
            changed = True
    return out, changed


def patch_m5_insert_authority_before_mom(
    story: dict[str, Any],
    *,
    max_line_chars: int = 30,
) -> tuple[dict[str, Any], bool]:
    """缺家规不本地补 canonical 台词，交精修/扩写反馈。"""
    del max_line_chars
    return story, False


def patch_ensure_injury_after_push(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """缺伤情不本地补固定喊疼句，交精修/扩写反馈。"""
    return story, False


def patch_m5_fix_pre_mom_sequence(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """妈妈问谁先动手须晚于服软+立规+拒和+加码（精修本地重排）。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 12:
        return story, False
    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    changed = False

    def _snapshot() -> tuple[list[str], list[str]]:
        ls = [str(r.get("line") or "").strip() for r in dlg]
        sps = [str(r.get("speaker") or "").strip() for r in dlg]
        return ls, sps

    lines, speakers = _snapshot()
    rule_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp in {"昭昭", "灿灿"}
            and RE_M5_AUTHORITY.search(line)
            and RE_M5_RULE.search(line)
        ),
        -1,
    )
    apology_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp in {"昭昭", "灿灿"} and RE_M5_APOLOGY.search(line)
        ),
        -1,
    )
    if rule_i >= 0 and apology_i > rule_i:
        dlg.insert(rule_i, dlg.pop(apology_i))
        changed = True
        lines, speakers = _snapshot()

    mom_ask_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp == "妈妈" and RE_MOM_ASK.search(line)
        ),
        -1,
    )
    if mom_ask_i < 0:
        return (out, changed) if changed else (story, False)
    after_mom = [
        i
        for i in range(mom_ask_i + 1, len(lines))
        if speakers[i] in {"昭昭", "灿灿"}
        and (
            RE_M5_STUBBORN.search(lines[i])
            or RE_M5_ESCALATE.search(lines[i])
        )
    ]
    if not after_mom:
        return (out, changed) if changed else (story, False)

    last_i = after_mom[-1]
    mom_row = dlg.pop(mom_ask_i)
    dlg.insert(last_i + 1, mom_row)
    return out, True


def patch_sanitize_iodine_line(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """碘伏收场句删 story_raw 未提 invent（录视频/发朋友圈）。"""
    import copy

    out = copy.deepcopy(story)
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("speaker") or "").strip() != "妈妈":
            continue
        line = str(item.get("line") or "").strip()
        if not RE_IODINE_CLOSE.search(line):
            continue
        if not RE_IODINE_INVENT.search(line):
            continue
        trimmed = re.sub(r"[，,]?我?(?:录|发).*$", "", line).strip("，, ")
        item["line"] = trimmed or "来，额头涂点碘伏消消毒。"
        changed = True
    return out, changed


def patch_trim_post_iodine_tail(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """碘伏/涂药妈妈句后删拖句 invent（精修本地，不手改 export）。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 12:
        return story, False
    lines = [str(r.get("line") or "").strip() for r in rows]
    iodine_idx = _iodine_close_line_index(lines)
    if iodine_idx <= 0 or iodine_idx >= len(rows):
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = list(rows[:iodine_idx])
    return out, True


def _trim_m5_merged_line(line: str) -> str:
    """一句内 M5 立规/拒和/加码合并 → 只保留立规段。"""
    raw = str(line or "").strip()
    if _m5_phrase_hits(raw) < 2:
        return raw
    m = re.search(
        r"((?:家规|规矩|规定).{0,24}?(?:谁先动手|先动手).{0,16}?[！!])",
        raw,
    )
    if m:
        return m.group(1)
    if RE_M5_STUBBORN.search(raw) and not RE_M5_ESCALATE.search(raw):
        m2 = re.search(r"[^！!]*不原谅[^！!]*[！!]?", raw)
        if m2:
            return m2.group(0).strip()
    if RE_M5_ESCALATE.search(raw) and not RE_M5_STUBBORN.search(raw):
        m3 = re.search(r"[^！!]*(?:道歉也没用|弄了好久|变不回来)[^！!]*[！!]?", raw)
        if m3:
            return m3.group(0).strip()
    return raw


def patch_split_m5_merged_line(
    story: dict[str, Any],
    *,
    max_line_chars: int = 30,
) -> tuple[dict[str, Any], bool]:
    """精修：M5 立规/拒和/加码同句合并时只保留立规（其余靠邻句/本地补拍）。"""
    import copy

    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for item in out["dialogue"]:
        if not isinstance(item, dict):
            continue
        if str(item.get("speaker") or "").strip() not in {"昭昭", "灿灿"}:
            continue
        line = str(item.get("line") or "").strip()
        if _m5_phrase_hits(line) < 2:
            continue
        trimmed = _trim_m5_merged_line(line)
        if trimmed and trimmed != line and len(trimmed) <= max_line_chars:
            item["line"] = trimmed
            changed = True
    return out, changed


def patch_fight_question_speaker(
    story: dict[str, Any],
    *,
    closing_intent: str = "",
) -> tuple[dict[str, Any], bool]:
    """精修：「还打不打架」speaker 对齐 closing_intent（允许改 speaker）。"""
    import copy

    asker = _parse_fight_question_asker(closing_intent)
    if not asker:
        return story, False
    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for item in out["dialogue"]:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "").strip()
        if not RE_FIGHT_QUESTION.search(line):
            continue
        sp = str(item.get("speaker") or "").strip()
        if sp != asker:
            item["speaker"] = asker
            changed = True
    return out, changed


# 站内人物关系只有姐弟一种（灿灿 = 10 岁姐姐、昭昭 = 7 岁弟弟）。源视频标题里的
# 关系标签按站内口径改写：**只换关系标签，内容词（抢娃娃/自砸头）原样保留**。
# 双胞胎/龙凤胎/兄妹/兄弟/姐妹 都不是站内关系 → 一律落回「姐弟」（不删除：删掉会丢
# 两人同框的关系锚点）。专家 2026-10-14 评审口径。
_METADATA_KINSHIP_REMAP: tuple[tuple[str, str], ...] = (
    ("双胞胎", "姐弟"),
    ("龙凤胎", "姐弟"),
    ("兄妹", "姐弟"),
    ("兄弟", "姐弟"),
    ("姐妹", "姐弟"),
    ("哥哥", "姐姐"),
    ("妹妹", "弟弟"),
)

# 其后紧跟的源稿标签不算主角色漏标（如「隔壁妹妹」「同学哥哥」）。
_THIRD_PARTY_PREFIXES = ("隔壁", "邻居", "同学", "朋友", "别人", "人家", "同事", "路人")

# 需要跟 theme 一起 remap 的元数据字段（不含对白正文：正文已由称谓 patch 处理）。
_KINSHIP_TEXT_FIELDS = ("scene_title", "key", "conflict_core", "punchline_explain")

# 单遍匹配用（长词优先，避免「兄妹」被拆）
_KINSHIP_REMAP_RE = re.compile(
    "|".join(
        re.escape(source)
        for source, _ in sorted(_METADATA_KINSHIP_REMAP, key=lambda item: -len(item[0]))
    )
)


def _after_third_party_prefix(text: str, index: int) -> bool:
    for size in (2, 1):
        if index >= size and text[index - size : index] in _THIRD_PARTY_PREFIXES:
            return True
    return False


def remap_source_kinship(text: str) -> str:
    """源稿关系标签 → 站内姐弟口径：双胞胎/兄妹/姐妹/兄弟 → 姐弟，哥哥 → 姐姐，妹妹 → 弟弟。

    只动关系标签，不动内容词；带第三方前缀（隔壁/同学…）的不动。
    单遍替换（替出的「姐弟/姐姐/弟弟」不再参与后续匹配，「龙凤胎兄妹」不会变成「姐弟姐弟」）。
    """
    out = str(text or "")
    if not out:
        return out
    mapping = dict(_METADATA_KINSHIP_REMAP)

    def _replace(match: re.Match[str]) -> str:
        if _after_third_party_prefix(out, match.start()):
            return match.group(0)
        return mapping[match.group(0)]

    remapped = _KINSHIP_REMAP_RE.sub(_replace, out)
    # 相邻两个标签（「龙凤胎兄妹」）会各替一次 → 收敛成一个「姐弟」
    while "姐弟姐弟" in remapped:
        remapped = remapped.replace("姐弟姐弟", "姐弟")
    return remapped


def remap_chat_kinship_metadata(
    story: dict[str, Any],
    *,
    theme: str,
) -> tuple[dict[str, Any], str, list[str]]:
    """落库前统一 remap：theme + 元数据字段的源稿关系标签 → 站内姐弟口径。

    返回 ``(story, theme, notes)``；notes 非空表示确实改写过（调用方记日志）。
    对白正文不在这里改（已有称谓 patch 按 banned_literals 处理），避免误伤第三方。
    """
    if story.get("gold_source_grounded") is True or story.get("gold_source_line_plan"):
        return story, theme, []

    import copy

    out = copy.deepcopy(story)
    notes: list[str] = []
    new_theme = remap_source_kinship(theme)
    if new_theme != theme:
        notes.append(f"theme: {theme!r} -> {new_theme!r}")
    for field in _KINSHIP_TEXT_FIELDS:
        value = out.get(field)
        if not isinstance(value, str) or not value:
            continue
        cleaned = remap_source_kinship(value)
        if cleaned != value:
            out[field] = cleaned
            notes.append(f"{field}: {value!r} -> {cleaned!r}")
    return out, new_theme, notes


def patch_remap_sibling_terms(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    import copy

    # Source contracts have already fixed the actual speakers and relations.
    # A blanket replacement would turn 昭昭 becoming 哥哥 into becoming 姐姐.
    if story.get("gold_source_grounded") is True or story.get("gold_source_line_plan"):
        return story, False

    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for item in out["dialogue"]:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "")
        if not line:
            continue
        new_line = (
            line.replace("哥哥", "姐姐")
            .replace("弟弟", "昭昭")
        )
        if new_line != line:
            item["line"] = new_line
            changed = True
    return out, changed


def patch_ensure_chorus_bukeda(
    story: dict[str, Any],
    *,
    closing_intent: str = "",
) -> tuple[dict[str, Any], bool]:
    """缺齐声「不打了」不本地插入固定句，交精修/扩写反馈。"""
    del closing_intent
    return story, False


def patch_fix_mom_ask_admission(
    story: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """缺承认句不本地写「弄花」固定台词，交精修/扩写反馈。"""
    return story, False


_KEEP_NE_CLOSE_MARKERS = ("八百个心眼子", "一招制敌", "灵魂拷问")


def _strip_trailing_ne(line: str) -> str:
    for punct in ("！", "!", "。", "?", "？"):
        if line.endswith(f"呢{punct}"):
            return line[:-2] + punct
    if line.endswith("呢"):
        return line[:-1]
    return line


def patch_trim_redundant_ne_suffix(
    story: dict[str, Any],
    *,
    max_ne_suffix: int = 6,
) -> tuple[dict[str, Any], list[str]]:
    """句尾「呢」过密时优先删昭昭侧冗余，保留收束点题与灿灿机语感。"""
    import copy

    out = copy.deepcopy(story)
    dialogue = out.get("dialogue")
    if not isinstance(dialogue, list) or not dialogue:
        return story, []

    def count_ne_suffixes() -> int:
        total = 0
        for item in dialogue:
            if not isinstance(item, dict):
                continue
            line = str(item.get("line") or "")
            if re.search(r"呢[！。!?？]$", line) or line.endswith("呢"):
                total += 1
        return total

    notes: list[str] = []
    changed = False
    while count_ne_suffixes() > max_ne_suffix:
        trimmed = False
        for item in dialogue:
            if not isinstance(item, dict):
                continue
            if str(item.get("speaker") or "").strip() != "昭昭":
                continue
            line = str(item.get("line") or "")
            if any(m in line for m in _KEEP_NE_CLOSE_MARKERS):
                continue
            if not (re.search(r"呢[！。!?？]$", line) or line.endswith("呢")):
                continue
            new = _strip_trailing_ne(line)
            if new == line:
                continue
            item["line"] = new
            notes.append(f"去冗余呢：{line[:14]}")
            changed = True
            trimmed = True
            break
        if not trimmed:
            break

    if not changed:
        return story, []
    opening = out.get("discovery_opening")
    if isinstance(opening, list) and dialogue:
        first = dialogue[0]
        if isinstance(first, dict) and opening:
            opening[0] = dict(first)
    return out, notes


def patch_dedupe_ne_suffix(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """句尾「呢呢」叠字 → 单「呢」。"""
    import copy

    out = copy.deepcopy(story)
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "")
        if not line.endswith("呢呢"):
            continue
        item["line"] = line[:-1]
        changed = True
    return (out, True) if changed else (story, False)


# 源稿站外称谓 → 站内角色名。
# 注意：站内「姐姐」是产品要求的合法称呼（见 gold_chat/prompts.py
# 「昭昭口中禁止直呼灿灿，一律称姐姐」），不得反向替换成「灿灿」，
# 否则会抹掉姐弟关系。这里只处理源稿称谓。
_KINSHIP_REPLACEMENTS = {
    "哥哥": "灿灿",
    "妹妹": "昭昭",
    "弟弟": "昭昭",
}


def patch_clamp_chat_key(story: dict[str, Any]) -> dict[str, Any]:
    """key 硬卡 2–8 字：称谓替换/点题补丁会把 key 撑长，验收前先本地截断。

    #144 实测：逐拍稿 key 原本 8 字，换称谓补丁后变 9 字，结构分 80 仍被判
    「key 须2–8字，当前9字」，白烧一轮修稿预算。
    """
    from app.services.daily_story.prompts import DAILY_STORY_KEY_CHARS_MAX

    out = dict(story)
    key = str(out.get("key") or "").strip()
    if len(key) > DAILY_STORY_KEY_CHARS_MAX:
        out["key"] = key[:DAILY_STORY_KEY_CHARS_MAX].strip()
    return out


def patch_replace_banned_kinship(
    story: dict[str, Any],
    *,
    banned_literals: list[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """禁词含亲属称谓时，落回站内角色名，避免整稿重抽。"""
    import copy

    terms = [
        str(item).strip()
        for item in (banned_literals or [])
        if str(item).strip() in _KINSHIP_REPLACEMENTS
    ]
    if not terms:
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "")
        new_line = line
        for term in terms:
            new_line = new_line.replace(term, _KINSHIP_REPLACEMENTS[term])
        if new_line != line:
            item["line"] = new_line
            changed = True
    return (out, True) if changed else (story, False)


def patch_fix_role_pronouns(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """妈妈台词：推他/推她 → 推姐姐；避免性别称谓错位。"""
    import copy

    out = copy.deepcopy(story)
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("speaker") or "").strip() != "妈妈":
            continue
        line = str(item.get("line") or "")
        new_line = (
            line.replace("推他", "推姐姐")
            .replace("推她", "推姐姐")
            .replace("原谅他", "原谅昭昭")
        )
        if new_line != line:
            item["line"] = new_line
            changed = True
    return out, changed


def patch_strip_mom_fight_question(
    story: dict[str, Any],
    *,
    closing_intent: str = "",
) -> tuple[dict[str, Any], bool]:
    """closing_intent 指定灿灿问时，删妈妈句内重复「还打不打架」。"""
    import copy

    asker = _parse_fight_question_asker(closing_intent)
    if asker != "灿灿":
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("speaker") or "").strip() != "妈妈":
            continue
        line = str(item.get("line") or "").strip()
        if not RE_FIGHT_QUESTION.search(line):
            continue
        trimmed = RE_FIGHT_QUESTION.sub("", line).strip("，, ")
        item["line"] = trimmed or "好了。"
        changed = True
    return out, changed


def patch_fix_mom_balance_line(
    story: dict[str, Any],
    *,
    conflict_text: str = "",
) -> tuple[dict[str, Any], bool]:
    """妈妈第二句定责：先点先动手方，再点受害方报复，禁单边原谅。"""
    import copy

    victim = _parse_conflict_victim(conflict_text)
    if not victim:
        return story, False
    rows = _dialogue_rows(story)
    mom_rows: list[tuple[int, str]] = []
    for i, row in enumerate(rows):
        if str(row.get("speaker") or "").strip() != "妈妈":
            continue
        line = str(row.get("line") or "").strip()
        if RE_MOM_ASK.search(line) or "住手" in line or "别打" in line:
            continue
        mom_rows.append((i, line))
    if not mom_rows:
        return story, False
    out = copy.deepcopy(story)
    changed = False
    for target_idx, line in mom_rows:
        if RE_MOM_BALANCE.search(line) and victim in line and "互相" not in line:
            continue
        if RE_ONE_SIDED.search(line) or (
            "原谅" in line and victim not in line
        ):
            new_line = (
                f"昭昭先撕不对，{victim}你也别撕回去。推人不对，额头先处理。"
            )
        elif "也有错" in line or RE_MOM_SOFT.search(line) or "互相" in line:
            new_line = (
                f"昭昭先撕不对，{victim}你也别撕回去。推人不对，额头先处理。"
            )
        elif "推" in line and victim not in line:
            new_line = (
                f"昭昭先撕不对，{victim}你也别撕回去。"
                f"推{victim}不对，额头先处理。"
            )
        else:
            continue
        new_line = f"昭昭先撕不对，{victim}别撕回去。先处理伤口。"
        out["dialogue"][target_idx]["line"] = new_line
        changed = True
    if not changed:
        return story, False
    return out, True


def patch_m5_move_rule_before_denial(
    story: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """M5 立规句移到首句拒和/加码之前。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 10:
        return story, False
    lines = [str(r.get("line") or "").strip() for r in rows]
    speakers = [str(r.get("speaker") or "").strip() for r in rows]
    rule_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp in {"昭昭", "灿灿"}
            and RE_M5_AUTHORITY.search(line)
            and RE_M5_RULE.search(line)
        ),
        -1,
    )
    deny_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp in {"昭昭", "灿灿"}
            and (RE_M5_STUBBORN.search(line) or RE_M5_ESCALATE.search(line))
        ),
        -1,
    )
    if rule_i < 0 or deny_i < 0 or rule_i < deny_i:
        return story, False
    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    dlg.insert(deny_i, dlg.pop(rule_i))
    return out, True


def patch_trim_closing_invent(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """删 story_raw 未提 invent：拉钩/小狗/一起重画等。"""
    import copy
    import re as _re

    inv = _re.compile(r"拉钩|谁打谁|小狗|一起重画|交换礼物")
    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    kept: list[dict] = []
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            continue
        line = str(item.get("line") or "").strip()
        if inv.search(line):
            changed = True
            continue
        kept.append(item)
    if not changed:
        return story, False
    out["dialogue"] = kept
    return out, True


def patch_remove_mom_forced_forgive(
    story: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """删妈妈「道歉了就要原谅」类单边逼和句。"""
    import copy

    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    kept: list[dict] = []
    changed = False
    for item in out.get("dialogue") or []:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        if str(item.get("speaker") or "").strip() != "妈妈":
            kept.append(item)
            continue
        line = str(item.get("line") or "").strip()
        if "就要原谅" in line or "道歉了就要" in line:
            changed = True
            continue
        kept.append(item)
    if not changed:
        return story, False
    out["dialogue"] = kept
    return out, True


def patch_m5_remove_premature_mom_blame(
    story: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """删妈妈问谁先动手之前的定责/扯平句（精修本地）。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 12:
        return story, False
    lines = [str(r.get("line") or "").strip() for r in rows]
    speakers = [str(r.get("speaker") or "").strip() for r in rows]
    mom_ask_i = next(
        (
            i
            for i, (sp, line) in enumerate(zip(speakers, lines))
            if sp == "妈妈" and RE_MOM_ASK.search(line)
        ),
        -1,
    )
    if mom_ask_i <= 0:
        return story, False
    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    changed = False
    for i in range(mom_ask_i - 1, -1, -1):
        if speakers[i] != "妈妈":
            continue
        line = lines[i]
        if RE_MOM_ASK.search(line):
            break
        if (
            "也有错" in line
            or "该道歉" in line
            or RE_MOM_SOFT.search(line)
            or RE_ONE_SIDED.search(line)
        ):
            dlg.pop(i)
            changed = True
    if not changed:
        return story, False
    return out, True


def apply_m5_h_local_patches(
    story: dict[str, Any],
    *,
    closing_intent: str = "",
    conflict_text: str = "",
) -> tuple[dict[str, Any], bool]:
    """M5+H 精修本地补丁：称谓 → 定责 → 立规 → 拆合并 → 问句 speaker → 齐声 → 加码 → 碘伏后删尾。"""
    from app.services.gold_story.gold_chat.source_structure import is_source_grounded_dialogue
    if is_source_grounded_dialogue(story):
        from copy import deepcopy
        return deepcopy(story), False
    data, c0 = patch_remap_sibling_terms(story)
    data, c0b = patch_fix_role_pronouns(data)
    data, c0c = patch_fix_mom_balance_line(data, conflict_text=conflict_text)
    data, c1 = patch_m5_rule_authority(data)
    data, c1r = patch_m5_move_rule_before_denial(data)
    data, c2 = patch_split_m5_merged_line(data)
    data, c2b = patch_m5_retaliation_action(data, conflict_text=conflict_text)
    data, c2c = patch_m5_soften_premature_push_blame(data, conflict_text=conflict_text)
    data, c3b = patch_strip_mom_fight_question(data, closing_intent=closing_intent)
    data, c3 = patch_fight_question_speaker(data, closing_intent=closing_intent)
    data, c4 = patch_ensure_chorus_bukeda(data, closing_intent=closing_intent)
    data, c5 = patch_m5_pre_mom_escalation(data)
    data, c7 = patch_ensure_injury_after_push(data)
    data, c8 = patch_m5_fix_pre_mom_sequence(data)
    data, c8b = patch_m5_remove_premature_mom_blame(data)
    data, c8c = patch_remove_mom_forced_forgive(data)
    data, c1b = patch_m5_insert_authority_before_mom(data)
    data, c0d = patch_m5_denial_speaker_swap(data)
    data, c8d = patch_fix_mom_ask_admission(data)
    data, c9 = patch_sanitize_iodine_line(data)
    data, c9b = patch_trim_closing_invent(data)
    data, c6 = patch_trim_post_iodine_tail(data)
    data, c10 = patch_dedupe_ne_suffix(data)
    return (
        data,
        c0
        or c0b
        or c0d
        or c0c
        or c1
        or c1r
        or c1b
        or c2
        or c2b
        or c2c
        or c3
        or c3b
        or c4
        or c5
        or c7
        or c8
        or c8b
        or c8c
        or c8d
        or c9
        or c9b
        or c6
        or c10,
    )


def patch_m5_pre_mom_escalation(story: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """缺拒和/加码不本地补拍固定台词，交精修/扩写反馈。"""
    return story, False


# 短 seed gold_chat：点题/closing 后另起第二轮（角色反转续写）
_SHORT_SEED_MAX = 12
_POST_CLOSE_TRIM_TYPES = frozenset({"C", "I", "L", "N"})
_I_POST_CLOSE_TAIL_ALLOW = 2
RE_GOLD_HOLDER_WANT = re.compile(
    r"帮我夹|够不着|馋这一口|我也想吃|给我夹|分我半|换一口|我说不吃是客气"
)
RE_GOLD_WANTER_GUARD = re.compile(
    r"我的盘|别盯.*盘|在我嘴里|你自己去夹|你手短|看我吃多好|你得意啥|小滑头"
)


def _gold_close_keywords(
    chat: dict[str, Any],
    payload: dict[str, Any],
) -> list[str]:
    """点题/closing 锚词：scene_title、key、末条 seed intent 短语。"""
    kws: list[str] = []
    for field in ("scene_title", "key"):
        v = str(chat.get(field) or "").strip()
        if len(v) >= 3:
            kws.append(v)
    seed = payload.get("dialogue_seed")
    if isinstance(seed, list) and seed:
        last = seed[-1]
        if isinstance(last, dict):
            intent = str(last.get("intent") or "")
            for m in re.finditer(r"[\u4e00-\u9fff]{4,}", intent):
                kws.append(m.group())
    seen: set[str] = set()
    out: list[str] = []
    for k in kws:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _find_gold_close_line_index(
    dialogue: list[dict[str, Any]],
    keywords: list[str],
) -> int:
    if not keywords:
        return -1
    ordered = sorted(keywords, key=len, reverse=True)
    n = len(dialogue)
    tail_start = max(0, int(n * 0.55))
    for kw in ordered:
        if len(kw) < 4:
            continue
        for i in range(n - 1, tail_start - 1, -1):
            line = str(dialogue[i].get("line") or "")
            if kw in line:
                return i
    for kw in ordered:
        for i in range(n - 1, -1, -1):
            line = str(dialogue[i].get("line") or "")
            if kw in line:
                return i
    return -1


def _beat_holder_wanter(beat_chain: list[Any] | None) -> tuple[str, str]:
    if not isinstance(beat_chain, list) or len(beat_chain) < 2:
        return "", ""
    b0, b1 = beat_chain[0], beat_chain[1]
    if not isinstance(b0, dict) or not isinstance(b1, dict):
        return "", ""
    return (
        str(b0.get("speaker") or "").strip(),
        str(b1.get("speaker") or "").strip(),
    )


def _tail_role_flipped(
    tail: list[dict[str, Any]],
    *,
    holder: str,
    wanter: str,
) -> bool:
    if not tail or not holder or not wanter:
        return False
    holder_wants = False
    wanter_guards = False
    for item in tail:
        sp = str(item.get("speaker") or "").strip()
        line = str(item.get("line") or "")
        if sp == holder and RE_GOLD_HOLDER_WANT.search(line):
            holder_wants = True
        if sp == wanter and RE_GOLD_WANTER_GUARD.search(line):
            wanter_guards = True
    return holder_wants and wanter_guards


def patch_gold_chat_post_close_tail(
    story: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
    structure_type: str = "",
    mechanism: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """seed 点题/closing 落实后删角色反转拖尾（M2+C 等短 seed 金稿）。"""
    import copy

    st = str(structure_type or story.get("story_type") or "").strip().upper()
    if st not in _POST_CLOSE_TRIM_TYPES:
        return story, []
    payload = payload if isinstance(payload, dict) else {}
    seed = payload.get("dialogue_seed")
    if isinstance(seed, list) and len(seed) > _SHORT_SEED_MAX:
        return story, []

    rows = _dialogue_rows(story)
    if len(rows) < 8:
        return story, []

    # I：制敌后拖尾——够字数硬裁，否则交给 patch_i 末段锚定（保篇幅）
    if st == "I":
        from app.services.daily_story.prompts import (
            DAILY_STORY_BODY_CHARS_MIN,
            dialogue_total_chars,
        )
        from app.services.daily_story.story_types.i.validate import RE_WIN_STUBBORN

        win_indices = [
            i
            for i, r in enumerate(rows)
            if RE_WIN_STUBBORN.search(str(r.get("line") or ""))
        ]
        if not win_indices:
            return story, []
        win_idx = win_indices[0]  # 首次制敌，防第二轮
        keep_end = win_idx + 1 + _I_POST_CLOSE_TAIL_ALLOW
        if len(rows) <= keep_end:
            return story, []
        kept = rows[:keep_end]
        from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN

        candidate = dict(story)
        candidate["dialogue"] = kept
        if len(kept) < CHAT_LINE_COUNT_MIN:
            return story, []
        if dialogue_total_chars(candidate) < DAILY_STORY_BODY_CHARS_MIN:
            return story, []
        out = copy.deepcopy(story)
        out["dialogue"] = kept
        dropped = len(rows) - keep_end
        return out, [f"gold_chat删I制敌后拖尾({dropped}句)"]

    keywords = _gold_close_keywords(story, payload)
    close_idx = _find_gold_close_line_index(rows, keywords)
    if close_idx < 0 or close_idx >= len(rows) - 1:
        return story, []

    tail = rows[close_idx + 1 :]
    sc = payload.get("scene_contract")
    if not isinstance(sc, dict):
        sc = {}
    beat_chain = sc.get("beat_chain") or payload.get("beat_chain") or []
    holder, wanter = _beat_holder_wanter(beat_chain)
    mech = str(mechanism or payload.get("mechanism") or "").strip().upper()

    should_trim = _tail_role_flipped(tail, holder=holder, wanter=wanter)
    if not should_trim and mech == "M2" and st == "C":
        should_trim = True
    if not should_trim and st == "C" and len(tail) >= 4:
        should_trim = True

    if not should_trim:
        return story, []

    kept = rows[: close_idx + 1]
    # 抽象安全下限：删尾后须仍满足 hard validate 同源门槛，避免短稿被剪穿
    from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN
    from app.services.daily_story.prompts import (
        DAILY_STORY_BODY_CHARS_MIN,
        dialogue_total_chars,
    )

    candidate = dict(story)
    candidate["dialogue"] = kept
    if len(kept) < CHAT_LINE_COUNT_MIN:
        return story, []
    if dialogue_total_chars(candidate) < DAILY_STORY_BODY_CHARS_MIN:
        return story, []

    out = copy.deepcopy(story)
    out["dialogue"] = kept
    dropped = len(rows) - close_idx - 1
    return out, [f"gold_chat删点题后拖尾({dropped}句)"]


# M2+C 结构：对齐现有 C 类 layer/boomerang scorer（不改 quality.py）
# M2+C 整件物（肉/吃商）=#24 校准域；牛奶/公平类勿套 #24 收束与再堵来回
_M2_C_MEAT_MARKERS = re.compile(r"肉|吃商|八百|心眼|分肉|夹.{0,2}块|盘里")
_M2_C_FAIR_MARKERS = re.compile(r"牛奶|公平|陷阱|让给|让出|偏心眼")


def m2_c_meat_whole_item_context(
    story: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
) -> bool:
    """True=走 #24 肉战 patch；False=非整件肉（如牛奶公平），禁硬贴吃商/八百。"""
    payload = payload if isinstance(payload, dict) else {}
    sc = payload.get("scene_contract")
    if not isinstance(sc, dict):
        sc = {}
    blob = "".join(
        str(story.get(k) or "")
        for k in ("scene_title", "setting", "conflict_core", "key")
    ) + str(sc.get("object") or "") + str(sc.get("conflict") or "")
    if _M2_C_FAIR_MARKERS.search(blob):
        return False
    return bool(_M2_C_MEAT_MARKERS.search(blob))


_RE_M2_C1 = re.compile(r"凭什么|归谁|谁先|应该给我|你抢")


def _m2_c_layer_blob(rows: list[dict[str, Any]]) -> str:
    return "".join(str(r.get("line") or "") for r in rows)


def _m2_c_snack_snack_name(story: dict[str, Any], payload: dict[str, Any] | None) -> str:
    blob = _m2_c_layer_blob(_dialogue_rows(story))
    if "薯片" in blob:
        return "薯片"
    if isinstance(payload, dict):
        obj = str(
            payload.get("object")
            or (payload.get("scene_contract") or {}).get("object")
            or ""
        )
        if "薯片" in obj:
            return "薯片"
    return "零食"


def _m2_c_is_snack_homework_ctx(
    story: dict[str, Any],
    *,
    meat_ctx: bool,
    payload: dict[str, Any] | None = None,
) -> bool:
    if meat_ctx:
        return False
    rows = _dialogue_rows(story)
    blob = _m2_c_layer_blob(rows)
    sc = ""
    if isinstance(payload, dict):
        sc = str(
            (payload.get("scene_contract") or {}).get("object")
            or payload.get("object")
            or ""
        )
        sc += str(
            (payload.get("scene_contract") or {}).get("conflict")
            or payload.get("conflict")
            or ""
        )
    hay = blob + sc + str(story.get("scene_title") or "")
    has_snack = bool(re.search(r"零食|薯片", hay))
    has_hw = bool(re.search(r"作业|本子", hay))
    return has_snack and has_hw


def patch_m2_c_snack_beat_rebuild(
    story: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
    boom_sp: str = "昭昭",
    last_sp: str = "灿灿",
) -> tuple[dict[str, Any], list[str]]:
    """零食+作业本 M2+C：按 beat 重建对白（禁吃肉赛规模板/垫词堆砌）。"""
    import copy

    snack = _m2_c_snack_snack_name(story, payload)
    out = copy.deepcopy(story)
    out["dialogue"] = [
        {
            "speaker": "灿灿",
            "line": f"沙发上这包{snack}归我，作业本归你，公平吧？",
        },
        {"speaker": "昭昭", "line": "凭什么你偷吃我的零食还定规矩？"},
        {"speaker": "灿灿", "line": "谁拿到算谁的才算数，你抢不到。"},
        {"speaker": "昭昭", "line": "那我拿到作业本，本子归我才算？"},
        {"speaker": "灿灿", "line": "本子不算！还得我攥手里才算真正归我。"},
        {"speaker": "昭昭", "line": "你一条接一条说，哪条作数啊？"},
        {"speaker": "灿灿", "line": "你敢撕本子，我就把零食全吃光！"},
        {"speaker": "昭昭", "line": "之前说过的，规矩是你自己定的。"},
        {"speaker": "灿灿", "line": "你撕了我也交不了差，零食你也保不住！"},
        {"speaker": "昭昭", "line": "那我先不撕，你还认不认这规矩？"},
        {"speaker": "灿灿", "line": "认什么呀，零食本来就是我的。"},
        {"speaker": "昭昭", "line": "本子我放下了，你说话算不算数？"},
        {"speaker": "灿灿", "line": f"别撕啦，{snack}给你还不行吗。"},
        {
            "speaker": boom_sp or "昭昭",
            "line": f"你刚说「{snack}归我，作业本归你」，说不通！",
        },
        {
            "speaker": last_sp or "灿灿",
            "line": "下次我先写在纸上，看你怎么钻空子啊。",
        },
    ]
    # 末两句 speaker 已按 closing；若 boom/last 同人则兜底交替
    if out["dialogue"][-1]["speaker"] == out["dialogue"][-2]["speaker"]:
        out["dialogue"][-1]["speaker"] = (
            "灿灿" if out["dialogue"][-2]["speaker"] == "昭昭" else "昭昭"
        )
    out["punchline_explain"] = (
        "C类：昭昭用灿灿刚立的规矩回旋镖堵住，灿灿语塞求饶，末句嘴硬约下次。"
    )
    title = str(out.get("scene_title") or story.get("scene_title") or "").strip()
    if title and not str(out.get("key") or "").strip():
        # 与 validate 的 2–8 字硬卡同口径；旧实现切 12 字，C 类补出来的 key
        # 会被自己的校验判死。
        out["key"] = title[:8]
    if not str(out.get("key") or "").strip():
        out["key"] = "零食作业战"
    if not str(out.get("scene_title") or "").strip():
        out["scene_title"] = str(out.get("key") or "零食作业战")
    if not str(out.get("setting") or "").strip():
        out["setting"] = "家中客厅，灿灿端着零食盒，昭昭攥着作业本"
    elif not re.search(r"厅|沙发|桌", str(out.get("setting") or "")):
        out["setting"] = f"客厅，{out['setting']}"
    from app.services.daily_story.prompts import sync_discovery_opening_from_dialogue

    sync_discovery_opening_from_dialogue(out)
    return out, ["M2+C零食战beat重建"]


def m2_c_snack_rebuild_fallback_eligible(
    story: dict[str, Any],
    *,
    last_err: str = "",
    payload: dict[str, Any] | None = None,
) -> bool:
    """扩写耗尽后是否允许零食模板重建：仅结构分/截断类失败，且原稿未呈完整零食战形态。"""
    from app.services.daily_story.story_types.quality import RE_BOOMERANG_RULE

    err = str(last_err or "")
    if not (
        err.startswith("structure_score:")
        or "截断" in err
        or "truncat" in err.lower()
        or err.startswith("align_refine_failed:")
        or err.startswith("align_structural:")
    ):
        return False
    meat_ctx = m2_c_meat_whole_item_context(story, payload=payload)
    if not _m2_c_is_snack_homework_ctx(
        story, meat_ctx=meat_ctx, payload=payload
    ):
        return False
    rows = _dialogue_rows(story)
    blob = _m2_c_layer_blob(rows)
    has_boom = bool(RE_BOOMERANG_RULE.search(blob)) or "说不通" in blob
    # 已较长且含回旋镖形态：勿整篇覆盖
    if len(rows) >= 12 and has_boom:
        return False
    return True


def patch_m2_c_structure(
    story: dict[str, Any],
    *,
    structure_type: str = "",
    mechanism: str = "",
    theme: str = "",
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """M2+C 机械 normalize：称谓/你刚才→你刚说、setting、剥垫词、清杂引。

    缺 C1 / 末段回旋镖只记 notes，不本地编句；交扩写/精修反馈闭环。
    不写开场「沙发上」、不 prepend C4、不本地扩句/补赛规。
    整篇零食 beat 重建仅 expand 耗尽兜底见 ``patch_m2_c_snack_beat_rebuild``。
    """
    import copy

    del theme  # 调用方兼容；主题锚不再本地改写 conflict_core

    if story.get("gold_source_line_plan"):
        # 来源角色与事件顺序已经锁定，不能再按收束关键词猜回旋镖说话人。
        return story, []

    st = str(structure_type or story.get("story_type") or "").strip().upper()
    mech = str(mechanism or "").strip().upper()
    if st != "C" or mech != "M2":
        return story, []

    out = copy.deepcopy(story)
    rows = _dialogue_rows(out)
    if len(rows) < 8:
        return out, []

    meat_ctx = m2_c_meat_whole_item_context(out, payload=payload)
    notes: list[str] = []
    changed = False
    closing = ""
    if isinstance(payload, dict):
        closing = str(
            payload.get("closing_intent")
            or (payload.get("scene_contract") or {}).get("closing_intent")
            or ""
        )
    # closing「昭昭用…回旋镖…灿灿嘴硬」→ 回旋镖 speaker=昭昭，末句=灿灿
    boom_sp = "昭昭" if "昭昭" in closing and "回旋镖" in closing else "灿灿"
    if "灿灿" in closing and "回旋镖" in closing and "昭昭用" not in closing:
        boom_sp = "灿灿"
    last_sp = "灿灿" if "灿灿嘴硬" in closing else ("昭昭" if "昭昭嘴硬" in closing else "")

    # setting 缺地点会扣开场分
    setting = str(out.get("setting") or "").strip()
    if setting and not re.search(r"厅|房|桌|沙发|厨房|门口|床", setting):
        out["setting"] = f"客厅，{setting}"
        notes.append("M2+C补setting地点")
        changed = True
    elif not setting:
        out["setting"] = "客厅"
        notes.append("M2+C补setting")
        changed = True

    # punchline_explain → C类前缀（不写死单篇解释）
    explain = str(out.get("punchline_explain") or "").strip()
    if explain and not explain.startswith("C类"):
        out["punchline_explain"] = f"C类：{explain}"
        notes.append("M2+C punchline→C类")
        changed = True

    for item in rows:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        line = str(item.get("line") or "").strip()
        if not line:
            continue
        new_line = line

        if "你刚才" in new_line:
            new_line = new_line.replace("你刚才不是", "你刚说").replace("你刚才说", "你刚说")
            new_line = new_line.replace("你刚才", "你刚说")
        new_line = re.sub(r"你刚说+", "你刚说", new_line)
        if sp == "灿灿" and "妈妈说" in new_line:
            new_line = new_line.replace("妈妈说", "之前说过")
        if "妈妈说过" in new_line:
            new_line = new_line.replace("妈妈说过", "之前说过")

        if new_line != line:
            item["line"] = new_line
            changed = True

    rows = _dialogue_rows(out)

    # C1：缺争归属只记 note，不改写对白
    c1_ok = False
    for item in rows[:3]:
        if str(item.get("speaker") or "") != "昭昭":
            continue
        ln = str(item.get("line") or "")
        if _RE_M2_C1.search(ln):
            c1_ok = True
            break
    if not c1_ok:
        notes.append("M2+C缺C1争归属")

    # 开场对白禁旁白定格起句
    for item in rows[:2]:
        ln = str(item.get("line") or "").strip()
        stripped = re.sub(
            r"^(?:客厅|厨房|卧室|沙发|门口|餐桌)(?:前|里|旁|边)?[，,]\s*",
            "",
            ln,
        )
        if stripped != ln and stripped:
            item["line"] = stripped
            notes.append("M2+C剥开场旁白定格")
            changed = True

    # 清误注入的整件物赛规；不在本地补新赛规台词
    rows = _dialogue_rows(out)
    snack_ctx = _m2_c_is_snack_homework_ctx(
        out, meat_ctx=meat_ctx, payload=payload
    )
    if snack_ctx:
        for item in rows:
            ln = str(item.get("line") or "")
            if not re.search(r"举过头顶|证明三次|光抱着不行", ln):
                continue
            new_ln = re.sub(r"光抱着不行，得举过头顶才算！?", "", ln)
            new_ln = re.sub(
                r"还得证明三次才算真正拿到！?",
                "",
                new_ln,
            ).strip("，, ")
            if new_ln and new_ln != ln:
                item["line"] = new_ln[:24]
                notes.append("M2+C清无关才算模板")
                changed = True

    from app.services.daily_story.story_types.quality import RE_BOOMERANG_RULE

    rows = _dialogue_rows(out)
    tail_rows = rows[-4:] if len(rows) >= 4 else rows
    tail_blob = _m2_c_layer_blob(tail_rows)

    def _tail_has_boomerang() -> bool:
        return bool(RE_BOOMERANG_RULE.search(tail_blob)) or "说不通" in tail_blob

    # 末句：只纠 speaker / 去「哼」
    if last_sp and rows:
        last = rows[-1]
        if str(last.get("speaker") or "") != last_sp:
            last["speaker"] = last_sp
            notes.append("M2+C末句嘴硬speaker")
            changed = True
        last_ln = str(last.get("line") or "")
        if "哼" in last_ln:
            trimmed = re.sub(r"哼[，,]?", "", last_ln).strip("，, ")
            if trimmed and trimmed != last_ln:
                last["line"] = trimmed[:24]
                notes.append("M2+C末句去哼")
                changed = True

    rows = _dialogue_rows(out)
    if not _tail_has_boomerang():
        notes.append("M2+C缺末段回旋镖")
    elif len(rows) >= 2:
        prev = rows[-2]
        prev_ln = str(prev.get("line") or "")
        if (
            RE_BOOMERANG_RULE.search(prev_ln) or "说不通" in prev_ln
        ) and str(prev.get("speaker") or "") != boom_sp:
            prev["speaker"] = boom_sp
            notes.append("M2+C回旋镖speaker")
            changed = True

    rows = _dialogue_rows(out)
    if len(rows) >= 2:
        prev = rows[-2]
        for item in rows[-4:-2] + rows[-1:]:
            ln = str(item.get("line") or "")
            if not re.search(r"你刚说|你说的|你不是说", ln):
                continue
            if item is prev:
                continue
            trimmed = re.sub(
                r"(不行[！!])?(?:你刚说|你说的|你不是说)[^，。！?]{0,16}",
                "",
                ln,
            ).strip("，, ")
            if trimmed and trimmed != ln:
                item["line"] = trimmed[:24]
                notes.append("M2+C清尾段杂引")
                changed = True

    # 剥垫字叠词：只清「现在/立刻/马上/快点」连拍，保留单次「真的/不行/啊/吧」
    rows = _dialogue_rows(out)
    for item in rows:
        ln = str(item.get("line") or "")
        new_ln = re.sub(r"(真的啊)+", "真的", ln)
        new_ln = re.sub(r"(不行吧)+", "不行", new_ln)
        new_ln = re.sub(r"(?:立刻|马上|现在|快点){2,}", "", new_ln)
        new_ln = re.sub(
            r"(?:现在|立刻|马上|快点)+(真的|不行|啊|吧)?([！。？!]?)$",
            r"\1\2",
            new_ln,
        )
        new_ln = new_ln.strip("，, ")
        if new_ln and new_ln != ln:
            item["line"] = new_ln[:24]
            notes.append("M2+C剥叠垫词")
            changed = True

    if snack_ctx:
        rows = _dialogue_rows(out)
        for item in rows[:-2]:
            ln = str(item.get("line") or "")
            if not re.search(r"你刚说|你说的|你不是说", ln):
                continue
            trimmed = re.sub(
                r"(不行[！!])?(?:你刚说|你说的|你不是说)[^，。！?]{0,18}",
                "",
                ln,
            ).strip("，,！!。？ ")
            if trimmed and trimmed != ln:
                item["line"] = trimmed[:24]
                notes.append("M2+C清中段杂引")
                changed = True

    if changed:
        from app.services.daily_story.prompts import sync_discovery_opening_from_dialogue

        sync_discovery_opening_from_dialogue(out)

    return out, notes



def patch_m2_c_eating_roles(
    story: dict[str, Any],
    *,
    mechanism: str = "",
    structure_type: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """M2+C：得意吃肉须灿灿说，昭昭不能「真香/啊呜」。"""
    st = str(structure_type or story.get("story_type") or "").strip().upper()
    mech = str(mechanism or "").strip().upper()
    if st != "C" or mech != "M2":
        return story, []

    rows = _dialogue_rows(story)
    if not rows:
        return story, []

    import copy

    out = copy.deepcopy(story)
    dlg = out["dialogue"]
    if not isinstance(dlg, list):
        return story, []

    changed = False
    for item in dlg:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        ln = str(item.get("line") or "")
        if sp == "昭昭" and re.search(r"真香|啊呜|吧唧", ln):
            item["speaker"] = "灿灿"
            changed = True
        if sp == "灿灿" and re.search(r"故意的|馋我", ln):
            item["speaker"] = "昭昭"
            changed = True

    if not changed:
        return story, []
    return out, ["M2+C吃肉角色纠错"]


def patch_m2_c_break_eating_consecutive(
    story: dict[str, Any],
    *,
    mechanism: str = "",
    structure_type: str = "",
) -> tuple[dict[str, Any], list[str]]:
    """M2+C：灿灿连说「吃给你看+真香」→ 拆成昭昭看/灿灿吃。"""
    st = str(structure_type or story.get("story_type") or "").strip().upper()
    mech = str(mechanism or "").strip().upper()
    if st != "C" or mech != "M2":
        return story, []

    import copy

    out = copy.deepcopy(story)
    dlg = out.get("dialogue")
    if not isinstance(dlg, list) or len(dlg) < 2:
        return story, []

    for i in range(len(dlg) - 1):
        a, b = dlg[i], dlg[i + 1]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        if str(a.get("speaker") or "") != "灿灿" or str(b.get("speaker") or "") != "灿灿":
            continue
        ln_a = str(a.get("line") or "")
        ln_b = str(b.get("line") or "")
        if ("吃给你看" in ln_a or "真香" in ln_b) and re.search(r"真香|啊呜", ln_b):
            a["speaker"] = "昭昭"
            # 只纠 speaker，不改写台词
            return out, ["M2+C拆连说吃肉"]
    return story, []


def _dialogue_pair_key(item: dict[str, Any]) -> tuple[str, str]:
    return (
        str(item.get("speaker") or "").strip(),
        str(item.get("line") or "").strip(),
    )


def patch_gold_chat_dedupe_dialogue_loop(
    story: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """删 2 句一组的连续复读环（LLM 凑字数常见）。"""
    import copy

    rows = _dialogue_rows(story)
    if len(rows) < 4:
        return story, []

    cut = len(rows)
    # ABAB…：当前句==两句前，且上一句==三句前 → 从第二组 AB 起截断
    for i in range(3, len(rows)):
        if (
            _dialogue_pair_key(rows[i]) == _dialogue_pair_key(rows[i - 2])
            and _dialogue_pair_key(rows[i - 1]) == _dialogue_pair_key(rows[i - 3])
        ):
            cut = i - 1
            break

    if cut >= len(rows):
        return story, []

    from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN
    from app.services.daily_story.prompts import (
        DAILY_STORY_BODY_CHARS_MIN,
        dialogue_total_chars,
    )

    kept = rows[:cut]
    candidate = dict(story)
    candidate["dialogue"] = kept
    if len(kept) < CHAT_LINE_COUNT_MIN:
        return story, []
    if dialogue_total_chars(candidate) < DAILY_STORY_BODY_CHARS_MIN:
        return story, []

    out = copy.deepcopy(story)
    out["dialogue"] = kept
    dropped = len(rows) - cut
    return out, [f"gold_chat删复读环({dropped}句)"]


def patch_m2_c_fix_opening(
    story: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """缺开场求物不本地插入固定求肉句，交扩写/精修反馈。"""
    del payload
    return story, []


def patch_m2_c_ensure_seed_close(
    story: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """缺 seed 收束不本地补妈妈/点题固定句，交扩写/精修反馈。"""
    del payload
    return story, []


def patch_gold_chat_c_seed_bridge(
    story: dict[str, Any],
    *,
    structure_type: str = "",
    mechanism: str = "",
    payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """缺再堵来回不本地插入固定肉战台词，交扩写/精修反馈。"""
    del structure_type, mechanism, payload
    return story, []


def _authority_beat0(
    beat_chain: list[Any] | None,
) -> tuple[str, str]:
    for item in beat_chain or []:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        intent = str(item.get("intent") or "").strip()
        if sp:
            return sp, intent
    return "", ""


def _intent_to_rule_line(intent: str, *, require_rule_slot: bool = True) -> str:
    """立规 intent → 可直接说出口的短句；绝不靠补“说好了”把剧情描述伪装成对白。

    K 类 authority 开场仍要求显式规则槽；opening causality 补拍可接受天然祈使句，
    例如“灿灿作业没写，先把作业补上”。
    """
    text = str(intent or "").strip()
    text = re.sub(r"^(?:立规|约好|规定|规矩|定规|说好|约定)[：:]", "", text).strip()
    if not text:
        return ""
    has_rule_slot = bool(RE_AUTH_RULE_SLOT.search(text))
    has_direct_imperative = bool(
        re.search(
            r"(?:先把|先去|先给|先做|先写|先补|先道歉|别|不要|不许|必须|得把|快把|赶紧|轮流|谁先|谁赢|赢了|输了|才能)",
            text,
        )
    )
    if require_rule_slot:
        if not has_rule_slot:
            return ""
    elif not (has_rule_slot or has_direct_imperative):
        # 如“端出蛋挞和烤鸭，宣布用绕口令抢吃”只是剧情描述，不能原样塞进对白。
        return ""
    if not text.endswith(("。", "！", "？", "~")):
        text = text + "。"
    if len(text) > 28:
        return ""
    return text


def patch_authority_opening_speaker(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """首句有立规槽但 speaker 错 → 重挂 beat0。"""
    import copy

    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    beat0, _ = _authority_beat0(beat_chain)
    rows = _dialogue_rows(story)
    if not beat0 or not rows:
        return story, False
    line0 = str(rows[0].get("line") or "").strip()
    sp0 = str(rows[0].get("speaker") or "").strip()
    if RE_AUTH_RULE_SLOT.search(line0) and sp0 != beat0:
        out = copy.deepcopy(story)
        out["dialogue"][0]["speaker"] = beat0
        return out, True
    return story, False


def patch_authority_move_rule_to_front(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """立规句被后置：仅前移该句（speaker=beat0 优先）。"""
    import copy

    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    beat0, _ = _authority_beat0(beat_chain)
    rows = _dialogue_rows(story)
    if len(rows) < 2:
        return story, False
    # already ok
    if RE_AUTH_RULE_SLOT.search(str(rows[0].get("line") or "")):
        return story, False
    hit = -1
    for i, row in enumerate(rows):
        line = str(row.get("line") or "")
        sp = str(row.get("speaker") or "").strip()
        if not RE_AUTH_RULE_SLOT.search(line):
            continue
        if beat0 and sp == beat0:
            hit = i
            break
        if hit < 0:
            hit = i
    if hit <= 0:
        return story, False
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    item = dlg.pop(hit)
    if beat0:
        item = dict(item)
        item["speaker"] = beat0
    dlg.insert(0, item)
    out["dialogue"] = dlg
    return out, True


def patch_authority_insert_rule_opening(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """首句仍无立规槽时：插入 beat0 立规句为第1句（不编新剧情）。"""
    import copy

    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    beat0, intent = _authority_beat0(beat_chain)
    rows = _dialogue_rows(story)
    if not beat0 or not rows:
        return story, False
    line0 = str(rows[0].get("line") or "")
    sp0 = str(rows[0].get("speaker") or "").strip()
    if RE_AUTH_RULE_SLOT.search(line0) and sp0 == beat0:
        return story, False
    # 首句不合格：优先改写首句，避免妈妈句数≥4被结构分 -10
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    rule_line = _intent_to_rule_line(intent)
    if not rule_line:
        return story, False
    rule = {"speaker": beat0, "line": rule_line}
    mom_n = sum(
        1
        for r in dlg
        if isinstance(r, dict) and str(r.get("speaker") or "").strip() == "妈妈"
    )
    if mom_n >= 3:
        dlg[0] = rule
    else:
        dlg.insert(0, rule)
    out["dialogue"] = dlg
    return out, True



def patch_authority_role_speakers(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """急哭/撇清语义句 speaker 与 beat 受害/藏物方不一致时重挂（不改台词）。"""
    import copy
    import re as _re

    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    victim = ""
    hider = ""
    for item in beat_chain or []:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        intent = str(item.get("intent") or item.get("beat") or "")
        if not victim and _re.search(r"急哭|找不到|急死", intent):
            victim = sp
        if not hider and _re.search(r"藏|占物|塞", intent):
            hider = sp
    if not victim or not hider or victim == hider:
        return story, False
    rows = _dialogue_rows(story)
    if not rows:
        return story, False
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    changed = False
    for i, row in enumerate(dlg):
        if not isinstance(row, dict):
            continue
        sp = str(row.get("speaker") or "").strip()
        line = str(row.get("line") or "").strip()
        if sp not in {"昭昭", "灿灿"}:
            continue
        hit_deny = bool(RE_AUTH_HIDER_DENY.search(line))
        hit_distress = bool(RE_AUTH_VICTIM_DISTRESS.search(line))
        if hit_deny and hit_distress:
            if _re.search(r"我没藏|没藏过", line):
                hit_distress = False
            else:
                hit_deny = False
        if hit_deny and sp != hider:
            dlg[i] = {**row, "speaker": hider}
            changed = True
        elif hit_distress and sp != victim:
            dlg[i] = {**row, "speaker": victim}
            changed = True
        elif RE_AUTH_HIDER_ACT.search(line) and sp != hider:
            dlg[i] = {**row, "speaker": hider}
            changed = True
    if not changed:
        return story, False
    out["dialogue"] = dlg
    return out, True



def patch_authority_insert_resist_after_reverse(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """正文缺抗拒/辩解槽：在反将句后插入一句（抽象词，不绑单篇）。"""
    import copy

    from app.services.daily_story.story_types.g.validate import (
        RE_AUTH_RESIST,
        RE_AUTH_REVERSE,
    )
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    rows = _dialogue_rows(story)
    if len(rows) < 3:
        return story, False
    body = "".join(str(r.get("line") or "") for r in rows)
    if RE_AUTH_RESIST.search(body):
        return story, False
    rev_i = -1
    for i, row in enumerate(rows):
        if RE_AUTH_REVERSE.search(str(row.get("line") or "")):
            rev_i = i
            break
    if rev_i < 0:
        return story, False
    beat0, _ = _authority_beat0(beat_chain)
    speaker = ""
    for j in range(rev_i + 1, len(rows)):
        sp = str(rows[j].get("speaker") or "").strip()
        if sp and sp != beat0 and sp != "妈妈":
            speaker = sp
            break
    if not speaker:
        for j in range(rev_i):
            sp = str(rows[j].get("speaker") or "").strip()
            if sp and sp != beat0 and sp != "妈妈":
                speaker = sp
                break
    if not speaker:
        return story, False
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    dlg.insert(
        rev_i + 1,
        {"speaker": speaker, "line": "我不会啊，换件事行不行。"},
    )
    out["dialogue"] = dlg
    return out, True



def _seed_speakable_rows(
    dialogue_seed: list[Any] | None,
    *,
    max_rows: int | None = None,
) -> list[tuple[str, str]]:
    """seed 里「能说出口」的拍，供本地补拍与拍序归位共用。"""
    rows: list[tuple[str, str]] = []
    for item in dialogue_seed or []:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        text = str(item.get("intent") or item.get("line") or "").strip()
        if not sp or not text:
            continue
        # 写作说明/约束（含括号或 勿/禁/须/不得）塞进对白会被终检判旁白，宁可不补。
        if any(tok in text for tok in ("（", "(", "勿", "禁", "须", "不得")):
            continue
        rows.append((sp, text))
    if max_rows is not None:
        rows = rows[:max_rows]
    return rows


_SEED_PREMISE_MAX_INSERTS = 2
# 覆盖补拍（整场缺席的角色）单独额度：不与引用补拍互抢，避免覆盖缺口挤掉
# 真正需要按序补回的前提拍。
_SEED_COVERAGE_MAX_INSERTS = 2


def _seed_premise_overlap(seed_text: str, line_text: str) -> bool:
    """seed 拍与对白行是否有 ≥3 字连续重叠（归一化标点后判断）。"""
    norm = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()《》【】…—-]+")
    a = norm.sub("", str(seed_text or ""))
    b = norm.sub("", str(line_text or ""))
    if len(a) < 3 or len(b) < 3:
        return bool(a) and a in b
    grams = {a[i : i + 3] for i in range(len(a) - 2)}
    return any(g in b for g in grams)


def patch_seed_premise_lines(
    story: dict[str, Any],
    *,
    dialogue_seed: list[Any] | None = None,
    max_seed_rows: int | None = None,
    only_speakers: set[str] | None = None,
) -> tuple[dict[str, Any], bool]:
    """前段 seed 拍若在对白里整拍缺席，按序补回该拍（前提须先立）。

    终检「缺前提」的根因是被引用的那句（如家长压人的「我是你妈」）没真说出口，
    而 seed 里本来就有这一拍——这是落地缺失，不是生成能力问题，故确定性补回。
    最多补 ``_SEED_PREMISE_MAX_INSERTS`` 句，插入位置必须落在
    「首个已落地的后继 seed 拍」之前；若根本找不到后继锚点则**不动**——
    宁可留着缺前提交给重掷，也不要把前提补到引用它的句子之后。
    ``max_seed_rows`` 默认 ``None``（扫描整条 seed），过窄的窗口会让后继锚点
    落在视野外，从而退化成后置补叙。``only_speakers`` 给出终检点名的说话人时，
    补拍额度只花在这些角色上（连续同角色的 seed 拍按一段记账）。

    补拍还必须落在契约给的说话人额度内：``story`` 里带
    ``_gold_chat_mom_lines_max`` / ``_gold_chat_dad_lines_max``（成稿在终检前注入）
    时按该额度封口，额度不足就不补——seed 把一拍拆成多句是 seed 的问题，不能靠
    补拍把硬卡撑爆（专家裁决：额度按契约元数据抬，不按 seed 行数抬）。
    """
    import copy

    seed_rows = _seed_speakable_rows(dialogue_seed, max_rows=max_seed_rows)
    if not seed_rows:
        return story, False

    out = copy.deepcopy(story)
    dialogue = out.get("dialogue")
    if not isinstance(dialogue, list) or len(dialogue) < 4:
        return story, False
    from app.services.gold_story.scene import (
        CHAT_LINE_COUNT_MAX,
        CHAT_LINE_COUNT_MIN,
    )

    lines = [
        str(item.get("line") or "")
        for item in dialogue
        if isinstance(item, dict)
    ]
    # 补拍不得越过契约给的说话人额度：额度来自契约元数据（成稿里以
    # `_gold_chat_*_lines_max` 注入），不是 seed 行数——按 seed 行数抬额会让脏 seed
    # 把硬卡撑爆。额度不足时宁可不补（缺口交给带反馈重掷），也不要补出必挂的稿子。
    quota: dict[str, int] = {}
    for sp_name, key in (("妈妈", "mom"), ("爸爸", "dad")):
        raw_quota = out.get(f"_gold_chat_{key}_lines_max")
        if raw_quota is None:
            raw_quota = out.get(f"{key}_lines_max")
        if raw_quota is None:
            continue
        try:
            quota[sp_name] = max(0, int(raw_quota))
        except (TypeError, ValueError):
            continue
    used: dict[str, int] = {}
    for item in dialogue:
        if isinstance(item, dict):
            sp_used = str(item.get("speaker") or "").strip()
            if sp_used:
                used[sp_used] = used.get(sp_used, 0) + 1
    changed = False
    inserts = 0
    coverage_inserts = 0
    last_inserted_speaker = ""
    # 已落地的 seed 拍下标（用于决定插入位置）
    landed: list[int] = []
    for sp, text in seed_rows:
        idx = next(
            (
                i
                for i, item in enumerate(dialogue)
                if isinstance(item, dict)
                and str(item.get("speaker") or "").strip() == sp
                and _seed_premise_overlap(text, str(item.get("line") or ""))
            ),
            -1,
        )
        landed.append(idx)
    # 「整场缺席」判定（与 `missing_seed_rows` 同一口径）：只对稿子里一句都没有的
    # 角色做尾拍补拍——模型换词写了同一拍时不能再插一行，否则补出语义重复。
    present_speakers = {
        str(item.get("speaker") or "").strip()
        for item in dialogue
        if isinstance(item, dict)
    }

    # 终检点名的说话人：补拍的额度只花在它们身上（专家裁决：缺拍关系要作为
    # 一等输入）。否则按 seed 顺序补，额度会被无关的前置拍吃光，真正缺失的
    # 前提拍（如整段家长解说）反而补不回来。
    wanted = (
        {str(x).strip() for x in only_speakers if str(x).strip()}
        if only_speakers
        else None
    )
    # 补拍顺序：**整场缺席的角色优先**（拍落地覆盖缺口），其次才是「字面没对上」
    # 的引用缺口。否则有限额度会被改写导致的假缺口吃光，真正整拍丢失的收尾拍
    # （家长反应）反而补不回来。各组内部保持 seed 顺序，避免插入乱序。
    coverage_first = [
        pos
        for pos in range(len(seed_rows))
        if seed_rows[pos][0] not in present_speakers
    ]
    coverage_first += [
        pos
        for pos in range(len(seed_rows))
        if seed_rows[pos][0] in present_speakers
    ]
    for pos in coverage_first:
        sp, text = seed_rows[pos]
        if wanted is not None and sp not in wanted:
            continue
        # 连续同角色的 seed 拍是一个整体（专家裁决：seed 自身连说允许，不得拆开），
        # 因此额度按「补了几段」记账，而不是按补了几句。
        continuing = pos > 0 and last_inserted_speaker == sp
        # 覆盖补拍（整场缺席的角色）与引用补拍各用各的额度：否则覆盖缺口会吃掉
        # 前提拍的额度，让「beat 没按序落地」这类引用缺口补不回来。
        is_coverage = sp not in present_speakers
        if not continuing:
            if is_coverage:
                if coverage_inserts >= _SEED_COVERAGE_MAX_INSERTS:
                    continue
            elif inserts >= _SEED_PREMISE_MAX_INSERTS:
                break
        if landed[pos] >= 0:
            continue
        if len(dialogue) >= CHAT_LINE_COUNT_MAX:
            break
        quota_left = quota.get(sp)
        if quota_left is not None and used.get(sp, 0) + 1 > quota_left:
            # 该角色的契约额度已满：补上去必然被硬卡判死，因此不补这一拍。
            continue
        # 插入窗口 [lower, upper]：上界是首个已落地的后继 seed 拍——前提必须先于
        # 引用它的话落地；下界是最后一个已落地的前驱拍之后。
        # 找不到后继锚点的**尾拍**不能直接放弃：收尾的旁观反应拍（如家长笑场）
        # 全稿无人引用，既不会触发「缺前提」，也不会有后继锚点，老逻辑会让它
        # 整拍静默丢失（专家裁决）。尾拍没有依赖它的句子，按 seed 顺序插到已落地
        # 前驱之后、尽量不越过收束句即可。
        upper = next(
            (landed[j] for j in range(pos + 1, len(landed)) if landed[j] >= 0),
            -1,
        )
        lowers = [landed[j] for j in range(0, pos) if landed[j] >= 0]
        lower = (max(lowers) + 1) if lowers else 1
        if upper < 0:
            # 尾拍只在「该角色整场缺席」时才补（与 `missing_seed_rows` 同口径）：
            # 模型换词写了同一拍不该再插一行，否则补出语义重复。
            if sp in present_speakers:
                continue
            tail_at = _seed_tail_insert_index(
                dialogue,
                sp,
                seed_speaker_before=(seed_rows[pos - 1][0] if pos > 0 else ""),
                lower=lower,
            )
            if tail_at is None:
                continue
            insert_at = tail_at
        else:
            insert_at = max(lower, min(upper, len(dialogue)))
        if insert_at <= 0:
            continue
        prev_sp = str(
            (dialogue[insert_at - 1] or {}).get("speaker") or ""
        ).strip()
        if prev_sp == sp and not (pos > 0 and seed_rows[pos - 1][0] == sp):
            # seed 顺序单调优先于「不连说」：seed 自身连续同角色时允许连说，
            # 只有草稿排版造成的连说才放弃该拍——绝不退格（退格会反转 seed 顺序）。
            continue
        dialogue.insert(insert_at, {"speaker": sp, "line": text})
        used[sp] = used.get(sp, 0) + 1
        for j in range(pos + 1, len(landed)):
            if landed[j] >= insert_at:
                landed[j] += 1
        landed[pos] = insert_at
        if not continuing:
            if is_coverage:
                coverage_inserts += 1
            else:
                inserts += 1
        last_inserted_speaker = sp
        changed = True
    if changed and len(dialogue) < CHAT_LINE_COUNT_MIN:
        # 句数仍不足时由后续补字链处理，这里不做假对白
        pass
    return out, changed


_SEED_ORDER_TAIL_GUARD = 3
_SEED_ORDER_MAX_FIXES = 2
_SEED_ORDER_MOVE_RATIO_DEN = 2


def _seed_tail_insert_index(
    dialogue: list[Any],
    speaker: str,
    *,
    seed_speaker_before: str,
    lower: int,
) -> int | None:
    """尾拍（没有已落地后继锚点）的插入点：收束句之前优先，其次末尾。

    收束句要留在最后（它是契约的收束拍），所以先试 ``len-1``；只有插入后不新增
    同角色连说才采用（seed 自身连续同角色例外——seed 顺序单调优先，绝不为避连说
    而退格反序）。找不到安全位置就返回 ``None``（宁可不补，也不补出必挂的稿子）。
    """
    if len(dialogue) < 2 or lower > len(dialogue):
        return None
    for insert_at in (len(dialogue) - 1, len(dialogue)):
        if insert_at < lower:
            continue
        prev_sp = str((dialogue[insert_at - 1] or {}).get("speaker") or "").strip()
        next_sp = (
            str((dialogue[insert_at] or {}).get("speaker") or "").strip()
            if insert_at < len(dialogue)
            else ""
        )
        if prev_sp != speaker and next_sp != speaker:
            return insert_at
        if seed_speaker_before == speaker:
            return insert_at
    return None


def missing_seed_rows(
    dialogue: list[Any] | None,
    dialogue_seed: list[Any] | None = None,
    *,
    max_seed_rows: int | None = None,
) -> list[tuple[str, str]]:
    """拍落地覆盖检查：整拍丢失的 seed 拍（说话人全稿一句都没有）。

    终检的「缺前提」只在后文引用了该前提时才触发，收尾的旁观反应拍全稿无人引用，
    会静默丢失（专家裁决：拍落地必须由本地覆盖检查强制，不能等引用）。判据只认
    「说话人整场缺席」这一抽象事实，不认字面重叠——模型把 seed 改写（同角色换词
    说了同一个意思）不算丢失，否则会补出语义重复的行；单条 seed 拍的缺失仍由引用
    驱动的 ``patch_seed_premise_lines`` 负责。返回 ``(speaker, text)`` 列表。
    """
    rows = _seed_speakable_rows(dialogue_seed, max_rows=max_seed_rows)
    if not isinstance(dialogue, list) or not rows:
        return []
    present = {
        str(item.get("speaker") or "").strip()
        for item in dialogue
        if isinstance(item, dict)
    }
    return [(sp, text) for sp, text in rows if sp not in present]


def _seed_first_landing(speaker: str, text: str, dialogue: list[Any]) -> int:
    """seed 拍在对白里的首现下标；未落地返回 -1。"""
    return next(
        (
            i
            for i, item in enumerate(dialogue)
            if isinstance(item, dict)
            and str(item.get("speaker") or "").strip() == speaker
            and _seed_premise_overlap(text, str(item.get("line") or ""))
        ),
        -1,
    )


def _speaker_adjacency_count(dialogue: list[Any]) -> int:
    spk = [str(item.get("speaker") or "").strip() for item in dialogue if isinstance(item, dict)]
    return sum(1 for a, b in zip(spk[:-1], spk[1:], strict=False) if a and a == b)


def _seed_order_move_safe(
    before: list[Any],
    after: list[Any],
    *,
    tail_must_hold: bool,
) -> bool:
    """移动前后必须同时满足：句数不变、不新增同角色连说、收束不变量不被打掉。"""
    if len(before) != len(after) or len(before) < 6:
        return False
    if _speaker_adjacency_count(after) > _speaker_adjacency_count(before):
        return False
    if tail_must_hold:
        from app.services.daily_story.story_types.k.resolve_check import (
            kid_self_resolve_in_tail,
        )

        spk = [str(item.get("speaker") or "") for item in after if isinstance(item, dict)]
        ln = [str(item.get("line") or "") for item in after if isinstance(item, dict)]
        if not kid_self_resolve_in_tail(spk, ln):
            return False
    return True


def patch_seed_order_monotonic(
    story: dict[str, Any],
    *,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """seed 锚点首现序单调：前提锚点若落在依赖它的锚点之后，就前移归位。

    抽象不变量（不绑单篇词表）：seed 里顺序在前、且已被后续拍引用的拍，其成稿
    首现位置不得晚于那些后续拍——否则后续台词在引用一件尚未发生的事。
    修复动作要软且有界：只动「已落地但明显倒置」的锚点，且跨距不超过整篇一半、
    不进收束窗口（末 ``_SEED_ORDER_TAIL_GUARD`` 句）、
    不新增同角色连说、不拆掉孩子自行恢复收束；任一条不满足就整体跳过，
    交回重掷或定点修稿，不做硬拦。
    """
    import copy

    seed_rows = _seed_speakable_rows(dialogue_seed)
    if len(seed_rows) < 2:
        return story, False
    dialogue = story.get("dialogue")
    if not isinstance(dialogue, list) or len(dialogue) < 6:
        return story, False

    from app.services.daily_story.story_types.k.resolve_check import (
        kid_self_resolve_in_tail,
    )

    spk0 = [str(item.get("speaker") or "") for item in dialogue if isinstance(item, dict)]
    ln0 = [str(item.get("line") or "") for item in dialogue if isinstance(item, dict)]
    tail_must_hold = kid_self_resolve_in_tail(spk0, ln0)

    out = copy.deepcopy(story)
    rows = list(out.get("dialogue") or [])
    changed = False
    for _ in range(_SEED_ORDER_MAX_FIXES):
        positions = [_seed_first_landing(sp, text, rows) for sp, text in seed_rows]
        protected_from = max(0, len(rows) - _SEED_ORDER_TAIL_GUARD)
        # 跨距只挡「横穿大半篇」的极端移动，真正的保护是收束窗口/连说/收束不变量。
        move_cap = max(2, (len(rows) + 1) // _SEED_ORDER_MOVE_RATIO_DEN)
        fix: tuple[int, int] | None = None
        for i, pos in enumerate(positions):
            if pos < 0 or pos >= protected_from:
                continue
            dependents = [q for q in positions[i + 1 :] if 0 <= q < pos]
            if not dependents:
                continue
            dst = min(dependents)
            if dst >= protected_from or pos - dst > move_cap:
                continue
            fix = (pos, dst)
            break
        if fix is None:
            break
        src, dst = fix
        probe = list(rows)
        moved = probe.pop(src)
        probe.insert(dst, moved)
        if not _seed_order_move_safe(rows, probe, tail_must_hold=tail_must_hold):
            break
        rows = probe
        changed = True
    if not changed:
        return story, False
    out["dialogue"] = rows
    return out, changed


def patch_authority_cull_extra_mom_lines(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """妈妈句过多时，优先删非立规/反将/点题的妈妈句，压到 ≤3。"""
    import copy

    from app.services.daily_story.story_types.g.validate import (
        RE_AUTH_PUNCH,
        RE_AUTH_REVERSE,
        RE_AUTH_RULE,
    )
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    del beat_chain  # 仅按台词槽判断
    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    rows = _dialogue_rows(story)
    mom_idx = [
        i
        for i, r in enumerate(rows)
        if str(r.get("speaker") or "").strip() == "妈妈"
    ]
    if len(mom_idx) <= 3:
        return story, False

    def _is_slot(i: int) -> bool:
        line = str(rows[i].get("line") or "")
        return bool(
            RE_AUTH_RULE.search(line)
            or RE_AUTH_REVERSE.search(line)
            or RE_AUTH_PUNCH.search(line)
        )

    # 先删非槽妈妈句
    drop = [i for i in mom_idx if not _is_slot(i)]
    remain = len(mom_idx) - len(drop)
    if remain > 3:
        # 槽位也过多：从中间槽再删
        slot_mids = [i for i in mom_idx if _is_slot(i) and i != mom_idx[0] and i != mom_idx[-1]]
        need = remain - 3
        drop.extend(slot_mids[:need])
    if not drop:
        return story, False
    # 只删到剩 3
    target = len(mom_idx) - 3
    drop = sorted(drop)[:target]
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    for i in sorted(drop, reverse=True):
        if 0 <= i < len(dlg):
            dlg.pop(i)
    out["dialogue"] = dlg
    return out, True




def patch_authority_ensure_end_punch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """末句缺权威点题槽：改写末句（或补一句）命中点题正则。"""
    import copy

    from app.services.daily_story.story_types.g.validate import RE_AUTH_PUNCH
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    rows = _dialogue_rows(story)
    if len(rows) < 4:
        return story, False
    last = str(rows[-1].get("line") or "")
    if RE_AUTH_PUNCH.search(last):
        return story, False
    beat0, _ = _authority_beat0(beat_chain)
    speaker = beat0 or "妈妈"
    # 末拍 intent → 短点题；无则稳妥抽象句
    punch = "这个家我说了算，听清楚了。"
    chain = beat_chain if isinstance(beat_chain, list) else []
    if chain:
        last_beat = chain[-1] if isinstance(chain[-1], dict) else {}
        intent = str(last_beat.get("intent") or "").strip()
        intent = re.sub(r"^[^：:]*[：:]", "", intent).strip() or intent
        if intent and RE_AUTH_PUNCH.search(intent):
            punch = intent if intent.endswith(("。", "！", "？")) else intent + "。"
            if len(punch) > 28:
                punch = punch[:27] + "。"
        elif intent and any(k in intent for k in ("第", "并列", "宣布", "排名")):
            punch = intent if intent.endswith(("。", "！", "？")) else intent + "。"
            if not RE_AUTH_PUNCH.search(punch):
                punch = "这个家我说了算，听清楚了。"
    out = copy.deepcopy(story)
    dlg = list(out.get("dialogue") or [])
    dlg[-1] = {"speaker": speaker, "line": punch}
    out["dialogue"] = dlg
    return out, True



def patch_authority_trim_after_cede(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """让渡后砍多余拉扯：至多保留1句推进过渡，点题紧随其后。"""
    import copy
    import re as _re

    from app.services.daily_story.story_types.g.validate import (
        RE_AUTH_CEDE,
        RE_AUTH_PUNCH,
    )
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    del beat_chain
    if str(story.get("closing_mode") or "").strip() != CLOSING_MODE_AUTHORITY_PUNCHLINE:
        return story, False
    rows = _dialogue_rows(story)
    if len(rows) < 5:
        return story, False
    lines = [str(r.get("line") or "") for r in rows]
    punch_idxs = [i for i, ln in enumerate(lines) if RE_AUTH_PUNCH.search(ln)]
    if not punch_idxs:
        return story, False
    punch_i = punch_idxs[-1]
    cede_before = [
        i for i, ln in enumerate(lines[:punch_i]) if RE_AUTH_CEDE.search(ln)
    ]
    if not cede_before:
        return story, False
    cede_i = cede_before[-1]
    mid = list(range(cede_i + 1, punch_i))
    if len(mid) <= 1:
        # still drop empty ellipsis mid if any
        keep_mid = []
        for i in mid:
            ln = lines[i].strip()
            if _re.search(r"[…⋯]", ln) and len(ln) <= 10:
                continue
            if _re.fullmatch(r"[我你他她它]?\s*[…⋯。.！!？?\s]*", ln or ""):
                continue
            keep_mid.append(i)
        if keep_mid == mid:
            return story, False
        mid = keep_mid
    else:
        # keep at most one non-empty advancing mid (prefer last non-empty)
        candidates = []
        for i in mid:
            ln = lines[i].strip()
            if _re.search(r"[…⋯]", ln) and len(ln) <= 10:
                continue
            if _re.fullmatch(r"[我你他她它]?\s*[…⋯。.！!？?\s]*", ln or ""):
                continue
            # drop obvious stall phrases
            if _re.search(r"偏就不信|别再乱动|马上给我挪开|我偏", ln):
                continue
            candidates.append(i)
        mid = candidates[-1:]  # at most one

    keep = set(range(0, cede_i + 1)) | set(mid) | {punch_i}
    # also drop empty fluff after punch if any (shouldn't)
    new_rows = [rows[i] for i in range(len(rows)) if i in keep]
    # keep 含 punch_i 且 mid ⊂ (cede, punch)，末行必然是点题句
    if len(new_rows) == len(rows) and all(
        str(new_rows[j].get("line")) == str(rows[j].get("line"))
        for j in range(len(rows))
    ):
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = new_rows
    return out, True


def _intent_text_is_speakable(text: str, *, speaker: str = "") -> bool:
    """契约 intent 原文能否直接当台词念：只放行**已经具备口语形态**的 intent。

    intent 回答「这一拍要表达什么」，台词回答「这一拍对谁说什么」——两者语义
    层级不同。原样搬运叙述句，等于让角色念剧本提示；源稿损坏时（ASR/OCR 乱码
    混在 intent 里）更会把乱码念出来。判据均不绑定具体剧情词：

    ① 不是分镜动作/神态说明（动作观众听不见）；
    ② 不含括号说明、转述腔、站外称谓（说出来就不是角色在说话）；
    ③ 有说话人视角的自述：含第一人称「我」的话即便没有第二人称，也是角色当场
       在讲自己的感受/判断（「黑面芯子难吃无比，我实在咽不下去」），不是旁白叙述。
       只有既无第一人称、又无第二人称/疑问/祈使的句子，才是「描述发生了什么」
       的第三人称叙述（「端来黑面饺子，问昭昭好不好吃」），不予放行。
    """
    from app.services.gold_story.scene import (
        collect_voice_errors,
        looks_like_narration_line,
    )

    raw = str(text or "").strip()
    if len(raw) < 4:
        return False
    if looks_like_narration_line(raw):
        return False
    if collect_voice_errors([{"speaker": speaker, "line": raw}]):
        return False
    addressed = bool(
        re.search(r"你|您|咱|喂|听着|别|不许|快|赶紧|给(?:我|妈妈|爸爸)", raw)
    )
    modal = bool(re.search(r"[？?]|吗|呢|吧$|怎么|为什么|什么|谁|哪|几|多少", raw))
    first_person = bool(re.search(r"我|俺|自个儿", raw))
    return addressed or modal or first_person


def _intent_to_authority_opening_line(
    intent: str,
    story: dict[str, Any],
    *,
    speaker: str = "",
) -> str:
    """beat1 权威触发 intent → 可说出口首句；责备/立规/定责共用。"""
    from app.services.gold_story.gold_chat.validate import (
        _RE_BLAME_LINE,
        _opening_authority_intent_kind,
    )

    raw = str(intent or "").strip()
    authority_kind = _opening_authority_intent_kind(raw)
    parts = re.split(r"[：:]", raw, maxsplit=1)
    text = parts[1].strip() if len(parts) == 2 else raw
    if authority_kind == "rule":
        # opening causality 补拍允许天然祈使句落地，但仍拒绝纯剧情描述；不补“说好了”。
        return _intent_to_rule_line(raw, require_rule_slot=False)
    if authority_kind == "directive":
        # directive beat 常是 "家长指令 + 孩子动作" 的剧情 intent；
        # 本地不能把它原样加问号当台词，交给 seed 或上层 LLM 修稿。
        return ""
    text = re.sub(r"[，,]?气氛紧张", "", text).strip()
    core = str(story.get("conflict_core") or "")
    blob = f"{text}{core}"
    if "作业" in blob or "没写" in blob or "没做" in blob:
        who = "灿灿" if "灿灿" in text or "灿灿" in core else "你"
        return f"{who}，怎么作业还没写？别磨蹭了！"
    if authority_kind == "accountability" and text:
        spoken = re.sub(r"^(?:指出|点明|明确|认定|判定)[：：,， ]*", "", text).strip()
        if spoken:
            line = spoken if spoken.endswith(("。", "！", "？")) else f"{spoken}。"
            return line[:28] + ("。" if len(line) > 28 else "")
    if authority_kind == "blame" and text:
        from app.services.gold_story.scene import (
            looks_like_narration_line,
            rewrite_narration_to_speech,
        )

        spoken = rewrite_narration_to_speech(text, speaker=speaker)
        if spoken and not looks_like_narration_line(spoken):
            line = spoken if spoken.endswith(("。", "！", "？")) else f"{spoken}！"
            return line[:36]
    if text and _RE_BLAME_LINE.search(text):
        line = text if text.endswith(("。", "！", "？")) else f"{text}？"
        return line[:28] + ("。" if len(line) > 28 else "")
    # 原文兜底：只在 intent 本身已经是当面说出口的话时才用（见判据注释），
    # 叙述型 intent 一律交给 seed 或上层限定范围修稿，不在本地伪造台词。
    if text and _intent_text_is_speakable(text):
        line = text if text.endswith(("。", "！", "？")) else f"{text}？"
        return line[:28]
    return "别磨蹭了，先把该做的事做完！"


def apply_n_viewer_trim_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """N + 家长当追问方：旁观手足不得占场（禁代问、句数 ≤2）。

    抽象不变量（专家口径）：旁观者的功能只能是笑/看/复述/补刀。
    这里删掉旁观者的**追问句**（关键追问功能），并把残余句数收到 2 句内；
    承担机制的孩子与家长的句子不动。
    """
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _N_DIALOGUE_QUESTION_ASK,
        _RE_N_ASK_BEAT_INTENT,
        _beat_chain_entries,
        _n_ask_beat_functions,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    # 逐拍模式：骨架 `_perbeat_slots()` 已把搭档句数钉在 ≤5 且禁代问，
    # 这一步按「旁观者句数 ≤2」的口径会砍掉正常的功能句（#138 实测：
    # 14 句被砍到 11 句、灿灿只剩「你别过来！」，字数掉到 216 触发
    # 「修稿把已达标正文压短」）。
    if _perbeat_mode():
        return story, False
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = _beat_chain_entries(chain)
    if not entries:
        return story, False
    parent_ask_entries = [
        entry
        for _beat_no, entry in entries
        if str(entry.get("speaker") or "").strip() in {"妈妈", "爸爸"}
        and _RE_N_ASK_BEAT_INTENT.search(
            str(entry.get("intent") or entry.get("beat") or "")
        )
    ]
    if not parent_ask_entries:
        return story, False
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 4:
        return story, False
    speakers = [
        str(row.get("speaker") or "").strip() for row in dlg
    ]
    kids = [name for name in dict.fromkeys(speakers) if name in {"昭昭", "灿灿"}]
    if len(kids) < 2:
        return story, False
    from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN

    chain_speakers = {
        str(entry.get("speaker") or "").strip()
        for _beat_no, entry in entries
        if str(entry.get("speaker") or "").strip()
    }
    # 契约角色表里没有的孩子（两人手稿里被模型擅自加回来的旁观）整段删除
    out_of_cast = [
        i
        for i, row in enumerate(dlg)
        if str(row.get("speaker") or "").strip() in {"昭昭", "灿灿"}
        and str(row.get("speaker") or "").strip() not in chain_speakers
    ]
    if out_of_cast and len(dlg) - len(out_of_cast) >= CHAT_LINE_COUNT_MIN:
        out = copy.deepcopy(story)
        out["dialogue"] = [row for i, row in enumerate(dlg) if i not in set(out_of_cast)]
        return out, True
    # 机制孩子 = 说怪词/解释/自洽的一方（占 line 多的一方；同数则按首现顺序）
    counts = {name: speakers.count(name) for name in kids}
    mechanism_kid = max(kids, key=lambda name: counts[name])
    viewer = next((name for name in kids if name != mechanism_kid), "")
    if not viewer:
        return story, False
    viewer_idx = [i for i, name in enumerate(speakers) if name == viewer]
    if not viewer_idx:
        return story, False
    remove: set[int] = set()
    for i in viewer_idx:
        line = str(dlg[i].get("line") or "").strip()
        funcs = _n_ask_beat_functions(
            " ".join(
                str(e.get("intent") or "") for e in parent_ask_entries
            )
        )
        if not _N_DIALOGUE_QUESTION_ASK.search(line):
            continue
        if "generic" in funcs or re.search(r"什么|啥|怎么|谁|哪", line):
            remove.add(i)
    # 双孩交替：她要承担交替位置的接话，不能再压到 2 句；
    # 只删「代问关键追问」的问句（那会让立规方被架空）。
    kept_viewer = [i for i in viewer_idx if i not in remove]
    del kept_viewer
    if not remove:
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = [row for i, row in enumerate(dlg) if i not in remove]
    return out, True


def apply_n_token_slot_local_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """N：契约声明的机制词槽没被说出口时，把该词缀回机制孩子的那句台词。

    只搬契约自己的字面词（不新造词、不新增剧情）；优先缀在落该拍的孩子句首，
    其次缀在机制孩子的第一句。句长超限时不改，交给上层重掷。
    """
    import copy

    from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        _line_fulfills_beat,
        _n_declared_word_token,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = _beat_chain_entries(chain)
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not entries or not dlg:
        return story, False
    body_lower = "\n".join(str(row.get("line") or "") for row in dlg).lower()
    changed_shape = False
    for _beat_no, entry in entries:
        intent = str(entry.get("intent") or entry.get("beat") or "")
        token = _n_declared_word_token(intent)
        if not token:
            continue
        if token.lower() in body_lower:
            # 词已出现，但可能带着病态形态（「waka了」「会waka」「waka吧」）。
            # 那种形态机检会判「词槽语法」，所以这里要做**就地修形**：
            # 把带病的形态还原成「原形 + 逗号」，让词保持独立出现。
            fixed_any = False
            for i, row in enumerate(dlg):
                line_i = str(row.get("line") or "")
                if token.lower() not in line_i.lower():
                    continue
                repaired = re.sub(
                    re.escape(token) + r"(?:了|着|过|呀|吧|呢|啊)",
                    f"{token}，",
                    line_i,
                )
                repaired = re.sub(
                    r"(?:会|要|去|叫)\s*" + re.escape(token),
                    token,
                    repaired,
                )
                repaired = re.sub(r"([，,])\s*([，,])", r"\1", repaired)
                if repaired != line_i:
                    dlg[i] = dict(row)
                    dlg[i]["line"] = repaired
                    fixed_any = True
            if fixed_any:
                out = dict(story)
                out["dialogue"] = dlg
                changed_shape = True
            continue
        speaker = str(entry.get("speaker") or "").strip()
        if not speaker:
            continue
        target = next(
            (
                i
                for i, row in enumerate(dlg)
                if str(row.get("speaker") or "").strip() == speaker
                and _line_fulfills_beat(
                    speaker, str(row.get("line") or "").strip(), entry
                )
            ),
            -1,
        )
        if target < 0:
            # 落不到该拍时，优先挑「像在讲圆/解释」的那一句（含因为/所以/就是/
            # 就是给钱一类），别把怪词缀到无关的报名字句上——那会让成稿读起来
            # 像突然插话（#87 实测 job 被缀到「我要找个好人来」前面）。
            reason_re = re.compile(r"因为|所以|就是|意思是|这样就能|才算")
            target = next(
                (
                    i
                    for i, row in enumerate(dlg)
                    if str(row.get("speaker") or "").strip() == speaker
                    and reason_re.search(str(row.get("line") or ""))
                ),
                -1,
            )
        if target < 0:
            target = next(
                (
                    i
                    for i, row in enumerate(dlg)
                    if str(row.get("speaker") or "").strip() == speaker
                ),
                -1,
            )
        if target < 0:
            continue
        line = str(dlg[target].get("line") or "").strip()
        merged = f"{token}，{line}" if line else f"{token}！"
        if len(merged) > CHAT_MAX_LINE_CHARS:
            continue
        dlg[target] = {"speaker": speaker, "line": merged}
        out = copy.deepcopy(story)
        out["dialogue"] = dlg
        return out, True
    if changed_shape:
        out = copy.deepcopy(story)
        out["dialogue"] = dlg
        return out, True
    return story, False


def _ask_line_from_intent(intent: str) -> str:
    """没有 seed 时，用契约追问拍自己的话要点拼出可问出口的一句。

    只搬契约里已写的语义（冒号后的部分，或去掉「追问/质问」等标签的部分），
    不新增剧情事实；拼不出可说问句时返回空串，交上层重掷。
    """
    from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS
    from app.services.gold_story.scene import looks_like_narration_line

    text = str(intent or "").strip()
    if not text:
        return ""
    if "：" in text or ":" in text:
        tail = re.split(r"[：:]", text, maxsplit=1)[1]
        candidate = re.sub(r"^(?:追问|质问|反问|发问|设问|问)", "", tail.strip())
    else:
        candidate = re.sub(
            r"^(?:震惊|皱眉|愣住|继续|再|当场|立刻|马上|一本正经)*"
            r"(?:追问|质问|反问|发问|设问|问)",
            "",
            text,
        )
    candidate = candidate.strip("，。；;、 ")
    # 并列的第二拍标签（如「震惊追问谁教的、皱眉追问：…」）只留后半句
    if "、" in candidate:
        candidate = re.split(r"[、，]", candidate)[-1].strip("，。；; ")
    if not candidate or len(candidate) > CHAT_MAX_LINE_CHARS:
        return ""
    if not candidate.endswith(("？", "?", "！", "!")):
        candidate += "？"
    if looks_like_narration_line(candidate):
        return ""
    return candidate


def _close_line_index(
    dlg: list[dict[str, Any]],
    entries: list[tuple[int, dict[str, Any]]],
) -> int:
    """N 收束行下标：末拍落地那一句；判不出时退回末句。

    补句、补拍一律不得越过这条线（N 收束后禁续写）。
    """
    if not dlg:
        return 0
    from app.services.gold_story.gold_chat.validate import _line_fulfills_beat

    idx = -1
    if entries:
        last_entry = entries[-1][1]
        for i, row in enumerate(dlg):
            if _line_fulfills_beat(
                str(row.get("speaker") or "").strip(),
                str(row.get("line") or "").strip(),
                last_entry,
            ):
                idx = i
    if idx < 0:
        idx = len(dlg) - 1
    return max(0, min(len(dlg) - 1, idx))


# 中文数字 + 阿拉伯数字（含「二十」「七年」「两天」这类数量词）
_RE_NUMERAL = re.compile(
    r"[零一二两三四五六七八九十百千万亿]+(?:年|天|次|岁|个|块|分钟|小时|遍|口)|"
    r"\d+(?:年|天|次|岁|个|块|分钟|小时|遍|口)?"
)


def _numeral_set(text: str) -> set[str]:
    return {m.group(0) for m in _RE_NUMERAL.finditer(str(text or ""))}


def apply_n_stun_close_window_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """N：把孩子的「愣住/接不住」句移进**末四句窗口**。

    N 的机制终点是「对方被问住」，机检只在末四句里找愣住。但 seed 的拍序
    常把语塞排在中段（#135 实测：妈妈设问→灿灿「呃……我……」→妈妈再追问，
    语塞被夹在两个家长问句之间），于是语句上是接得住的，闸门却判「收束须愣住」。

    做法：句子内容不动，只调整位置——把该句移到**最后一个家长句之前**
    （家长的收尾句保持最末）。移动后若造成同一孩子连说，就近换位。
    """
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 5:
        return story, []
    from app.services.daily_story.story_types.n.validate import (
        RE_STUN_CLOSE,
        stun_close_hit,
    )

    lines = [str(r.get("line") or "") for r in dlg]
    if stun_close_hit(lines):
        return story, []
    parents = {"妈妈", "爸爸"}
    kids = {"昭昭", "灿灿"}

    # 找最后一句「孩子被问住」：含愣住词、且不是反问（问句是追问不是破功）
    stun_idx = -1
    for i, row in enumerate(dlg):
        sp = str(row.get("speaker") or "").strip()
        ln = str(row.get("line") or "").strip()
        if sp not in kids or not ln:
            continue
        if not RE_STUN_CLOSE.search(ln):
            continue
        if ln.rstrip().endswith(("？", "?")):
            continue
        stun_idx = i
    if stun_idx < 0:
        return story, []

    parent_idx = [i for i, r in enumerate(dlg) if str(r.get("speaker") or "").strip() in parents]
    target = parent_idx[-1] if parent_idx and parent_idx[-1] > stun_idx else len(dlg) - 1
    if target == stun_idx:
        return story, []

    row = dlg.pop(stun_idx)
    if stun_idx < target:
        target -= 1
    target = max(0, min(target, len(dlg)))
    dlg.insert(target, row)

    def _adjacent(rows: list[dict[str, Any]]) -> bool:
        sp = [str(r.get("speaker") or "").strip() for r in rows]
        return any(a == b and a in kids for a, b in zip(sp, sp[1:]))

    if _adjacent(dlg):
        # 就近换位：原位置往前后各试一格，仍不行就放弃（交给上层重掷）
        dlg.pop(target)
        for alt in (target - 1, target + 1, target - 2):
            if 0 <= alt <= len(dlg):
                dlg.insert(alt, row)
                if not _adjacent(dlg):
                    break
                dlg.pop(alt)
        else:
            return story, []
    if not stun_close_hit([str(r.get("line") or "") for r in dlg]):
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"N愣住句移入末四段:{stun_idx + 1}→{target + 1}"]


_RE_SELF_THIRD_PERSON = re.compile(
    r"(?:不能这样弄|别这样弄|别这么弄|别欺负|不能这么弄|别弄)(昭昭|灿灿)"
)


def apply_n_parent_beat_ownership_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """N：孩子用**第三人称说自己**时，把这句还给家长。

    判据窄且确定：孩子不会说「不能这样弄<自己的名字>」——那是大人打圆场的口气
    （#135 实测：妈妈那句「不能这样弄X，跟他玩吧」被写进灿灿名下，
    变成灿灿在骂自己，读者直接读不通）。

    只认「劝止词 + 自己的名字」这一种形态。**不要**用 `_line_fulfills_beat`
    按 beat 宽匹配：它会把「这玩具是妈妈买的，归我」误判成家长的追问拍，
    于是把昭昭的开场句改挂到妈妈名下，反而制造 `保真-seed角色`（实测 20 次）。
    """
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 3:
        return story, []
    kids = {"昭昭", "灿灿"}
    parents = ["妈妈", "爸爸"]
    # 本场谁是家长：优先用契约里出现过的家长名
    present_parent = ""
    for item in beat_chain or []:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        if sp in parents:
            present_parent = sp
            break
    if not present_parent:
        present_parent = "妈妈"

    notes: list[str] = []
    changed = 0
    for row in dlg:
        sp = str(row.get("speaker") or "").strip()
        if sp not in kids:
            continue
        line = str(row.get("line") or "").strip()
        m = _RE_SELF_THIRD_PERSON.search(line)
        if not m or m.group(1) != sp:
            continue
        row["speaker"] = present_parent
        notes.append(f"劝止句误挂孩子:{sp}→{present_parent}")
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, notes[:3]

def apply_n_seed_numeral_fidelity_patch(
    story: dict[str, Any],
    *,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """把 seed 里的**数量词**还原回正文。

    seed 是素材事实：数字（喊了几年妈、几岁、几天…）来自原片，不是措辞。
    LLM 修稿会以"这不合理"为由把它改成合理数字，恰好把童言无忌的荒诞抹平
    （#135 实测：seed「我喊了二十年妈妈」被改写为「七年」——7 岁孩子说 7 年
    是事实不是胡说，笑点当场消失，两位审稿人都因此判不成立）。

    只对「同一个说话人 + 字符重合度高」的那一句还原数字，不做整句替换，
    避免把 LLM 的扩写成果覆盖掉。
    """
    if not isinstance(dialogue_seed, list) or not dialogue_seed:
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, []
    notes: list[str] = []
    changed = 0
    for item in dialogue_seed:
        if not isinstance(item, dict):
            continue
        sp = str(item.get("speaker") or "").strip()
        src = str(item.get("line") or item.get("intent") or "").strip()
        src_nums = _numeral_set(src)
        if not sp or not src_nums:
            continue
        src_bare = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", src)
        if not src_bare:
            continue
        # 逐个候选句：所有「同说话人 + 提到同一批数量词」的句子都要还原。
        # 不能只改重合度最高的那一句——LLM 会在稿子里**重复**同一个数量主张，
        # 只改第一处就会留下前后矛盾（#135 实测：第5句已是「二十年」，
        # 第14句又写「我喊了七年，你才两年」，两位审稿人同时判自相矛盾）。
        fixed_any = False
        for i, row in enumerate(dlg):
            if str(row.get("speaker") or "").strip() != sp:
                continue
            cur_line = str(row.get("line") or "")
            cur_nums = _numeral_set(cur_line)
            if not cur_nums or cur_nums == src_nums:
                continue
            # 必须与 seed 句共享至少一个数量词，否则是无关句，不要动
            if not (cur_nums & src_nums):
                continue
            cur_bare = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", cur_line)
            if not cur_bare:
                continue
            # 用**字符集合重合度**（Jaccard），不用位置比对：
            # LLM 复述同一主张时会换语序（「反正我喊了七年，你才两年」
            # vs seed「你才喊了两年妈，我喊了二十年妈妈」），位置比对得 0 分，
            # 集合重合度约 0.47。改用集合后既能认出同一主张，又不会误吞无关句。
            _s1, _s2 = set(src_bare), set(cur_bare)
            if not _s1 or not _s2:
                continue
            if len(_s1 & _s2) / len(_s1 | _s2) < 0.4:
                continue
            # 按**出现顺序**逐个对齐：句子结构没变时，第 i 个数量词对应第 i 个。
            # 按长度/内容匹配会互相抢位（实测把「七年」替换成了「两年」）。
            cur_seq = [m.group(0) for m in _RE_NUMERAL.finditer(cur_line)]
            src_seq = [m.group(0) for m in _RE_NUMERAL.finditer(src)]
            if len(cur_seq) == len(src_seq):
                new_line = cur_line
                for bad, good in zip(cur_seq, src_seq):
                    if bad != good:
                        new_line = new_line.replace(bad, good, 1)
            else:
                # 数量词个数都变了：不是改写，是**整段论据被换掉**。
                # 典型是 LLM 把「一年顶十年，我喊了七十年」压缩成「我喊了二十年」，
                # 荒诞换算规则整条消失——恰好是笑点本体（#135 实测，两位审稿人
                # 都以「7 岁说 20 年」判硬伤）。此时以 seed 那句为准整句还原。
                new_line = src if len(src) <= 24 else cur_line
            if new_line != cur_line:
                dlg[i]["line"] = new_line
                fixed_any = True
                notes.append(
                    f"seed数量词还原:第{i + 1}句{sp}{sorted(cur_nums)}→{sorted(src_nums)}"
                )
        if fixed_any:
            changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, notes[:3]


def apply_n_seed_coverage_local_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
    mom_lines_max: int | None = None,
    max_inserts: int = 5,
) -> tuple[dict[str, Any], bool]:
    """N：正文不足字数时，用 H3b seed 的**未落地拍**按拍序补回。

    seed 是已生成契约，搬它不新增剧情事实、也不占 LLM 修稿预算；
    比模板垫字更贴机制链。家长额度按 mom_lines_max 控制，
    收束拍之后不再补（N 收束后禁续写）。
    """
    import copy

    from app.services.daily_story.prompts import (
        DAILY_STORY_BODY_CHARS_MIN,
        dialogue_total_chars,
    )
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        _line_fulfills_beat,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = _beat_chain_entries(chain)
    if not entries:
        return story, False
    seed = dialogue_seed
    if not isinstance(seed, list):
        return story, False
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, False
    from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS

    mom_max = None if mom_lines_max is None else max(0, int(mom_lines_max))
    inserts = 0
    changed = False
    for entry_index, (_beat_no, entry) in enumerate(entries):
        if inserts >= max_inserts:
            break
        if dialogue_total_chars({"dialogue": dlg}) >= DAILY_STORY_BODY_CHARS_MIN:
            break
        speaker = str(entry.get("speaker") or "").strip()
        if not speaker:
            continue
        if any(
            _line_fulfills_beat(
                str(row.get("speaker") or "").strip(),
                str(row.get("line") or "").strip(),
                entry,
            )
            for row in dlg
        ):
            continue
        if speaker in {"妈妈", "爸爸"} and mom_max is not None:
            used = sum(
                1 for row in dlg if str(row.get("speaker") or "").strip() == speaker
            )
            if used >= mom_max:
                continue
        candidates: list[Any] = []
        if 0 <= entry_index < len(seed):
            candidates.append(seed[entry_index])
        candidates.extend(
            item for i, item in enumerate(seed[: len(entries)]) if i != entry_index
        )
        line = ""
        for item in candidates:
            if not isinstance(item, dict):
                continue
            if str(item.get("speaker") or "").strip() != speaker:
                continue
            raw = str(item.get("line") or "").strip()
            if not raw:
                raw = str(item.get("intent") or "").strip()
                parts = re.split(r"[：:]", raw, maxsplit=1)
                raw = parts[1].strip() if len(parts) == 2 else raw
            if not raw:
                continue
            if not raw.endswith(("。", "！", "？", "!", "?", "~")):
                raw += "。"
            if len(raw) > CHAT_MAX_LINE_CHARS:
                continue
            from app.services.gold_story.scene import looks_like_narration_line

            if looks_like_narration_line(raw):
                continue
            from app.services.gold_story.gold_chat.length import (
                _pad_line_is_duplicate,
            )

            if _pad_line_is_duplicate(
                raw, [str(row.get("line") or "") for row in dlg]
            ):
                continue
            line = raw
            break
        if not line:
            continue
        anchor = -1
        for prev_index in range(entry_index - 1, -1, -1):
            prev_entry = entries[prev_index][1]
            for i, row in enumerate(dlg):
                if _line_fulfills_beat(
                    str(row.get("speaker") or "").strip(),
                    str(row.get("line") or "").strip(),
                    prev_entry,
                ):
                    anchor = max(anchor, i)
            if anchor >= 0:
                break
        insert_at = len(dlg) - 1 if anchor < 0 else anchor + 1
        insert_at = max(0, min(len(dlg), insert_at))
        insert_at = min(insert_at, _close_line_index(dlg, entries))
        dlg.insert(insert_at, {"speaker": speaker, "line": line})
        inserts += 1
        changed = True
    if not changed:
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = dlg
    return out, True


def apply_cast_membership_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """契约外说话人一律删除，收束句之后也不例外。

    机检的「保真-角色表外台词」是无条件硬拦，而此前所有清理补丁都只处理
    到收束句为止，收束之后的旁观句无人管——实测灿灿的句子几乎都落在
    收束句之后（#87）。这里做一次全局收口：删掉契约 beat_chain 里没有拍
    的孩子台词（家长按额度另管），并保证句数不低于下限、收束句仍在末尾。
    """
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        resolve_story_beat_chain,
    )

    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = _beat_chain_entries(chain)
    cast = {
        str(entry.get("speaker") or "").strip()
        for _n, entry in entries
        if str(entry.get("speaker") or "").strip()
    }
    if len(cast) < 2:
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, []
    parents = {"妈妈", "爸爸"}
    # 产品规则「必须有两个孩子出场」优先于「契约拍里有没有他」。
    # 昭昭/灿灿都是合法在场人：即便契约漏写了某一方的拍，也不能删他的台词，
    # 否则会与「插反应句拆孩子连说」形成删-插死循环（#87 实测 150 次）。
    # 只删两个既定孩子之外的、契约未登记的闯入者。
    known_kids = {"昭昭", "灿灿"}
    kept: list[dict[str, Any]] = []
    dropped: list[str] = []
    for row in dlg:
        speaker = str(row.get("speaker") or "").strip()
        if (
            speaker
            and speaker not in cast
            and speaker not in parents
            and speaker not in known_kids
        ):
            dropped.append(speaker)
            continue
        kept.append(row)
    if not dropped:
        return story, []
    # 契约外台词是**无条件硬拦**，删了句数不足就交给后续补位/垫字去补，
    # 不能因为「删完会短」就整体放行——放行等于把违规稿送进终检。
    out = copy.deepcopy(story)
    out["dialogue"] = kept
    return out, [f"删除契约外说话人:{'、'.join(dict.fromkeys(dropped))}"]


# 桥接句：**最后手段**。只在成稿真的连说时才插，用于把连说拆开。
# 不承载剧情信息（那不是它的职责），只做最小承接，避免被判「对象动机落空」。
_N_BRIDGE_LINES: tuple[str, ...] = (
    "你这话说得我心里直打鼓。",
    "我怎么觉得越听越没边了。",
    "照你这么说，这事还真能成？",
    "你要是能圆回来，我就信你。",
    "我琢磨着这里头有点不对。",
)

# 同一条原则：最小承接，不评价、不提问（避免答非所问）。
_N_REACT_LINES: tuple[str, ...] = (
    "你这话我可要琢磨琢磨。",
    "我听着怎么这么玄乎。",
    "照这说法，我也能试试。",
    "你要是真行，我就服你。",
    "这里头我怕是有诈。",
    "你可别把我绕进去。",
)


# 纯动作句的改写词库：把「笑了一声」这类舞台说明换成**真的说出口的话**。
# 按动作语义分档，避免把「笑」一律改成同一句。
_ACTION_TO_SPEECH: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"笑|噗|拍腿"), ("你可真敢说。", "这也太好笑了吧。")),
    (re.compile(r"点头|点头|嗯"), ("行，我信你。", "那就这么定了。")),
    (re.compile(r"摇头|撇嘴|翻白眼"), ("我可不信。", "你这话太离谱了。")),
    (re.compile(r"愣|发愣|无语|僵"), ("你再说一遍？", "我没听明白。")),
    (re.compile(r"皱眉|瞪|挑眉"), ("你这么说我可不服。", "你这话我可不爱听。")),
    (re.compile(r"叹|深吸|倒吸"), ("唉，随你吧。", "我真拿你没办法。")),
)


def apply_pure_action_to_speech_patch(
    story: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """把只有动作/神态的台词改成真的说出口的话。

    对话稿里动作不能当台词（观众听到的是演员在念动作说明）。机检会直接
    拒绝这类句子，但拒绝之后还得有人改——这里按动作语义给一句自然对白，
    句数与 speaker 不变，只换措辞。
    """
    if not isinstance(story, dict):
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, []
    from app.services.gold_story.gold_chat.validate import _looks_like_pure_action

    existing = [str(r.get("line") or "").strip() for r in dlg]
    changed = 0
    for row in dlg:
        line = str(row.get("line") or "").strip()
        if not _looks_like_pure_action(line):
            continue
        replacement = ""
        for pat, cands in _ACTION_TO_SPEECH:
            if not pat.search(line):
                continue
            for cand in cands:
                if cand not in existing:
                    replacement = cand
                    break
            if replacement:
                break
        if not replacement:
            continue
        row["line"] = replacement
        existing.append(replacement)
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"纯动作句改台词:{changed}"]


def apply_n_token_repeat_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """机制怪词只允许在「蹦出」那一句出现原形，之后一律用「这词」指代。

    绕圈规则是按「同一个词出现在连续 4 句」扣分的，而怪词很容易连着出现
    （孩子抛词 → 旁观问词 → 孩子解释词 → 家长追问词），四条连在一起就
    直接扣 10 分、结构分掉到 70（#87 实测）。

    处理方式：
      - 保留**首次**出现（那正是机制要的「突然蹦出」）；
      - 后续行若以「词+问号/逗号」开头且本行已有指代 → 直接删掉那个词头；
      - 其它情况把词换成「这词」，保证句子仍然通顺。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        _n_declared_word_token,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    # 逐拍填词的每一句都已强制「照搬上一句的具体词」咬合（_perbeat_anchor_ok），
    # 这里再按上一句的语义类型换词库句，只会把好句子换成「反正我就是不让」
    # 这类态度句（#138 实测：第 3、12 句被子换成池子句，终检判接不上）。
    if _perbeat_mode():
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    tokens = {
        tok
        for _n, entry in _beat_chain_entries(chain)
        for tok in [
            _n_declared_word_token(str(entry.get("intent") or ""))
        ]
        if tok
    }
    if not tokens:
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, []
    seen_first = False
    changed = 0
    for row in dlg:
        line = str(row.get("line") or "")
        if not line:
            continue
        hit = next((t for t in tokens if t in line), "")
        if not hit:
            continue
        if not seen_first:
            seen_first = True
            continue
        # 词头 + 标点，且本行已有指代 → 删掉词头
        head_re = re.compile(
            r"^\s*" + re.escape(hit) + r"\s*[，,？?！!。…]?\s*"
        )
        if re.search(r"这词|这个词", line) and head_re.search(line):
            row["line"] = re.sub(head_re, "", line, count=1)
            changed += 1
            continue
        row["line"] = line.replace(hit, "这词")
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"N怪词重复已收敛:{changed}"]


_N_CLOSE_LINE_YANK_RE = re.compile(
    r"我认栽|我服了|行吧|服了|接不住|说不出|放弃|算了|打草稿"
)


# 同伙加码的兜底台词：自足、不依赖上下文、不问任何信息。
# 用在「模型把她的拍写成了关键追问」时替换——她可以抢着编，但不能替妈妈发问。
_PARTNER_PILE_ON_BY_INTENT: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"报出一串|也报|名字"), "我也报几个，比他那些还多。"),
    (re.compile(r"更离谱|细节|编得更圆"), "他还说下回要带一帮人一起来。"),
    (re.compile(r"也见过|作证"), "我也见过，就在楼下那条街上。"),
    (re.compile(r"往下推|煞有介事"), "这算什么，往后还有更热闹的。"),
    (re.compile(r"更厉害|抢着"), "我那边还有更厉害的说法呢。"),
    (re.compile(r"纠正|改成自己"), "不对不对，他那版说错了一个地方。"),
)
_PARTNER_FALLBACK = "我也知道这事，比他说的还离谱。"


_TOKEN_DEF_RE = re.compile(r"就是|意思是|指的|算是")


_N_DISMISSIVE_RE = re.compile(
    r"反正我就这么说|你信不信都行|你自己想吧|我说完了|信不信随你|"
    r"爱信不信|随你怎么想"
)


def apply_n_dismissive_prune_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """清掉「敷衍收摊」类句子，最多保留一句。

    「反正我就这么说」+「我说完了，你自己想吧」+「你信不信都行」是同一个
    态度换词说多遍，判换词重复；而且这类句子**不含任何信息**，既不推进
    也不能被接住，紧跟在任何一句后面都是「接不上」（#87 实测反复）。

    保留最后一句（它离收束最近，起「嘴硬到底」作用），其余删掉。
    """
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 4:
        return story, []
    hits = [
        i
        for i, row in enumerate(dlg)
        if _N_DISMISSIVE_RE.search(str(row.get("line") or ""))
    ]
    if len(hits) <= 1:
        return story, []
    keep = hits[-1]
    drop = {i for i in hits if i != keep}
    out_dlg = [row for i, row in enumerate(dlg) if i not in drop]
    # 删句会造成新的同人相邻：这里就地拆开（把重复那条挪到后面）
    kids = {"昭昭", "灿灿"}
    for k in range(len(out_dlg) - 1):
        a = str(out_dlg[k].get("speaker") or "").strip()
        b = str(out_dlg[k + 1].get("speaker") or "").strip()
        if a in kids and a == b:
            row = out_dlg.pop(k + 1)
            close_now = max(
                (
                    z
                    for z, rr in enumerate(out_dlg)
                    if str(rr.get("speaker") or "").strip() in {"妈妈", "爸爸"}
                ),
                default=len(out_dlg) - 1,
            )
            out_dlg.insert(max(1, min(close_now, len(out_dlg) - 1)), row)
            break
    out = dict(story)
    out["dialogue"] = out_dlg
    return out, [f"N敷衍句去重:{len(drop)}句"]


def apply_n_explain_dedup_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """机制解释句只留一句，重复的那句改写成「补一层细节」。

    同义重复很容易出现：先说「X 就是别人给你钱，因为你在街上工作」，
    家长追问后再答「就是别人给你钱，因为你在街上工作」——后半段完全一样，
    终检判换词重复（#87 实测，这是最后一类残留硬伤）。

    处理：找出第二处及以后的定义式句子（含「就是/意思是/指的/算是」且
    与前面某句高度重合），把它改写成**推进一层**的说法（不重复定义）。
    """
    from app.services.gold_story.gold_chat.validate import _bigrams

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 4:
        return story, []
    parents = {"妈妈", "爸爸"}
    defs: list[tuple[int, set[str]]] = []
    changed = 0
    for i, row in enumerate(dlg):
        line = str(row.get("line") or "")
        if str(row.get("speaker") or "").strip() in parents:
            continue
        if not _TOKEN_DEF_RE.search(line):
            continue
        grams = _bigrams(line)
        dup = any(
            len(grams & prev) >= max(4, min(len(grams), len(prev)) // 2)
            for _j, prev in defs
        )
        if dup:
            # 改写成推进一层：给一个新的具体观察，不重复定义
            row["line"] = "他还说这事一个月能碰上好几回。"
            changed += 1
        defs.append((i, grams))
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"N解释句去重:{changed}句"]


_RE_PINNED_LINE = re.compile(r"｜台词：\s*(.+)$")


def apply_n_beat_line_pin_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """把契约里**已经写好的台词**（intent 里 `｜台词：…`）落到正文。

    这是最直接的收敛手段：既然契约里那句话已经是成品（自足、含怪词、
    与相邻拍呼应），就不该再让模型改写。改写只会引入接不上/重复。
    按拍序与正文顺序对齐，逐个说话人依次替换。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = [e for _n, e in _beat_chain_entries(chain)]
    if not entries:
        return story, []
    pinned: dict[str, list[str]] = {}
    for e in entries:
        sp = str(e.get("speaker") or "").strip()
        m = _RE_PINNED_LINE.search(str(e.get("intent") or ""))
        if sp and m:
            pinned.setdefault(sp, []).append(m.group(1).strip())
    if not pinned:
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    seen: dict[str, int] = {}
    changed = 0
    for row in dlg:
        sp = str(row.get("speaker") or "").strip()
        lines = pinned.get(sp)
        if not lines:
            continue
        k = seen.get(sp, 0)
        if k >= len(lines):
            continue
        seen[sp] = k + 1
        target = lines[k]
        if str(row.get("line") or "").strip() == target:
            continue
        row["line"] = target
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"契约台词落到正文:{changed}句"]


# 「对说话本身的评论」——不含任何故事内容，接在谁后面都接不住。
_N_META_TALK_RE = re.compile(
    r"反正我就这么说|你信不信都行|我说完了|你自己想吧|"
    r"我可要琢磨|你这话|爱信不信|随你怎么想|接着往下讲|"
    r"这话我可|"
    # 「自证真诚 / 复述自己刚才说过的话」：同样不含任何新信息，
    # 插在问句后面就是答非所问（#138 实测：「我认真的，不是随口说说」
    # 「当然，我刚才就是这么认真回答的」被终检判「没接住话头」）。
    r"我是认真讲的|我认真的|不是随口|你别不信|你别打岔|"
    r"我刚才就是这么|我刚才说了|我说的是真的|"
    r"我是认真|说真的|真的呀$"
)

# 「嘴硬」句：只表达**坚持自己说过的话**这一态度，不含任何具体剧情。
# 早前这一池写过 #87 的具体内容（「好人给我钱」），于是任何 N 类故事
# 只要用到这一池，就会凭空冒出「好人确实给我钱」这种别的故事的情节
# （#135 实测：正文里出现了 #87 的台词）。态度池必须与剧情无关。
# 这一池专门替换「空话/元话语」句，位置几乎总是**紧跟在对方一句主张之后**
# （对方宣示所有权、放话、指责）。所以每条都必须能接住「主张」这个话头：
# 表态不认、顶回去，且不引用任何具体剧情。
# 早前写的是「我说的是真的，你爱信不信」——对方还没质疑真实性，这话头对不上，
# 终检直接判「接不上」（#135 实测）。
_N_INSIST_LINES: tuple[str, ...] = (
    "反正我就是不让，你能拿我怎么样！",
    "我说不给就是不给，你别再问了！",
    "你说了半天也没用，我还是这句！",
    "我不管你怎么说，反正我不松口！",
)

# 第二个孩子的台词**按上一句的类型**选——这样位置就保证了咬合：
#   上一句在报名字 → 她比数量；上一句在讲钱 → 她要入伙；
#   上一句是个短补词 → 她认下并请对方继续；其余 → 她表态相信。
# 这类配对是按「拍的语义类型」设计的，与具体剧情无关。
_N_SIDE_BY_PREV: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(r"叫|名字|好人来"),
        (
            "才三个？我认识五个，比你说的这几个还多。",
            "这名字我也会编，一口气能给你报出五个来。",
            "你报的这几个我都没听过，我另给你说一批。",
            "我这边认识的人更多，名字能报上一长串。",
        ),
    ),
    (
        re.compile(r"钱|给|挣|赚"),
        (
            "有钱拿你居然不早说，这事必须算我一个。",
            "那我也去，你带上我，我给你打下手。",
            "我也去，我跑得比你还快，少不了我。",
            "这种事你得叫上我，我可不想落下。",
        ),
    ),
    (
        re.compile(r"反正|认准|真的|记着"),
        (
            "行行，我信你，你说什么我都当真。",
            "你说的我都听，这个我不跟你争。",
            "好，就按你说的算，我一个字都不怀疑。",
            "我信我信，你说的这些我全记着。",
        ),
    ),
)
# 上一句是「极短补词」（如「苹果。」）时的接法：认下 + 请对方继续
_N_SIDE_AFTER_ADDON: tuple[str, ...] = (
    "行，这个我记下了，你接着说别的。",
    "这个我也写下来了，你再往下讲。",
    "好，这个我记着，你继续往下说。",
)


_THIRD_PARTY_RE = re.compile(r"^(?:他|她|那人|那个人|他们)(?:还)?说")


def apply_n_addon_prune_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """补词句只出现一次，后面不许再延展；未确立的第三方发言要换掉。

    两个都是终检反复点的硬伤：
      - 补词（如「苹果。」）本身就是荒诞的顺手一抛，后续再「买苹果、买完
        苹果再去要钱」就是把玩笑当成情节发展，读者接不住；
      - 「他还说……」「那人说……」引出一个前文没交代的人，判「缺前提」。
    处理：补词之后的句子不再提该词；提到未确立第三方的句子换成嘴硬句。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    # 逐拍模式：这里会把「提到未确立第三方」的句子换成嘴硬句
    # （「你说了半天也没用，我还是这句！」），而逐拍稿的每个第三方提及
    # 都已在生成阶段限定为契约在场角色，不该再被替换（#138 实测）。
    if _perbeat_mode():
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = [e for _n, e in _beat_chain_entries(chain)]
    parents = {"妈妈", "爸爸"}
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 4:
        return story, []
    used = {str(r.get("line") or "").strip() for r in dlg}

    # 找补词行：孩子说的、去掉标点≤4 字的独立短句
    addon_idx = -1
    addon_word = ""
    for i, row in enumerate(dlg):
        if str(row.get("speaker") or "").strip() in parents:
            continue
        bare = re.sub(r"[^\u4e00-\u9fffA-Za-z]", "", str(row.get("line") or ""))
        if 0 < len(bare) <= 4:
            addon_idx = i
            addon_word = bare
            break

    changed = 0
    for i, row in enumerate(dlg):
        if i <= addon_idx or not addon_word:
            break
        line = str(row.get("line") or "")
        if addon_word and addon_word in line:
            # 延展补词 → 换成不带该词的说法
            repl = next(
                (c for c in _N_INSIST_LINES if c not in used and addon_word not in c),
                "",
            )
            if repl:
                row["line"] = repl
                used.add(repl)
            else:
                # 没有可用的替换句就留空，由后面的删空句步骤处理
                row["line"] = ""
            changed += 1
    for row in dlg:
        line = str(row.get("line") or "")
        if not _THIRD_PARTY_RE.search(line):
            continue
        repl = next((c for c in _N_INSIST_LINES if c not in used), "")
        if not repl:
            continue
        row["line"] = repl
        used.add(repl)
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"N补词延展/未确立第三方已清理:{changed}句"]


def apply_n_meta_talk_and_side_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """① 清掉「评论说话本身」的空话；② 第二个孩子的句子按上一句类型咬合。

    这是「两个人各说各的」的完整根因链：
      - 昭昭后半段被垫进「反正我就这么说」「你这话我可要琢磨琢磨」这类空话，
        它们不含任何故事内容，接在谁后面都接不住；
      - 灿灿的台词原本是「自足句」，自足就等于不接话头，放进对话必然
        判答非所问（#87 实测：16 句里有 7 句零重合）。
    所以空话换成有内容的嘴硬句，灿灿的句子按上一句的**语义类型**配对。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        _n_declared_word_token,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    # 逐拍模式：逐拍稿的每一句都由 _perbeat_anchor_ok 强制咬合上一句，
    # 这里「空话→嘴硬句」「按上一句类型换词库句」两步只会把好句子换成
    # 「反正我就是不让」「我说不给就是不给」这类无剧情态度句，终检必判
    # 接不上/错位（#138 实测：第 3、7 句被子换成池子句后整稿退回）。
    if _perbeat_mode():
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = [e for _n, e in _beat_chain_entries(chain)]
    if not entries:
        return story, []
    slot_owner = ""
    for e in entries:
        if _n_declared_word_token(str(e.get("intent") or "")):
            slot_owner = str(e.get("speaker") or "").strip()
            break
    kids = {
        str(e.get("speaker") or "").strip()
        for e in entries
        if str(e.get("speaker") or "").strip() in {"昭昭", "灿灿"}
    }
    partner = next((k for k in sorted(kids) if k != slot_owner), "") if slot_owner else ""
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 3:
        return story, []
    parents = {"妈妈", "爸爸"}
    used = {str(r.get("line") or "").strip() for r in dlg}
    changed_meta = 0
    changed_side = 0
    dropped_meta = 0
    drop_idx: set[int] = set()

    def _first_unused(options: tuple[str, ...]) -> str:
        for cand in options:
            if cand not in used and len(cand) <= 24:
                return cand
        return ""

    # ── 该角色尚未落地的契约拍：优先用它替换/贴靠，而不是词库 ──────────
    # 词库句只表态度、不含剧情，插到语义槽位上必然被终检判「答非所问」
    # （#138 实测：「反正我就是不让」「照这说法，我也能试试」全被驳回）。
    # 契约里该角色还没落地的拍本身就是有内容的台词。
    from app.services.gold_story.gold_chat.validate import _line_fulfills_beat
    from app.services.gold_story.scene import _seed_intent_to_line

    from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS as _LINE_MAX

    unlanded: dict[str, list[str]] = {}
    for entry in entries:
        owner = str(entry.get("speaker") or "").strip()
        if owner not in {"昭昭", "灿灿"}:
            continue
        landed = any(
            _line_fulfills_beat(owner, str(r.get("line") or "").strip(), entry)
            for r in dlg
        )
        if landed:
            continue
        text = _seed_intent_to_line(str(entry.get("intent") or ""))
        # 只收已经是「说出口的话」的 intent：叙述型（「一本正经说妈妈像老虎」）
        # 转出来仍是旁白腔，直接插进对白会被终检判旁白/语病（#138 实测）。
        if text and len(text) <= _LINE_MAX and _intent_text_is_speakable(
            text, speaker=owner
        ):
            unlanded.setdefault(owner, []).append(text)

    def _next_contract(speaker: str) -> str:
        queue = unlanded.get(speaker) or []
        while queue:
            cand = queue.pop(0)
            if cand not in used:
                return cand
        return ""

    # seed 里该角色尚未说出口的行：本故事的**真实素材**，比态度词库更能接住话头。
    # 词库句（「反正我就是不让」「照这说法我也能试试」）不含剧情，插进语义槽位
    # 必被终检判「答非所问」（#138 实测数十次）。
    from app.services.gold_story.scene import _seed_intent_to_line as _to_line

    seed_queue: dict[str, list[str]] = {}
    for _item in dialogue_seed or []:
        if not isinstance(_item, dict):
            continue
        _sp = str(_item.get("speaker") or "").strip()
        _raw = str(_item.get("intent") or _item.get("line") or "").strip()
        if not _sp or not _raw:
            continue
        _txt = _to_line(_raw)
        if not _txt or _txt in used:
            continue
        if not _intent_text_is_speakable(_txt, speaker=_sp):
            continue
        seed_queue.setdefault(_sp, []).append(_txt)

    def _take_seed(speaker: str) -> str:
        sq = seed_queue.get(speaker) or []
        while sq:
            cand0 = sq.pop(0)
            if cand0 not in used:
                return cand0
        return ""

    def _best_line(speaker: str, pool: tuple[str, ...]) -> str:
        """seed 优先，其次契约未落地拍，最后才是态度词库。

        词库只在 seed/契约都取不到时兜底：没有内容可用时，插一句无内容的话
        仍好过让连说留在稿里（结构分直接扣 15 分过不了线）。
        """
        return _take_seed(speaker) or _next_contract(speaker) or _first_unused(pool)

    # ① 空话 → 有内容的嘴硬（孩子句）
    for i, row in enumerate(dlg):
        sp = str(row.get("speaker") or "").strip()
        if sp in parents:
            continue
        if not _N_META_TALK_RE.search(str(row.get("line") or "")):
            continue
        # 紧跟在家长提问后的孩子句是**应答槽**，不能换成「反正我就是不让」
        # 这类顶嘴——换成顶嘴就是答非所问（#135 实测：妈妈问「你妈是谁」，
        # 昭昭被换成「不给就是不给」，终检判接不上）。
        if i > 0 and str(dlg[i - 1].get("speaker") or "").strip() in parents:
            continue
        # seed/契约都取不到内容时，**删掉这句空话**而不是拿态度池顶。
        # 「不给就是不给」「我不松口」这类态度句不含剧情，插到饭桌对话里
        # 必被终检判「接不上」（#111 实测：一整段被子换成嘴硬句，结构分掉到 48）。
        cand = _take_seed(sp) or _next_contract(sp)
        if not cand:
            prev_sp = str(dlg[i - 1].get("speaker") or "").strip() if i > 0 else ""
            next_sp = (
                str(dlg[i + 1].get("speaker") or "").strip()
                if i + 1 < len(dlg)
                else ""
            )
            # 删掉会让孩子连说：这种情况下退回态度池兜底，宁可句子空一点
            if prev_sp and prev_sp == next_sp:
                cand = _first_unused(_N_INSIST_LINES)
                if not cand:
                    continue
            else:
                drop_idx.add(i)
                dropped_meta += 1
                continue
        row["line"] = cand
        used.add(cand)
        changed_meta += 1

    # ② 第二个孩子按上一句类型咬合
    if partner:
        for i in range(1, len(dlg)):
            row = dlg[i]
            if str(row.get("speaker") or "").strip() != partner:
                continue
            prev = str(dlg[i - 1].get("line") or "").strip()
            if not prev:
                continue
            cur = str(row.get("line") or "").strip()
            # 已成型的契约台词不许被词库替换：这一步只负责把**空话/元语言**句
            # 换成咬合上一句的话。若该行本来就是契约拍落地的正式台词，换掉它
            # 等于用态度句顶掉有内容的拍，语义终检必判「答非所问」
            # （#138 实测：灿灿的口径清晰的契约句被换成「反正我就是不让」）。
            if cur and any(
                _line_fulfills_beat(partner, cur, entry) for entry in entries
            ):
                continue
            bare_prev = re.sub(r"[^\u4e00-\u9fffA-Za-z]", "", prev)
            is_addon = 0 < len(bare_prev) <= 4
            if is_addon:
                options = _N_SIDE_AFTER_ADDON
            else:
                options = ()
                for pat, cands in _N_SIDE_BY_PREV:
                    if pat.search(prev):
                        options = cands
                        break
                if not options:
                    options = _N_SIDE_BY_PREV[-1][1]
            # 契约拍优先：灿灿自己的未落地拍是有内容的台词，比词库态度句更
            # 容易通过语义审核（词库句被判「答非所问」，#138 实测）。
            cand = _best_line(partner, options)
            if not cand:
                continue
            if str(row.get("line") or "").strip() == cand:
                continue
            row["line"] = cand
            used.add(cand)
            changed_side += 1

    if drop_idx:
        dlg = [row for j, row in enumerate(dlg) if j not in drop_idx]
    if not changed_meta and not changed_side and not dropped_meta:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    notes: list[str] = []
    if changed_meta:
        notes.append(f"N空话句换嘴硬句:{changed_meta}句")
    if dropped_meta:
        notes.append(f"N空话句删除:{dropped_meta}句")
    if changed_side:
        notes.append(f"第二孩按上句类型咬合:{changed_side}句")
    return out, notes


def apply_n_partner_line_pin_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """把第二个孩子的台词**钉成契约里写的具体台词**。

    她的拍在契约里已经是写好的具体句子（自足、不依赖上文、不含怪词）。
    但模型会自由改写，改出来的句子反复被判「接不上/答非所问/换词重复」
    （#87 实测 30+ 轮，每换一种意图描述就换一种错法）。

    既然契约里的句子本身就是可用的成品台词，这里直接照用：按她的拍序
    依次替换她的台词。只替换「她的说话人」，其余不动。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = [e for _n, e in _beat_chain_entries(chain)]
    if not entries:
        return story, []
    # 旁观主角 = 出现过的、不是机制词槽持有者的那个孩子
    from app.services.gold_story.gold_chat.validate import _n_declared_word_token

    slot_owner = ""
    for e in entries:
        if _n_declared_word_token(str(e.get("intent") or "")):
            slot_owner = str(e.get("speaker") or "").strip()
            break
    kids = {
        str(e.get("speaker") or "").strip()
        for e in entries
        if str(e.get("speaker") or "").strip() in {"昭昭", "灿灿"}
    }
    partner = next((k for k in sorted(kids) if k != slot_owner), "") if slot_owner else ""
    if not partner:
        return story, []
    partner_lines = [
        str(e.get("intent") or "").strip()
        for e in entries
        if str(e.get("speaker") or "").strip() == partner
    ]
    # 只钉「像成品台词」的拍（含句末标点或长度足够），避免把意图当台词写进去
    partner_lines = [
        ln
        for ln in partner_lines
        if ln and (ln.endswith(("。", "！", "？", "…")) or len(ln) >= 8)
        and not re.search(r"^\s*[^：:]{0,12}[：:]", ln)
    ]
    if not partner_lines:
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    changed = 0
    idx = 0
    for row in dlg:
        if str(row.get("speaker") or "").strip() != partner:
            continue
        if idx >= len(partner_lines):
            break
        target = partner_lines[idx]
        idx += 1
        if str(row.get("line") or "").strip() == target:
            continue
        # 她的台词若引用了**还没发生过的事**（如「对，苹果」而对方还没说苹果），
        # 钉住就会造成「先有回应后有事件」。这种情况换成不引用具体名词的说法。
        prev_lines = "".join(
            str(r.get("line") or "") for r in dlg[: dlg.index(row)]
        )
        nouns = [
            w
            for w in re.findall(r"[\u4e00-\u9fff]{2,4}", target)
            if w in target and w not in prev_lines
        ]
        if nouns and re.search(r"^对|^是|^没错", target):
            target = "我也听人这么说过，听着还挺像真的。"
        row["line"] = target
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"第二孩台词钉成契约台词:{changed}句"]


def apply_n_partner_ask_to_pile_on_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """旁观主角不得代问机制关键追问：改写成「同伙加码」。

    她是主角之一，可以抢着编、帮着作证、把谎编得更圆——这些都自足，
    接在哪一拍都成立。但「这词什么意思／谁教你的」必须由立规方问，
    她一问就把妈妈的追问拆断（#87 实测：同一追问被两人各问一半）。

    所以这里把她写出来的关键追问，改成该拍 intent 对应的加码台词。
    """
    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    entries = [e for _n, e in _beat_chain_entries(chain)]
    if not entries:
        return story, []
    # 机制主体 = 词槽持有者；另一个孩子就是旁观主角
    slot_owner = ""
    for e in entries:
        from app.services.gold_story.gold_chat.validate import _n_declared_word_token

        if _n_declared_word_token(str(e.get("intent") or "")):
            slot_owner = str(e.get("speaker") or "").strip()
            break
    kids = {
        str(e.get("speaker") or "").strip()
        for e in entries
        if str(e.get("speaker") or "").strip() in {"昭昭", "灿灿"}
    }
    if not slot_owner:
        # 没有声明词槽的 N 故事（机制靠「自创规则」而非某个怪词，如 #135
        # 「一年顶十年」）就没有 slot_owner，原实现在这里直接早退，
        # 于是搭档的关键追问完全不受约束（实测 27 次被判「追问归属」）。
        # 退而用「机制拍最多」的孩子当机制主体，与其它 N 补丁同一口径。
        from app.services.gold_story.scene import _N_MECHANISM_CHILD_RE

        _mech: dict[str, int] = {}
        for e in entries:
            sp_e = str(e.get("speaker") or "").strip()
            if sp_e in kids and _N_MECHANISM_CHILD_RE.search(
                str(e.get("intent") or "")
            ):
                _mech[sp_e] = _mech.get(sp_e, 0) + 1
        if _mech:
            slot_owner = max(_mech, key=lambda k: _mech[k])
    partner = next((k for k in sorted(kids) if k != slot_owner), "") if slot_owner else ""
    if not partner:
        return story, []
    # 搭档自己那些「关键追问」拍不能当改写素材，否则改出来的还是追问
    from app.services.gold_story.gold_chat.validate import _RE_KEY_ASK_CONTENT

    partner_intents = [
        str(e.get("intent") or "")
        for e in entries
        if str(e.get("speaker") or "").strip() == partner
        and not _RE_KEY_ASK_CONTENT.search(str(e.get("intent") or ""))
    ]
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    existing = [str(r.get("line") or "").strip() for r in dlg]
    changed = 0
    pidx = 0
    for row in dlg:
        if str(row.get("speaker") or "").strip() != partner:
            continue
        line = str(row.get("line") or "")
        intent = partner_intents[pidx % len(partner_intents)] if partner_intents else ""
        pidx += 1
        is_key_ask = bool(re.search(r"[？?]", line)) and bool(
            re.search(
                r"什么意思|啥意思|是什么|是啥|什么词|这词|那词|谁教|"
                r"哪来|哪儿来|什么时候|几点|哪天|在哪儿|什么地方|哪里|几个|多少",
                line,
            )
        )
        if not is_key_ask:
            continue
        replacement = ""
        for pat, cand in _PARTNER_PILE_ON_BY_INTENT:
            if pat.search(intent) and cand not in existing:
                replacement = cand
                break
        if not replacement:
            replacement = _PARTNER_FALLBACK
        row["line"] = replacement
        existing.append(replacement)
        changed += 1
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = dlg
    return out, [f"旁观主角代问改加码:{changed}句"]


def apply_n_move_close_to_tail_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """把家长的破功收束句挪到**最后一句**。

    收束是 N 的机制终点：家长被整懵后收场，之后不该再有人说话。
    但补拍/插反应句很容易把句子塞到它后面，于是「收束在中间、后面继续
    演」——这既不合机制，也让愣住收束离开末段窗口（只能靠旁人一句
    「妈妈接不住了」蒙混过闸，#87 实测）。

    做法：找出最后一句家长破功句，若它后面还有句子，就把后面那些
    **孩子之间**的对话整体前移（保持相对顺序），让收束落到末尾。
    """
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 4:
        return story, []
    parents = {"妈妈", "爸爸"}
    close_idx = -1
    for i, row in enumerate(dlg):
        sp = str(row.get("speaker") or "").strip()
        if sp not in parents:
            continue
        if _N_CLOSE_LINE_YANK_RE.search(str(row.get("line") or "")):
            close_idx = i
    if close_idx < 0 or close_idx == len(dlg) - 1:
        return story, []
    after = dlg[close_idx + 1:]
    # 收束后面若还有家长句，说明不止一个收束，交给别的规则；这里只处理孩子句
    if any(str(r.get("speaker") or "").strip() in parents for r in after):
        return story, []
    # 收束前不得提前「剧透」家长破功（旁人说「妈妈接不住了」这类），
    # 那会让真正的收束失去力度，也属于替家长收场（归属错位）。
    _pre_empt = re.compile(r"妈妈.{0,4}(接不住|服了|认栽|说不出)")
    cleaned: list[dict[str, Any]] = []
    for row in dlg[:close_idx]:
        if str(row.get("speaker") or "").strip() in {"昭昭", "灿灿"} and _pre_empt.search(
            str(row.get("line") or "")
        ):
            continue
        cleaned.append(row)
    if len(cleaned) != close_idx:
        # 有句子被删：句数可能不足，交回上游补位（不要在这里硬凑）
        dlg = cleaned + dlg[close_idx:]
        close_idx = len(cleaned)
    close_row = dlg[close_idx]
    head = dlg[:close_idx]
    out_dlg = [*head, *after, close_row]
    out = dict(story)
    out["dialogue"] = out_dlg
    return out, [f"N收束句移至末尾:后移{len(after)}句"]


def apply_n_alternation_lines_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """N：同一个孩子连说时，插入另一个孩子的短反应，让两人交替。

    用户裁决：孩子禁止连说，戏份靠两个孩子交替解决——**不靠删句**。
    这里只做一件事：每段连说里，除第一句外每句前面插一句另一个孩子的
    短反应，把连说拆开。反应句短、无新事实、去重，不占家长额度。
    """
    from app.services.gold_story.scene import CHAT_LINE_COUNT_MAX

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    # 逐拍模式：骨架 `_perbeat_slots()` 已保证「不相邻同人」，走到这里还出现
    # 连说必然是别处插句造成；此时再靠插「另一个孩子的短反应」去拆，会插入
    # 契约/seed 里的原始意图句，把已经顺好的对白打乱（#138 实测：14 句被补到
    # 19 句，第 8/10 句随即判「接不上/错位」）。这里只做删除式收口，
    # 交给 repair_sibling_adjacency_terminal。
    if _perbeat_mode():
        return story, []
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    # 可交替的孩子 = 对白里已出现 ∪ 契约 beat 里登记的
    # （契约里有灿灿、成稿只写了昭昭时，正是要靠她来拆连说）
    kids = {
        str(r.get("speaker") or "").strip()
        for r in dlg
        if str(r.get("speaker") or "").strip() in {"昭昭", "灿灿"}
    } | {
        str(r.get("speaker") or "").strip()
        for r in (beat_chain or [])
        if isinstance(r, dict)
        and str(r.get("speaker") or "").strip() in {"昭昭", "灿灿"}
    }
    if len(kids) == 1:
        # 只有一个孩子：按用户裁决补一个同侧搭档来承担交替位
        # （不豁免连说、也不删句）。
        kids.add("灿灿" if "昭昭" in kids else "昭昭")
    if len(kids) < 2:
        return story, []
    existing = [
        str(r.get("line") or "").strip() for r in dlg if str(r.get("line") or "").strip()
    ]
    # ── 插句内容优先取「对方尚未落地的 seed 行」────────────────────────
    # 词库句只表达态度、不含剧情，插在语义槽位上必然被终检判「答非所问」
    # （#138 实测：「反正我就是不让」「照这说法，我也能试试」全被驳回）。
    # seed 才是本故事的真实素材、本身就能说出口，用它拆连说既能补拍又能过
    # 语义审核；契约 intent 多为叙述句（「一本正经说妈妈像老虎」）不能当台词，
    # 所以只作次选；两者都没有才退回词库句。
    unlanded: dict[str, list[str]] = {}
    if dialogue_seed:
        from app.services.gold_story.scene import _seed_intent_to_line

        spoken_so_far = "".join(
            str(r.get("line") or "") for r in dlg if isinstance(r, dict)
        )
        for item in dialogue_seed:
            if not isinstance(item, dict):
                continue
            owner = str(item.get("speaker") or "").strip()
            if owner not in {"昭昭", "灿灿"}:
                continue
            raw = str(item.get("intent") or item.get("line") or "").strip()
            if not raw:
                continue
            text = _seed_intent_to_line(raw)
            if not text or text in spoken_so_far:
                continue
            if not _intent_text_is_speakable(text, speaker=owner):
                continue
            unlanded.setdefault(owner, []).append(text)
    if beat_chain:
        from app.services.gold_story.gold_chat.validate import (
            _beat_chain_entries,
            _line_fulfills_beat,
        )
        from app.services.gold_story.scene import _seed_intent_to_line

        from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS

        for _beat_no, entry in _beat_chain_entries(beat_chain):
            owner = str(entry.get("speaker") or "").strip()
            if owner not in {"昭昭", "灿灿"}:
                continue
            landed = any(
                _line_fulfills_beat(owner, str(r.get("line") or "").strip(), entry)
                for r in dlg
            )
            if landed:
                continue
            text = _seed_intent_to_line(str(entry.get("intent") or ""))
            if (
                text
                and len(text) <= CHAT_MAX_LINE_CHARS
                and _intent_text_is_speakable(text, speaker=owner)
                and text not in (unlanded.get(owner) or [])
            ):
                unlanded.setdefault(owner, []).append(text)

    def _next_contract_line(speaker: str) -> str:
        from app.services.gold_story.gold_chat.length import _pad_line_is_duplicate

        queue = unlanded.get(speaker) or []
        while queue:
            cand = queue.pop(0)
            if not _pad_line_is_duplicate(cand, existing):
                return cand
        return ""

    # 是否有 seed 素材：决定「取不到内容时」能不能退回词库。
    # 有 seed 就不退——词库句不含本场剧情，插进去必被语义终检判接不上；
    # 缺口应交给带缺拍反馈的重掷，而不是塞一句无关的态度句。
    _seed_unavailable = not any(
        isinstance(x, dict)
        and str(x.get("speaker") or "").strip() in {"昭昭", "灿灿"}
        for x in (dialogue_seed or [])
    )

    out_rows: list[dict[str, Any]] = []
    prev_sp = ""
    react_i = 0
    inserted = 0
    inserted_contract = 0
    for row in dlg:
        sp = str(row.get("speaker") or "").strip()
        is_kid = sp in kids
        if is_kid and sp == prev_sp and len(out_rows) < CHAT_LINE_COUNT_MAX:
            other = next(k for k in sorted(kids) if k != sp)
            line = _next_contract_line(other)
            if line:
                inserted_contract += 1
            if not line and _seed_unavailable:
                # 只有在**完全没有 seed 素材**时才退回词库短反应。
                # 有 seed 却取不到可用行，说明缺口应由重掷补（带缺拍反馈），
                # 而不是塞一句与本场无关的态度句——那种句子必被语义终检判
                # 「凭空冒出/答非所问」（#138 实测：词库句几乎全被驳回，
                # 还会把整段变成无来由的『给不给』拉锯）。
                for k in range(len(_N_REACT_LINES)):
                    cand = _N_REACT_LINES[(react_i + k) % len(_N_REACT_LINES)]
                    from app.services.gold_story.gold_chat.length import (
                        _pad_line_is_duplicate,
                    )

                    if not _pad_line_is_duplicate(cand, existing):
                        line = cand
                        react_i += 1
                        break
            if line:
                out_rows.append({"speaker": other, "line": line})
                existing.append(line)
                inserted += 1
                prev_sp = other
        out_rows.append(row)
        prev_sp = sp if is_kid else ""
    if not inserted:
        return story, []
    out = dict(story)
    out["dialogue"] = out_rows
    note = f"N孩子交替补反应句:{inserted}"
    if inserted_contract:
        note += f"（其中契约未落地拍 {inserted_contract} 句）"
    return out, [note]


def repair_sibling_adjacency_terminal(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
    rounds: int = 3,
) -> tuple[dict[str, Any], list[str]]:
    """孩子相邻连说的终态兜底：最终行序确定之后、结构评分之前再清一次。

    判据只认「说话人 + 相邻位置」这一抽象不变量（不认剧情/词表）：同一孩子
    在两行相连就是连说。修复动作与类型补丁共用同一套（插一句另一个孩子的
    短反应，不删句），属确定性可解项，不该拿 LLM 修稿预算去换。

    之所以要单独做成终态动作：清连说不是单调的，任何后续重排/补拍插入都能
    重新造出相邻同人（#138：契约重排与终检补拍都在清理之后）。调用方在最终
    行序后跑一次，就能把「补丁被后续步骤覆盖」降级成可检测的终态违规。
    """
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, []
    data = dict(story)
    notes: list[str] = []
    for _ in range(max(1, int(rounds))):
        data, round_notes = apply_n_alternation_lines_patch(
            data, beat_chain=beat_chain, dialogue_seed=dialogue_seed,
        )
        if not round_notes:
            break
        notes.extend(round_notes)
    if not notes:
        return story, []
    return data, notes


def _perbeat_mode() -> bool:
    """逐拍填词模式（GOLD_CHAT_PERBEAT=1）。

    逐拍模式用「一句一槽、说话人锁死」的骨架生成，契约拍全部在生成阶段就已
    落地。此时再跑那些「替自由扩写补齐/归位契约拍」的种子补丁，只会把成稿
    重新按 seed 行铺一遍：昭昭的包袱被搬到妈妈名下、seed 原句重复铺陈、妈妈
    句数超契约（#138 实测 妈妈 4→5 被导入硬卡判死）。所以这些补丁在逐拍
    模式下必须跳过，只保留纯机械收口（角色表/连说/额度/去重/旁白转口语）。
    """
    from app.config import gold_chat_perbeat_enabled

    return gold_chat_perbeat_enabled()


def apply_n_contract_local_patches(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
    mom_lines_max: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """N 类确定性契约补丁：收旁观占场 → 补机制词槽 → 补家长关键追问拍。"""
    if story.get("gold_source_line_plan"):
        # 有只读分句来源时由定点修稿修复，旧词槽/重排补丁会破坏素材索引。
        return story, []
    notes: list[str] = []
    # 先做全局收口：契约外说话人一律删除（收束句之后也不例外）
    data, _cast_notes = apply_cast_membership_patch(
        story,
        beat_chain=beat_chain,
    )
    if _cast_notes:
        notes.extend(_cast_notes)
    # 纯动作台词先改成真话（对话稿不允许舞台说明当台词）
    data, _action_notes = apply_pure_action_to_speech_patch(data)
    if _action_notes:
        notes.extend(_action_notes)
    # 孩子连说先拆开（插反应句，不删句）
    # 旁观主角的台词**直接换成契约里的具体台词**（确定性兜底）。
    # 模型自由发挥的句子反复被判「接不上/答非所问/换词重复」，
    # 而契约里给她写的是自足的具体台词，照用即可（#87 实测 30+ 轮）。
    _perbeat = _perbeat_mode()
    if not _perbeat:
        data, _beatpin_notes = apply_n_beat_line_pin_patch(
            data, beat_chain=beat_chain
        )
        if _beatpin_notes:
            notes.extend(_beatpin_notes)
        data, _pin_notes = apply_n_partner_line_pin_patch(
            data, beat_chain=beat_chain
        )
        if _pin_notes:
            notes.extend(_pin_notes)
    # 钉完必须检查是否咬住上一句（自足句放进对话就是答非所问）
    data, _echo_notes = apply_n_meta_talk_and_side_patch(
        data, beat_chain=beat_chain, dialogue_seed=dialogue_seed
    )
    if _echo_notes:
        notes.extend(_echo_notes)
    data, _addon_notes = apply_n_addon_prune_patch(data, beat_chain=beat_chain)
    if _addon_notes:
        notes.extend(_addon_notes)
    # 旁观主角代问关键追问 → 改成同伙加码（她可以抢编，但不能替妈妈发问）
    data, _pile_notes = apply_n_partner_ask_to_pile_on_patch(
        data, beat_chain=beat_chain
    )
    if _pile_notes:
        notes.extend(_pile_notes)
    data, _dis_notes = apply_n_dismissive_prune_patch(data, beat_chain=beat_chain)
    if _dis_notes:
        notes.extend(_dis_notes)
    data, _dedup_notes = apply_n_explain_dedup_patch(data, beat_chain=beat_chain)
    if _dedup_notes:
        notes.extend(_dedup_notes)
    data, _tokrep_notes = apply_n_token_repeat_patch(data, beat_chain=beat_chain)
    if _tokrep_notes:
        notes.extend(_tokrep_notes)
    data, _close_notes = apply_n_move_close_to_tail_patch(
        data, beat_chain=beat_chain
    )
    if _close_notes:
        notes.extend(_close_notes)
    data, _alt_notes = apply_n_alternation_lines_patch(
        data, beat_chain=beat_chain, dialogue_seed=dialogue_seed
    )
    if _alt_notes:
        notes.extend(_alt_notes)
    data, viewer_trimmed = apply_n_viewer_trim_patch(data, beat_chain=beat_chain)
    if viewer_trimmed:
        notes.append("N旁观手足占场已收束")
    data, token_patched = apply_n_token_slot_local_patch(
        data,
        beat_chain=beat_chain,
    )
    if token_patched:
        notes.append("N机制词槽已补回")
    if not _perbeat:
        data, ask_patched = apply_n_ask_beat_local_patch(
            data,
            beat_chain=beat_chain,
            dialogue_seed=dialogue_seed,
            mom_lines_max=mom_lines_max,
        )
        if ask_patched:
            notes.append("N关键追问拍已补回")
        data, coverage_patched = apply_n_seed_coverage_local_patch(
            data,
            beat_chain=beat_chain,
            dialogue_seed=dialogue_seed,
            mom_lines_max=mom_lines_max,
        )
        if coverage_patched:
            notes.append("N未落地拍按拍序补回")
    data, budget_trimmed = _trim_n_parent_overflow(
        data,
        beat_chain=beat_chain,
        mom_lines_max=mom_lines_max,
    )
    if budget_trimmed:
        notes.append("N家长句数超契约已收束")
    data, alternation_fixed = apply_n_alternation_local_patch(
        data,
        beat_chain=beat_chain,
        dialogue_seed=dialogue_seed,
    )
    if alternation_fixed:
        notes.append("N同人连说/换词重复已清理")
    # 去重/去连说可能再次削掉词槽句，最后再补一次（幂等）
    data, token_repatched = apply_n_token_slot_local_patch(
        data,
        beat_chain=beat_chain,
    )
    if token_repatched:
        notes.append("N机制词槽再次补回")
    # 去重/去连说之后家长句数可能又变了：最后再收一次额度
    data, budget_trimmed2 = _trim_n_parent_overflow(
        data,
        beat_chain=beat_chain,
        mom_lines_max=mom_lines_max,
    )
    if budget_trimmed2:
        notes.append("N家长句数二次收束")
    # ── 终极收敛：孩子连说是硬规则，必须放在**所有**插入/删除之后 ──
    # 前面任何一步（补拍、补词槽、额度裁剪）都可能重新造出连说，
    # 所以这里再拆一次，直到没有连说为止。
    for _ in range(3):
        data, _final_alt = apply_n_alternation_lines_patch(
            data, beat_chain=beat_chain, dialogue_seed=dialogue_seed
        )
        if not _final_alt:
            break
        notes.extend(_final_alt)
    # 收束句必须压在最末（上面的插入可能又把它挤到中间）
    data, _final_close = apply_n_move_close_to_tail_patch(
        data, beat_chain=beat_chain
    )
    if _final_close:
        notes.extend(_final_close)
    # 家长拍归属：打圆场/立规/追问被安到孩子名下时改回家长
    if not _perbeat:
        data, _own_notes = apply_n_parent_beat_ownership_patch(
            data, beat_chain=list(beat_chain or [])
        )
        if _own_notes:
            notes.extend(_own_notes)

    # seed 数量词保真：LLM 会把「不可能的数字」改合理，正好抹平荒诞笑点
    data, _num_notes = apply_n_seed_numeral_fidelity_patch(
        data, dialogue_seed=list(dialogue_seed or [])
    )
    if _num_notes:
        notes.extend(_num_notes)

    # ── 最终成稿：按 seed 重排（内容来自 seed/契约，不写死剧情）──────────
    # 必须放在**所有**润色之后：LLM 扩写/修稿会自己发明情节
    # （实测过「上回在菜市场，好人塞给我五块钱」这类凭空事件），
    # 而 seed 是真实素材，照着它排出来的对白不会凭空多出东西。
    from app.services.gold_story.scene import build_n_two_kid_dialogue

    if not _perbeat:
        _final_rows, _final_notes = build_n_two_kid_dialogue(
            {"story_type": "N", "beat_chain": list(beat_chain or [])},
            existing=list(data.get("dialogue") or []),
            dialogue_seed=list(dialogue_seed or []),
        )
        if _final_rows:
            data = dict(data)
            data["dialogue"] = _final_rows
            notes.extend(_final_notes)
        # seed 重建会按 seed 行数重新铺家长句，可能超契约额度（#138 实测
        # 妈妈 4→5，导入硬卡「妈妈台词须≤4句」照旧判死）。契约预算是硬卡，
        # 必须放在重建之后。
        data, _rebuild_trimmed = _trim_n_parent_overflow(
            data,
            beat_chain=beat_chain,
            mom_lines_max=mom_lines_max,
        )
        if _rebuild_trimmed:
            notes.append("N家长句数按seed重建后收束")

    # 愣住句必须落在末四句（N 收束是机制终点，不能夹在中段）。
    # 必须放在 seed 重建**之后**：重建会按 seed 拍序重排，放在前面会被覆盖
    # （#135 实测：补丁打了但成稿排序仍回到 seed 原序，闸门照旧判缺愣住）。
    data, _stun_notes = apply_n_stun_close_window_patch(
        data, beat_chain=list(beat_chain or [])
    )
    if _stun_notes:
        notes.extend(_stun_notes)
    # 补句/改写可能带进旁白腔：最后统一过一遍旁白→口语（既有的转换器）
    from app.services.gold_story.scene import patch_dialogue_narration_to_speech

    narration_notes = patch_dialogue_narration_to_speech(data)
    if narration_notes:
        notes.append(f"N旁白句转口语{len(narration_notes)}句")
    # ── 真·终态：连说必须在**所有**重排/插入之后清，而本函数最后几步正是重排 ──
    # 上面那个「终极收敛」循环在 seed 重建（build_n_two_kid_dialogue）之前，
    # 重排会把刚拆开的相邻同人又排到一起，出去时带着连说（#138 实测：
    # 候选出 refine 后仍第 9、10 句同人，结构分被扣到 65）。
    data, _terminal_alt = repair_sibling_adjacency_terminal(
        data, beat_chain=list(beat_chain or [])
    )
    if _terminal_alt:
        notes.extend(_terminal_alt)
    if not notes:
        return story, []
    return data, notes


def apply_n_alternation_local_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """N：清掉同人连说与换词重复（补句/垫字最常见的两笔结构扣分）。

    规则（抽象，不看剧情词）：
    - 同一说话人连续 ≥2 句时，只保留第一句；若要删的那句是本拍唯一落地点，
      则不删（保住契约拍）。
    - 归一化后互为包含（一句是另一句的子串）视为换词重复，删后出现的那句。
    """
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _beat_chain_entries,
        _line_fulfills_beat,
        resolve_story_beat_chain,
    )

    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    # 逐拍模式：这一步是**删除式**收口。逐拍稿里同人连说根本不会出现，
    # 而「换词重复」判据会把刻意照搬上一句关键词（专家要求的咬合证据）当成
    # 重复删掉——#138 实测：14 句被删到 10 句，直接掉到「句数须≥12，当前10」。
    # 连说收口交给 repair_sibling_adjacency_terminal（只在真出现时动手）。
    if _perbeat_mode():
        return story, False
    entries = _beat_chain_entries(
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if len(dlg) < 3:
        return story, False
    if not entries:
        # 没有契约拍就无从判断哪句该保：留给篇幅/类型链处理
        return story, False

    def _norm(text: str) -> str:
        from app.services.gold_story.gold_chat.length import _norm_pad_line

        return _norm_pad_line(text)

    def _beats_of(row: dict[str, Any]) -> set[int]:
        speaker = str(row.get("speaker") or "").strip()
        line = str(row.get("line") or "").strip()
        return {
            beat_no
            for beat_no, entry in entries
            if _line_fulfills_beat(speaker, line, entry)
        }

    beat_hits: dict[int, int] = {}
    for row in dlg:
        for beat_no in _beats_of(row):
            beat_hits[beat_no] = beat_hits.get(beat_no, 0) + 1

    changed = False
    # 需要在某句前插入的对方接话：{行下标: 说话人}
    bridge: dict[int, str] = {}
    # 1) 换词重复：后出现的包含句/被包含句删掉（若其拍仍被别句覆盖）
    drop: set[int] = set()
    for i, row in enumerate(dlg):
        if i in drop:
            continue
        core = _norm(str(row.get("line") or ""))
        if len(core) < 4:
            continue
        # 开场句/收束句是骨架，不参与换词重复删除
        if i == 0:
            continue
        for j in range(i + 1, len(dlg)):
            if j in drop:
                continue
            if j == len(dlg) - 1:
                continue
            other = _norm(str(dlg[j].get("line") or ""))
            if len(other) < 4:
                continue
            if core not in other and other not in core:
                continue
            beats = _beats_of(dlg[j])
            exact_dup = core == other
            # 「后者只是前者的加长版」：内容已被前句说完，不算新落地。
            # 这种句子即使挂着某个拍，也只是同一拍的重复写法，
            # 留着会被结构分判「存在同人连说」并扣 15 分（#87 实测）。
            superset_repeat = core in other and len(core) / max(len(other), 1) >= 0.5
            if not exact_dup and not beats and not superset_repeat:
                continue
            if (
                beats
                and not superset_repeat
                and any(beat_hits.get(b, 0) <= 1 for b in beats)
            ):
                continue
            # 删完不能让正文明显变短（相对保护，避免把篇幅砍穿）
            if superset_repeat:
                total_now = sum(len(str(r.get("line") or "")) for r in dlg)
                remain = sum(
                    len(str(r.get("line") or ""))
                    for k, r in enumerate(dlg)
                    if k not in drop and k != j
                )
                if remain < total_now * 0.8:
                    continue
            for b in beats:
                beat_hits[b] = max(0, beat_hits.get(b, 1) - 1)
            drop.add(j)
            changed = True

    # 2) 同人连说：每段连说里保住最有信息量的那句，其余在拍仍被覆盖时删掉
    runs: list[list[int]] = []
    current: list[int] = []
    prev_speaker = ""
    for i, row in enumerate(dlg):
        if i in drop:
            continue
        speaker = str(row.get("speaker") or "").strip()
        if speaker != prev_speaker:
            if len(current) > 1:
                runs.append(current)
            current = []
            prev_speaker = speaker
        current.append(i)
    if len(current) > 1:
        runs.append(current)
    # 禁止孩子连说（用户硬规则）：不再「只在拍被覆盖时删」——那样会留下连说。
    # 处理顺序：
    #   1) 拍仍被别句覆盖 → 直接删，最省事；
    #   2) 删不得（本拍唯一落地点）→ 在该句前插另一个孩子的接话，把连说拆开。
    # 绝不豁免、也不靠删句把正文砍空。
    for run in runs:
        kid_run = {
            str(dlg[i].get("speaker") or "").strip()
            for i in run
        }
        # 只处理孩子之间的连说（家长连说由额度与家长侧规则管）
        if not kid_run or not kid_run <= {"昭昭", "灿灿"}:
            continue
        keeper = max(
            run,
            key=lambda i: (
                len(_beats_of(dlg[i])),
                len(str(dlg[i].get("line") or "")),
            ),
        )
        for pos, i in enumerate(run):
            if i == keeper:
                continue
            beats = _beats_of(dlg[i])
            droppable = bool(beats) and not any(
                beat_hits.get(b, 0) <= 1 for b in beats
            )
            if droppable:
                for b in beats:
                    beat_hits[b] = max(0, beat_hits.get(b, 1) - 1)
                drop.add(i)
                changed = True
                continue
            # 删不得 → 插对方一句接话
            speaker_i = str(dlg[i].get("speaker") or "").strip()
            other = "灿灿" if speaker_i == "昭昭" else "昭昭"
            if i in bridge:
                continue
            bridge[i] = other
            changed = True

    if not changed:
        return story, False
    out = copy.deepcopy(story)
    rebuilt: list[dict[str, Any]] = []
    for i, row in enumerate(dlg):
        if i in drop:
            continue
        if i in bridge:
            other = bridge[i]
            line_pick = ""
            # 桥接句优先取 seed 里该角色尚未说出口的行：seed 是本故事的真实素材，
            # 有内容、能接住话头；词库桥接句只表态度，必被语义终检判「凭空冒出」
            # （#138 实测：桥接句在终检里几乎全被驳回，且连带把整段变成无来由拉锯）。
            from app.services.gold_story.gold_chat.prompts import (
                CHAT_MAX_LINE_CHARS as _BR_MAX,
            )
            from app.services.gold_story.scene import (
                _seed_intent_to_line as _br_to_line,
            )

            said = {
                str(r.get("line") or "").strip() for r in rebuilt
            } | {str(r.get("line") or "").strip() for r in dlg}
            for item in dialogue_seed or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("speaker") or "").strip() != other:
                    continue
                cand_seed = _br_to_line(
                    str(item.get("intent") or item.get("line") or "")
                )
                if (
                    cand_seed
                    and cand_seed not in said
                    and len(cand_seed) <= _BR_MAX
                    and _intent_text_is_speakable(cand_seed, speaker=other)
                ):
                    line_pick = cand_seed
                    break
            if not line_pick:
                for cand in _N_BRIDGE_LINES:
                    if not any(
                        str(r.get("line") or "").strip() == cand for r in rebuilt
                    ):
                        line_pick = cand
                        break
            if line_pick:
                rebuilt.append({"speaker": other, "line": line_pick})
        rebuilt.append(row)
    out["dialogue"] = rebuilt
    # 桥接后可能仍有残留连说（插入位置使相邻关系变化）：再收敛一轮，
    # 直到没有孩子连说或用尽轮次。收敛不动就交给上层重掷，绝不返回带连说的稿。
    out, extra = apply_n_alternation_lines_patch(
        out, beat_chain=beat_chain, dialogue_seed=dialogue_seed
    )
    changed = changed or bool(extra)
    return out, changed


def _trim_n_parent_overflow(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    mom_lines_max: int | None = None,
) -> tuple[dict[str, Any], bool]:
    """N：家长句数超过 mom_lines_max 时，删掉最不承担机制的家长句。

    保护顺序：立规（首句）、收束（末拍落地行）、追问句（机制拍）都不删；
    只删中间的家长填充句（扩写灌进来的短反应）。删不动就留给上层重掷。
    """
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _N_DIALOGUE_QUESTION_ASK,
        _beat_chain_entries,
        _line_fulfills_beat,
        resolve_story_beat_chain,
    )

    if mom_lines_max is None:
        return story, False
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    budget = max(0, int(mom_lines_max))
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    entries = _beat_chain_entries(
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    protected: set[int] = set()
    if dlg:
        # 开场与收束是 N 的骨架句，任何情况下都不删（锚词匹配不到也要保住）
        protected.update({0, len(dlg) - 1})
    if entries:
        for i, row in enumerate(dlg):
            if _line_fulfills_beat(
                str(row.get("speaker") or "").strip(),
                str(row.get("line") or "").strip(),
                entries[0][1],
            ) or _line_fulfills_beat(
                str(row.get("speaker") or "").strip(),
                str(row.get("line") or "").strip(),
                entries[-1][1],
            ):
                protected.add(i)
    changed = False
    while True:
        mom_idx = [
            i
            for i, row in enumerate(dlg)
            if str(row.get("speaker") or "").strip() == "妈妈"
        ]
        if len(mom_idx) <= budget:
            break
        removable = [
            i
            for i in mom_idx
            if i not in protected
            and not _N_DIALOGUE_QUESTION_ASK.search(str(dlg[i].get("line") or ""))
        ]
        if not removable:
            break
        dlg.pop(removable[len(removable) // 2])
        changed = True
    if not changed:
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = dlg
    return out, True


def trim_parent_quota_overflow(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    mom_lines_max: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """非 N：家长句数超契约时删中间非机制句。

    保护开场、收束、灵魂拷问和机制追问；先删没有问句的过渡/哄人句。
    这样不会为了额度删掉孩子下句要回答的那一问。
    """
    import copy

    from app.services.daily_story.story_types.i.validate import RE_SOUL_QUESTION
    from app.services.gold_story.gold_chat.validate import (
        _RE_STUN_REACT_LINE,
    )

    if mom_lines_max is None:
        return story, []
    if str(story.get("story_type") or "").strip().upper() == "N":
        return story, []
    budget = max(0, int(mom_lines_max))
    rows = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    mom_idx = [
        i for i, row in enumerate(rows)
        if str(row.get("speaker") or "").strip() == "妈妈"
    ]
    if len(mom_idx) <= budget:
        return story, []

    del beat_chain  # 开场/收束/追问由可见对白直接保护，不靠锚词猜
    protected: set[int] = set()
    if rows:
        protected.update({0, len(rows) - 1})
    if mom_idx:
        protected.add(mom_idx[-1])
    for i in mom_idx:
        line = str(rows[i].get("line") or "").strip()
        if RE_SOUL_QUESTION.search(line):
            protected.add(i)
        # 追问是孩子下句的因果前提；额度不够时宁可不动，删过渡句。
        if re.search(r"[？?]", line):
            protected.add(i)
        if _RE_STUN_REACT_LINE.search(line):
            protected.add(i)

    removed = 0
    while True:
        current = [
            i for i, row in enumerate(rows)
            if str(row.get("speaker") or "").strip() == "妈妈"
        ]
        if len(current) <= budget:
            break
        removable = [i for i in current if i not in protected]
        if not removable:
            break
        non_questions = [
            i for i in removable
            if not re.search(r"[？?]", str(rows[i].get("line") or ""))
        ]
        pool = non_questions or removable
        # 中间过渡句优先；同优先级删较短的那句，损失最小。
        drop = min(pool, key=lambda i: (len(str(rows[i].get("line") or "")), i))
        rows.pop(drop)
        protected = {i - 1 if i > drop else i for i in protected if i != drop}
        removed += 1

    if not removed:
        return story, []
    out = copy.deepcopy(story)
    out["dialogue"] = rows
    return out, [f"家长额度收口:删{removed}句"]


def apply_n_ask_beat_local_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
    mom_lines_max: int | None = None,
) -> tuple[dict[str, Any], bool]:
    """N：关键追问拍未落地时，用 H3b seed 的同槽问句确定性补回。

    只搬已生成契约里的 seed 行，不新增剧情事实，也不占用 LLM 修稿预算。
    家长额度已满时改为**替换**家长的非问句填充行（如扩写灌进来的
    「因为他说得通，所以我才一本正经」），保持家长句数不超契约；
    首尾两拍（立规 / 收束）不参与替换。
    """
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _N_DIALOGUE_QUESTION_ASK,
        _RE_N_ASK_BEAT_INTENT,
        _beat_chain_entries,
        _line_fulfills_beat,
        _n_ask_beat_landed,
        resolve_story_beat_chain,
    )

    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    if len(chain) < 2:
        return story, False
    if str(story.get("story_type") or "").strip().upper() != "N":
        return story, False
    entries = _beat_chain_entries(chain)
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, False
    seed = dialogue_seed
    if not isinstance(seed, list):
        embedded = story.get("dialogue_seed")
        seed = embedded if isinstance(embedded, list) else []
    # seed 为空也要继续：追问拍可以用契约自己的话要点补（见 _ask_line_from_intent），
    # 否则「保真-N家长追问拍」会静默无解、把整篇反复打回重掷。
    mom_max = None if mom_lines_max is None else max(0, int(mom_lines_max))
    changed = False

    def _seed_ask_line(entry_index: int, speaker: str) -> str:
        candidates: list[Any] = []
        if 0 <= entry_index < len(seed):
            candidates.append(seed[entry_index])
        candidates.extend(
            item
            for i, item in enumerate(seed[: len(entries)])
            if i != entry_index
        )
        from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS

        for item in candidates:
            if not isinstance(item, dict):
                continue
            if str(item.get("speaker") or "").strip() != speaker:
                continue
            raw = str(item.get("line") or "").strip()
            if not raw:
                raw = str(item.get("intent") or "").strip()
                parts = re.split(r"[：:]", raw, maxsplit=1)
                raw = parts[1].strip() if len(parts) == 2 else raw
            if not raw or not _N_DIALOGUE_QUESTION_ASK.search(raw):
                continue
            if not raw.endswith(("。", "！", "？", "!", "?", "~")):
                raw += "？"
            if len(raw) > CHAT_MAX_LINE_CHARS:
                continue
            from app.services.gold_story.scene import looks_like_narration_line

            if looks_like_narration_line(raw):
                continue
            return raw
        return ""

    for entry_index, (beat_no, entry) in enumerate(entries):
        if not _RE_N_ASK_BEAT_INTENT.search(
            str(entry.get("intent") or entry.get("beat") or "")
        ):
            continue
        speaker = str(entry.get("speaker") or "").strip()
        if not speaker:
            continue
        if _n_ask_beat_landed(
            [r for r in dlg if isinstance(r, dict)], speaker, entry
        ):
            continue
        ask_line = _seed_ask_line(entry_index, speaker)
        if not ask_line:
            # seed 缺失时用契约自己的追问要点拼一句，别让追问拍静默落空
            ask_line = _ask_line_from_intent(
                str(entry.get("intent") or entry.get("beat") or "")
            )
        if not ask_line:
            continue
        # 落点：紧跟前一拍已落地的台词；找不到就放在收束前。
        anchor = -1
        for prev_index in range(entry_index - 1, -1, -1):
            prev_entry = entries[prev_index][1]
            for i, row in enumerate(dlg):
                if _line_fulfills_beat(
                    str(row.get("speaker") or "").strip(),
                    str(row.get("line") or "").strip(),
                    prev_entry,
                ):
                    anchor = max(anchor, i)
            if anchor >= 0:
                break
        insert_at = len(dlg) - 1 if anchor < 0 else anchor + 1
        insert_at = max(0, min(len(dlg), insert_at))
        # 收束拍之后禁止插句（N 收束后禁续写）：插句点必须早于收束行
        insert_at = min(insert_at, _close_line_index(dlg, entries))
        if speaker in {"妈妈", "爸爸"} and mom_max is not None:
            mom_n = sum(
                1 for item in dlg if str(item.get("speaker") or "").strip() == speaker
            )
            if mom_n >= mom_max:
                # 额度已满：替换家长的非问句填充行（跳过首尾两拍）
                target = -1
                for i in range(max(1, insert_at - 1), len(dlg) - 1):
                    row = dlg[i]
                    if str(row.get("speaker") or "").strip() != speaker:
                        continue
                    line = str(row.get("line") or "").strip()
                    if not line or _N_DIALOGUE_QUESTION_ASK.search(line):
                        continue
                    target = i
                    break
                if target < 0:
                    continue
                dlg[target] = {"speaker": speaker, "line": ask_line}
                changed = True
                continue
        dlg.insert(insert_at, {"speaker": speaker, "line": ask_line})
        changed = True

    if not changed:
        return story, False
    out = copy.deepcopy(story)
    out["dialogue"] = dlg
    return out, True


_OUT_OF_PRODUCT_KINSHIP = (
    (re.compile(r"哥哥"), "灿灿"),
    (re.compile(r"弟弟"), "昭昭"),
)


def apply_kinship_label_patch(story: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """把正文里的站外称谓（哥哥/弟弟）换成站内名。

    站内固定是灿灿（10岁姐姐）/ 昭昭（7岁弟弟），源稿常写「哥哥/弟弟」。
    硬卡 `collect_voice_errors` 见到这两个词直接拦，但原先**没有对应的修**，
    于是任何含「哥哥的妈」这类台词的稿子都只能反复重掷到预算耗尽
    （#135 实测：5 处命中，每轮都拦）。

    只换称谓词，不动句子其余部分；「姐姐」站内允许，不在替换范围内。
    """
    if not isinstance(story, dict):
        return story, []
    if story.get("gold_source_grounded") is True or story.get("gold_source_line_plan"):
        return story, []
    dialogue = story.get("dialogue")
    if not isinstance(dialogue, list):
        return story, []
    rows: list[dict[str, Any]] = []
    changed = 0
    for item in dialogue:
        if not isinstance(item, dict):
            rows.append(item)  # type: ignore[arg-type]
            continue
        row = dict(item)
        line = str(row.get("line") or "")
        new_line = line
        for pat, name in _OUT_OF_PRODUCT_KINSHIP:
            if pat.search(new_line):
                new_line = pat.sub(name, new_line)
        if new_line != line:
            row["line"] = new_line
            changed += 1
        rows.append(row)
    if not changed:
        return story, []
    out = dict(story)
    out["dialogue"] = rows
    return out, [f"站外称谓改站内名:{changed}句"]


def apply_opening_causality_local_patch(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    mom_lines_max: int | None = None,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """闭合 opening beat：优先复用 seed/已有句；只有权威 trigger 才允许本地生首句。"""
    import copy

    from app.services.gold_story.gold_chat.validate import (
        _RE_ACCOUNTABILITY_LINE,
        _RE_BLAME_LINE,
        _RE_PARENT_TRIGGER_LINE,
        _RE_STUN_REACT_LINE,
        _beat_chain_entries,
        _intent_speech_acts,
        _line_fulfills_beat,
        _opening_authority_intent_kind,
        _opening_clause_matches_line,
        _opening_semantic_clauses,
        _parent_trigger_starts_as_late_reaction,
        collect_opening_causality_issues,
        opening_causality_passes,
        resolve_story_beat_chain,
    )

    chain = (
        beat_chain
        if isinstance(beat_chain, list) and beat_chain
        else resolve_story_beat_chain(story)
    )
    if len(chain) < 2:
        return story, False
    mom_max = 1 if mom_lines_max is None else max(0, int(mom_lines_max))
    if opening_causality_passes(story, chain, mom_lines_max=mom_max):
        return story, False
    issues = collect_opening_causality_issues(story, chain, mom_lines_max=mom_max)
    if not issues:
        return story, False

    entries = _beat_chain_entries(chain)
    beat1_entry = entries[0][1]
    dlg = [dict(x) for x in (story.get("dialogue") or []) if isinstance(x, dict)]
    if not dlg:
        return story, False
    changed = False
    seed = dialogue_seed
    if not isinstance(seed, list):
        embedded_seed = story.get("dialogue_seed")
        seed = embedded_seed if isinstance(embedded_seed, list) else []

    def _seed_spoken_row(entry_index: int, entry: dict[str, Any]) -> dict[str, Any] | None:
        expected = str(entry.get("speaker") or "").strip()
        if not expected or not seed:
            return None
        candidates: list[tuple[Any, bool]] = []
        if 0 <= entry_index < len(seed):
            candidates.append((seed[entry_index], True))
        candidates.extend(
            (item, False)
            for i, item in enumerate(seed[: len(entries)])
            if i != entry_index
        )
        from app.services.gold_story.gold_chat.prompts import CHAT_MAX_LINE_CHARS

        for item, same_slot in candidates:
            if not isinstance(item, dict):
                continue
            if str(item.get("speaker") or "").strip() != expected:
                continue
            raw_line = str(item.get("line") or "").strip()
            raw_intent = str(item.get("intent") or "").strip()
            spoken = raw_line
            if not spoken and raw_intent:
                parts = re.split(r"[：:]", raw_intent, maxsplit=1)
                spoken = parts[1].strip() if len(parts) == 2 else raw_intent
            if not spoken:
                continue
            if not spoken.endswith(("。", "！", "？", "!", "?", "~")):
                spoken += "。"
            if len(spoken) > CHAT_MAX_LINE_CHARS:
                continue
            # 我们要的是**对话稿**：seed 里的叙述句（「蛋挞烤鸭上桌，绕口令抢吃」
            # 「磕巴念绕口令，口误笑场」）不是能说出口的台词，不能插进对白。
            from app.services.gold_story.scene import (
                looks_like_narration_line,
                rewrite_narration_to_speech,
            )

            if looks_like_narration_line(spoken):
                spoken = rewrite_narration_to_speech(spoken, speaker=expected)
                if looks_like_narration_line(spoken):
                    continue
            if _line_fulfills_beat(expected, spoken, entry):
                return {"speaker": expected, "line": spoken}

            # H3b 同槽 seed 可能用语义标签表达 speech-act，而冒号后才是真正对白。
            # 例如 beat 写“嬉皮笑脸东拉西扯”，seed 写“嬉皮笑脸：姐你今天真好看”。
            # 仅信任“同槽 + 标签命中 beat + 冒号后为可说出口对白”，避免把动作 seed 当台词。
            if same_slot and raw_intent and re.search(r"[：:]", raw_intent):
                tag = re.split(r"[：:]", raw_intent, maxsplit=1)[0].strip()
                entry_intent = str(entry.get("intent") or entry.get("beat") or "")
                if 2 <= len(tag) <= 12 and tag in entry_intent:
                    from app.services.gold_story.scene import (
                        collect_voice_errors,
                        looks_like_narration_line,
                    )

                    seed_row = {"speaker": expected, "line": spoken}
                    if (
                        not looks_like_narration_line(spoken)
                        and not collect_voice_errors([seed_row])
                    ):
                        return seed_row

            # H3b seed 是已生成契约，可接受与 beat intent 的自然改写；
            # 但只在家长立规拍里把语义等价 seed 补成显式规则句，
            # 不放宽普通正文的 opening validator。
            intent = str(entry.get("intent") or "")
            if expected not in {"妈妈", "爸爸"} or _opening_authority_intent_kind(intent) != "rule":
                continue
            clauses = _opening_semantic_clauses(intent)
            line_han = "".join(re.findall(r"[\u4e00-\u9fff]", spoken))
            hits = sum(
                1
                for clause in clauses
                if _opening_clause_matches_line(clause, line_han)
            )
            required = len(clauses) if len(clauses) <= 2 else 2
            if not clauses or hits < required:
                continue
            rule_spoken = _intent_to_rule_line(spoken, require_rule_slot=False)
            if not rule_spoken:
                continue
            if (
                len(rule_spoken) <= CHAT_MAX_LINE_CHARS
                and _line_fulfills_beat(expected, rule_spoken, entry)
            ):
                return {"speaker": expected, "line": rule_spoken}
        return None

    # 对中间缺拍优先用 H3b seed 落地：seed 是已生成契约，不新增剧情事实，且不占 LLM 修稿预算。
    # 每次只补一拍后重新收集 issue，避免旧行号在插入后继续使用。
    beat1_speaker = str(beat1_entry.get("speaker") or "").strip()

    def _beat1_landed_at_head() -> bool:
        if not dlg or not beat1_speaker:
            return False
        return _line_fulfills_beat(
            str(dlg[0].get("speaker") or "").strip(),
            str(dlg[0].get("line") or "").strip(),
            beat1_entry,
        )

    # 开场只有一条家长责备、但没带足 beat1 的关键词时，额度可能刚好已满，
    # 下面的 seed 插入会被 mom_max 拦住。这里不新增句数：用 seed beat1
    # 原位替换一条早段家长触发句，再把它移到开头。典型场景是首句写成
    # 「衣服弄这么脏」却漏掉机制原话「傻」，后续孩子台词因此失去前提。
    if not _beat1_landed_at_head() and beat1_speaker in {"妈妈", "爸爸"}:
        seed_beat1 = _seed_spoken_row(0, beat1_entry)
        if seed_beat1 is not None:
            donor = -1
            for i, row in enumerate(dlg):
                if i >= max(1, len(dlg) - 2):
                    break
                if str(row.get("speaker") or "").strip() != beat1_speaker:
                    continue
                line = str(row.get("line") or "").strip()
                if _RE_STUN_REACT_LINE.search(line):
                    continue
                if _RE_PARENT_TRIGGER_LINE.search(line) or _RE_BLAME_LINE.search(line):
                    donor = i
                    break
            if donor < 0:
                for i, row in enumerate(dlg):
                    if i >= max(1, len(dlg) - 2):
                        break
                    if str(row.get("speaker") or "").strip() != beat1_speaker:
                        continue
                    if _RE_STUN_REACT_LINE.search(str(row.get("line") or "")):
                        continue
                    donor = i
                    break
            if donor >= 0:
                dlg[donor] = dict(seed_beat1)
                if donor > 0:
                    dlg.insert(0, dlg.pop(donor))
                changed = True

    for _ in range(min(3, len(entries))):
        probe = copy.deepcopy(story)
        probe["dialogue"] = [dict(row) for row in dlg]
        current_issues = collect_opening_causality_issues(
            probe, chain, mom_lines_max=mom_max,
        )
        if not current_issues:
            return probe, bool(changed)
        inserted = False
        for issue in current_issues:
            missing = issue.get("missing_beat")
            if not isinstance(missing, dict):
                continue
            missing_no = missing.get("beat")
            entry_index = next(
                (i for i, (beat_no, _entry) in enumerate(entries) if beat_no == missing_no),
                -1,
            )
            if entry_index < 0:
                continue
            entry = entries[entry_index][1]
            row = _seed_spoken_row(entry_index, entry)
            if row is None:
                continue
            expected = str(row.get("speaker") or "").strip()
            if expected == "妈妈" and mom_max >= 0:
                mom_n = sum(
                    1 for item in dlg
                    if str(item.get("speaker") or "").strip() == "妈妈"
                )
                if mom_n >= mom_max:
                    continue
            try:
                before_line = int(issue.get("before_line_no") or 1)
            except (TypeError, ValueError):
                before_line = 1
            insert_at = max(0, min(len(dlg), before_line - 1))
            dlg.insert(insert_at, row)
            changed = True
            inserted = True
            break
        if not inserted:
            break

    probe = copy.deepcopy(story)
    probe["dialogue"] = [dict(row) for row in dlg]
    if opening_causality_passes(probe, chain, mom_lines_max=mom_max):
        return probe, bool(changed)

    speaker = str(beat1_entry.get("speaker") or "").strip()
    if not speaker:
        return story, False
    beat1_acts = _intent_speech_acts(str(beat1_entry.get("intent") or ""))
    # 非权威旧事/陈述开场不能拿 authority 生成器生造台词；seed 也补不了就交上层修稿。
    if "trigger" not in beat1_acts or speaker not in {"妈妈", "爸爸"}:
        return story, False

    late_head_row = None
    first_row = dlg[0]
    if (
        str(first_row.get("speaker") or "").strip() == speaker
        and _parent_trigger_starts_as_late_reaction(str(first_row.get("line") or ""))
    ):
        late_head_row = first_row

    move_idx = -1
    for i, row in enumerate(dlg):
        if _line_fulfills_beat(
            str(row.get("speaker") or "").strip(),
            str(row.get("line") or "").strip(),
            beat1_entry,
        ):
            move_idx = i
            break

    def _matches_later_opening(row: dict[str, Any]) -> bool:
        row_speaker = str(row.get("speaker") or "").strip()
        row_line = str(row.get("line") or "").strip()
        return any(
            _line_fulfills_beat(row_speaker, row_line, entry)
            for _beat_no, entry in entries[1: min(3, len(entries))]
        )

    if move_idx > 0:
        dlg.insert(0, dlg.pop(move_idx))
        changed = True
    elif move_idx < 0:
        intent = str(beat1_entry.get("intent") or "")
        opening_line = _intent_to_authority_opening_line(
            intent,
            story,
            speaker=speaker,
        )
        if not opening_line:
            # 立规 intent 若只是剧情描述，本地不伪造对白；保留此前安全 seed 补丁，
            # 其余缺拍交给上层限定范围修稿。
            return probe, bool(changed)
        new_row = {
            "speaker": speaker,
            "line": opening_line,
        }
        mom_n = sum(
            1
            for r in dlg
            if str(r.get("speaker") or "").strip() == speaker
        )
        if mom_max >= 0 and mom_n >= mom_max:
            # 新 beat1 已补在最前面时，先删后段重复的家长触发，保留愣住/收束反应。
            # 这样不会为了配额把真正的反应句删掉，却留下一个迟到且可能对象错位的“再次训话”。
            for j, row in enumerate(dlg):
                if str(row.get("speaker") or "").strip() != speaker:
                    continue
                line = str(row.get("line") or "")
                if (
                    row is late_head_row
                    or _RE_STUN_REACT_LINE.search(line)
                    or _matches_later_opening(row)
                ):
                    continue
                if (
                    _RE_ACCOUNTABILITY_LINE.search(line)
                    or _RE_BLAME_LINE.search(line)
                    or _RE_PARENT_TRIGGER_LINE.search(line)
                ):
                    dlg.pop(j)
                    changed = True
                    break
            mom_n = sum(
                1
                for r in dlg
                if str(r.get("speaker") or "").strip() == speaker
            )
            if mom_n >= mom_max and mom_max >= 0:
                # 仍超额时优先删非愣住/非收束家长句；愣住类只作为最后兜底。
                removed = False
                for j in range(len(dlg) - 1, -1, -1):
                    row = dlg[j]
                    if str(row.get("speaker") or "").strip() != speaker:
                        continue
                    if (
                        _RE_STUN_REACT_LINE.search(str(row.get("line") or ""))
                        or _matches_later_opening(row)
                    ):
                        continue
                    dlg.pop(j)
                    changed = True
                    removed = True
                    break
                if not removed:
                    # 所有家长句都是 opening 必需拍/愣住拍时，宁可交上层修稿，不能删拍“验过”。
                    return story, False
        dlg.insert(0, new_row)
        changed = True

    # 原首句若其实是家长对后续台词的回应（如“你说啥？”），补/前移 beat1 后
    # 必须把这条回应放回真正 beat2 之后；不能留下“beat1→回应→beat2”的倒序。
    if late_head_row is not None and len(entries) >= 2:
        reaction_idx = next(
            (i for i, row in enumerate(dlg) if row is late_head_row),
            -1,
        )
        if reaction_idx >= 0:
            reaction_row = dlg.pop(reaction_idx)
            beat2_entry = entries[1][1]
            beat2_idx = next(
                (
                    i
                    for i, row in enumerate(dlg)
                    if i > 0
                    and _line_fulfills_beat(
                        str(row.get("speaker") or "").strip(),
                        str(row.get("line") or "").strip(),
                        beat2_entry,
                    )
                ),
                -1,
            )
            if beat2_idx >= 0:
                dlg.insert(beat2_idx + 1, reaction_row)
                changed = True
            else:
                dlg.insert(min(reaction_idx, len(dlg)), reaction_row)

    if not changed:
        return story, False

    out = copy.deepcopy(story)
    out["dialogue"] = dlg
    if opening_causality_passes(out, chain, mom_lines_max=mom_max):
        return out, True
    return story, False


def apply_authority_punchline_local_patches(
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
    dialogue_seed: list[Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """authority_punchline 结构兜底：开场立规 + 角色重挂；末尾 seed 归位。"""
    import copy

    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    chain = beat_chain
    if not isinstance(chain, list) or not chain:
        gb = story.get("gold_beat_chain")
        chain = gb if isinstance(gb, list) else None
    data = copy.deepcopy(story) if story.get("closing_mode") else dict(story)
    # 调用方偶发丢 closing_mode：有 beat 链时仍按权威开场兜底
    if not str(data.get("closing_mode") or "").strip() and chain:
        data["closing_mode"] = CLOSING_MODE_AUTHORITY_PUNCHLINE
    data, c1 = patch_authority_opening_speaker(data, beat_chain=chain)
    data, c2 = patch_authority_move_rule_to_front(data, beat_chain=chain)
    data, c3 = patch_authority_insert_rule_opening(data, beat_chain=chain)
    data, c4 = patch_authority_role_speakers(data, beat_chain=chain)
    data, c5 = patch_authority_insert_resist_after_reverse(data, beat_chain=chain)
    data, c6 = patch_authority_ensure_end_punch(data, beat_chain=chain)
    data, c7 = patch_authority_trim_after_cede(data, beat_chain=chain)
    data, c8 = patch_authority_cull_extra_mom_lines(data, beat_chain=chain)
    # 权威改 speaker 后必须再 seed 归位（专家：嵌在本函数末尾，避免调用点漏跑）
    c9 = False
    seed = dialogue_seed
    if seed is None:
        seed = data.get("dialogue_seed")
    if isinstance(seed, list) and seed:
        from app.services.gold_story.gold_chat.validate import (
            apply_seed_phrase_speaker_align,
        )

        data, c9 = apply_seed_phrase_speaker_align(
            data, dialogue_seed=seed
        )
    return data, c1 or c2 or c3 or c4 or c5 or c6 or c7 or c8 or c9

