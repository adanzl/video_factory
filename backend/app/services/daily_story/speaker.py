"""日常故事：对白 speaker / 台词在场角色 与画面文案中的角色名对齐。"""

from __future__ import annotations

import re
from typing import Any

DAILY_STORY_SPEAKER_NAMES: tuple[str, ...] = ("昭昭", "灿灿", "妈妈", "爸爸")
_PARENT_SPEAKERS = frozenset({"妈妈", "爸爸"})

DAILY_STORY_RELATION_RULE = (
    "【固定人物关系】昭昭是7岁男孩、弟弟；灿灿是10岁女孩、姐姐。"
    "昭昭称灿灿为姐姐，灿灿称昭昭为昭昭或弟弟。"
    "源素材的人名、性别、长幼关系须整体映射，不能只换speaker而保留错误称呼；"
    "这条角色事实也约束契约和素材种子，优先于其中沿用的错误称谓。"
    "第三方亲属与明确引用的别人的话须按实际指向区分。"
)


_RE_QUOTED_SEGMENT = re.compile(r"[「『]([^」』]*)[」』]")
_RE_RELAY_AFTER = re.compile(r"(?:说|讲|问|答|念叨|复述)[：:]")
# 灿灿把昭昭当哥哥叫：仅直接称呼，单字「哥」不泛拦
_RE_CANCAN_DIRECT_GE = re.compile(
    r"(?:^|[，。！？…])(?:昭昭[，,])?(?:你)?哥[，,！？吧呢啊]|^哥[，,！？]",
)
_RE_TP_SIBLING_PREFIX = re.compile(
    r"(?:隔壁|同学|别家|邻家|对面|楼上|楼下|人家|别的|其他|小朋友)(?:的)?$",
)
def _relay_or_quote_ranges(line: str) -> list[tuple[int, int]]:
    """转述/引用片段：其中的哥哥妹妹不当作说话人对姐弟的称呼。"""
    ranges: list[tuple[int, int]] = [m.span() for m in _RE_QUOTED_SEGMENT.finditer(line)]
    for m in _RE_RELAY_AFTER.finditer(line):
        start = m.end()
        end = len(line)
        for j in range(start, len(line)):
            if line[j] in "。！？":
                end = j
                break
        ranges.append((start, end))
    return ranges


def _pos_in_ranges(pos: int, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in ranges)


def _third_party_sibling_token(line: str, start: int, token: str) -> bool:
    """仅当该处哥哥/妹妹紧挨第三人指代前缀，或属「哥哥的/妹妹的」物主用法。"""
    prefix = line[max(0, start - 8) : start]
    if _RE_TP_SIBLING_PREFIX.search(prefix):
        return True
    after = line[start + len(token) : start + len(token) + 1]
    if token in ("哥哥", "妹妹") and after in ("的", "地"):
        if re.search(r"(你|昭昭|灿灿|姐姐|弟弟)$", prefix):
            return False
        return True
    return False


def _ge_positions_inside_gege(line: str) -> frozenset[int]:
    """「哥哥」占用的字位，单字扫描时整段跳过。"""
    occupied: set[int] = set()
    for m in re.finditer("哥哥", line):
        occupied.add(m.start())
        occupied.add(m.start() + 1)
    return frozenset(occupied)


def _cancan_direct_ge_to_zhao(line: str, start: int) -> bool:
    """灿灿单字「哥」高置信直呼弟弟（不含哥哥 内字位、表哥等）。"""
    if start in _ge_positions_inside_gege(line):
        return False
    if start > 0 and line[start - 1] in "表堂舅老":
        return False
    # A suffix in a nickname (e.g. 豆哥) is not a standalone sibling address.
    head = re.split(r"[，,。！？!?；;…]", line[:start])[-1].strip()
    tail = line[start + 1:]
    if head in ("", "昭昭", "你", "昭昭你") and re.match(r"[，,！？吧呢啊]", tail):
        return True
    return bool(re.search(r"(?:叫|喊|称|称呼)你(?:为|作|做)?$", head))



