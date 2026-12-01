"""日常故事「人读」审稿：逐句查读着出戏的硬伤。

关键词打分只认字面，抓不到「一粒米都没有」和「把剩饭倒掉了」互相打架、
「我藏车你藏零食」下一句被说反、同一质问问三遍这类问题，故加一道审读。

次数写死，无回环：
1. `collect_local_issues` 程序先查同义重复句与两字空句；
2. 审读 1 次（LLM 以读者身份逐句读）→ 结构化问题清单；
3. 定点修 1 次（只回改动行，按行号替换，说话人与行数不动）；
4. 再审读 1 次 → 剩余问题若含可修正文行（开场片头副本与末段
   原话闭环除外）再补一轮定点修；修不掉的才扣分写进 quality。
首轮不再双遍并集（双遍+thinking 曾把单稿拖到十几分钟）。
"""

from __future__ import annotations

from app.services.gold_story.gold_chat.source_structure import has_complete_source_structure, is_source_grounded_dialogue

import json
import logging
import re
from typing import Any, Callable, cast

from app.services.gold_story.gold_chat.pad_stack import (
    collect_pad_stack_issues,
    pad_stack_issue_for_line,
)
from app.services.gold_story.scene import has_dialogue_meta_label
from app.services.daily_story.speaker import (
    DAILY_STORY_RELATION_RULE,
    collect_character_address_errors,
)

logger = logging.getLogger(__name__)

REVIEW_KINDS: tuple[str, ...] = (
    "矛盾",
    "错位",
    "称谓",
    "示范",
    "重复",
    "塑料",
    "语病",
    "书面",
    "旁白",
    "引用无据",
    "动作误说",
    "接不上",
    "无效证据",
    "缺前提",
    "无效插话",
    "其他",
)

# 各类硬伤扣分（读着最出戏的扣最重）
_KIND_PENALTY: dict[str, int] = {
    "矛盾": 8,
    "错位": 8,
    "称谓": 8,
    "示范": 10,
    "重复": 5,
    "塑料": 5,
    "语病": 8,
    "书面": 5,
    "旁白": 8,
    "引用无据": 8,
    "动作误说": 5,
    "接不上": 8,
    "无效证据": 8,
    "缺前提": 8,
    "无效插话": 8,
    "其他": 3,
}
REVIEW_PENALTY_CAP = 25
REVIEW_MAX_ISSUES = 10
# 首轮单遍：召回靠本地检 + 复审，禁止双遍 LLM 把单稿拖长
REVIEW_FIRST_PASSES = 1

# 过去式自述段：孩子不会把自己刚做完的动作当旁白念出来（「我抢过壶」）。
_SELF_REPORT_RE = re.compile(
    r"我(?:抢|拿|抓|端|抱|举|接|扫|擦|关|开|浇|倒|扯|拆|解)"
    r"[^，。！？]{0,6}过[^，。！？]{0,8}|"
    r"我(?:举|端|抬|抱|拿|抢|抓|接|浇|倒)"
    r"[^，。！？]{0,8}到[^，。！？]{0,8}",
)
# 嘲讽确认句缺语气词：如「你满意了」→「你满意了吧」。
_TONE_PARTICLE_FIXES: tuple[tuple[str, str], ...] = (
    ("你满意了", "你满意了吧"),
)

# 独立「童语化润色」用的书面信号：通用词表，不按主题穷举。
# 只做疑似标记，最终改写交给 Flash，命中后走定点修+硬卡+回滚。
_WRITTEN_SIGNAL_RES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:两|一|几|半)成力|半指宽|一指宽|\d+\s*(?:厘米|毫米|米|毫升)",
    ),
    re.compile(
        r"深痕|锯齿状|证据|亲手|松半分|加力|超标|按规矩|够数|补救|叮嘱的效果",
    ),
    # 行动宣言：孩子不会先大喊自己要做的具体动作（「我来扯掉这夹子」）。
    # 只认「我来/我要 + 具体动词 + 后续内容」，短命令「我来关！」不误伤。
    re.compile(
        r"(?:我来|我要)把[^，。！？]{1,8}"
        r"(?:扯|拆|拿|搬|端|抬|扫|浇|推|夹|解|关|揉|拍|抓)"
        r"(?:下来|下去|起来|掉|开|走|出|进|上|下|住)?[^，。！？]{0,8}|"
        r"(?:我来|我要)(?:扯|拆|拿|搬|端|抬|扫|浇|推|夹|解|关|揉|拍|抓)"
        r"(?:下来|下去|起来|掉|开|走|出|进|上|下|住)?[^，。！？]{1,8}",
    ),
    _SELF_REPORT_RE,
    re.compile(
        r"进行|完成|非常|十分|迅速|立刻|由于|因此|从而|以及",
    ),
)
# 视频标题/旁白/meta：孩子台词里不应出现（通用，不限故事类型）
_RE_NARRATION_META = re.compile(r"一招制敌|服不服")

_RE_PUNCT = re.compile(r"[，。！？…、：；~—\s·「」“”\"'?!.,]")
# 行动宣言段：孩子不会先大喊自己将做的具体动作（「我来扯掉这夹子」）。
# 只认「我来/我要 + 具体动词 + 后续内容」；短命令「我来关！」不误伤。
_ACTION_DECL_RE = re.compile(
    r"(?:我来|我要)把[^，。！？]{1,8}"
    r"(?:扯|拆|拿|搬|端|抬|扫|浇|推|夹|解|关|揉|拍|抓)"
    r"(?:下来|下去|起来|掉|开|走|出|进|上|下|住)?[^，。！？]{0,12}|"
    r"(?:我来|我要)(?:扯|拆|拿|搬|端|抬|扫|浇|推|夹|解|关|揉|拍|抓)"
    r"(?:下来|下去|起来|掉|开|走|出|进|上|下|住)?[^，。！？]{1,12}",
)
# 末段结构句：引用原话闭环，跟前面质问像也不算复读
_RE_STRUCT_CLOSE = re.compile(r"你自己说|那你刚才算不算|那你刚才也")
# E 中段感官换判据：另立摸/滑/糙/干当新标准，离开当场没做完的动作。
# 观感问题走润色，不做生成硬拦；不写单篇题面词。
_RE_E_SENSE_DRIFT = re.compile(
    r"滑不滑|摸下试试|我摸过|比纸还|"
    r"油皮|泡泡印|冬天干|干干的",
)
# A 灿灿给失误起名或另开目的（抽象句式，不按主题穷举）。
_RE_A_NAME_EXCUSE = re.compile(r"我这是|这叫|故意|为了给你看")
_RE_A_NA_NEW_NAME = re.compile(r"那不一样.{0,16}(?:教学|风格|可以歪|艺术)")
# 正文接开场后第一句还在应答「剪一条给你看」，没写手上第一下。
_RE_A_BODY_REHASH = re.compile(r"给你看|当标准|剪一条")
# 句位库之外另起物理开脱（手滑），与「这刀不算 + 手上动作」打架。
_RE_A_SLIP_EXCUSE = re.compile(r"手滑")

# E 孩子对妈当面「你」硬质问；灿灿对弟弟的你（你看/低头）不拦。
_RE_E_YOU_TO_MOM = re.compile(
    r"可你|你刚才|你说(?!得)|你一个|你手|你就走|"
    r"那你(?!看|低头|摸|别)",
)
_RE_KID_YOU_TO_SIB = re.compile(r"你低头|你看|你摸|你别|你听")

# B 段4甩锅：童语宜短（≤10 字），禁大人问责腔（提醒太晚/没拦住等）。
_RE_B_BLAME_ADULT = re.compile(
    r"提醒太晚|没拦住|来不及|提醒不及时|没来及|幸亏|要不是|"
    r"疏忽|责任在你|没提醒好",
)
_B_BLAME_CORE_MAX = 10
# 甩锅句里已点名的物证/翻车动作：润色只删冗词，禁改成「明明是你」空泛句。
_RE_B_BLAME_CONCRETE = re.compile(
    r"弄撒|洒|破|裂|喷|撒|踩|粘|塞|拽|踢|倒|掉|湿|渣|袋|薯|饼|糖|酱|水|胶|线|袜|鞋",
)


def _b_blame_wording_fix(line: str, *, adult_blame: bool) -> str:
    if adult_blame:
        return (
            "改成≤10字短句，如「都怪你！」「都怪你让我踢！」；"
            "禁提醒太晚/没拦住/来不及；一句一气口，勿逗号连两拍"
        )
    if _RE_B_BLAME_CONCRETE.search(line):
        return (
            "删冗词和大人生腔（如手忙脚乱），保留当场物证/动作；"
            "如「你手忙脚乱弄撒薯片，还怪我？」→「你弄撒的薯片，还怪我？」；"
            "禁改成「明明是你/都怪你」这类空泛甩锅"
        )
    return (
        "压短到≤10字，保留具体物证或动作，"
        "勿改成「明明是你/都怪你」这类空泛句"
    )

# 话题聚类：换词复读近邻检测抓不到时，按话题打标签计数
# (标签, 正则, 触发阈值) —— ≥阈值才报，末 2 句不计入质问类
_TOPIC_SPECS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    (
        "空锅干碗物证",
        re.compile(
            r"空锅|干碗|一粒米|碗.{0,6}干|干干的|锅里.{0,10}(?:没|空)|"
            r"盘子.{0,4}空|空盘",
        ),
        3,
    ),
    (
        "肚子饿物证",
        re.compile(r"咕咕叫|肚子.{0,4}饿|没吃饱|没吃到|一口都没"),
        3,
    ),
    (
        "质问电话撒谎",
        re.compile(
            r"(?:电话里|跟奶奶).{0,14}(?:说|谎)|为啥.{0,2}说|为什么.{0,2}说|"
            r"那句话算不算|算不算谎",
        ),
        3,
    ),
)
# 自套逻辑那句常含「跟奶奶说」，不当质问复读
_RE_SELF_APPLY_SKIP = re.compile(
    r"那我(?:也|跟|对)|我也(?:这么|这样)|"
    r"我(?:明天|以后|回头)?跟(?:老师|奶奶|爷爷|外婆)说",
)


def _dialogue(story: dict) -> list[dict]:
    rows = story.get("dialogue")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]


def narration_meta_issue(line: str, *, line_no: int) -> dict[str, Any] | None:
    """姐弟台词命中 narration/meta 词时，交给润色模块改口语。"""
    if not _RE_NARRATION_META.search(line):
        return None
    return {
        "lines": [line_no],
        "kind": "旁白腔",
        "desc": f"像视频标题/旁白/meta，不像孩子现场说：{line}",
        "fix": "改成当场互怼口语（如「哼，看你还嘴硬！」），"
        "删「一招制敌」「服不服」等 narration 词",
    }


def collect_narration_meta_issues(story: dict) -> list[dict[str, Any]]:
    """通用：扫 narration/meta 词，供 gold_chat 与 daily_story 润色共用。"""
    out: list[dict[str, Any]] = []
    for i, row in enumerate(_dialogue(story), 1):
        sp = str(row.get("speaker") or "").strip()
        line = str(row.get("line") or "").strip()
        if not line or sp not in ("昭昭", "灿灿"):
            continue
        issue = narration_meta_issue(line, line_no=i)
        if issue:
            out.append(issue)
    return out


def numbered_dialogue(story: dict) -> str:
    """给审读用的带行号台词表（行号从 1 起）。"""
    out: list[str] = []
    for i, row in enumerate(_dialogue(story), 1):
        sp = str(row.get("speaker") or "").strip()
        line = str(row.get("line") or "").strip()
        out.append(f"{i}. {sp}：{line}")
    return "\n".join(out)


def _review_script_with_visuals(story: dict, visual_actions: dict[str, Any] | None) -> str:
    """Keep dialogue numbering fixed; present verified pictures at their actual time."""
    text = numbered_dialogue(story)
    if visual_actions is None:
        return text
    result: list[str] = []
    for no, line in enumerate(text.splitlines(), 1):
        items = [item for item in visual_actions["items"] if item["line"] == no]
        def picture(item: dict[str, Any]) -> str:
            timing = {"before": "之前", "during": "同时", "after": "之后"}[item.get("timing", "during")]
            actors = "、".join(item["actors"])
            return f"【已绑定画面，非配音；第{no}句{timing}；执行角色{actors}；来源事实{item['source_fact']}】{item['text']}"
        result.extend(picture(item) for item in items if item.get("timing", "during") != "after")
        result.append(line)
        result.extend(picture(item) for item in items if item.get("timing", "during") == "after")
    return "\n".join(result)


def _norm(line: str) -> str:
    return _RE_PUNCT.sub("", line)


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _near_duplicate(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    # 下限压到 6 字：「要诚实不能说谎」只有 7 字，卡 8 字会漏掉整句复读
    if len(na) < 6 or len(nb) < 6:
        return False
    if na == nb or na in nb or nb in na:
        return True
    ga, gb = _bigrams(na), _bigrams(nb)
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= 0.55


def _is_struct_close(line: str, *, index: int, n: int) -> bool:
    """末 3 句里的原话闭环，不当复读。"""
    return index >= n - 3 and bool(_RE_STRUCT_CLOSE.search(line))


def _collect_topic_repeats(lines: list[str]) -> list[dict[str, Any]]:
    """同一话题换词说满阈值次 → 重复。"""
    n = len(lines)
    issues: list[dict[str, Any]] = []
    for label, pattern, threshold in _TOPIC_SPECS:
        hits = [
            i + 1
            for i, ln in enumerate(lines)
            if pattern.search(ln)
            and not _is_struct_close(ln, index=i, n=n)
            and not _RE_SELF_APPLY_SKIP.search(ln)
        ]
        if len(hits) < threshold:
            continue
        nos = "、".join(str(h) for h in hits)
        issues.append({
            "lines": hits,
            "kind": "重复",
            "desc": f"「{label}」在第{nos}句反复出现，换词复读",
            "fix": (
                f"只保留一处{label}，其余改成新信息或删掉"
            ),
        })
    return issues


def _is_opening_mirror(i: int, j: int, open_len: int) -> bool:
    """开场片头（前 open_len 句）与正文开头几句重合是拼接设计，不算重复。

    D 尤其如此：开场邀约与正文首句立规须是同一件事（扣 theme），
    程序把「帮我浇绿萝」开场句 vs 正文首句「你来浇水吧」判成重复是误报。
    只豁免开场 ↔ 正文前 2 句这一小区域，别处重叠照常报。
    """
    return i < open_len and j < open_len + 2


def collect_local_issues(story: dict) -> list[dict[str, Any]]:
    """程序能直接判死的：同义重复、话题复读、两三字空句。"""
    rows = _dialogue(story)
    lines = [str(r.get("line") or "").strip() for r in rows]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    issues: list[dict[str, Any]] = []

    seen_pairs: set[int] = set()
    for i in range(n):
        if i in seen_pairs or _is_struct_close(lines[i], index=i, n=n):
            continue
        for j in range(i + 1, n):
            if j in seen_pairs or _is_struct_close(lines[j], index=j, n=n):
                continue
            if _is_opening_mirror(i, j, open_len):
                continue
            if not _near_duplicate(lines[i], lines[j]):
                continue
            seen_pairs.add(j)
            issues.append({
                "lines": [i + 1, j + 1],
                "kind": "重复",
                "desc": f"第{i + 1}句与第{j + 1}句说的是同一件事，换词重复",
                "fix": f"把第{j + 1}句改成推进新信息的话，勿复述第{i + 1}句",
            })
            break

    issues.extend(_collect_topic_repeats(lines))

    for i, line in enumerate(lines, 1):
        # 「怎么办！」这类三字惊慌句是有效反应，只揪「行！」级别的空应答
        # 末句豁免：各类型硬模板末句都是嘴硬/认输收场（「……哼/行/算了」），
        # 1–2 字短收场是正常结构，不算占行不推进（2026-08-07 见 C 稿 L21「哼。」被误伤）。
        if i < n and len(_norm(line)) <= 2:
            issues.append({
                "lines": [i],
                "kind": "其他",
                "desc": f"第{i}句是空应答（{line}），占行不推进",
                "fix": f"把第{i}句改成带信息的一句，或并进相邻句",
            })

    return issues


_RE_QUOTED_SEGMENT = re.compile(r"[「『]([^」』]*)[」』]")
_RE_RELAY_AFTER = re.compile(r"(?:说|讲|问|答|念叨|复述)[：:]")
# 灿灿把昭昭当哥哥叫：仅直接称呼，单字「哥」不泛拦
_RE_CANCAN_DIRECT_GE = re.compile(
    r"(?:^|[，。！？…])(?:昭昭[，,])?(?:你)?哥[，,！？吧呢啊]|^哥[，,！？]",
)
_RE_TP_SIBLING_PREFIX = re.compile(
    r"(?:隔壁|同学|别家|邻家|对面|楼上|楼下|人家|别的|其他|小朋友)(?:的)?$",
)
_ESCALATION_CHATTER_PHRASES: tuple[str, ...] = (
    "谁怕谁",
    "不让步",
    "没认输",
    "不认输",
)
_LLM_EXPORT_BLOCKING_KINDS: frozenset[str] = frozenset({
    "矛盾",
    "称谓",
    "错位",
    "重复",
    "旁白",
    "引用无据",
    "动作误说",
    "接不上",
    "语病",
    "缺前提",
    "无效插话",
})

# 不可降级的阻断类（安全性/事实/价值观高风险）：evidence 不可核验时直接失败或
# 转人工，绝不静默放过。其余阻断类（重复/接不上/语病/错位/旁白/无效插话）属
# 观感类，审读引文写错只说明该条不可机器核验，不等于稿子语义失败（专家裁决 2026-10）。
_NON_DOWNGRADABLE_EXPORT_BLOCKING_KINDS: frozenset[str] = frozenset({
    "矛盾",
    "称谓",
    "引用无据",
    "动作误说",
    "缺前提",
})

# 单次终检可降级（证据不可核验）条目上限：总数 ≤ 此值，且不超过全部阻断条目的 1/3。
EXPORT_DOWNGRADE_MAX_ITEMS = 2

# 弱核验片段最大长度：desc 切成 2..此值 字的中文片段。
_DESC_KEYWORD_MAX_CHARS = 6

# 弱核验关键词黑名单：这些词出现在任何稿子里都不构成方向性证据。
_DESC_KEYWORDS_IGNORED: frozenset[str] = frozenset({
    "第", "句", "问题", "一句", "句子", "内容", "表达", "这里", "那里",
    "需要", "应该", "建议", "明显", "完全", "就是", "还是", "一直",
    "重复", "啰嗦", "拖沓", "生硬", "不顺", "不通", "改法", "改成",
})

_RE_DESC_KEYWORD = re.compile(r"[\u4e00-\u9fff]{2,}")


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
    if re.match(r"(?:昭昭[，,])?(?:你)?哥[，,！？吧呢啊]", line[start:]):
        return True
    if start == 0 and len(line) > start + 1 and line[start + 1] in "，,！？":
        return True
    window = line[max(0, start - 2) : start + 3]
    return bool(re.search(r"叫你?哥", window))


def _sibling_address_violations(speaker: str, line: str) -> list[str]:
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


def collect_sibling_address_issues(story: dict) -> list[dict[str, Any]]:
    """姐弟互称硬错：高置信度，供 gold_chat 终验与润色共用。"""
    issues: list[dict[str, Any]] = []
    for i, row in enumerate(_dialogue(story), 1):
        speaker = str(row.get("speaker") or "").strip()
        line = str(row.get("line") or "").strip()
        if not line:
            continue
        violations = collect_character_address_errors([row])
        violations.extend(_sibling_address_violations(speaker, line))
        if not violations:
            continue
        issues.append({
            "lines": [i],
            "kind": "称谓",
            "desc": f"{violations[0]}：{line}",
            "fix": "姐弟互称用姐姐/弟弟或名字，勿哥哥/妹妹/哥",
        })
    return issues


def collect_dialogue_meta_label_issues(story: dict) -> list[dict[str, Any]]:
    """角色不得把结构/审稿标签当作台词念出来。"""
    issues: list[dict[str, Any]] = []
    for i, row in enumerate(_dialogue(story), 1):
        line = str(row.get("line") or "").strip()
        if not line or not has_dialogue_meta_label(line):
            continue
        issues.append({
            "lines": [i],
            "kind": "元标签",
            "desc": f"结构/审稿标签泄漏进对白：{line}",
            "fix": "改成角色当场会说的口语，删除一锤定音/镇住话题等结构标签",
        })
    return issues



def _source_repeat_needs_semantic_review(story: dict, issue: dict) -> bool:
    """来源素材自身的复读须全文判定功能；这不是重复审核的通过标记。"""
    plan, rows, numbers = story.get("gold_source_line_plan"), story.get("dialogue"), issue.get("lines")
    if (not story.get("source_raw") or not isinstance(plan, list) or not isinstance(rows, list)
            or len(plan) != len(rows) or not isinstance(numbers, list) or len(numbers) != 2):
        return False
    selected = []
    refs = []
    for no in numbers:
        if type(no) is not int or not 1 <= no <= len(plan):
            return False
        item = plan[no - 1]
        ids = item.get("source_seed_ids") if isinstance(item, dict) else None
        if (not isinstance(item, dict) or item.get("line") != no or item.get("role") != "content"
                or item.get("speaker") != rows[no - 1].get("speaker")
                or not isinstance(ids, list) or not ids or any(type(ref) is not int or ref <= 0 for ref in ids)
                or ids != sorted(set(ids))):
            return False
        refs.extend(ids)
        selected.append(item)
    if len(set(refs)) != len(refs) or selected[0].get("speaker") != selected[1].get("speaker"):
        return False
    if any(sum(ref in (p.get("source_seed_ids") or []) for p in plan if isinstance(p, dict)) != 1 for ref in refs):
        return False
    first, second = (str(item.get("intent") or "") for item in selected)
    # 不同来源事实在扩写后可能仅剩一个关键字不同（比较对象、否定、评价）。
    # 字符相似度不能直接判为同一件事；强制送入现有逐对语义重复审核。
    if story.get("gold_source_grounded") is True:
        from app.services.daily_story.story_types.n.validate import source_grounded_plan_valid
        if source_grounded_plan_valid(story):
            return True
    if _near_duplicate(first, second):
        return True
    # 极短原句未达到近义检测的长度下限；仅接受原文中确实重复出现的逐字短句。
    shorter, longer = sorted((_norm(first), _norm(second)), key=len)
    return bool(len(shorter) >= 4 and shorter in longer
                and _norm(str(story.get("source_raw") or "")).count(shorter) >= 2)


def _source_repeat_pairs(story: dict) -> list[list[int]]:
    return [item["lines"] for item in collect_local_issues(story)
            if item.get("kind") == "重复" and _source_repeat_needs_semantic_review(story, item)]


def collect_export_blocking_local_issues(story: dict) -> list[dict[str, Any]]:
    """终验本地硬拦：明显重复 + 称谓错位 + 结构标签泄漏。"""
    repeats = [
        it
        for it in collect_local_issues(story)
        if it.get("kind") == "重复" and not _source_repeat_needs_semantic_review(story, it)
    ]
    address = collect_sibling_address_issues(story)
    meta = collect_dialogue_meta_label_issues(story)
    return merge_issues(repeats, address, meta)


def collect_escalation_chatter_signals(story: dict) -> list[str]:
    """争吵套话密度：仅审核信号，不硬拦。"""
    rows = _dialogue(story)
    text = "".join(str(r.get("line") or "") for r in rows)
    counts = {p: text.count(p) for p in _ESCALATION_CHATTER_PHRASES}
    total = sum(counts.values())
    if total <= 2:
        return []
    parts = [f"{p}×{n}" for p, n in counts.items() if n]
    return [f"争吵套话偏多（审核信号）：{'，'.join(parts)}"]


def _strict_issue_line_number(value: Any) -> int | None:
    """审读行号：仅接受 JSON 整数，排除 bool 与 float 截断。"""
    if isinstance(value, bool):
        return None
    if type(value) is not int:
        return None
    return value


def _parse_issue_evidence_entries(
    raw: Any,
    *,
    allowed_lines: frozenset[int],
    line_count: int,
) -> list[dict[str, int | str]] | None:
    """evidence 形状非法时返回 None；省略 evidence 键时由调用方传 raw=None。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        return None
    out: list[dict[str, int | str]] = []
    for ev in raw:
        if not isinstance(ev, dict):
            return None
        line_no = _strict_issue_line_number(ev.get("line"))
        if line_no is None:
            return None
        if line_no < 1 or line_no > line_count:
            return None
        # 不再要求行号必须落在 issue.lines 内：错位/重复/接不上天然要引
        # 「问题句 + 对照句」，在这里整条丢掉 evidence，下游的
        # `_issue_has_line_evidence` 就只能看到空证据、判无效（放宽等于白放）。
        # 覆盖性要求统一由 `_issue_has_line_evidence` 负责。
        quote = ev.get("quote")
        if not isinstance(quote, str):
            return None
        q = quote.strip()
        if len(q) < 2:
            return None
        out.append({"line": line_no, "quote": q})
    return out


_EVIDENCE_QUOTE_NORM = re.compile(r"[\s，。！？、；：,.!?;:\"'“”‘’（）()《》【】…—-]+")


def _quote_matches_line(quote: str, line_text: str) -> bool:
    """证据引文是否为该行连续子串；容忍标点/空白差异，不容忍改写。

    只放宽标点与空白：内容仍须逐字连续出现，避免把「引错内容」当证据。
    """
    if not quote or not line_text:
        return False
    if quote in line_text:
        return True
    norm_q = _EVIDENCE_QUOTE_NORM.sub("", quote)
    if len(norm_q) < 2:
        return False
    return norm_q in _EVIDENCE_QUOTE_NORM.sub("", line_text)


def _issue_has_line_evidence(
    issue: dict[str, Any],
    rows: list[dict[str, Any]],
) -> bool:
    """逐条核对 evidence.quote 是否为对应行的连续子串，且覆盖 issue.lines。

    ``evidence`` 允许引用 ``lines`` 之外的行：错位/重复/接不上这类问题天然要引
    「出问题的一句 + 对照的一句」，审读只把问题句写进 ``lines``。旧规则要求每条
    证据的行号都落在 ``lines`` 内，于是这几类问题永远判「证据无效」→ 降级 →
    ``review_pending``，等于把真问题当假问题放行（#138 五条全部如此）。
    现在只要求：``lines`` 里每一行都至少被一条逐字匹配该行的引文覆盖；多出来的
    证据行必须是合法行号且引文逐字匹配它自己那一行，引错内容照样判无效。
"""
    nos = issue.get("lines")
    if not isinstance(nos, list) or not nos:
        return False
    issue_lines: set[int] = set()
    for no in nos:
        line_no = _strict_issue_line_number(no)
        if line_no is None:
            return False
        issue_lines.add(line_no)
    if not issue_lines:
        return False

    evidence = issue.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return False

    covered: set[int] = set()
    for ev in evidence:
        if not isinstance(ev, dict):
            return False
        line_no = _strict_issue_line_number(ev.get("line"))
        if line_no is None:
            return False
        quote_raw = ev.get("quote")
        if not isinstance(quote_raw, str):
            return False
        quote = quote_raw.strip()
        if len(quote) < 2:
            return False
        idx = line_no - 1
        if not (0 <= idx < len(rows)):
            return False
        line_text = str(rows[idx].get("line") or "")
        if not _quote_matches_line(quote, line_text):
            return False
        if line_no in issue_lines:
            covered.add(line_no)

    return issue_lines <= covered


def _strict_beat_number(value: Any) -> int | None:
    """契约 beat 编号：仅接受 JSON 整数，排除 bool 与 float 截断。"""
    if isinstance(value, bool):
        return None
    if type(value) is not int:
        return None
    return value


def _normalize_missing_beat(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    intent = str(raw.get("intent") or raw.get("event") or "").strip()
    beat_raw = raw.get("beat")
    beat_no: int | None = None
    if "beat" in raw:
        if beat_raw is None:
            return None
        beat_no = _strict_beat_number(beat_raw)
        if beat_no is None:
            return None
    if not intent and beat_no is None:
        return None
    out: dict[str, Any] = {}
    if intent:
        out["intent"] = intent
    if beat_no is not None:
        out["beat"] = beat_no
    return out if out else None


def _normalize_missing_relation(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    return text[:160] if text else None


def _beat_chain_entry(
    beat_chain: list[Any] | None,
    beat_no: int,
) -> dict[str, Any] | None:
    if not isinstance(beat_chain, list) or beat_no < 1:
        return None
    if beat_no > len(beat_chain):
        return None
    item = beat_chain[beat_no - 1]
    return item if isinstance(item, dict) else None


def _intent_matches_chain(reported: str, chain_intent: str) -> bool:
    r, c = reported.strip(), chain_intent.strip()
    if not r or not c:
        return False
    return r == c or r in c or c in r


def _missing_beat_matches_chain(
    mb: dict[str, Any],
    beat_chain: list[Any] | None,
) -> bool:
    beat_no = mb.get("beat")
    if not isinstance(beat_no, int):
        return False
    intent = str(mb.get("intent") or "").strip()
    if not intent:
        return False
    entry = _beat_chain_entry(beat_chain, beat_no)
    if entry is None:
        return False
    chain_intent = str(entry.get("intent") or "").strip()
    return _intent_matches_chain(intent, chain_intent)


def format_export_blocking_issue_summary(item: dict[str, Any]) -> str:
    """终检硬拦条目摘要（含已核实的 missing_beat）。"""
    lines = item.get("lines")
    line_txt = lines if isinstance(lines, list) else [lines]
    base = f"第{line_txt}句·{item.get('kind')}：{item.get('desc')}"
    mb = item.get("missing_beat")
    if isinstance(mb, dict):
        beat = mb.get("beat")
        intent = str(mb.get("intent") or "").strip()
        if beat is not None or intent:
            base += f"（缺失契约 beat={beat} {intent}）".rstrip()
    relation = _normalize_missing_relation(item.get("missing_relation"))
    if relation:
        base += f"（缺失关系：{relation}）"
    return base


def _issue_has_contract_gap_evidence(
    issue: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    beat_chain: list[Any] | None = None,
) -> bool:
    """缺前提：契约缺拍或文本关系缺失；evidence 只引现有依赖句。"""
    mb = _normalize_missing_beat(issue.get("missing_beat"))
    relation = _normalize_missing_relation(issue.get("missing_relation"))
    if mb is not None and not _missing_beat_matches_chain(mb, beat_chain):
        return False
    if mb is None and relation is None:
        return False
    nos = issue.get("lines")
    if not isinstance(nos, list) or not nos:
        return False
    issue_lines: set[int] = set()
    for no in nos:
        line_no = _strict_issue_line_number(no)
        if line_no is None:
            return False
        issue_lines.add(line_no)

    evidence = issue.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return False

    hit_lines: set[int] = set()
    for ev in evidence:
        if not isinstance(ev, dict):
            return False
        line_no = _strict_issue_line_number(ev.get("line"))
        if line_no is None or line_no not in issue_lines:
            return False
        quote_raw = ev.get("quote")
        if not isinstance(quote_raw, str):
            return False
        quote = quote_raw.strip()
        if len(quote) < 2:
            return False
        idx = line_no - 1
        if not (0 <= idx < len(rows)):
            return False
        line_text = str(rows[idx].get("line") or "")
        if quote not in line_text:
            return False
        hit_lines.add(line_no)
    return bool(hit_lines)


def _issue_has_blocking_evidence(
    issue: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    beat_chain: list[Any] | None = None,
) -> bool:
    kind = str(issue.get("kind") or "")
    if kind == "缺前提":
        return _issue_has_contract_gap_evidence(
            issue,
            rows,
            beat_chain=beat_chain,
        )
    return _issue_has_line_evidence(issue, rows)


def _normalize_issue_line_numbers(nos: Any) -> list[int] | None:
    one = _strict_issue_line_number(nos)
    if one is not None:
        return [one]
    if isinstance(nos, list):
        if not nos:
            return None
        picked: list[int] = []
        for n in nos:
            line_no = _strict_issue_line_number(n)
            if line_no is None:
                return None
            picked.append(line_no)
        return picked
    return None


_REVIEW_ISSUE_ALIAS_KEYS: tuple[str, ...] = (
    "问题",
    "problems",
    "findings",
    "checks",
    "review_issues",
    "records",
    "列表",
)

# 语义审读最多调用次数（首发 + 最多 2 次格式纠正）：模型偶发连报形状漂移，
# 纠错提示词会带上最小骨架；仍不合规即判未完成，绝不把格式失败当通过。
EXPORT_REVIEW_MAX_CALLS = 3


def normalize_review_raw_shape(raw: Any) -> dict[str, Any]:
    """审读 JSON 常见形状漂移的保守归一：只换键名/包壳，不放松任何校验。

    模型偶发把 issues 写成 problems/findings 等别名，或直接返回数组。
    这些情形下问题内容仍在，只是键名不同，故归一后照常走严格校验；
    归一不通过时依旧报格式无效，绝不把格式失败当审核通过。
    """
    if isinstance(raw, list):
        return {"issues": raw, "_shape_alias": "list"}
    if not isinstance(raw, dict):
        return {}
    if "issues" in raw:
        return raw
    for key in _REVIEW_ISSUE_ALIAS_KEYS:
        value = raw.get(key)
        if isinstance(value, list):
            out = dict(raw)
            out["issues"] = value
            out["_shape_alias"] = key
            return out
    return raw


def drop_unverifiable_evidence_issues(
    raw: dict[str, Any],
    *,
    line_count: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """剔除 evidence 形状不合规的问题条目，返回 (清洗后 raw, 被剔除条目)。

    专家裁决（2026-10）：evidence 写不规范只说明该条不可机器核验，不证明稿子
    语义失败。纠正预算用尽后按此剔除并继续导出，日志保留被剔除条目供抽检。
    """
    issues = raw.get("issues")
    if not isinstance(issues, list):
        return raw, []
    kept: list[Any] = []
    dropped: list[dict[str, Any]] = []
    for item in issues:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        nos = _normalize_issue_line_numbers(item.get("lines"))
        bad = False
        if nos is not None:
            parsed_ev = _parse_issue_evidence_entries(
                item.get("evidence"),
                allowed_lines=frozenset(nos),
                line_count=line_count,
            )
            if item.get("evidence") is not None and parsed_ev is None:
                bad = True
        if bad:
            dropped.append(item)
        else:
            kept.append(item)
    if not dropped:
        return raw, []
    out = dict(raw)
    out["issues"] = kept
    return out, dropped


def _validate_export_review_raw(
    raw: dict[str, Any],
    *,
    line_count: int,
) -> str | None:
    """审读 JSON **结构**不合法时返回错误说明，合法则 None。

    只查 JSON 骨架（键名/类型/行号是否合法）：evidence 对不上原文属于「不可核验」
    而非「结构错」，走 ``_evidence_repair_reason`` / ``_resolve_unverifiable_evidence``
    的证据通道，不再借这条路重试整份审读（专家裁决 2026-10：证据问题不该烧掉
    格式纠正预算）。
    """
    issues = raw.get("issues")
    if not isinstance(issues, list):
        return "issues 须为数组"
    for idx, item in enumerate(issues):
        if not isinstance(item, dict):
            return f"issues[{idx}] 须为对象"
        kind = str(item.get("kind") or "").strip()
        if not kind:
            return f"issues[{idx}].kind 无效"
        if kind not in REVIEW_KINDS:
            return f"issues[{idx}].kind 未识别"
        nos = _normalize_issue_line_numbers(item.get("lines"))
        if nos is None:
            return f"issues[{idx}].lines 无效"
        for n in nos:
            if n < 1 or n > line_count:
                return f"issues[{idx}].lines 越界"
        desc = item.get("desc")
        if not isinstance(desc, str) or not str(desc).strip():
            return f"issues[{idx}].desc 无效"
        missing_beat = _normalize_missing_beat(item.get("missing_beat"))
        missing_relation = _normalize_missing_relation(item.get("missing_relation"))
        if kind == "缺前提":
            if missing_beat is None and missing_relation is None:
                return f"issues[{idx}] 缺少有效 missing_beat/missing_relation"
        elif "missing_beat" in item and missing_beat is None:
            # missing_beat 只服务于「缺前提」。其他类型偶发携带坏的可选字段时，
            # 不应让整份终检 JSON 作废；parse_review_issues 会自然丢掉它。
            pass
        if "missing_relation" in item and missing_relation is None:
            return f"issues[{idx}].missing_relation 无效"
    humor = raw.get("humor")
    if humor is not None and not isinstance(humor, dict):
        return "humor 须为对象或省略"
    return None


def _validate_export_review_evidence_shape(
    raw: dict[str, Any],
    *,
    line_count: int,
) -> str | None:
    """evidence **自身形状**非法时返回说明，否则 None（与「引文对不上原文」无关）。

    只查：非数组、line 非整数/越界/不在该条 lines 内、quote 非字符串或短于 2 字。
    引文是否为该行原文的连续子串需要原文，属另一条通道，不在这里判。
    """
    issues = raw.get("issues")
    if not isinstance(issues, list):
        return None
    for idx, item in enumerate(issues):
        if not isinstance(item, dict):
            continue
        nos = _normalize_issue_line_numbers(item.get("lines"))
        if nos is None:
            continue
        if item.get("evidence") is None:
            continue
        if (
            # 形状校验只查「行号存在且合法」：错位/重复这类问题天然要引
            # 「问题句 + 对照句」，把 evidence 限制在 issue.lines 内，
            # 整条证据会被判形状非法直接丢掉（#138 实测：跨句对照永远传不进来）。
            # 覆盖性（issue.lines 是否都被引到）由 _issue_has_line_evidence 判。
            _parse_issue_evidence_entries(
                item.get("evidence"),
                allowed_lines=frozenset(range(1, line_count + 1)),
                line_count=line_count,
            )
            is None
        ):
            return f"issues[{idx}].evidence 无效"
    return None


def _n_type_token_premise_exempt(
    issue: dict[str, Any],
    story: dict,
) -> bool:
    """N 类「怪词/补词」不算缺前提（机制本身要求突然出现）。

    N 的机制是：孩子**突然**蹦出一个自造词 → 家长愣住追问 → 孩子再解释，
    以及答完再「淡定补一句」更离谱的词。这两处按常识判必然被判
    「前文没有交代 / 答非所问」，但它们正是机制（#87 实测：这类判词
    长期霸占终检第一名，导致合格稿永远过不了）。

    豁免范围严格限定：
      - 只对 N 类；
      - 只对 kind ∈ {缺前提, 引用无据, 语病, 接不上}；
      - 被点名的句子必须**确实指向**契约声明的怪词，或是**孩子**说出的
        极短独立补词（「苹果。」这类），或与之相邻的延续拍；
      - 描述里若指控的是「凭空多出人物/道具/旧事/身份」，一律不豁免。
    """
    kind = str(issue.get("kind") or "")
    if kind not in {"缺前提", "引用无据", "语病", "接不上"}:
        return False
    if str(story.get("story_type") or "").strip().upper() != "N":
        return False
    rows = [r for r in _dialogue(story) if isinstance(r, dict)]
    lines = [str(r.get("line") or "") for r in rows if str(r.get("line") or "").strip()]
    if not lines:
        return False
    nos = _normalize_issue_line_numbers(issue.get("lines"))
    if not nos:
        return False

    from app.services.gold_story.gold_chat.validate import _n_declared_word_token

    # 契约链可能在 gold_beat_chain，也可能在 beat_chain（终检传的是后者）。
    # 只认前者会让豁免在真实调用路径上**永远不生效**（#87 实测）。
    chain: list[Any] = []
    for _key in ("gold_beat_chain", "beat_chain"):
        _c = story.get(_key)
        if isinstance(_c, list) and _c:
            chain = _c
            break
    tokens: set[str] = set()
    for entry in chain:
        if not isinstance(entry, dict):
            continue
        tok = _n_declared_word_token(str(entry.get("intent") or ""))
        if tok:
            tokens.add(tok.lower())
    if not tokens:
        return False

    # 补词位置：**孩子**说的、去掉标点 ≤4 字的独立短句（「苹果。」）。
    # 必须排除家长句，否则「哪个好人。」这种短问句会被误当补词。
    parent_speakers = {"妈妈", "爸爸"}
    addon_idxs: set[int] = set()
    for k, row in enumerate(rows):
        line = str(row.get("line") or "")
        if not line.strip():
            continue
        if str(row.get("speaker") or "").strip() in parent_speakers:
            continue
        bare = re.sub(r"[^\u4e00-\u9fffA-Za-z]", "", line)
        if 0 < len(bare) <= 4 and line.strip().endswith(("。", "！", "…")):
            addon_idxs.add(k)

    hit_tokens = False
    for n in nos:
        idx = n - 1
        if 0 <= idx < len(lines) and any(
            tok in lines[idx].lower() for tok in tokens
        ):
            hit_tokens = True
            break

    # 补词及其延续拍：被点名的这一段（含紧邻其外一句）里有补词即算
    hit_addon = False
    lo = max(0, min(nos) - 2)
    hi = min(len(rows) - 1, max(nos))
    if any(j in addon_idxs for j in range(lo, hi + 1)):
        hit_addon = True

    if not hit_tokens and not hit_addon:
        return False

    desc = str(issue.get("desc") or "")
    # 只排除「凭空多出人物/道具/旧事/身份」这类真缺前提。
    # 不能用「关系」二字做排除——审读会把机制本身的因果关系写成
    # 「缺失关系：缺 X → Y」，一撞就整条豁免失效（#87 实测）。
    if any(k in desc for k in ("人物", "道具", "旧事", "身份", "身份关系")):
        return False
    if kind == "语病":
        token_focus = any(
            k in desc
            for k in (
                "这个词", "这词", "怪词", "自造",
                "没有任何可理解的关联", "到底指什么", "不知道这词",
            )
        )
        if not token_focus and not hit_addon:
            return False
    if kind == "接不上" and not hit_addon:
        return False
    return True



# 「观感类」硬伤：审读凭语感就能报，但机器必须能指着具体文字复现，
# 否则同一句稿子这次判「答非所问」、下次判「能接上」（#138 实测）。
_QUALITY_ONLY_BLOCKING_KINDS: frozenset[str] = frozenset({
    "重复",
    "接不上",
})

# 逐字重复到这个长度才算「同一件事换词说两遍」里的真复述。
_REPEAT_VERBATIM_MIN = 5


def _longest_common_run(a: str, b: str) -> int:
    """两句之间最长的逐字公共子串长度（短句，O(n*m) 足够）。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0] * (len(b) + 1)
        for j, bch in enumerate(b, 1):
            if ch == bch:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