def _bound_sibling_reference(line: str, start: int, token: str) -> bool:
    """Only a direct address or explicit bound identity proves a local conflict."""
    head = re.split(r"[，,。！？!?；;]", line[:start])[-1].strip()
    tail = line[start + len(token):]
    if not head and re.match(r"[，,！!？?]|你|别|快|把|还给", tail):
        return True
    if re.search(r"(?:昭昭|灿灿|你)(?:你|这个|这位|是|就是|的)*$", head):
        return True
    if re.search(r"(?:叫|喊|称|称呼)(?:我|你|昭昭|灿灿)(?:为|作|做)?$", head):
        return True
    return False


def sibling_address_violations(speaker: str, line: str) -> list[str]:
    """按片段识别称谓对象，避免整句第三人豁免。"""
    relay = _relay_or_quote_ranges(line)
    msgs: list[str] = []

    def in_relay(start: int) -> bool:
        return _pos_in_ranges(start, relay)

    if speaker == "昭昭":
        for m in re.finditer(r"哥哥|妹妹", line):
            token = m.group(0)
            if in_relay(m.start()):
                continue
            if _third_party_sibling_token(line, m.start(), token):
                continue
            if not _bound_sibling_reference(line, m.start(), token):
                continue
            if token == "哥哥":
                msgs.append("昭昭应称姐姐，勿称哥哥")
            else:
                msgs.append("昭昭不应把灿灿叫妹妹")
            break
    elif speaker == "灿灿":
        for m in re.finditer(r"哥哥|妹妹", line):
            token = m.group(0)
            if in_relay(m.start()):
                continue
            if _third_party_sibling_token(line, m.start(), token):
                continue
            if not _bound_sibling_reference(line, m.start(), token):
                continue
            if token == "哥哥":
                msgs.append("灿灿不应把昭昭叫哥哥")
            else:
                msgs.append("灿灿应称弟弟，勿称妹妹")
            break
        if not msgs:
            gege_pos = _ge_positions_inside_gege(line)
            for m in re.finditer(r"哥", line):
                if m.start() in gege_pos:
                    continue
                if in_relay(m.start()):
                    continue
                ctx = line[max(0, m.start() - 1) : m.end() + 2]
                if re.search(r"哥们|大哥|小哥", ctx):
                    continue
                if _cancan_direct_ge_to_zhao(line, m.start()):
                    msgs.append("灿灿把弟弟叫成哥")
                    break
    return msgs


def collect_character_address_errors(rows: list[Any]) -> list[str]:
    """只判已绑定站内人物的称谓冲突，不把合法亲属词全局禁掉。"""
    invalid = {"昭昭": ("姐姐", "妹妹", "哥哥"), "灿灿": ("哥哥", "弟弟", "妹妹")}
    errors: list[str] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        line = str(row.get("line") or row.get("text") or row.get("intent") or "")
        # 引用里可能是在复述他人的称呼错误；留给全文语义审核判断。
        direct = re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"', "", line)
        for name, terms in invalid.items():
            for term in terms:
                named = re.search(rf"{name}{term}(?!的)", direct)
                addressed = (
                    row.get("addressee") == name
                    and re.match(rf"^{term}[，,！!？?]", direct.strip())
                )
                wrong_role_terms = {"昭昭": {"姐姐", "妹妹"}, "灿灿": {"哥哥", "弟弟"}}
                role_subject = rf"(?:{name}|我)" if row.get("speaker") == name else name
                wrong_self_role = term in wrong_role_terms[name] and re.search(
                    rf"{role_subject}(?:以后|将来|快要|就要|要|也|就)*(?:当|做|成为){term}", direct,
                )
                if named or addressed or wrong_self_role:
                    errors.append(f"第{i + 1}行称谓与人物不符：{name}不能称为{term}")
                    break
    return errors