_CONTENT_STOP_CHARS = frozenset(
    "的了是我你她他它们不也就还又在有吗呢吧啊么什这那个一上下里说"
)


def _shared_bigrams(a: str, b: str) -> int:
    """两句共有的双字片段数（去掉标点与纯语气词）。"""
    def grams(text: str) -> set[str]:
        t = re.sub(r"[\s，。！？、；：…—\"'“”‘’（）()《》〈〉【】]+", "", text)
        # 只数实词：「不是/妈妈」这类虚词/称呼几乎任何两句都共有，
        # 拿它们当「接上了」的依据，会把真正的跑题判成观感问题。
        return {
            t[i : i + 2]
            for i in range(len(t) - 1)
            if not (set(t[i : i + 2]) & _CONTENT_STOP_CHARS)
        }

    return len(grams(a) & grams(b))


def _issue_is_hard_defect(issue: dict[str, Any], rows: list[dict[str, Any]]) -> bool:
    """这条「观感类」问题是不是真硬伤：只有能指认具体文字时才算。

    重复——两句之间存在 ≥5 字逐字重复；
    接不上——回句与上一句**一个双字词都不共享**（完全换了话题）；
    无效插话——纯修辞评价，永不硬拦。
    """
    kind = str(issue.get("kind") or "")
    if kind not in _QUALITY_ONLY_BLOCKING_KINDS:
        return True
    nums = [int(n) for n in (issue.get("lines") or []) if isinstance(n, int)]
    nums = [n for n in nums if 1 <= n <= len(rows)]
    if not nums:
        return False
    texts = [str(rows[n - 1].get("line") or "") for n in nums]
    if kind == "重复":
        if len(texts) < 2:
            return False
        return _longest_common_run(texts[0], texts[-1]) >= _REPEAT_VERBATIM_MIN
    if kind == "接不上":
        # 引了两行时按「问句 vs 回句」判；只引一行时退回看它的上一句。
        if len(texts) >= 2:
            return _shared_bigrams(texts[0], texts[-1]) == 0
        first = nums[0]
        prev = str(rows[first - 2].get("line") or "") if first >= 2 else ""
        if not prev:
            return False
        return _shared_bigrams(prev, texts[0]) == 0
    return True