# 点名但非当场在画：转述旧规矩、询问去向、刻意避开等（不授予入画）
# 口语常写「妈」；妈妈? = 妈|妈妈，避免「别让妈看见」漏判导致粘性硬塞三人
_ABSENT_MOM_RE = re.compile(
    r"妈妈?(?:说过|说的|让我们|叫我们|呢|在哪儿?|去哪儿?)"
    r"|听妈妈?的"
    r"|(?:别|先别|不要).{0,4}(?:告诉|让).{0,3}妈妈?"
    r"|(?:躲|背|瞒)着妈妈?"
    r"|别让妈妈?(?:看见|发现|知道)"
    r"|别被妈妈?(?:看见|发现)"
    r"|不让妈妈?知道"
    r"|趁妈妈?不在"
    r"|(?:听见?|听着?).{0,6}妈妈?(?:脚步声|脚步|声音|动静)"
    # 妈妈是「听见/听到」的主语：她隔着房间听到动静，还没到场（如「妈听见响声了」）
    r"|妈妈?(?:刚)?(?:听见|听到)"
    # 「回」在未来/假设句里不授予入画：妈妈还没到场，只预判她回来会怎样
    r"|(?:不然|否则|等|等到|如果|要是|万一).{0,3}妈妈?回来"
    r"|妈妈?(?:马上|就|快要).{0,3}回来了?"
    r"|妈妈?回来(?:要|就|会)"
)

# 台词写明妈妈当场可见：动作/状态，或当面称呼
_PRESENT_MOM_RE = re.compile(
    r"妈妈?(?:还|正|就)?(?:在)?"
    r"(?:躺|刷|拿|握|坐|站|睡|笑|吃|嗑|看|玩|举|点|回|戴|听|抱)"
    r"|妈妈?(?:手里|手机|屏幕|沙发|被窝|床上)"
    r"|妈妈?还在"
    r"|(?:^|[，,。！？\s])妈[，,]"
    r"|妈妈[，,]"
    r"|妈妈?你"
)

# 爸爸：口语「爸/爸爸」；镜像妈妈在场/离场逻辑
_ABSENT_DAD_RE = re.compile(
    r"爸爸?(?:说过|说的|让我们|叫我们|呢|在哪儿?|去哪儿?)"
    r"|听爸爸?的"
    r"|(?:别|先别|不要).{0,4}(?:告诉|让).{0,3}爸爸?"
    r"|(?:躲|背|瞒)着爸爸?"
    r"|别让爸爸?(?:看见|发现|知道)"
    r"|别被爸爸?(?:看见|发现)"
    r"|不让爸爸?知道"
    r"|趁爸爸?不在"
    r"|(?:听见?|听着?).{0,6}爸爸?(?:脚步声|脚步|声音|动静)"
    r"|爸爸?(?:刚)?(?:听见|听到)"
    r"|(?:不然|否则|等|等到|如果|要是|万一).{0,3}爸爸?回来"
    r"|爸爸?(?:马上|就|快要).{0,3}回来了?"
    r"|爸爸?回来(?:要|就|会)"
)

_PRESENT_DAD_RE = re.compile(
    r"爸爸?(?:还|正|就)?(?:在)?"
    r"(?:躺|刷|拿|握|坐|站|睡|笑|吃|嗑|看|玩|举|点|回|戴|听|抱)"
    r"|爸爸?(?:手里|手机|屏幕|沙发|被窝|床上)"
    r"|爸爸?还在"
    r"|(?:^|[，,。！？\s])爸[，,]"
    r"|爸爸[，,]"
    r"|爸爸?你"
)

_ABSENT_CHILD_RE = {
    "昭昭": re.compile(r"昭昭(?:说过|呢|在哪|去哪)"),
    "灿灿": re.compile(r"灿灿(?:说过|呢|在哪|去哪)"),
}

_PRESENT_CHILD_RE = {
    "昭昭": re.compile(
        r"昭昭(?:还|正|就)?(?:在)?"
        r"(?:躺|拿|握|坐|站|笑|吃|举|指|抢|夺|藏|摊|耸|叉|瞪|看)"
        r"|昭昭[，,]"
        r"|昭昭你"
    ),
    "灿灿": re.compile(
        r"灿灿(?:还|正|就)?(?:在)?"
        r"(?:躺|拿|握|坐|站|笑|吃|举|指|抢|夺|藏|摊|耸|叉|瞪|看)"
        r"|灿灿[，,]"
        r"|灿灿你"
    ),
}

_ROOM_WORDS = (
    "客厅",
    "厨房",
    "卧室",
    "卫生间",
    "厕所",
    "阳台",
    "餐厅",
    "书房",
    "玄关",
    "门口",
)
_ROOM_RE = re.compile("|".join(_ROOM_WORDS))
_SETTING_OFFSCREEN_MOM_RE = re.compile(
    r"妈妈(?:还|正|就)?(?:在|待在|留在|躲在)?"
    r"(客厅|厨房|卧室|卫生间|厕所|阳台|餐厅|书房|玄关|门口)"
)
_SETTING_OFFSCREEN_DAD_RE = re.compile(
    r"爸爸(?:还|正|就)?(?:在|待在|留在|躲在)?"
    r"(客厅|厨房|卧室|卫生间|厕所|阳台|餐厅|书房|玄关|门口)"
)

__all__ = [
    "DAILY_STORY_SPEAKER_NAMES",
    "allowed_cast_from_dialogue",
    "allowed_cast_from_segment",
    "annotate_sticky_stage_speakers",
    "collect_speaker_leak_issues",
    "collect_speaker_leak_segments",
    "dad_should_stay_offscreen",
    "leaked_speaker_names_in_text",
    "mom_should_stay_offscreen",
    "present_cast_from_dialogue",
    "scrub_leaked_speaker_names",
    "scrub_offscreen_doorway_cues",
    "speakers_from_dialogue",
    "stage_cast_from_setting",
]


def speakers_from_dialogue(dialogue: list | None) -> set[str]:
    names: set[str] = set()
    for item in dialogue or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("speaker") or "").strip()
        if name:
            names.add(name)
    return names


def _line_texts(dialogue: list | None) -> list[str]:
    texts: list[str] = []
    for item in dialogue or []:
        if not isinstance(item, dict):
            continue
        # daily 分镜用 text；故事原稿用 line
        raw = item.get("text")
        if raw is None:
            raw = item.get("line")
        text = str(raw or "").strip()
        if text:
            texts.append(text)
    return texts


def present_cast_from_dialogue(dialogue: list | None) -> set[str]:
    """台词写明当场在场/动作的角色（可不发言）。

    不含仅转述/询问去向的点名（如「妈妈说过」「妈妈呢」）。
    """
    present: set[str] = set()
    for text in _line_texts(dialogue):
        if _PRESENT_MOM_RE.search(text) and not _ABSENT_MOM_RE.search(text):
            present.add("妈妈")
        if _PRESENT_DAD_RE.search(text) and not _ABSENT_DAD_RE.search(text):
            present.add("爸爸")
        for name in ("昭昭", "灿灿"):
            if _PRESENT_CHILD_RE[name].search(text) and not _ABSENT_CHILD_RE[
                name
            ].search(text):
                present.add(name)
    return present


def allowed_cast_from_dialogue(dialogue: list | None) -> set[str]:
    """本段可入画角色 = 发言角色 ∪ 台词写明在场角色。"""
    return speakers_from_dialogue(dialogue) | present_cast_from_dialogue(dialogue)


def mom_should_stay_offscreen(dialogue: list | None) -> bool:
    """台词明确要求避开妈妈视线时，妈妈本段不得入画。"""
    speakers = speakers_from_dialogue(dialogue)
    if "妈妈" in speakers:
        return False
    present = present_cast_from_dialogue(dialogue)
    if "妈妈" in present:
        return False
    return any(_ABSENT_MOM_RE.search(text) for text in _line_texts(dialogue))


def dad_should_stay_offscreen(dialogue: list | None) -> bool:
    """台词明确要求避开爸爸视线时，爸爸本段不得入画。"""
    speakers = speakers_from_dialogue(dialogue)
    if "爸爸" in speakers:
        return False
    present = present_cast_from_dialogue(dialogue)
    if "爸爸" in present:
        return False
    return any(_ABSENT_DAD_RE.search(text) for text in _line_texts(dialogue))


def _primary_room_from_setting(setting: str | None) -> str | None:
    text = str(setting or "")
    m = _ROOM_RE.search(text)
    return m.group(0) if m else None