def partition_llm_export_blocking_issues(
    issues: list[dict[str, Any]],
    story: dict,
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """导出硬拦：证据有效 vs 报了硬伤但 evidence 无效。"""
    rows = _dialogue(story)
    valid: list[dict[str, Any]] = []
    invalid_evidence: list[dict[str, Any]] = []
    for it in issues:
        kind = str(it.get("kind") or "")
        if kind not in _LLM_EXPORT_BLOCKING_KINDS:
            continue
        # N 类怪词突现属于机制，不算缺前提（只在词槽句上豁免）
        if _n_type_token_premise_exempt(it, story):
            continue
        if not _issue_is_hard_defect(it, rows):
            # 观感类且指不出具体文字：不是「证据写错」，也不该拦导出。
            # 之前塞进 invalid_evidence，终检会把它当「审核证据无效」整稿作废，
            # 等于一条核验不上的观感意见就能废掉一稿。
            continue
        if _issue_has_blocking_evidence(it, rows, beat_chain=beat_chain):
            valid.append(it)
        else:
            invalid_evidence.append(it)
    return valid, invalid_evidence


def filter_llm_export_blocking_issues(
    issues: list[dict[str, Any]],
    story: dict,
    *,
    beat_chain: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """LLM 叙事/连续性硬伤须 evidence 有效才拦导出；纯“书面”风格不硬拦。"""
    valid, _ = partition_llm_export_blocking_issues(
        issues,
        story,
        beat_chain=beat_chain,
    )
    return valid


def _desc_keywords(desc: str) -> list[str]:
    """从 issue.desc 抽中文片段（2..N 字 n-gram，去黑名单），供弱核验定位用。

    审读的 desc 常写整句判断（「这两句都在说抢车这件事」），整句匹配原文必然失配，
    故切成短片段：只要有一个片段落在限定行内，就说明描述方向可落地。
    """
    out: list[str] = []
    for run in _RE_DESC_KEYWORD.findall(str(desc or "")):
        for size in range(2, min(len(run), _DESC_KEYWORD_MAX_CHARS) + 1):
            for start in range(0, len(run) - size + 1):
                word = run[start : start + size]
                if word in _DESC_KEYWORDS_IGNORED:
                    continue
                if word not in out:
                    out.append(word)
    return out


def _weak_verify_desc_hits_lines(
    issue: dict[str, Any],
    rows: list[dict[str, Any]],
) -> bool:
    """弱核验：desc 里的中文片段是否出现在 issue.lines 指定的行里。

    审读引文（evidence）写错时，desc 指的方向可能仍是真的。desc 按中文连续段
    切成 ≥2 字的 n-gram（去掉「重复/问题」这类空词），只要有一个片段能在限定行
    内落地，就认为弱核验通过；一个都对不上则按疑似幻觉处理，不降级。
    """
    nos = _normalize_issue_line_numbers(issue.get("lines"))
    if not nos:
        return False
    keywords = _desc_keywords(str(issue.get("desc") or ""))
    if not keywords:
        return False
    texts: list[str] = []
    for n in nos:
        idx = n - 1
        if 0 <= idx < len(rows):
            texts.append(str(rows[idx].get("line") or ""))
    if not texts:
        return False
    joined = "".join(texts)
    return any(word in joined for word in keywords)


def partition_export_blocking_for_acceptance(
    issues: list[dict[str, Any]],
    story: dict,
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """终检阻断三分：(证据可核验, 可降级, 不可降级)。

    单一事实源（专家裁决 2026-10）：降级判定只在这里做一次；审读出口与终检
    出口都只消费本函数结果，不再各自二次裁决（同一份审读两个口径是此前的 bug）。
    """
    rows = _dialogue(story)
    valid: list[dict[str, Any]] = []
    downgradable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for it in issues:
        kind = str(it.get("kind") or "")
        if kind not in _LLM_EXPORT_BLOCKING_KINDS:
            continue
        if _issue_has_blocking_evidence(it, rows, beat_chain=beat_chain):
            valid.append(it)
            continue
        if kind in _NON_DOWNGRADABLE_EXPORT_BLOCKING_KINDS:
            blocked.append(it)
            continue
        if not _weak_verify_desc_hits_lines(it, rows):
            blocked.append(it)
            continue
        downgradable.append(it)
    total_blocking = len(valid) + len(downgradable) + len(blocked)
    # 上限：≤2 条，且不超过全部阻断条目的 1/3（向上取整，保证只报 1 条时允许降级）。
    cap = min(
        EXPORT_DOWNGRADE_MAX_ITEMS,
        (total_blocking + 2) // 3 if total_blocking > 0 else 0,
    )
    if len(downgradable) > cap:
        blocked.extend(downgradable[cap:])
        downgradable = downgradable[:cap]
    return valid, downgradable, blocked


def format_downgraded_issue_record(
    issue: dict[str, Any],
    *,
    reason: str = "invalid_evidence",
) -> dict[str, Any]:
    """降级条目留档：人工抽检要能看到原始 issue 与降级原因。

    ``reason``：``invalid_evidence``（证据核验不过、弱核验通过）或
    ``source_verbatim``（引文是作者原句，机器不该判它语病）。
    """
    out: dict[str, Any] = {
        "kind": str(issue.get("kind") or ""),
        "lines": issue.get("lines"),
        "desc": str(issue.get("desc") or ""),
        "downgrade_reason": reason,
        "weak_verified": True,
    }
    evidence = issue.get("evidence")
    if evidence is not None:
        out["invalid_evidence"] = evidence
    return out


class ExportSemanticReviewResult:
    """gold_chat 导出前语义审读结果。

    ``downgraded``：evidence 不可核验但弱核验通过的观感类条目（已从 issues
    剔除）。这些条目不再拦导出，但必须随导出稿留档供人工抽检。
    """

    __slots__ = ("completed", "issues", "humor", "error", "downgraded")

    def __init__(
        self,
        *,
        completed: bool,
        issues: list[dict[str, Any]] | None = None,
        humor: dict[str, Any] | None = None,
        error: str | None = None,
        downgraded: list[dict[str, Any]] | None = None,
    ) -> None:
        self.completed = completed
        self.issues = issues or []
        self.humor = humor
        self.error = error
        self.downgraded = downgraded or []


def _format_beat_chain_for_review(beat_chain: list[Any] | None) -> str:
    if not isinstance(beat_chain, list) or not beat_chain:
        return ""
    lines: list[str] = ["scene_contract.beat_chain（终检须对照，不可只读 setting）："]
    for i, beat in enumerate(beat_chain, 1):
        if not isinstance(beat, dict):
            continue
        sp = str(beat.get("speaker") or "").strip()
        intent = str(beat.get("intent") or "").strip()
        if intent:
            lines.append(f"{i}. {sp or '?'}：{intent}")
    return "\n".join(lines) if len(lines) > 1 else ""


def _evidence_repair_reason(
    raw: dict[str, Any],
    story: dict[str, Any],
    *,
    line_count: int,
    beat_chain: list[Any] | None = None,
) -> str:
    """审读 JSON 里证据不可核验时返回摘要，全部可核验时返回空串。

    两条子通道共用同一次定向修复机会：

    - evidence 自身形状不合规（行号非整数/越界/不在 lines 内、引文短于 2 字）；
    - 形状合规但引文对不上原文（含弱核验不通过、高风险类）。
    """
    shape_reason = _validate_export_review_evidence_shape(
        raw,
        line_count=line_count,
    )
    if shape_reason:
        return shape_reason
    parsed_issues = parse_review_issues(raw, line_count=line_count, for_export=True)
    _valid_blocking, downgradable, blocked = partition_export_blocking_for_acceptance(
        parsed_issues,
        story,
        beat_chain=beat_chain,
    )
    problem = [*blocked, *downgradable]
    if not problem:
        return ""
    return "阻断问题 evidence 与原文不一致：" + "；".join(
        format_export_blocking_issue_summary(it) for it in problem[:3]
    )


def _resolve_unverifiable_evidence(
    raw: dict[str, Any],
    story: dict[str, Any],
    *,
    line_count: int,
    beat_chain: list[Any] | None = None,
) -> ExportSemanticReviewResult:
    """证据不可核验时的**唯一**出口：降级留档，或对高风险条目判未完成。

    - 形状不合规的 evidence：整条剔除（``drop_unverifiable_evidence_issues``）；
    - 形状合规但引文对不上：只有观感类且弱核验通过、数量不超限才降级；
    - 高风险类、弱核验不过、超限：返回未完成，由终检拒绝导出。

    专家裁决（2026-10）：证据写错只说明该条不可机器核验，不等于稿子语义失败；
    但也不能静默放过，降级条目必须随导出稿留档供人工抽检。
    """
    cleaned, dropped_shape = drop_unverifiable_evidence_issues(
        raw,
        line_count=line_count,
    )
    parsed_issues = parse_review_issues(cleaned, line_count=line_count, for_export=True)
    _valid_blocking, downgradable, blocked = partition_export_blocking_for_acceptance(
        parsed_issues,
        story,
        beat_chain=beat_chain,
    )
    if blocked:
        return ExportSemanticReviewResult(
            completed=False,
            error="审核证据无效（"
            + "；".join(
                format_export_blocking_issue_summary(it) for it in blocked[:5]
            )
            + "）",
        )
    dropped_ids = {id(it) for it in downgradable}
    kept = [it for it in parsed_issues if id(it) not in dropped_ids]
    downgraded = [
        format_downgraded_issue_record(it)
        for it in (*dropped_shape, *downgradable)
        if str(it.get("kind") or "") in _LLM_EXPORT_BLOCKING_KINDS
    ]
    if downgraded:
        logger.warning(
            "[GOLD_CHAT] review downgraded %s unverifiable issue(s) "
            "to manual spotcheck: %s",
            len(downgraded),
            "；".join(f"第{d.get('lines')}句·{d.get('kind')}" for d in downgraded[:3]),
        )
    return ExportSemanticReviewResult(
        completed=True,
        issues=kept,
        humor=parse_humor(cleaned),
        downgraded=downgraded,
    )


def _validate_source_audit(raw: dict[str, Any], story: dict[str, Any]) -> str:
    """来源计划逐行审读不可缺项；引文必须来自实际送审行。"""
    if (story.get("source_link_review") and story.get("story_type") == "F"
            and not has_complete_source_structure(story)):
        from app.services.daily_story.story_types.f.validate import source_f_audit_error

        error = source_f_audit_error(story, raw.get("f_structure_audit"))
        if error:
            return error
    if (story.get("source_link_review") and story.get("story_type") == "G"
            and "gold_g_source_structure" in story and story.get("closing_mode") != "authority_punchline"
            and not has_complete_source_structure(story)):
        from app.services.daily_story.story_types.g.validate import source_g_audit_error, resolve_source_g_evidence

        raw["g_structure_audit"] = resolve_source_g_evidence(story, raw.get("g_structure_audit"))
        error = source_g_audit_error(story, raw.get("g_structure_audit"))
        if error:
            return error
    plan = story.get("gold_source_line_plan")
    if not isinstance(plan, list) or not plan:
        return ""
    rows = story.get("dialogue") or []
    audit = raw.get("source_audit")
    if not isinstance(audit, list) or len(audit) != len(plan):
        return "source_audit 须按来源计划逐行给出判定，不能缺项"
    if len(rows) != len(plan):
        return "成稿行数与锁定来源计划不一致"
    for expected, item in zip(plan, audit):
        no = expected.get("line")
        if (not isinstance(item, dict) or type(item.get("line")) is not int
                or item.get("line") != no
                or ("role" in item and item["role"] != expected.get("role"))
                or ("source_seed_ids" in item and (
                    not isinstance(item["source_seed_ids"], list)
                    or any(type(ref) is not int for ref in item["source_seed_ids"])
                    or item["source_seed_ids"] != expected.get("source_seed_ids")))):
            keys = ("line", "role", "source_seed_ids")
            return ("source_audit 行号、角色类型、素材编号须与来源计划逐项一致；"
                    f"第{no}行期望{json.dumps({k: expected.get(k) for k in keys}, ensure_ascii=False)}，"
                    f"实际{json.dumps({k: item.get(k) for k in keys} if isinstance(item, dict) else item, ensure_ascii=False)}")
        if type(no) is not int or not 1 <= no <= len(rows):
            return "来源计划行号越界"
        line = str(rows[no - 1].get("line") or "")
        quote = str(item.get("quote") or "")
        if len(quote) < 2 or quote not in line or not str(item.get("reason") or "").strip():
            return f"source_audit 第{no}行缺少可核验原句引文或判定依据"
        if type(item.get("pass")) is not bool:
            return f"source_audit 第{no}行缺少布尔判定 pass"
        if str(rows[no - 1].get("speaker") or "") != expected.get("speaker"):
            return f"第{no}行说话人偏离锁定素材计划"
    # The plan owns role/source IDs. A line's verdict and actual quote stay
    # model-owned; optional legacy echoes must still match when supplied.
    for expected, item in zip(plan, audit):
        item["role"] = expected.get("role")
        item["source_seed_ids"] = list(expected.get("source_seed_ids") or [])
    pairs = _source_repeat_pairs(story)
    if pairs:
        repeated = raw.get("source_repeat_audit")
        if not isinstance(repeated, list) or len(repeated) != len(pairs):
            return "source_repeat_audit须逐对独立判断来源复述的功能，不能缺项"
        for pair, item in zip(pairs, repeated):
            if (not isinstance(item, dict) or item.get("lines") != pair
                    or type(item.get("pass")) is not bool or not str(item.get("reason") or "").strip()):
                return "来源复述审核缺少对应行号、布尔判定或上下文功能依据"
            quotes = item.get("quotes")
            if not isinstance(quotes, list) or len(quotes) != 2:
                return "来源复述审核须引用两行实际台词"
            if any(not isinstance(q, str) or len(q) < 2 or q not in str(rows[no - 1].get("line") or "")
                   for no, q in zip(pair, quotes)):
                return "来源复述审核引文与对应行不匹配"
    declared = story.get("gold_n_expression_contract")
    if declared:
        from app.services.daily_story.story_types.n.validate import source_rhetorical_contract
        if declared != source_rhetorical_contract(plan):
            return "N表达契约与只读来源单元不一致"
        n_audit = raw.get("n_structure_audit")
        aspects = ("challenge", "followup", "reason", "closing")
        if not isinstance(n_audit, list) or len(n_audit) != len(aspects):
            return "n_structure_audit 须完整核验设问、追问、自洽、愣住四项"
        for aspect, item in zip(aspects, n_audit):
            no = declared[f"{aspect}_line"]
            if (not isinstance(item, dict) or item.get("aspect") != aspect
                    or type(item.get("line")) is not int or item.get("line") != no
                    or type(item.get("pass")) is not bool):
                return "n_structure_audit 须按声明的四项顺序和行号给出布尔判定"
            quote = str(item.get("quote") or "")
            if len(quote) < 2 or quote not in str(rows[no - 1].get("line") or "") or not item.get("reason"):
                return "n_structure_audit 缺少可核验引文或结构语义依据"
    return ""


def _source_audit_failures(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """明确不合格是内容修稿，不是审核接口失败；此类问题禁止豁免。"""
    failures = [{"kind": "接不上", "lines": [item["line"]], "desc": item["reason"],
             "evidence": [{"line": item["line"], "quote": item["quote"]}],
             "source_audit_failed": True}
            for item in [*raw.get("source_audit", []), *raw.get("n_structure_audit", []), *raw.get("f_structure_audit", []), *raw.get("g_structure_audit", [])]
            if item.get("pass") is False]
    failures.extend({"kind": "重复", "lines": item["lines"], "desc": item["reason"],
                     "evidence": [{"line": no, "quote": q} for no, q in zip(item["lines"], item["quotes"])],
                     "source_audit_failed": True}
                    for item in raw.get("source_repeat_audit", []) if item.get("pass") is False)
    return failures


def run_export_semantic_review(
    theme: str,
    story: dict[str, Any],
    *,
    beat_chain: list[Any] | None = None,
) -> ExportSemanticReviewResult:
    """审读格式无效时纠正再试；调用异常直接返回未完成。

    两条通道相互独立：

    - **JSON 形状**：预算 ``EXPORT_REVIEW_MAX_CALLS``（首发 + 最多 ``-1`` 次格式
      纠正）。实测模型偶发连报两次形状漂移（缺 issues / 换键名），故留两次纠正。
    - **证据**：整篇审读只给一次 evidence-only 修复（不占格式纠正预算），仍不可
      核验则走 ``_resolve_unverifiable_evidence`` 单一出口降级留档，不再因引文
      写错判整稿失败。
    """
    # 正文与锁定计划不一致是输入错误，LLM 无法通过修改审核 JSON 纠正。
    plan = story.get("gold_source_line_plan")
    if isinstance(plan, list) and plan:
        rows = story.get("dialogue") or []
        if len(rows) != len(plan):
            return ExportSemanticReviewResult(completed=False, error="审读输入无效：成稿行数与锁定来源计划不一致")
        for no, (expected, actual) in enumerate(zip(plan, rows), 1):
            if (not isinstance(expected, dict) or not isinstance(actual, dict)
                    or expected.get("line") != no
                    or expected.get("speaker") != actual.get("speaker")):
                return ExportSemanticReviewResult(
                    completed=False, error=f"审读输入无效：第{no}行说话人或行号偏离锁定素材计划",
                )

    from app.services.llm import llm_mgr

    from app.services.llm.llm_mgr import llm_deadline

    client = llm_mgr._get_client()
    chat_json_raw = getattr(client, "_chat_json", None)
    if not callable(chat_json_raw):
        return ExportSemanticReviewResult(
            completed=False,
            error="LLM 客户端不可用",
        )
    chat_json: Callable[..., tuple[dict[str, Any], str | None]] = cast(
        Callable[..., tuple[dict[str, Any], str | None]],
        chat_json_raw,
    )
    system, user = build_review_prompts(
        theme,
        story,
        beat_chain=beat_chain,
    )
    n_lines = len(story.get("dialogue") or [])
    review_user = user
    max_calls = EXPORT_REVIEW_MAX_CALLS
    evidence_fix_used = False
    for attempt in range(max_calls):
        try:
            from time import monotonic
            outer_deadline = llm_deadline.get()
            call_deadline = monotonic() + 60.0
            token = llm_deadline.set(min(outer_deadline, call_deadline) if outer_deadline else call_deadline)
            try:
                raw, _ = chat_json(
                    system,
                    review_user,
                    thinking_enabled=False,
                    temperature=0.0,
                )
            finally:
                llm_deadline.reset(token)
        except Exception as exc:
            err = str(exc) or "LLM 调用失败"
            # _chat_json 内部已经对坏 JSON 做过一次格式重试；若两次都只是
            # JSON 语法失败，export reviewer 再给同一稿件一次完整审核机会。
            # 网络/超时等调用异常仍直接失败，绝不把格式失败当审核通过。
            if (
                attempt == 0
                and isinstance(exc, ValueError)
                and "invalid JSON" in err
            ):
                shape_err = f"审读 JSON 解析失败：{err}"
                raw = {}
                logger.warning(
                    "[GOLD_CHAT] export semantic review JSON parse retry 1/1: %s",
                    err,
                )
            else:
                logger.warning("[GOLD_CHAT] export semantic review call failed: %s", exc)
                return ExportSemanticReviewResult(
                    completed=False,
                    error=err,
                )
        else:
            raw = normalize_review_raw_shape(raw)
            alias = str(raw.get("_shape_alias") or "") if isinstance(raw, dict) else ""
            if alias:
                logger.warning(
                    "[GOLD_CHAT] review shape normalized alias=%s", alias
                )
            if not isinstance(raw, dict) or "issues" not in raw:
                keys = sorted(raw.keys())[:12] if isinstance(raw, dict) else []
                logger.warning(
                    "[GOLD_CHAT] review JSON missing issues; keys=%s", keys
                )
                shape_err = (
                    "审读 JSON 缺 issues 字段"
                    + (f"（实际键：{'/'.join(keys)}）" if keys else "（返回非对象）")
                )
            else:
                shape_err = _validate_export_review_raw(raw, line_count=n_lines)
                if not shape_err:
                    shape_err = _validate_source_audit(raw, story)
                    if not shape_err and (story.get("gold_source_line_plan") or (
                            story.get("source_link_review") and story.get("story_type") in {"F", "G"})):
                        source_failures = _source_audit_failures(raw)
                        if source_failures:
                            return ExportSemanticReviewResult(completed=True, issues=source_failures, humor=parse_humor(raw))
        evidence_err = ""
        if not shape_err:
            evidence_err = _evidence_repair_reason(
                raw,
                story,
                line_count=n_lines,
                beat_chain=beat_chain,
            )
        if not shape_err and not evidence_err:
            return ExportSemanticReviewResult(
                completed=True,
                issues=parse_review_issues(raw, line_count=n_lines, for_export=True),
                humor=parse_humor(raw),
            )
        if shape_err:
            if attempt >= max_calls - 1:
                return ExportSemanticReviewResult(
                    completed=False,
                    error=f"审读 JSON 格式无效：{shape_err}",
                )
            logger.warning(
                "[GOLD_CHAT] review format correction %s/%s: %s",
                attempt + 1,
                max_calls - 1,
                shape_err,
            )
            review_user = (
                user
                + f"\n【审核格式纠正 {attempt + 1}/{max_calls - 1}】\n"
                + f"上一份审核未通过格式校验：{shape_err}\n"
                + "稿件未改变。请纠正审核 JSON，保持审核标准，勿为通过校验删除问题。"
                + '**顶层必须是对象且必须带 issues 数组**；没问题就是 `{"issues": []}`，'
                + "不要省略 issues，也不要用 problems/findings/results 等别的键名或只返回数组。"
                + "每个 issue 须有 kind/lines/desc；"
                + "kind=缺前提 时必须说明 missing_relation；若对应 beat_chain 缺拍，再输出 missing_beat 对象"
                + '{"beat":1,"intent":"对应 beat_chain 的 intent 原文"}，'
                + "beat 必须是 beat_chain 的 1-based JSON 整数，不能是字符串、小数或 null；"
                + "其他 kind 不要输出 missing_beat；missing_relation 必须是简短字符串。"
                + "若有来源分句计划，须同时给完整 source_audit，不能以 issues=[] 代替逐行素材审核。"
                + "输出完整审核 JSON，不要改写稿件。\n上一份审核：\n"
                + json.dumps(
                    {k: v for k, v in raw.items() if not str(k).startswith("_")},
                    ensure_ascii=False,
                )
            )
            continue
        # 证据通道：与 JSON 形状纠正分开，整篇审读只给一次 evidence-only 修复，
        # 且不占格式纠正预算（专家裁决 2026-10：证据问题不该烧掉格式纠正预算）。
        if not evidence_fix_used and attempt < max_calls - 1:
            evidence_fix_used = True
            logger.warning(
                "[GOLD_CHAT] review evidence repair 1/1: %s",
                evidence_err,
            )
            review_user = (
                user
                + "\n【审核证据纠正 1/1】\n"
                + f"上一份审核的 evidence 无法核验：{evidence_err}\n"
                + "稿件未改变，问题判断本身也不必改。请只纠正 evidence："
                + "line 必须是该 issue.lines 内的 JSON 整数，"
                + "quote 必须从该行原文原样摘录至少两个字。"
                + "若确实无法从原文摘出引文，就删除该条问题，"
                + "不要编造引文，也不要为了通过校验而保留。"
                + "其他条目原样保留，输出完整审核 JSON，不要改写稿件。\n上一份审核：\n"
                + json.dumps(
                    {k: v for k, v in raw.items() if not str(k).startswith("_")},
                    ensure_ascii=False,
                )
            )
            continue
        return _resolve_unverifiable_evidence(
            raw,
            story,
            line_count=n_lines,
            beat_chain=beat_chain,
        )
    return ExportSemanticReviewResult(completed=False, error="审核格式纠正未完成")



def collect_wording_issues(
    story: dict,
    *,
    type_code: str | None = None,
) -> list[dict[str, Any]]:
    """规则扫疑似成人书面措辞，交给独立润色环节处理。"""
    rows = _dialogue(story)
    lines = [str(r.get("line") or "").strip() for r in rows]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    out: list[dict[str, Any]] = list(collect_sibling_address_issues(story))
    for i, row in enumerate(rows, 1):
        line = str(row.get("line") or "").strip()
        if not line:
            continue
        # 妈妈句未点名主题物（节拍表主题物随稿携带）——定向喂润色重写
        theme_object = str((story.get("_beats_theme_object") or "")).strip()
        if theme_object:
            for j, row in enumerate(rows, 1):
                sp = str(row.get("speaker") or "").strip()
                ln = str(row.get("line") or "").strip()
                if (
                    sp == "妈妈"
                    and re.search(r"站好|过来|罚|今晚|别想|拿的什么", ln)
                    and theme_object not in ln
                ):
                    out.append({
                        "lines": [j],
                        "kind": "妈妈物证",
                        "desc": f"妈妈句未点名主题物：{ln}",
                        "fix": (
                            f"妈妈句须点名主题物「{theme_object}」"
                            "（可带碎渣/满地等主证据），勿只写笼统的满地狼藉；"
                            "短惩罚令与说话人不变"
                        ),
                    })
                    break
        # 开场片头与末段原话闭环是结构设计行，润色跳过，避免拆掉收束。
        if _on_design_line(i, lines, n, open_len):
            continue
        if (
            (type_code or "").upper()[:1] == "E"
            and open_len
            and i == open_len + 1
            and re.search(r"你刚说.{2,20}[，,]", line)
        ):
            out.append({
                "lines": [i],
                "kind": "复读立规",
                "desc": f"正文首句复读开场立规：{line}",
                "fix": "改成当场指物证抓现行，勿「你刚说X，Y呢」；"
                       "引原话留给末段闭环",
            })
            continue
        speaker = str(row.get("speaker") or "").strip()
        if speaker in ("昭昭", "灿灿"):
            meta_issue = narration_meta_issue(line, line_no=i)
            if meta_issue:
                out.append(meta_issue)
                continue
            pad_issue = pad_stack_issue_for_line(line, i)
            if pad_issue:
                out.append(pad_issue)
                continue
        if speaker in ("昭昭", "灿灿") and "站住" in line:
            out.append({
                "lines": [i],
                "kind": "塑料",
                "desc": f"孩子对大人喊站住：{line}",
                "fix": "改成还没做完就走，勿像警察喊站住，对妈勿用你硬质问",
            })
            continue
        if (
            (type_code or "").upper()[:1] == "E"
            and speaker in ("昭昭", "灿灿")
            and i <= n - 2
            and _RE_E_YOU_TO_MOM.search(line)
            and not (
                _RE_KID_YOU_TO_SIB.search(line)
                and not _RE_E_YOU_TO_MOM.search(
                    _RE_KID_YOU_TO_SIB.sub("", line),
                )
            )
        ):
            out.append({
                "lines": [i],
                "kind": "对妈硬质问",
                "desc": f"孩子对妈用你硬质问：{line}",
                "fix": "去掉对妈的「你」，改成刚才/手上/自己说；"
                       "灿灿对弟弟的你保留",
            })
            continue
        if (
            (type_code or "").upper()[:1] == "A"
            and speaker == "灿灿"
            and open_len
            and i == open_len + 1
            and _RE_A_BODY_REHASH.search(line)
        ):
            out.append({
                "lines": [i],
                "kind": "复读开场",
                "desc": f"正文首句复读开场要示范：{line}",
                "fix": "改成手上第一下（下剪/顺着推/压着剪），"
                       "勿再说剪一条给你看/当标准",
            })
            continue
        if (
            (type_code or "").upper()[:1] == "A"
            and speaker == "灿灿"
            and i > open_len
            and (
                _RE_A_NAME_EXCUSE.search(line)
                or _RE_A_NA_NEW_NAME.search(line)
                or _RE_A_SLIP_EXCUSE.search(line)
            )
        ):
            out.append({
                "lines": [i],
                "kind": "起名开脱",
                "desc": f"灿灿给失误起名或另开目的：{line}",
                "fix": "改回「这刀不算」加一个手上动作（转纸、对线、翻面）；"
                       "勿另起手滑/示范/教学",
            })
            continue
        if (
            (type_code or "").upper()[:1] == "E"
            and i <= n - 2
            and _RE_E_SENSE_DRIFT.search(line)
        ):
            out.append({
                "lines": [i],
                "kind": "感官换判据",
                "desc": f"中段另起感官鉴定：{line}",
                "fix": "改回当场没做完的动作，勿用摸/滑/干另立标准；"
                       "灿灿继续假开脱，勿训弟",
            })
            continue
        if (type_code or "").upper()[:1] == "B":
            from app.services.daily_story.story_types.b.validate import (
                RE_BLAME_TURN,
            )

            if RE_BLAME_TURN.search(line):
                core_len = len(_norm(line))
                two_clause = "，" in line or "," in line
                adult_blame = bool(_RE_B_BLAME_ADULT.search(line))
                if (
                    adult_blame
                    or core_len > _B_BLAME_CORE_MAX
                    or (two_clause and core_len > 8)
                ):
                    out.append({
                        "lines": [i],
                        "kind": "甩锅书面",
                        "desc": (
                            f"甩锅句太长或像大人问责，不像小孩抢话：{line}"
                        ),
                        "fix": _b_blame_wording_fix(
                            line,
                            adult_blame=adult_blame,
                        ),
                    })
                    continue
        matched = [pat for pat in _WRITTEN_SIGNAL_RES if pat.search(line)]
        if not matched:
            continue
        out.append({
            "lines": [i],
            "kind": "书面",
            "desc": f"疑似成人书面措辞：{line}",
            "fix": "改成孩子口语，保持原意与信息量",
        })
    return out[:REVIEW_MAX_ISSUES]


def build_review_prompts(
    theme: str,
    story: dict,
    *,
    beat_chain: list[Any] | None = None,
) -> tuple[str, str]:
    """审读提示：读者视角挑硬伤与口语感（书面/绕口/旁白腔）。"""
    from app.services.gold_story.gold_chat.source_structure import source_visual_action_evidence
    visual_actions = source_visual_action_evidence(story)
    premise_context = "前面对白或对应时点已经成立的绑定画面" if visual_actions is not None else "前面对白"
    reading_task = ("你的唯一任务是像观众一样审读带已绑定画面动作的对白成稿，挑出「读着出戏」的硬伤。\n"
                    if visual_actions is not None else
                    "你的唯一任务是像观众一样逐句读这段对白，挑出「读着出戏」的硬伤。\n")
    event_premise_rule = (
        "D 事件前提：后文结果、损坏、分割、输赢、拿到某物等若依赖前文事件，"
        "须先在对白或对应时点已经成立的绑定画面中有依据；"
        if visual_actions is not None else
        "D 事件前提：后文结果、损坏、分割、输赢、拿到某物等若依赖前文事件，须先有文本依据；"
    )
    export_beat_block = ""
    if beat_chain:
        export_beat_block = (
            "\n\n【gold_chat 终检 · beat 契约】\n"
            "除逐句读对白外，须对照 beat_chain 核对：\n"
            f"13 缺前提：回应/解围依赖的触发事件在{premise_context}中未成立"
            "（setting/conflict_core 不算已交代）；"
            "issues 须带 missing_beat（契约 intent/beat），"
            "evidence 只引**现有**依赖句 quote，禁止伪造缺失句引文。\n"
            "14 无效插话：「听我说完/别插嘴/先别吵」类插话后无实质接续，"
            "或插话把同一人本应连贯的解释拆断；"
            "evidence 须含插话句 + 后续（或前句）quote。\n"
            "合理同人连续解释（如先求打再解释 Q 弹）勿报无效插话。\n"
        )
    system = (
        "你是儿童短视频文案的审稿人，不是作者。"
        f"{DAILY_STORY_RELATION_RULE}\n"
        f"{reading_task}"
        "issues只列判定确实成立的问题；已排除的疑点不得放入issues。"
        "每项kind、desc与证据结论须一致，不能标成旁白/错位却在desc解释它是自然交际、不构成错误。\n"
        "判错前先区分客观事实、人物辩解、规则提议和引用，不能混为一层："
        "承认做了某动作、却辩称该动作不算违规，是人物的争议立场，"
        "不能仅因借口不成立就报作者事实矛盾；仍须检查对方是否接住并反驳该借口。"
        "这只适用于对已承认事实的定性、归责或规则解释；"
        "借口新增的客观断言仍要核对，不能借此否认已建立的可见动作或状态。"
        "人物明确改规则、对方接受后又选择回到已出现的原规则，可以是戏中的反转；"
        "问哪条规则作数、回答最开始那条，属于有效问答，不因选择对自己不利就报接不上。"
        "没有回应的新规则却强行判赢、换了权利对象、物件无依据换手、"
        "同一客观动作前后相反且没有改口交代，仍须报硬伤。\n"
        "同一现场、在场人物当前可感知的观察可以首次建立动作或状态，"
        "不要求动作执行者先自述一遍；过去或他处事件、转述不能套用此例外。"
        "对方指出道具移动或状态变化，可以就是该事件的文本依据。"
        "结合问答动机区分自然提醒/惊呼/辩解与连续念舞台指令，"
        "不能仅凭一句描述当前动作或结果就报旁白。\n"
        "先做五项全文关系核对，且只依据稿内可验证信息，不靠题材常识脑补：\n"
        "A 自然对白：角色是在对现场的人说话，而不是念剧情指令、规则说明、舞台动作或作者旁白；"
        "自然立规对白本身允许，判断要结合说话动机、对方回应和冲突现场。\n"
        "B 人物/物件：关键人物、物件、数量、归属、位置或状态发生变化时，前后须有可追踪的建立/转场；"
        "多个物件同时存在完全正常，只有后文依赖了一个未经交代的替换/状态变化才报。\n"
        "C 规则：谁宣布什么规则、按什么判输赢、谁赢、赢了得到什么须前后一致；"
        "允许角色明确提出加赛/改规则，但不能无对白依据地从一种玩法跳到另一种。\n"
        f"{event_premise_rule}"
        "若缺失，kind=缺前提，并写 missing_relation 说明『缺什么关系/事件 → 后文哪句依赖它』。\n"
        "E 重复推进：同一质问组按“质问对象 + 依据/后果 slot”比较；"
        "只有某句与同组任一句在对象、依据、后果、时间或条件上新增 slot 数为 0 才报重复。"
        "每句都引入新的具体依据/后果（如弄脏衣服 vs 不小心、耳朵疼 vs 不想动）算递进，"
        "不要用句数阈值判重复。换词反复同一态度/同一不服且没有新增信息，要报重复；"
        "结尾一次引用前文规则作回旋镖不算重复。\n"
        "只报下面这些类别，别夸、别改写全文；纯风格问题和叙事硬伤必须分开：\n"
        "1 矛盾：前后事实打架"
        "（例：说「锅里一粒米都没有」，后面又说「你把剩饭倒掉了」；"
        "或同一件道具的位置/状态打架：钥匙一会儿还挂在门口钩上，"
        "一会儿又被说成跑掉了；"
        "或物理常识反了：相框/纸/本子是扁平物不会「滚」，只有球/瓶盖才会滚）。\n"
        "2 错位：谁做什么前后对不上"
        "（例：约定「我藏车你藏零食」，下一句却说成「你塞零食我塞车」；"
        "或某人做的事后来被说成另一人做的；"
        "或连锁里把坏结果归到对方动作上——自己挤胶却怪「你手一抖」）。\n"
        "  例外·拆句：本片要求两个孩子都出场，而原稿某些回合只记了一个孩子，"
        "于是同一拍的内容会被拆成「拍主说前半、另一个孩子说后半」。"
        "只要后文按**实际说话的**那个孩子称呼，这不算错位、不算主体被换；"
        "只有内容与拍完全无关、或后文仍硬按契约拍主称呼时才算错。\n"
        "3 示范：大人开口指导孩子去隐瞒或说谎"
        "（例：妈妈说「这事不能让奶奶知道」「别告诉爸爸」）。\n"
        "  注意：大人自己言行不一、被孩子当场抓住双标，是本片的笑点设定，"
        "不算坏示范，别报；孩子之间商量瞒着大人也是设定，别报。\n"
        "4 重复：同一件事换词说两遍以上，或同一个质问/态度反复说而“对象+依据/后果 slot”"
        "没有任何新增；"
        "帮腔开脱用同一个理由说两遍也算；"
        "段4互甩只许一轮（各1句），来回两圈（你还说我→你也怪）也算重复。\n"
        "5 塑料：不像真人会说的话"
        "（例：被当场抓住的人不接话，张口先讲道理教育对方；"
        "或 10 岁孩子嘴硬说「买新的/我明天买/攒钱买」——孩子没有购买力，"
        "要说就「找妈妈要/让妈妈买」，自己出钱买超龄）。\n"
        "6 书面/绕口：措辞偏成人或不够口语，但仍是角色对现场的人自然可说、能听懂的话；"
        "这是风格建议，不是导出硬伤。只有真的影响理解时改报语病/接不上。\n"
        "7 旁白：角色台词实际在念动作、镜头、舞台说明或剧情指令，这是硬伤"
        "（例：昭昭自述「我轻轻推门，客厅门缝还开着」；"
        "或「我一弯腰，头撞到茶几角了」这种「我+动作过程+结果」自述；"
        "或一句念完多步因果「你绊倒了，相框又飞出去，砸到茶几腿」）。"
        "这些句型也须结合语境判定，不能只按动作词拦截；"
        "当场惊呼、提醒、求助、解释原因可以自然提到动作及结果，"
        "只有台词在替镜头复述流程、缺少对现场人的说话动机时才报。"
        "注意：只因句子稍完整、稍书面，不得报旁白。"
        "若前文明确在问过去经历或回忆旧事，角色回应这个提问、讲自己当时做了什么属于对话，"
        "不能仅凭「我+动作过程+结果」判旁白；仍须核对时间、人称、问答与事实来源，"
        "不豁免把当前动作、镜头或舞台指令念出来的句子。\n"
        "8 语病/看不懂：句子读一遍读不懂，结构断裂、指代不清、语义混乱"
        "（例：「你说轻点，我就轻轻推，没使劲，门合不上吗？」——"
        "不知道他在问什么；"
        "或「我够不着，你手短，你去捡」——够不着还让手更短的去捡，逻辑自相矛盾）。"
        "这不是风格问题，是硬伤，必须改。\n"
        "9 引用无据：只有**明确归因**才算引用——句子里出现「你说/你刚说/你明明说过/"
        "你刚才还夸/你之前说」这类把某个说法归到别人身上的话，才要求前文真的出现过"
        "那个说法（例：灿灿只说过「土湿透就行」，昭昭却说「这不就是你之前说的效果」）。"
        "单纯使用一个评价词（眉清目秀、嘴变快、好看、结实）**不算引用**，"
        "不需要前文出现：昭昭说「眉清目秀也压不住吼声」是自己给判断，不报。\n"
        "引用允许截取前文原句中连续、完整表达同一意思的片段，"
        "不要求带上开头的称呼、语气词或刚才重申规则时的引导语；"
        "但不得删掉限制条件而改变原义。对方已改口不抹去他说过的旧话，"
        "以旧话指出改口可以成立；须核对真实出处和这次追问的作用。\n"
        "「你自己说过某要求」归因的是说话行为，不等于声称对方承诺过自己遵守。"
        "要求、承诺、建议、提问、假设和转述须按真实言语行为区分，不得互相替换。"
        "对方曾要求别人这么做，后来自己反着做，引用该要求质疑双标可以成立，"
        "不能仅因对方没有承诺自守就报引用无据；但只适用特定对象/阶段的合理限制"
        "不能偷换成普遍禁令，救急或消除危险也不能被硬扣为违反安全提醒。\n"
        "  例外·现场可见：同一屋里的人都看得见/听得见的东西——表情、眼神、脸色、"
        "手上动作、脚步、谁往谁跟前凑——属于共享的现场上下文，"
        "**不需要前文用台词交代过**。「你刚也瞧见妈妈那眼神」「你别过来」这类，"
        "只要现场成立就不算引用无据、也不算接不上。\n"
        "10 动作误说：把大人的动作说成“说”"
        "（例：灿灿把托盘浇满，昭昭却说「怎么现在又说托盘浇满了」）。\n"
        "11 接不上：回句没接住上一句的话头，答非所问或训错对象"
        "（例：孩子说「你自己没换鞋就进来了」，"
        "大人却回头命令孩子「赶紧脱了放鞋柜上」——孩子并没穿着鞋）。\n"
        "明确认输、撤回过头要求、承认瑕疵后拿同一件事的结果嘴硬，"
        "可以作为对质的收束，不要求每次回应都正面回答或再给新证据；"
        "结果须有前文依据或现场可见，且回应当前质疑，"
        "不能为新造事实、无关话题跳转、重复空转补造动机。\n"
        "  例外·在场者插话：一家人围着桌子，**没被点名的孩子可以主动接话**、"
        "顺着现场话题补一句、甚至替某一方帮腔，这是正常的多人对话，"
        "不要用「没人问她」「谁也没让她说」「帮腔」「硬塞进来」这类理由报接不上或错位；"
        "内容须与当前话题有可追踪的承接；无关跳转、没有话题桥接或把事实归错了人仍须报。\n"
        "12 无效证据：追问方摆出的证据在证明一个没人否认的事，"
        "没打在对方刚说的开脱上"
        "（例：大人已承认没换鞋、只辩称「拿个东西不算」，"
        "孩子却还在花几句证明「这双就是出门的鞋」——该拆的是「不算」）。\n"
        "  故意荒诞的开脱（钥匙会跑、地板长花纹）是笑点设定，"
        "若只是对已承认事实的拟人化辩解、对方也接住该借口，可以成立；"
        "不能据此否认已建立的物件位置、动作或状态。\n"
        "13 其他：上面装不下但确实读着出戏的。\n"
        f"{export_beat_block}"
        "下面几处是本类结构设计，即使看着像重复也别报：\n"
        "- 开场两句是片头定格，与正文开头重合是正常拼接；\n"
        "- 最后一句大人认输软收，倒数第二句孩子引用大人原话闭环。\n"
        "- 逐句加重的递进不算重复：同一处惨状每回换更具体的形态/程度再说"
        "（白印→勒红→鼓包；水漫过根→根泡烂；掉几颗→全洒一地），"
        "是刻意的一级级加码，别报；"
        "同一句执行原话只在全文中段出现 1 次、被收束原样引用 1 次，也不算重复。\n"
        "- A 类「权威翻车·偷吃/管教」：灿灿被抓现行后先赖账、再换借口层层加码"
        "（果汁溅脸→检查样品不算吃→咽下去看不了→检样不算开饭），\n"
        "开脱词前后互相矛盾正是「越描越黑」破功的笑点设定，勿当矛盾/接不上报；\n"
        "只有当开脱直接否认昭昭**已亲眼看到、无法反悔**的现实时才算矛盾。\n"
        "- B 类「结盟翻车」段5双人定格短句（完了/死定了/被发现了/这下完了…）"
        "是标准收束，不算空应答/占行/水词，别报。\n"
        "- I 类「问倒收束」：收束前赢家「还嘴硬？我不说了还不行？」"
        "是收摊试探，末段「哼，看你还嘴硬/一招制敌」是制敌收束；"
        "两句都带「嘴硬」但是递进（先赌气收摊→对方也闭嘴→再制敌），"
        "别当重复报。中段连续追问若每句都新增具体依据/后果/对象（脏衣服→不小心、"
        "耳朵疼→不想动），按递进处理；只有 slot 无新增的换词复述才算重复。\n"
        "- J 类「权威压住」：昭昭反复求放行、灿灿反复「我说了算/不行」"
        "是哀求加码与否决压住，别当重复报；末段灿灿仍占上风、昭昭怂退"
        "是标准收场，勿按 A 式末四拍反噬理解。\n"
        "- K 类「家长看戏」：越劝越凶、互骂来回是升级链，别当重复报；"
        "末段僵持不和好、勿报缺破功；禁止 H 式拉手/不打了当收束。\n"
        "- L 类「退让点破」：成人催让+拒收+点破偏心后勿再开第二轮争夺，"
        "拒收句与点破句递进，别当重复报。\n"
        "- 妈妈短惩罚令（站好/过来/交出来/罚…）单独成句是权威落槌，"
        "不算空应答/占行，别报。\n"
        "除此之外，同一个质问被反复问、同一条规矩被说两遍，都要报。\n"
        "没问题就返回空数组，不要为凑数硬报。\n\n"
        "返回前逐条复核自己的判定：若理由已经说明引用有据、"
        "属于允许的情节或不构成硬伤，就不要把它列入对应硬伤类别的 issues。"
        "不要一边解释没有问题、一边仍要求拦截。\n"
        "按四步走，别跳步：\n"
        "第一步 facts：逐条记下读到的事实——谁答应做什么（分工、约定）、"
        "出现过哪些实物状态（锅空/碗干/袋破/渣在哪）、"
        "每个人做过哪些动作。\n"
        "第二步 chain（对质戏必做）：先写一句「争议点」——"
        "被抓的人**承认了什么、还在辩什么**；"
        "然后从被抓现行那句起**逐句**标注"
        "「第n句 回应第m句的哪个点」。"
        "标注时当场判：某句标不出它回应上一句的什么，就是「接不上」；"
        "孩子摆的证据落在「已承认」一侧而不是争议点上，就是「无效证据」；"
        "开脱句与前面记下的实物状态硬碰（钥匙明明还挂着却说跑了），"
        "就是「矛盾」。\n"
        "第三步 checks：前 11 类**每一类都必须表态**，"
        "写「无」或写清哪几句有问题，不许省略某一类。\n"
        "第四步 issues：把 checks 里判「有」的逐条展开。\n\n"
        "issues 每条须带 evidence 数组，供程序核对原句（勿只在 desc 里写「」概括）：\n"
        "- evidence 元素：{\"line\":行号,\"quote\":\"从对白该行**原样复制**的连续子串，≥2字}；"
        "禁止改写、缩写、拼接两句。\n"
        "- issues.lines 里每一句，evidence 至少覆盖一条（跨句矛盾/接不上须逐句摘录）。\n"
        "- issues.lines **只列真正需要修改的故障行**；用于理解问题的正常上下文行、正确问句/答句不要塞进 lines。"
        "例如只有第11、13句把人物主体说反，就写 lines:[11,13]，不要扩大成[11,12,13,14]；"
        "evidence 只需且必须逐一覆盖 issues.lines。\n"
        "- kind 为矛盾/称谓/错位/重复/书面/引用无据/动作误说/接不上/语病/缺前提/无效插话时 evidence 必填；"
        "quote 须能在该行对白中逐字找到；\n"
        "- kind=缺前提 必须写 missing_relation（简短说明缺失事件/关系及后文依赖）；"
        "若它对应 beat_chain 缺拍，再额外写 missing_beat，且必须严格写成对象"
        '{"beat":1,"intent":"对应 beat_chain 的 intent 原文"}；'
        "beat 是 scene_contract.beat_chain 的 1-based JSON 整数，禁止字符串、小数/null；"
        "intent 直接复制该 beat 的 intent，不要改写；其他 kind 不要输出 missing_beat。\n"
        "重复类仍以本地检测为主，报重复时也请给 evidence 便于人读。\n"
        "缺前提示例见 missing_beat + evidence（勿伪造缺失句 quote）。\n\n"
        "只输出 JSON，**issues 必须放在最前**（facts/chain/checks 是思考过程，可省）：\n"
        '{"issues":[{"lines":[5,6],"kind":"矛盾",'
        '"desc":"第5句说锅里一粒米都没有，第6句又说把剩饭倒掉了",'
        '"evidence":[{"line":5,"quote":"一粒米都没有"},'
        '{"line":6,"quote":"把剩饭倒掉了"}],'
        '"fix":"第6句改成…"}],'
        '"humor":{"funny_score":14,"best_moment":"我正看到关键处，你等会儿",'
        '"humor_type":"natural"},'
        '"facts":["3昭昭分工:自己藏车、灿灿藏零食","5锅里没米"],'
        '"chain":{"争议点":"妈妈承认没换鞋，辩「拿东西不算进屋」",'
        '"标注":["4回应3的抓现行:辩拿钥匙","8回应不了7:在证明已承认的事→无效证据"]},'
        '"checks":{"矛盾":"第5句锅里没米，第6句又倒剩饭","错位":"无",'
        '"示范":"无","重复":"第5句与第8句都说碗干","塑料":"无","语病":"无",'
        '"书面":"无","引用无据":"无","动作误说":"无",'
        '"接不上":"无","无效证据":"第8句"}}\n'
        "顶层必须是对象且**必须带 issues 数组**：没问题写 {\"issues\": []}，"
        "绝不可以省略 issues，也不要用 problems/findings/results 等别的键名或只返回数组；"
        "写不完也先保证 issues 完整。\n"
        f"lines 用左侧行号；最多报 {REVIEW_MAX_ISSUES} 条，按严重度排序；"
        "fix 写一句具体怎么改，别写空话。\n\n"
        "全部硬伤检查做完后，**换一种心态**，别再当挑错的审稿人，"
        "当一名普通读者，为整篇故事的「好笑/有趣程度」打一个 0-20 分"
        "（这部分与硬伤数量完全无关，别因硬伤多就打低，也别因没硬伤就偏高）：\n"
        "- 0-4 完全不好笑；5-9 偶尔莞尔；10-14 有明显笑点；15-20 笑出声或想再看一遍。\n"
        "- 笑点不只看单句包袱：人物一本正经地把小事越争越离谱、道具眼看要遭殃、"
        "大人介入仍压不住、最后还各自嘴硬，这类由连续几句共同成立的情境反差，"
        "也算明显笑点；不要因为找不到独立金句就把整段压到 5-9 分。\n"
        "- best_moment 仍须引一条原文（≤40 字），但它只是整段笑点的代表锚点，"
        "不要求这句话脱离上下文单独像段子；评分看完整情境，不是只给这句打分。\n"
        "- humor_type 三选一：natural 自然好笑（源于人物性格/情境反差）/ "
        "formulaic 套路好笑（抛判据→加赛→扣原话这种能套进模板的笑点）/ "
        "none 无明显好笑点。"
    )
    beat_text = _format_beat_chain_for_review(beat_chain)
    source_plan = story.get("gold_source_line_plan")
    source_block = ""
    if story.get("source_link_review"):
        source_block = (
            "\n【只读原始素材，须独立核验成稿接话】\n"
            + str(story.get("source_raw") or "") + "\n"
            "原素材明确的反问、拒绝回答、回避或转移话题须按其真实言语行为与人物关系核验，"
            "不能一律要求正面回答。也不能只凭原文出现某个词就放过新增的答非所问、无据引用、"
            "人物错位或编造指控。程序生成的旁观反应须自然承接、不代答、不打断问答、不空转。"
            "此处没有已通过的语义结论，必须独立全文审查，发现问题写入issues并引用实际台词。\n"
        )
    if isinstance(source_plan, list) and source_plan:
        source_block = (
            "\n【只读素材分句依据，不是成稿】\n"
            f"源故事：{str(story.get('source_raw') or '')[:6000]}\n"
            f"独立素材单元：{json.dumps(source_plan, ensure_ascii=False)}\n"
            f"原片身份与实际演员映射：{str(story.get('source_role_mapping') or '')}\n"
            "speaker是实际演员标签，原片身份及亲属权限按上述映射核对；例如原片成年角色由爸爸演员饰演，"
            "不能仅因speaker标签写爸爸就把原片身份判成父亲或说原片角色换了人。"
            "原片长辈可以用身份自称，例如爷爷对孩子说‘爷爷给你做好吃的’，不能仅因自称爷爷就判成替别人传话。"
            "仍须检查实际台词称谓、事件主人和物权归属；分配对白功能不允许把当事人的私有经历换成另一人的经历。"
            "源故事是事实依据；独立素材单元是派生的改编计划，不是原声逐字稿。"
            "计划中的无源否认、伤情、动作或动机不能当成原片事实，成稿不应为匹配计划而补入。"
            "动作可通过已有结果和当事人自然反应表达，不要求逐词朗读蹲下、举起、挥动等姿态步骤；"
            "源故事中已明确发生的画面动作是场景上下文，不要求施动者先自述动作，受影响者才能抱怨其结果。"
            "原文已交代人物返回或看见某物时，可直接回应现场结果，不必另加一句到场解说。"
            "催促、命令、抱怨、询问和简短回忆都是交际行为，不能只因含动作词或站姿、沉默词就判旁白。"
            "旁白指缺少对话交际功能、机械朗读连续操作步骤或镜头描述；仍须结合具体句子判断。"
            "仍须核验关键事实、先后顺序、行动者、因果和否定，缺主干事实或新增情节必须判false。"
            "逐个核对单元所对应的真实来源内容在成稿里是否完整落地、说话人是否正确；"
            "同一拍的两个不同回答不能只保留一个，也不能互相复述。"
            "若不同来源单元本来就是复述，须结合原文上下文独立判断是否承担追问、误会或递进笑点；"
            "不能仅凭字面相同判废，也不能仅凭有来源就放过拖沓。新增重复和空转仍须判false。"
            "区分原素材明示的误答/歪解笑点与改编新增的接话断裂；原有笑点可保留，须在判定依据中指明来源，不能据此豁免新增硬伤。"
            "只在计划里出现不算正文已交代，须从正文引用证据。"
            "接话句须承接真实前文，不得抢替后续回答、捏造事实或空转凑句；"
            "逐条核对 role=reaction 的行：与两侧素材衔接、无新事实、非重复、非空转，"
            "任一不满足就报硬伤；收束前的接话只能回应已发生事件，不能添细节或因果。"
            "标witness_only的行是旁观表态，按addressee辨明被问者，不得替其回答。"
            "旁观陈述不要求下一句接住，也不强制新增信息或推动争执；须有明确所指与具体反应，"
            "可指出两条已出说法的反差。但纯复述加万能感受、多个同类空感受、角色认错、无据动作或新事实仍判false。"
            "不要把接话当成天然正确的评论：先还原前文每个代称实际指谁，核对列举/数量，"
            "再检验接话所否定或断言的事实是否为真；若前文已包含某人/某物，后句不能说遗漏了它。"
            "只有content来源单元明示的误答/歪解才可作为原有笑点保留；reaction中新造的错误断言"
            "必须判false，不得用‘故意曲解式幽默’‘孩子开玩笑’替它编动机放行。"
            "接话提出的问题必须被紧随其后的实际台词回答，不能因同属一个话题就算承接；此要求不套用于旁观陈述。"
            "问答即使有共同词也可能答非所问，没有共同词也可能通过代词自然承接。"
            "仍按现有硬伤类别报告问题，不能因有素材编号就认定内容合格。\n"
            "此外必须输出顶层 source_audit 数组，严格按计划每行一个对象："
            '{"line":行号,"pass":true或false,"quote":"该行实际原文引文","reason":"判定依据"}。'
            "每行的role与source_seed_ids由程序按锁定计划关联，不返回或重分这些标识；"
            "仍须按计划中content/reaction的各自要求逐行独立判断。"
            "content逐项核对完整素材与人物归属，reaction核对衔接、无新事实、非重复、非空转；"
            "reaction的reason须写明所依据的前文事实，以及评价为何成立，不能只写‘衔接自然、无新事实’等通用结论。"
            "每行均检查问答自然、句子完整、不是舞台旁白。缺项不能通过，问题仍须写入issues。\n"
        )
        if story.get("gold_n_expression_contract"):
            source_block += (
                "\n【N类表达契约】" + json.dumps(story["gold_n_expression_contract"], ensure_ascii=False)
                + "\n本篇来源已声明反问形态：不能仅因缺为什么/因为/所以判结构缺失，"
                "也不能仅因有反问标记就认定成立。须结合前后文与来源，判断是否真的形成"
                "设问→离谱应答→追问→孩子以自己的理解自洽→对方愣住的链条。"
                "尤其reason要解释反问表达了孩子怎样的理解、为何能形成笑点；空问句不能过。"
                '顶层另输出 n_structure_audit，按challenge/followup/reason/closing顺序四项，'
                '每项为{"aspect":"reason等","line":契约行号,"pass":true或false,'
                '"quote":"实际原句引文","reason":"结构语义依据"}。缺项或虚假自洽不能通过。\n'
            )
    if (story.get("source_link_review") and story.get("story_type") == "F"
            and not has_complete_source_structure(story)):
        source_fragments = re.findall(r"[^，。！？；\n]+[，。！？；]?", str(story.get("source_raw") or ""))
        source_block += (
            "\n【原文逐字片段，仅供定位引文】"
            + json.dumps([{"id": i, "text": text} for i, text in enumerate(source_fragments, 1)], ensure_ascii=False)
            + "\nsource_quote须从上表或完整原文逐字复制；不能复制改写后的当前对白，不得补字、换称谓。"
            "片段编号不是证据，不替代原文匹配和结构语义判断。"
            "\n【F来源结构独立终审】前序程序的结构分不能充当通过证据。"
            "核验双方冲突/互呛→升级（包括逻辑争论升级为权威对峙）→僵持→中止收束。"
            "中止须实际结束争执（退让、退场、外部打断或放下当下争论留待以后），不能仅因在末句就算。"
            "四阶段必须同时有原文和当前对白支持，普通聊天、车轱辘争辩不能算升级。"
            "仍独立检查所有行的新事实、串角色、重复、缺拍、完整句和笑点，不按词表放行。"
            f"角色映射：{story.get('source_role_mapping') or ''}。"
            "另输出f_structure_audit，依conflict/escalation/standoff/closing顺序四项，line严格递增且closing在末三句。"
            '每项{"aspect":"conflict等","line":行号,"pass":true或false,"quote":"当前句连续引文",'
            '"source_quote":"原始素材连续引文（不改称谓）","reason":"结构依据或不成立原因"}。缺项不能通过。\n'
        )
    if (story.get("source_link_review") and story.get("story_type") == "G"
            and "gold_g_source_structure" in story and story.get("closing_mode") != "authority_punchline"
            and not has_complete_source_structure(story)):
        from app.services.daily_story.story_types.g.validate import G_SOURCE_AUDIT_RULES, source_g_evidence_catalog

        source_block += (
            "\n【G来源结构独立终审】" + G_SOURCE_AUDIT_RULES
            + "\nevidence_catalog=" + json.dumps(source_g_evidence_catalog(story), ensure_ascii=False)
            + "\n【原始素材原文，source_quote只能逐字取自这里】\n" + str(story.get("source_raw") or "")
            + "\n角色映射只用于理解，source_quote不得改称谓、同义替换或补字；不是引用当前成稿。\n"
        )
    if story.get("story_type") in {"F", "G"} and has_complete_source_structure(story):
        source_block += (
            "\n【规范原片改编的结构标准】F/G是来源分类标签，不能据此要求原片没有的互呛升级、僵持中止、先拒绝、后心软或暖收。"
            "请直接对照源故事与实际成稿，独立核验事件缘由、发展、原片结局是否完整自然。"
            "前序结构结论不能代替本次审核；缺拍、串角色、新事实、重复或无笑点仍须指出。"
            "逐行source_audit及重复审核仍完整输出，不输出创作模板的f_structure_audit或g_structure_audit；"
            "不要为满足模板建议新增拒绝、道歉、帮助或不同结局。\n"
        )
    if visual_actions is not None:
        system += (
            "\n【本篇实际成稿的画面与对白依据】本次审核的实际成稿包含已绑定的原片画面动作和配音对白。"
            "下面source_visual_actions是程序验证过演员、原片事实及具体行时点的画面指令。"
            "前述事件前提、状态、位置的核验须同时依据这些画面与对白，不能限定为必须先有另一句台词交代。"
            "before动作在该行对白前成立，during动作可与该行对白同时成立，after动作不能当作该行对白已经听到或看到的前提。"
            "已绑定的具体动作可直接支持同一时点当事人的自然询问、惊呼或提醒；不能仅因其第一次由该行画面呈现就报缺前提。"
            "这些指令不能证明未列出的动作，也不能替代原有发言或改变行动者、归属、顺序和结果；"
            "过去的转述不自动算当前发生，原片中的伴随动作也不允许机械念成口播。\n"
        )
        source_block += (
            "\n【成稿已绑定原片画面动作，不是配音】"
            + json.dumps(visual_actions["items"], ensure_ascii=False)
            + "。动作来自审核通过的规范原片观察事实，line表示对应对白发生时的画面，演员已固定。"
            "逐行source_audit可据对应画面动作核验该动作已落实，不要求角色朗读蹲下、抹胶、追跑或拥抱等操作步骤。"
            "对应台词仍须自然交际、符合当时上下文，不能机械念动作或新增问答；"
            "当场请求、邀请、征求同意或提出帮助可以自然提及动作，例如‘对不起，抱一下吧’是交际行为，不能只因提到拥抱就判旁白；"
            "‘我走到你跟前，然后抱住你’这种自述操作过程仍是旁白。否认之后在原片调解语境中道歉、改口，并非客观事实自相矛盾。"
            "原片发言及复合事实中的发言仍须保留，不能用画面动作替代。"
            "必须核对全部原片事实、行动者、顺序和结果；未列出的动作不能凭计划意图声称已实现。"
        )
    repeat_pairs = _source_repeat_pairs(story)
    if repeat_pairs:
        source_block += (
            "\n【来源复述待审，不是豁免】本地检测发现以下成稿与来源单元均近似的行对："
            + json.dumps(repeat_pairs) + "。逐对结合原文、相邻句和实际成稿，判断复述是否承担明确的追问/强调/误会笑点。"
            "没有具体功能的车轱辘、添出的空转、无法判断均pass=false，有来源本身不能当通过理由。"
            '必须输出source_repeat_audit数组，按上面顺序每对一项：'
            '{"lines":[行号1,行号2],"pass":true或false,"quotes":[第一行实际引文,第二行实际引文],'
            '"reason":"说明上下文功能成立或不成立的具体依据"}。不能用source_audit或issues=[]替代。\n'
        )
    if story.get("source_adaptation"):
        source_block += (
            "\n【用户授权重构说明】本篇允许重构情节和笑点；上面的source_raw是授权后的创作素材。"
            "source_audit及f_structure_audit的source_quote只匹配授权重构素材，不匹配下面的原始视频素材。"
            "原始视频素材仅标识改编来源，不要求逐句复刻；重构后的成稿仍须满足完整结构、无矛盾、"
            "衔接自然、无重复和好笑度标准，授权本身不构成审核通过。\n"
            + json.dumps(story["source_adaptation"], ensure_ascii=False) + "\n"
        )
    if is_source_grounded_dialogue(story) and str(story.get("source_role_mapping") or "").strip():
        system += (
            "\n【本篇来源演员与角色身份的适用规则】实际演员绑定："
            + str(story["source_role_mapping"])
            + "。通用家庭关系按此原片身份映射解释；speaker是出镜演员标签，不是原片角色身份。"
            "例如爸爸演员可以饰演原片爷爷或店主，不能据speaker=爸爸推断他必是故事中孩子的父亲，"
            "也不能默认他在现场或替远端角色传话。角色位置、称谓和亲属权限均据原片事实核对。"
            "长辈用身份自称（爷爷给你做好吃的）可以是本人发言；仍检查真实台词是否改变人物、物权、因果或私有经历。\n"
        )
    if is_source_grounded_dialogue(story) and "双孩对白来源映射" in str(story.get("source_role_mapping") or ""):
        system += (
            "\n【本篇已核准的单孩对白分配】"
            "当映射明确列出‘双孩对白来源映射’时，源角色的已有不同对白功能允许按顺序分给两孩，"
            "不能仅因原文只有一个孩子或主绑定演员是昭昭，就把灿灿承担原有问答判成换人。"
            "共同的当下处境与已有不同问答（例如都在课后吃饭、分别回应同一话题）可以共享，不能把所有第一人称都判成私有经历。"
            "仍按本成稿实际称呼、问答对象、行动和物件关系核对：同一被责备、被打、受伤、认错、持物等具体事件"
            "须始终指向同一当事人；不能让两人各自声称经历了一次，也不能把问昭昭的问题无交代换给灿灿认错。"
            "没有双孩共享来源映射的两名原儿童仍是两个独立主体，不得合并或串用经历。\n"
        )
    user = (
        f"主题：{theme}\n"
        f"场景：{story.get('setting') or ''}\n"
        f"矛盾内核：{story.get('conflict_core') or ''}\n\n"
        f"{beat_text + chr(10) + chr(10) if beat_text else ''}"
        f"{source_block}"
        f"{'实际成稿（画面行非配音，编号仅指对白）' if visual_actions is not None else '对白'}：\n"
        f"{_review_script_with_visuals(story, visual_actions)}\n\n"
        "逐句读一遍，按上面类别输出 JSON。"
    )
    return system, user


def parse_review_issues(
    raw: Any,
    *,
    line_count: int,
    for_export: bool = False,
) -> list[dict[str, Any]]:
    """解析审读输出，丢掉行号越界与类型不认的条目。"""
    if not isinstance(raw, dict):
        return []
    items = raw.get("issues")
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        if kind not in REVIEW_KINDS:
            kind = "其他"
        nos_raw = item.get("lines")
        nos = _normalize_issue_line_numbers(nos_raw)
        if nos is None:
            continue
        picked = [n for n in nos if 1 <= n <= line_count]
        if not picked:
            continue
        desc = str(item.get("desc") or "").strip()
        if not desc:
            continue
        entry: dict[str, Any] = {
            "lines": picked,
            "kind": kind,
            "desc": desc,
            "fix": str(item.get("fix") or "").strip(),
        }
        if "evidence" in item:
            parsed_ev = _parse_issue_evidence_entries(
                item.get("evidence"),
                allowed_lines=frozenset(picked),
                line_count=line_count,
            )
            if parsed_ev is not None:
                entry["evidence"] = parsed_ev
        mb = _normalize_missing_beat(item.get("missing_beat"))
        if mb is not None:
            entry["missing_beat"] = mb
        relation = _normalize_missing_relation(item.get("missing_relation"))
        if relation is not None:
            entry["missing_relation"] = relation
        out.append(entry)
    # 严重度优先：避免「书面」等轻问题先占满名额，把「矛盾/语病」挤掉；
    # 风格类「书面」最多计 2 条，其余类型仍受 REVIEW_MAX_ISSUES 总控。
    out.sort(key=lambda it: -_KIND_PENALTY.get(it["kind"], 0))
    kept: list[dict[str, Any]] = []
    style_seen = 0
    for it in out:
        if it["kind"] == "书面" and not for_export:
            if style_seen >= 2:
                continue
            style_seen += 1
        kept.append(it)
        if len(kept) >= REVIEW_MAX_ISSUES:
            break
    return kept


def parse_humor(raw: Any) -> dict[str, Any] | None:
    """解析审读输出的好笑评估字段；格式不符返回 None（沿用旧逻辑）。"""
    if not isinstance(raw, dict):
        return None
    h = raw.get("humor")
    if not isinstance(h, dict):
        return None
    try:
        fs = int(h.get("funny_score"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (0 <= fs <= 20):
        return None
    best = str(h.get("best_moment") or "").strip()
    htype = str(h.get("humor_type") or "").strip()
    if htype not in ("natural", "formulaic", "none"):
        htype = "none"
    return {
        "funny_score": fs,
        "best_moment": best[:40],
        "humor_type": htype,
    }


def merge_issues(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并问题清单：同类且行号有交集视为同一条，避免同一处重复扣分。"""
    out: list[dict[str, Any]] = []
    for group in groups:
        for item in group:
            lines = set(item["lines"])
            for kept in out:
                if kept["kind"] == item["kind"] and lines & set(kept["lines"]):
                    kept["lines"] = sorted(set(kept["lines"]) | lines)
                    break
            else:
                out.append({**item, "lines": sorted(lines)})
    return out[:REVIEW_MAX_ISSUES]


def build_spot_fix_prompts(
    theme: str,
    story: dict,
    issues: list[dict[str, Any]],
    *,
    line_chars_max: int,
) -> tuple[str, str]:
    """定点修提示：只回被点出的那几行，行数与说话人不动。"""
    system = (
        "你是儿童短视频文案的修订者。给你一段对白和审稿人挑出的问题，"
        "只重写被点到的那几行，其余一字不动。\n"
        "硬要求：\n"
        f"- 行数不变、说话人不变、每行≤{line_chars_max}字；\n"
        "- line 只写台词本身，**不要带「昭昭：」这种说话人前缀**；\n"
        "- 只改被点到的行号，勿顺手改别处，勿新增或删除行；\n"
        "- 改完后前后事实要对得上，别再造新矛盾；\n"
        "- **末段孩子引用大人原话的闭环句与最后一句认输，一律不许改**"
        "（那是收束硬结构）；\n"
        "- 口语，像真人小孩和妈妈说话，勿写旁白与镜头描写。\n"
        "只输出 JSON：\n"
        '{"fixes":[{"no":5,"line":"改好的这一句"}]}'
    )
    issue_text = "\n".join(
        f"- 第{'、'.join(str(n) for n in it['lines'])}句"
        f"（{it['kind']}）：{it['desc']}"
        + (f" 建议：{it['fix']}" if it.get("fix") else "")
        for it in issues
    )
    user = (
        f"主题：{theme}\n"
        f"场景：{story.get('setting') or ''}\n"
        f"矛盾内核：{story.get('conflict_core') or ''}\n\n"
        f"对白：\n{numbered_dialogue(story)}\n\n"
        f"审稿人挑出的问题：\n{issue_text}\n\n"
        "只输出需要改的行（no 用左侧行号）。"
    )
    return system, user


def build_wording_polish_prompts(
    theme: str,
    story: dict,
    issues: list[dict[str, Any]],
    *,
    type_code: str | None = None,
    line_chars_max: int,
    full_scan: bool = False,
) -> tuple[str, str]:
    """童语化润色提示：只改被点行的措辞，结构/说话人/行数不动。"""
    from app.services.daily_story.story_types import story_type_tag

    type_line = ""
    if type_code:
        type_line = f"当前类型：{story_type_tag(type_code)}。"
    system = (
        "你是儿童短视频台词的口语化修订者。只重写被点到的行，其余一字不动。\n"
        f"{type_line}\n"
        "硬要求：\n"
        f"- 行数不变、说话人不变、每行≤{line_chars_max}字；\n"
        "- line 只写台词本身，**不要带「昭昭：」这种说话人前缀**；\n"
        "- 灿灿除开场外禁止喊「昭昭，」；出现则直接删掉「昭昭」和后面的逗号，"
        "勿改成别的称呼；\n"
        "- 昭昭口中禁止直呼「灿灿」，一律称「姐姐」；\n"
        "- 只改被点到的行号，勿顺手改别处，勿新增或删除行；\n"
        "- 孩子台词改成小孩会说的口语；妈妈台词只去掉书面/旁白，保持大人语气；\n"
        "- 保持原意、信息量、事实与前后句衔接；\n"
        "- **不改收束结构、末段回旋镖引话、开场片头**"
        "（正文首句不是闭环，可以改）。\n"
    )
    issue_kinds = {str(it.get("kind") or "") for it in issues}
    if (
        (type_code or "").upper()[:1] == "A"
        and issue_kinds & {"起名开脱", "复读开场"}
    ):
        system += (
            "【A类口径】只改被点到的行。"
            "灿灿给失误起名、另开目的、手滑或甩锅道具时，"
            "改回「这刀不算 / 我还没认真剪」加一个手上动作"
            "（转纸、对线、翻面、压线）。"
            "正文开场后第一句只写手上第一下（下剪/顺着推/压着剪），"
            "勿再说剪一条给你看/当标准。"
            "「那不一样」只把刚才那一刀划出去（这刀不算 / 检样不算开饭）；"
            "末句改成让出道具或收手（剪刀给你 / 我不教了）。"
            "开场两句、昭昭引话、未点到的性格口（如我是姐姐）一字不动，"
            "勿把它们改成句位库。\n"
        )
    if (type_code or "").upper()[:1] == "E":
        system += (
            "【E类中段】禁另起摸/滑/干/印的感官鉴定支线。"
            "被点到的行改回当场没做完的动作（没搓完、只冲了两下、"
            "没按规矩做完），灿灿继续假开脱，勿训弟。"
            "妈妈中段那一句短开脱可压短勿删。"
            "孩子对妈妈禁喊「站住」（像警察），改成还没做完就走。"
            "昭昭对妈禁「你刚才/你说/你手」硬质问，改成刚才/手上/自己说；"
            "灿灿对弟弟的「你看/你低头」保留。"
            "勿改开场与末两句闭环破功。\n"
        )
    if (type_code or "").upper()[:1] == "B" and issue_kinds & {"甩锅书面"}:
        system += (
            "【B类甩锅】段4互甩每句≤10字，像小孩抢话，勿写大人问责腔。"
            "「都怪你提醒太晚，没拦住我」→「都怪你！」（本就抽象可压短）；"
            "「你手忙脚乱弄撒薯片，还怪我？」→「你弄撒的薯片，还怪我？」"
            "（删手忙脚乱，保留薯片物证，勿改成「明明是你」）；"
            "禁提醒太晚/没拦住/来不及；一句一气口，勿逗号连两拍。\n"
        )
    if issue_kinds & {"垫字叠字"}:
        system += (
            "【垫字叠字】被点行须去掉呢呢/啊呢/吧呢/你呀呢等叠字；"
            "勿为凑字数堆语气词，可用实义短句补（如「我改还不成吗」「我可盯着呢」）。\n"
        )
    if issue_kinds & {"旁白腔"}:
        system += (
            "【旁白/meta】被点行须改成孩子对角色说的现场口语；"
            "删视频标题/评点词（一招制敌、服不服等），"
            "可改成嘴硬得意（如「哼，看你还嘴硬！」）。\n"
        )
    system += (
        "对照示例：\n"
        "- 深痕 → 深印子\n"
        "- 加力 → 加点力\n"
        "- 亲手把夹子拆了 → 把夹子拆了\n"
        "- 两成力/半指宽 → 一点点/一丢丢\n"
        "只输出 JSON：\n"
        '{"fixes":[{"no":5,"line":"改好的这一句"}]}'
    )
    if full_scan or not issues:
        system += (
            "\n【语句层检查（全句扫描）】逐句检查三类问题：\n"
            "- 语序绕：主语/动作顺序拧、气口乱；\n"
            "- 搭配错：动词和宾语搭配不自然；\n"
            "- 比喻混搭：同一句比较维度不一致；\n"
            "- 动作/物件不匹配：动作和道具/场景对不上；\n"
            "- 道具运动方式不符形状：扁平/片状物（相框/纸/本子）不会「滚」，"
            "只能「滑/掉/掀/飞」（「相框滚到柜子脚」→「相框滑到柜子脚」）；"
            "球/瓶盖等圆形物才会滚；\n"
            "- 措辞级逻辑矛盾：句子内部自相矛盾时直接改字修，"
            "如「我够不着，你手短，你去捡」→「我够不着，你手长，你去捡」"
            "（够不着应让手长/个子高的去够，别让更够不着的人去）；\n"
            "- 妈妈惩罚句笼统：只写「满地狼藉/一片狼藉/乱七八糟」时，"
            "要点名本场核心物（开场被弄坏/藏起/偷吃的那件东西），"
            "如「满地玻璃渣，相框还裂着，站好！」；短惩罚令与说话人不变；\n"
            "- 段4互甩只许 2 句（各1句），禁止新增甩锅/互怼对白；"
            "结尾定格照抄节拍表，段落后不再加对白；\n"
            "- 段3连锁至少 1 处儿童夸张感知（黏糊糊说成「手和本子黏在一起了」"
            "、渣粘鞋底走一步一个印、兜撑破饼干蹦出来等），用拟声/通感/反差"
            "预期制造笑点，但不得改成旁白；\n"
            "- 旁白式概括：像在念画面/总结/报幕，不像对角色说话。\n"
            "  **视频标题/meta 词**：如「一招制敌」「服不服」——"
            "像 UP 主评点，不像孩子现场说，须改成互怼口语；\n"
            "  **重点抓「事后解说动作结果」**：孩子把自己刚做完/刚发生的事"
            "当旁白念出来（如「我滑了一跤」「相框又掉地上了」这类结果解说），"
            "也抓「我+动作过程+结果」自述（如「我一弯腰，头撞到茶几角了」"
            "「我一伸手，碰倒了花瓶」），"
            "也抓多步因果解说（如「你绊倒了，相框又飞出去，砸到茶几腿」"
            "——一句念完两三步因果，谁绊谁拿都没交代），"
            "也抓「结果+拟声词连念」（如「花瓶倒了，哗啦！」「瓶子掉了，啪嗒！」"
            "——把结果和声音一起念完是解说；改成进行时惊呼「花瓶！要倒——！」"
            "「瓶子！掉了——！」，拟声词留给下一拍），"
            "要改成当场惊呼或正在进行的动作（「哎呀胶水！滑——」「相框！又掉了！」），"
            "结果留给画面和下一个反应；\n"
            "- 表态句无新动作：只有表态没有推进，改成同一条歪读的新动作。\n"
            "- 施动者/被动句：动作发出者和承受者写反或主语不清；\n"
            "- 叠词/重复试探：连续两个试探/验证口气，读着绕口；\n"
            "- 引用无据：孩子引用大人没说过的话，改成有出处的说法；\n"
            "- 动作误说：把大人的动作写成“说”，改成动作表达（说→把/做）。\n"
            "- 语气/反问缺失：该带语气词或反问的地方太干"
            "（如「你满意了」→「你满意了吧」），补上但别堆语气词。\n"
            "- 行动宣言/预告：角色先大声宣布自己将做的动作"
            "（如「我来X/我要X」）再执行，不像真孩子；"
            "**直接删掉「我来/我要+动作」段**，只留短命令或惊呼"
            "（如「让开，袜子都被你毁了！」），动作留给画面。\n"
            "- 开场刚立规后的正文首句：勿「你刚说X，Y呢」把规矩再念一遍；"
            "先指当场物证抓现行，引原话留给末段闭环。\n"
            "只改确有问题的行，其余一字不动。"
        )
    issue_text = "\n".join(
        f"- 第{'、'.join(str(n) for n in it['lines'])}句"
        f"（{it['kind']}）：{it['desc']}"
        + (f" 建议：{it['fix']}" if it.get("fix") else "")
        for it in issues
    )
    if not issue_text:
        issue_text = "（无规则命中，做全句语句层扫描）"
    user = (
        f"主题：{theme}\n"
        f"场景：{story.get('setting') or ''}\n"
        f"矛盾内核：{story.get('conflict_core') or ''}\n\n"
        f"对白：\n{numbered_dialogue(story)}\n\n"
        f"疑似成人书面措辞的行：\n{issue_text}\n\n"
        "只输出需要改的行（no 用左侧行号）。"
    )
    return system, user


def build_local_coherence_prompts(
    prev: str,
    revised: str,
    next_line: str,
) -> tuple[str, str]:
    """局部衔接快验：只判断修改句与前后句是否自然接上。"""
    system = (
        "你是儿童短视频对话的衔接检查员。"
        "只判断修改后的台词和前后句是否自然接上，不改写台词。\n"
        "只输出 JSON：{\"coherent\": true} 或 {\"coherent\": false}。"
    )
    user = (
        f"上一句（原文未改）：{prev or '（无）'}\n"
        f"修改句：{revised}\n"
        f"下一句（原文未改）：{next_line or '（无）'}\n\n"
        "这三句是同一段儿童对话。判断修改句与前后句是否自然衔接；"
        "话题延续、语气接得上、没有突然跳走，就输出 true，否则输出 false。"
    )
    return system, user


def _strip_speaker_prefix(line: str, *, speaker: str) -> str:
    """模型爱把「昭昭：」抄进台词，带前缀会顶爆单句字数硬卡。"""
    for name in (speaker, "昭昭", "灿灿", "妈妈"):
        if name and line.startswith(name):
            return line[len(name) :].lstrip("：:").strip()
    return line


def _strip_action_declaration(line: str) -> str:
    """剥掉「我来/我要+具体动作」和「我+动作+过」自述段，只留短命令/惊呼/反应。"""
    if not line or not (
        _ACTION_DECL_RE.search(line) or _SELF_REPORT_RE.search(line)
    ):
        return line
    cleaned = _ACTION_DECL_RE.sub("", line)
    cleaned = _SELF_REPORT_RE.sub("", cleaned)
    cleaned = re.sub(r"[，,]{1,}", "，", cleaned)
    cleaned = re.sub(r"[，,]+([。！？])", r"\1", cleaned)
    cleaned = re.sub(r"^[，,\s]+|[，,\s]+$", "", cleaned)
    return cleaned


def _fix_missing_tone_particle(line: str) -> str:
    """给嘲讽确认句补语气词，避免干收。"""
    if not line:
        return line
    for old, new in _TONE_PARTICLE_FIXES:
        if old in line and old + "吧" not in line and old + "？" not in line:
            line = line.replace(old, new, 1)
    return line


_RE_CANCAN_ZHAO_VOCATIVE = re.compile(r"昭昭[，,]\s*")


def _cancan_zhao_vocative_allowed(index0: int, story: dict) -> bool:
    """灿灿只许在开场喊「昭昭，」；无开场时仅首句灿灿可喊。"""
    rows = _dialogue(story)
    open_len = len(story.get("discovery_opening") or [])
    if open_len:
        return index0 < open_len
    for i, row in enumerate(rows):
        if str(row.get("speaker") or "").strip() == "灿灿":
            return index0 == i
    return False


def strip_cancan_mid_zhaozhao_vocatives(story: dict) -> dict:
    """润色规则：灿灿开场外删除「昭昭」及紧跟逗号，不改其余字。"""
    rows = _dialogue(story)
    for i, row in enumerate(rows):
        if str(row.get("speaker") or "").strip() != "灿灿":
            continue
        if _cancan_zhao_vocative_allowed(i, story):
            continue
        line = str(row.get("line") or "")
        cleaned = _RE_CANCAN_ZHAO_VOCATIVE.sub("", line).lstrip()
        if cleaned and cleaned != line:
            row["line"] = cleaned
    return story


def rewrite_zhao_cancan_to_jiejie(story: dict) -> dict:
    """昭昭口中「灿灿」一律改「姐姐」（弟弟直呼姐姐名字不礼貌）。"""
    for key in ("dialogue", "discovery_opening"):
        rows = story.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("speaker") or "").strip() != "昭昭":
                continue
            line = str(row.get("line") or "")
            if "灿灿" not in line:
                continue
            row["line"] = line.replace("灿灿", "姐姐")
    return story


def apply_sibling_address_rules(story: dict) -> dict:
    """姐弟当面称呼本地硬规则。"""
    story = strip_cancan_mid_zhaozhao_vocatives(story)
    return rewrite_zhao_cancan_to_jiejie(story)


def apply_local_wording_sanitization(
    story: dict,
    *,
    theme: str,
    type_code: str | None = None,
) -> dict:
    """本地确定性清理：剥掉自述动作段，不依赖 LLM；每处都过硬卡再落。"""
    import copy

    from app.services.daily_story.prompts import validate_daily_story_json

    story = apply_sibling_address_rules(story)
    rows = _dialogue(story)
    lines = [str(r.get("line") or "").strip() for r in rows]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    changed = False
    for i, row in enumerate(rows, 1):
        if _on_design_line(i, lines, n, open_len):
            continue
        line = str(row.get("line") or "").strip()
        cleaned = _fix_missing_tone_particle(_strip_action_declaration(line))
        if not cleaned or cleaned == line:
            continue
        trial = copy.deepcopy(story)
        trial["dialogue"][i - 1]["line"] = cleaned
        trial["_theme"] = theme
        try:
            validate_daily_story_json(trial, phase="full")
        except ValueError as exc:
            logger.info(
                "[DAILY_STORY] local wording sanitize line %d dropped: %s",
                i,
                exc,
            )
            continue
        story = trial
        lines[i - 1] = cleaned
        changed = True
        logger.info(
            "[DAILY_STORY] local wording sanitize line %d: %s -> %s",
            i,
            line,
            cleaned,
        )
    if story.get("_theme") is not None:
        story.pop("_theme", None)
    return story


def fix_line_numbers(raw: Any) -> list[int]:
    """取出定点修想改的行号，供逐条试用。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("fixes"), list):
        return []
    out: list[int] = []
    for item in raw["fixes"]:
        if not isinstance(item, dict):
            continue
        try:
            no = int(item.get("no"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if no not in out:
            out.append(no)
    return out


def apply_spot_fixes(
    story: dict,
    raw: Any,
    *,
    only: set[int] | None = None,
) -> tuple[dict, list[str]]:
    """按行号替换台词；同步 discovery_opening；返回新故事与改动说明。

    `only` 限定本次只落哪几行，用于逐条试落、避开会破硬卡的那条。
    `speaker` 可选：仅末四拍/收束槽位错位时用来改说话人（其余情况不带该键）。
    """
    import copy

    from app.services.daily_story.speaker import DAILY_STORY_SPEAKER_NAMES

    if not isinstance(raw, dict):
        return story, []
    fixes = raw.get("fixes")
    if not isinstance(fixes, list):
        return story, []

    out = copy.deepcopy(story)
    rows = _dialogue(out)
    opening = out.get("discovery_opening")
    notes: list[str] = []
    for item in fixes:
        if not isinstance(item, dict):
            continue
        try:
            no = int(item.get("no"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        new_speaker = str(item.get("speaker") or "").strip()
        if new_speaker and new_speaker not in DAILY_STORY_SPEAKER_NAMES:
            new_speaker = ""
        new_line = _strip_speaker_prefix(
            str(item.get("line") or "").strip(),
            speaker=new_speaker
            or (
                str(rows[no - 1].get("speaker") or "").strip()
                if 1 <= no <= len(rows)
                else ""
            ),
        )
        new_line = _strip_action_declaration(new_line)
        if not new_line or not (1 <= no <= len(rows)):
            continue
        if only is not None and no not in only:
            continue
        old_line = str(rows[no - 1].get("line") or "").strip()
        old_speaker = str(rows[no - 1].get("speaker") or "").strip()
        speaker_changed = bool(new_speaker and new_speaker != old_speaker)
        if new_line == old_line and not speaker_changed:
            continue
        rows[no - 1]["line"] = new_line
        if speaker_changed:
            rows[no - 1]["speaker"] = new_speaker
            notes.append(f"第{no}句（{old_speaker}→{new_speaker}）")
        else:
            notes.append(f"第{no}句")
        # 开场是正文前两句的副本，改了就得同步，否则拼接后自相矛盾
        if isinstance(opening, list) and no <= len(opening):
            row = opening[no - 1]
            if isinstance(row, dict) and str(row.get("line") or "").strip() == old_line:
                row["line"] = new_line
    return out, notes


def review_penalty(issues: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """剩余硬伤换算扣分与 quality 里要写的原因。"""
    if not issues:
        return 0, []
    points = 0
    reasons: list[str] = []
    for item in issues:
        points += _KIND_PENALTY.get(item["kind"], _KIND_PENALTY["其他"])
        nos = "、".join(str(n) for n in item["lines"])
        reasons.append(f"审读第{nos}句{item['kind']}：{item['desc']}")
    return min(REVIEW_PENALTY_CAP, points), reasons


def _on_design_line(
    no: int,
    lines: list[str],
    n: int,
    open_len: int,
) -> bool:
    """该句是否是结构设计行：开场片头 / 末段原话闭环。

    审读（尤其 LLM 二次审）会把「立规矩句 ↔ 回旋镖引原话句」、
    「开场邀约 ↔ 正文首句立规」当换词重复来报，但这两对是本片结构，
    重复类硬伤不成立，扣分前滤掉。
    """
    idx = no - 1
    if idx < open_len:
        return True
    return idx >= n - 3 and bool(_RE_STRUCT_CLOSE.search(lines[idx]))


def apply_review_to_quality(
    story: dict,
    issues: list[dict[str, Any]],
    humor: dict[str, Any] | None = None,
    *,
    apply_penalty: bool = True,
    bind_review: bool = False,
) -> dict:
    """把审读结果落到 quality：扣硬伤分、写入 LLM 好笑分、判定发布线。

    humor 为审读同批输出的好笑评估 {funny_score, best_moment, humor_type}。
    有 humor：总分 = 结构分（正则，≤80）+ LLM 好笑（0-20）− 审读硬伤；
    发布线 = 结构≥75 且 好笑≥HUMOR_PUBLISH_MIN。无 humor：保持旧扣分逻辑（兼容 mock）。
    ``apply_penalty=False``：仅注入好笑与 ``review_issues``（如 gold_chat 导入），
    硬伤待润色后再扣；正式 ``run_daily_story_review`` 仍为 True。
    """
    from app.services.daily_story.quality import (
        HUMOR_PUBLISH_MIN,
        _grade_from_score,
        enrich_quality_acceptance_defaults,
        stamp_story_review_binding,
    )

    quality = story.get("quality")
    if not isinstance(quality, dict):
        return story
    lines = [str(r.get("line") or "").strip() for r in _dialogue(story)]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    penalized = [
        it
        for it in issues
        if not (
            it.get("kind") == "重复"
            and it.get("lines")
            and all(
                _on_design_line(no, lines, n, open_len)
                for no in it["lines"]
            )
        )
    ]
    quality["review_issues"] = issues
    points, reasons = review_penalty(penalized)
    if not apply_penalty:
        if points and reasons:
            quality["reasons"] = [
                *(quality.get("reasons") or []),
                *reasons,
                f"审读硬伤待润色后扣分（约{points}分）",
            ]
        points = 0

    if humor and isinstance(humor, dict):
        from app.services.daily_story.quality import finalize_daily_story_total

        if apply_penalty and reasons:
            quality["reasons"] = [
                *(quality.get("reasons") or []),
                *reasons,
            ]
        finalize_daily_story_total(
            quality,
            humor=humor,
            review_penalty_points=points,
        )
        if bind_review:
            stamp_story_review_binding(story, semantic_pass=not bool(issues))
        enrich_quality_acceptance_defaults(quality)
        return story

    if not points:
        if bind_review:
            stamp_story_review_binding(story, semantic_pass=not bool(issues))
        enrich_quality_acceptance_defaults(quality)
        return story
    score = max(0, int(quality.get("score") or 0) - points)
    quality["score"] = score
    quality["grade"] = _grade_from_score(score)
    quality["reasons"] = [*(quality.get("reasons") or []), *reasons]
    head = reasons[0]
    quality["summary"] = (
        f"{head}，另有{len(reasons) - 1}项" if len(reasons) > 1 else head
    )
    if bind_review:
        stamp_story_review_binding(story, semantic_pass=not bool(issues))
    enrich_quality_acceptance_defaults(quality)
    return story


def _fixable_body_lines(
    issues: list[dict[str, Any]],
    story: dict,
) -> set[int]:
    """第二轮可修的行：跳过开场片头副本与末段原话闭环（设计行）。

    开场片头是成片要播的定格、末段闭环是收束硬结构，都不是可改的重复；
    只把真正的正文行交给第二轮定点修。
    """
    lines = [str(r.get("line") or "").strip() for r in _dialogue(story)]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    out: set[int] = set()
    for it in issues:
        for no in it.get("lines") or []:
            if not _on_design_line(int(no), lines, n, open_len):
                out.add(int(no))
    return out


def _issue_fully_fixed(
    item: dict[str, Any],
    accepted: set[int],
    story: dict,
) -> bool:
    """该 issue 的非设计行是否全部被定点修接受（已修掉）。"""
    lines = [str(r.get("line") or "").strip() for r in _dialogue(story)]
    n = len(lines)
    open_len = len(story.get("discovery_opening") or [])
    non_design = [
        no
        for no in item.get("lines") or []
        if not _on_design_line(int(no), lines, n, open_len)
    ]
    if not non_design:
        return False
    return all(int(no) in accepted for no in non_design)


def _cjk_overlap_ratio(old: str, new: str) -> float:
    """旧句汉字有多少出现在新句里；全句扫描用，挡整句换槽。"""
    old_chars = {ch for ch in old if "\u4e00" <= ch <= "\u9fff"}
    if not old_chars:
        return 1.0
    new_chars = {ch for ch in new if "\u4e00" <= ch <= "\u9fff"}
    return len(old_chars & new_chars) / len(old_chars)


def _full_scan_edit_too_heavy(old: str, new: str) -> bool:
    """全句扫描只许小改；整句换成句位库或换意算误伤。"""
    if not old or not new or old == new:
        return False
    for slot in ("这刀不算", "我还没认真剪"):
        if slot in new and slot not in old:
            return True
    return _cjk_overlap_ratio(old, new) < 0.5


def _apply_fixes_greedily(
    story: dict,
    raw_fixes: Any,
    *,
    theme: str,
    allowed: set[int] | None = None,
    coherence_checker: Callable[[dict, int], bool] | None = None,
    skip_coherence: set[int] | None = None,
    conservative: bool = False,
) -> tuple[dict, set[int]]:
    """逐条试落定点修：能过硬卡的留下，会破结构的那条丢掉。

    审读只看读感，不知道各类的收束硬卡（如末段须扣原话闭环、
    说谎题须留实物反证），整批落盘常被硬卡整体打回，逐条试才留得下好的。
    `allowed` 限定本次只试落这些行（第二轮只改正文可改行，防误伤开场片头
    与末段原话闭环）。返回 (落盘后的故事, 被接受的行号集合)。
    `skip_coherence`：连续几句一条链（如 E 感官换判据）逐句过衔接
    会被未改的邻句卡死，这些行只过硬卡。
    `conservative`：全句扫描用，整句换槽/换意的改动丢掉。
    """
    from app.services.daily_story.prompts import validate_daily_story_json
    from app.services.daily_story.quality import attach_daily_story_quality

    accepted: set[int] = set()
    skip_coh = skip_coherence or set()
    old_rows = _dialogue(story)
    for no in fix_line_numbers(raw_fixes):
        if allowed is not None and no not in allowed:
            continue
        trial = accepted | {no}
        condition, notes = apply_spot_fixes(story, raw_fixes, only=trial)
        if not notes:
            continue
        if conservative and 1 <= no <= len(old_rows):
            old_line = str(old_rows[no - 1].get("line") or "").strip()
            new_rows = _dialogue(condition)
            new_line = (
                str(new_rows[no - 1].get("line") or "").strip()
                if 1 <= no <= len(new_rows)
                else ""
            )
            if _full_scan_edit_too_heavy(old_line, new_line):
                logger.info(
                    "[DAILY_STORY] spot fix line %d dropped (too heavy)",
                    no,
                )
                continue
        try:
            validate_daily_story_json(condition, phase="full")
        except ValueError as exc:
            logger.info(
                "[DAILY_STORY] spot fix line %d dropped (breaks hard card): %s",
                no,
                exc,
            )
            continue
        if (
            coherence_checker is not None
            and no not in skip_coh
            and not coherence_checker(condition, no)
        ):
            logger.info(
                "[DAILY_STORY] spot fix line %d dropped (local coherence)",
                no,
            )
            continue
        accepted = trial

    if not accepted:
        logger.warning("[DAILY_STORY] spot fix produced nothing usable")
        return story, accepted

    fixed, notes = apply_spot_fixes(story, raw_fixes, only=accepted)
    # 定点改句后可能又带回重复立规等；再跑一轮本地结构 patch
    from app.services.daily_story.prompts import try_local_patch_daily_story_body

    fixed["_theme"] = theme
    patched, patch_notes = try_local_patch_daily_story_body(fixed)
    if patch_notes:
        fixed = patched
        notes.extend(patch_notes)
        logger.info(
            "[DAILY_STORY] local patch after spot fix: %s",
            ",".join(patch_notes),
        )
    if isinstance(fixed, dict):
        fixed.pop("_theme", None)
        fixed.pop("_story_type", None)
    try:
        validate_daily_story_json(fixed, phase="full")
    except ValueError as exc:
        logger.warning(
            "[DAILY_STORY] spot fix+patch still breaks hard card, keep pre-fix: %s",
            exc,
        )
        return story, accepted
    attach_daily_story_quality(fixed, theme=theme)
    logger.info("[DAILY_STORY] spot fix applied: %s", "，".join(notes))
    return fixed, accepted


def polish_daily_story_wording_iteratively(
    story: dict,
    client: Any,
    theme: str,
    *,
    type_code: str | None = None,
    max_rounds: int = 3,
    coherence_checker: Callable[[dict, int], bool] | None = None,
) -> tuple[dict, int]:
    """独立童语化润色：规则检测→Flash 改措辞→硬卡/衔接/回滚，可反复多轮。

    返回 (润色后的故事, 接受的行数合计)。可单独调用，也会被
    run_daily_story_review 在正式审读前调用一次。
    """
    polish = getattr(client, "polish_daily_story_wording", None)
    if not callable(polish):
        return apply_sibling_address_rules(story), 0

    def _sense_drift_lines(s: dict) -> set[int]:
        return {
            int(no)
            for it in collect_wording_issues(s, type_code=type_code)
            if it.get("kind") in (
                "感官换判据",
                "对妈硬质问",
                "复读开场",
                "起名开脱",
            )
            for no in it.get("lines") or []
        }

    def _skip_coh(issues: list[dict[str, Any]]) -> set[int]:
        return {
            int(no)
            for it in issues
            if it.get("kind") in (
                "感官换判据",
                "对妈硬质问",
                "复读开场",
                "起名开脱",
            )
            for no in it.get("lines") or []
        }

    total_accepted = 0
    issues = collect_wording_issues(story, type_code=type_code)
    # 有规则命中：只改被点行。先全句扫描会把性格口改成句位库。
    if not issues:
        raw = polish(theme, story, [], type_code=type_code, full_scan=True)
        story, accepted = _apply_fixes_greedily(
            story,
            raw,
            theme=theme,
            coherence_checker=coherence_checker,
            skip_coherence=_sense_drift_lines(story),
            conservative=True,
        )
        total_accepted += len(accepted)
        if accepted:
            logger.info(
                "[DAILY_STORY] wording full-scan polish accepted=%d",
                len(accepted),
            )
        story = apply_sibling_address_rules(story)
        return story, total_accepted

    for _ in range(max(1, max_rounds)):
        issues = collect_wording_issues(story, type_code=type_code)
        if not issues:
            break
        allowed = _fixable_body_lines(issues, story)
        if not allowed:
            break
        raw = polish(
            theme,
            story,
            issues,
            type_code=type_code,
            full_scan=False,
        )
        story, accepted = _apply_fixes_greedily(
            story,
            raw,
            theme=theme,
            allowed=allowed,
            coherence_checker=coherence_checker,
            skip_coherence=_skip_coh(issues),
        )
        if not accepted:
            break
        total_accepted += len(accepted)
        logger.info(
            "[DAILY_STORY] wording polish round accepted=%d total=%d",
            len(accepted),
            total_accepted,
        )
    story = apply_sibling_address_rules(story)
    return story, total_accepted


def run_daily_story_review(
    client: Any,
    theme: str,
    story: dict,
) -> dict:
    """审读→定点修→复审→（remaining 可修时）再补一轮定点修，全程固定次数。

    审读与好笑评估合并为一次 LLM 调用（review_daily_story_issues 返回
    (issues, humor)）；每次正文发生定点修改后，以最终正文最后一次审读的
    humor/semantic 结果为准并绑定正文摘要。客户端不支持审读则只走程序检查。
    """
    if not isinstance(story, dict) or not _dialogue(story):
        return story

    review = getattr(client, "review_daily_story_issues", None)
    spot_fix = getattr(client, "spot_fix_daily_story", None)
    coherence = getattr(client, "check_local_coherence", None)

    def _coherence_ok(s: dict, no: int) -> bool:
        if not callable(coherence):
            return True
        rows = _dialogue(s)
        prev = str(rows[no - 2].get("line") or "").strip() if no >= 2 else ""
        revised = (
            str(rows[no - 1].get("line") or "").strip()
            if 1 <= no <= len(rows)
            else ""
        )
        next_line = (
            str(rows[no].get("line") or "").strip()
            if no < len(rows)
            else ""
        )
        return bool(coherence(prev, revised, next_line))

    from app.services.daily_story.story_types import resolve_story_type_code

    type_code = resolve_story_type_code(story, theme=theme)
    story = apply_local_wording_sanitization(
        story,
        theme=theme,
        type_code=type_code,
    )
    story, polish_n = polish_daily_story_wording_iteratively(
        story,
        client,
        theme,
        type_code=type_code,
        max_rounds=2,
        coherence_checker=_coherence_ok,
    )
    if polish_n:
        logger.info(
            "[DAILY_STORY] wording polish applied %d line(s) before review",
            polish_n,
        )

    humor_seen: dict[str, Any] | None = None
    semantic_review_completed = False

    def _run_review(s: dict) -> list[dict[str, Any]]:
        nonlocal humor_seen, semantic_review_completed
        # 每次整篇复审都以当前正文为唯一依据；最终稿未返回 humor 时必须待审，
        # 不能回退沿用上一版正文的好笑分。没有实际调用 LLM 审读时也不能伪造
        # semantic_pass=True，只能保留“语义待审”。
        humor_seen = None
        semantic_review_completed = False
        issues: list[dict[str, Any]] = []
        for _ in range(REVIEW_FIRST_PASSES):
            if not callable(review):
                continue
            issues_, humor_ = review(theme, s)  # type: ignore[call-arg]
            semantic_review_completed = True
            issues = merge_issues(issues, issues_)
            if humor_:
                humor_seen = humor_
        return merge_issues(collect_local_issues(s), issues)

    issues = _run_review(story)
    if not issues:
        logger.info("[DAILY_STORY] review clean, no spot fix")
        return apply_review_to_quality(
            story,
            [],
            humor=humor_seen,
            bind_review=semantic_review_completed,
        )

    logger.info(
        "[DAILY_STORY] review found %d issue(s): %s",
        len(issues),
        "；".join(f"{i['kind']}@{i['lines']}" for i in issues),
    )

    if callable(spot_fix):
        story, _ = _apply_fixes_greedily(
            story,
            spot_fix(theme, story, issues),
            theme=theme,
            coherence_checker=_coherence_ok,
        )

    remaining = _run_review(story)
    if remaining:
        logger.warning(
            "[DAILY_STORY] review remaining %d issue(s) after spot fix",
            len(remaining),
        )
        # 第二轮定点修：remaining 含可修正文行（开场片头/末段闭环除外）时
        # 再修一轮，修不掉的才扣分——避免「标了重复却只扣分不修」。
        if callable(spot_fix):
            allowed = _fixable_body_lines(remaining, story)
            if allowed:
                story, accepted = _apply_fixes_greedily(
                    story,
                    spot_fix(theme, story, remaining),
                    theme=theme,
                    allowed=allowed,
                    coherence_checker=_coherence_ok,
                )
                if accepted:
                    # 第二轮正文已经改变：必须对最终版本完整复审，不能沿用修前
                    # remaining 或首轮好笑分。
                    remaining = _run_review(story)
    return apply_review_to_quality(
        story,
        remaining,
        humor=humor_seen,
        bind_review=semantic_review_completed,
    )