def _mom_should_stay_offscreen_in_setting(setting: str | None) -> bool:
    """setting 只表示妈妈在另一房间/门外时，不授予当前镜头入画。"""
    text = str(setting or "")
    primary_room = _primary_room_from_setting(text)
    mom_room_m = _SETTING_OFFSCREEN_MOM_RE.search(text)
    if not primary_room or not mom_room_m:
        return False
    return mom_room_m.group(1) != primary_room


def _dad_should_stay_offscreen_in_setting(setting: str | None) -> bool:
    """setting 只表示爸爸在另一房间/门外时，不授予当前镜头入画。"""
    text = str(setting or "")
    primary_room = _primary_room_from_setting(text)
    dad_room_m = _SETTING_OFFSCREEN_DAD_RE.search(text)
    if not primary_room or not dad_room_m:
        return False
    return dad_room_m.group(1) != primary_room


def stage_cast_from_setting(setting: str | None) -> set[str]:
    """setting 点名的角色视为开场已在场（同场戏粘性起点）。"""
    text = str(setting or "")
    cast = {name for name in DAILY_STORY_SPEAKER_NAMES if name in text}
    if _mom_should_stay_offscreen_in_setting(text):
        cast.discard("妈妈")
    if _dad_should_stay_offscreen_in_setting(text):
        cast.discard("爸爸")
    return cast


def annotate_sticky_stage_speakers(
    segments: list | None,
    *,
    setting: str | None = None,
) -> None:
    """同场粘性入画：setting 已点名 + 前面镜已出场的角色，后续镜继续保留。

    写入每段 ``speakers``（有序）。例：餐桌戏妈妈先出场后，
    姐弟互怼镜仍须三人同框，不能把妈妈 scrub 掉。

    若 setting 已同时点到家长与另一角色，或开场镜家长已发言且
    全文三人都会出场，则开场起全员同框。
    """
    segs = [s for s in (segments or []) if isinstance(s, dict)]
    sticky = stage_cast_from_setting(setting)
    # 无 setting 重跑拼装时，保留已有 speakers，避免把开场三人冲成两人
    if not str(setting or "").strip():
        for seg in segs:
            raw = seg.get("speakers")
            if isinstance(raw, list) and raw:
                sticky |= {str(s).strip() for s in raw if str(s).strip()}
    story_speakers: set[str] = set()
    for seg in segs:
        story_speakers |= speakers_from_dialogue(seg.get("dialogue"))
    ordered = sorted(
        segs,
        key=lambda s: int(s.get("segment_index") or 0),
    )
    opening = speakers_from_dialogue(
        ordered[0].get("dialogue") if ordered else None,
    )
    family_stage = (
        (bool(sticky & _PARENT_SPEAKERS) and len(sticky) >= 2)
        or (
            bool(opening & _PARENT_SPEAKERS)
            and len(story_speakers) >= 3
        )
    )
    if family_stage:
        sticky |= story_speakers
    for seg in ordered:
        local = allowed_cast_from_dialogue(seg.get("dialogue"))
        if mom_should_stay_offscreen(seg.get("dialogue")):
            local.discard("妈妈")
            # 当前段明确要求避开妈妈视线时，打断“妈妈持续同框”的粘性；
            # 后续若台词再次明确在场或由妈妈发言，会自然重新入画。
            sticky.discard("妈妈")
        if dad_should_stay_offscreen(seg.get("dialogue")):
            local.discard("爸爸")
            sticky.discard("爸爸")
        sticky |= local
        seg["speakers"] = [n for n in DAILY_STORY_SPEAKER_NAMES if n in sticky]


def allowed_cast_from_segment(seg: dict | None) -> set[str]:
    """优先用显式 speakers 字段，否则从 dialogue 推导（含在场）。"""
    seg = seg or {}
    raw = seg.get("speakers")
    if isinstance(raw, list) and raw:
        allowed = {str(s).strip() for s in raw if str(s).strip()}
        if mom_should_stay_offscreen(seg.get("dialogue")):
            allowed.discard("妈妈")
        if dad_should_stay_offscreen(seg.get("dialogue")):
            allowed.discard("爸爸")
        return allowed
    return allowed_cast_from_dialogue(seg.get("dialogue"))


def leaked_speaker_names_in_text(text: str, allowed: set[str]) -> list[str]:
    """返回文本中出现、但不在 allowed 里的固定角色名。"""
    body = text or ""
    return [
        name
        for name in DAILY_STORY_SPEAKER_NAMES
        if name not in allowed and name in body
    ]


def scrub_leaked_speaker_names(text: str, allowed: set[str]) -> str:
    """去掉含未授权角色的分句；若删光则退回纯场景占位。"""
    raw = (text or "").strip()
    if not raw or not leaked_speaker_names_in_text(raw, allowed):
        return raw
    parts = re.split(r"(?<=[。！？；;!?])", raw)
    kept = [
        p for p in parts if p and not leaked_speaker_names_in_text(p, allowed)
    ]
    cleaned = "".join(kept).strip()
    if cleaned:
        return cleaned
    return "室内场景，无未授权角色入画。"


# 家长未入画时，「盯/瞟门口」会诱使 T2I 画出陌生人（如「妈出来了」却无妈妈外貌）
_OFFSCREEN_DOOR_GAZE_RE = re.compile(
    r"(?:同时)?"
    r"(?:眼睛|目光|余光|身体)?"
    r"(?:扭头)?"
    r"(?:紧)?"
    r"(?:瞟|瞥|盯|望|看)(?:向|着)?"
    r"(?:厨房|客厅|卧室|卫生间|厕所|阳台|餐厅|玄关)?"
    r"门口"
    r"(?:方向)?"
)


def scrub_offscreen_doorway_cues(text: str, *, allowed: set[str]) -> str:
    """家长都不在 allowed 时，去掉「盯/瞟门口」，避免暗示第三人入画。"""
    body = (text or "").strip()
    if not body or ("妈妈" in allowed) or ("爸爸" in allowed):
        return body

    cleaned = _OFFSCREEN_DOOR_GAZE_RE.sub("", body)
    cleaned = re.sub(r"[，,]{2,}", "，", cleaned)
    cleaned = re.sub(r"[；;]{2,}", "；", cleaned)
    return cleaned.strip("，,；; ").strip()


def _image_prompt_body_for_speaker_check(text: str) -> str:
    """去掉 daily wrap 硬编码前缀后再做入画校验，避免参考图外貌句误报。"""
    body = text or ""
    marker = "孩子气的构图。"
    if "基于参考图调整人物动作" in body and marker in body:
        idx = body.find(marker)
        if idx >= 0:
            return body[idx + len(marker) :]
    return body


def collect_speaker_leak_segments(
    segments: list[dict],
    *,
    check_image_prompt: bool = True,
    check_visual_brief: bool = True,
) -> list[dict]:
    """返回 [{segment_index, field, leaks, speakers}, ...]。"""
    rows: list[dict] = []
    for seg in segments:
        idx = seg.get("segment_index")
        allowed = allowed_cast_from_segment(seg)
        if check_visual_brief:
            leaks = leaked_speaker_names_in_text(
                str(seg.get("visual_brief") or ""),
                allowed,
            )
            if leaks:
                rows.append(
                    {
                        "segment_index": idx,
                        "field": "visual_brief",
                        "leaks": leaks,
                        "speakers": sorted(allowed),
                    },
                )
        if check_image_prompt:
            prompt_body = _image_prompt_body_for_speaker_check(
                str(seg.get("image_prompt") or ""),
            )
            leaks = leaked_speaker_names_in_text(prompt_body, allowed)
            if leaks:
                rows.append(
                    {
                        "segment_index": idx,
                        "field": "image_prompt",
                        "leaks": leaks,
                        "speakers": sorted(allowed),
                    },
                )
    return rows


def collect_speaker_leak_issues(
    segments: list[dict],
    *,
    check_image_prompt: bool = True,
    check_visual_brief: bool = True,
) -> list[str]:
    """汇总 daily 分镜未授权角色入画违规文案。"""
    rows = collect_speaker_leak_segments(
        segments,
        check_image_prompt=check_image_prompt,
        check_visual_brief=check_visual_brief,
    )
    return [
        f"segment {r['segment_index']}: {r['field']} 含未授权角色 {r['leaks']} "
        f"(cast={r['speakers'] or '[]'})"
        for r in rows
    ]
