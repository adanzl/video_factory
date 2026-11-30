"""按原始行选择完整事件，正文由代码拷贝，禁止整理时改写或截掉揭晓。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import llm

VERSION = "literal_source_event_v2"


def _index(value: Any, size: int, label: str) -> int:
    if type(value) is not int or not 1 <= value <= size:
        raise llm.ModelOutputError("source event invalid " + label)
    return value


def select_event(*, transcript: str, feedback: str = "", title: str = "") -> dict[str, Any]:
    source = transcript.strip()
    if not source or len(source) > 12000:
        raise llm.ModelOutputError("source event evidence budget invalid")
    lines = source.splitlines()
    indexed = [{"line": i + 1, "text": text} for i, text in enumerate(lines)]
    payload: Any = {"selection_hint": title.strip()[:300], "source_lines": indexed} if title.strip() else indexed
    data = llm._h0c_chat_json(
        "你是原始转写事件定位员。只返回原文行号，不改写正文，不分配未知说话人。"
        "先区分完整事件，再选择含有明确问题或起因、关键回应及实际收束的一件事。"
        "若有selection_hint，只用于识别本次选题关注哪件事；事实仍只以source_lines为准，不能补入标题独有的人物、动作或结局。"
        "当前问题尚未解决时，继续追问、揭穿、改口、身份揭晓和最终回应属于同一事件，必须包含。"
        "不能在找到物品、拿出照片、念出分数、表达想哭等中间状态截断，若后面有同事件解释或揭晓必须保留。"
        "短问答已有具体回答即可收束，不要求新增升级、动作或他人再回应。"
        "补回前因不等于把片尾包装也当结局；未被人物实际讨论的祝福、歌词、水印和引流不得冒充角色发言或收束。"
        "选段开头须覆盖触发这次回应的问题；开场预告与后文重复时按实际事件顺序选择。"
        "优先选择已有完整冲突与反转的事件，不因事件后半段更短或更易理解就丢掉关键前因。"
        "只可把确无事件含义的水印、广告、孤立乱码列入noise_lines；真实人物、否定、数量、问答和结果不可删除。"
        "other_events列出其它完整事件范围，并说明所选事件为何可以自足。前后场主题相关或有历史因果，不等于必须合并。"
        "若后场已在原话中完整重新交代必要前因，并有自己的问题、回应及收束，可独立选后场；不能依赖被排除段中尚未交代的事实。"
        "未被标明为噪声或其它完整事件的范围外原文仍会保留，不得默默截去前因或揭晓。"
        "不清楚的关键事实不能靠猜；无法确认完整事件时has_complete_event=false，recognition_uncertain说明是否因识别含混。"
        "opening_line是实际起因/问题，closing_line是最后实际回应/揭晓；required_lines只标本事件不可缺的关键事实，不是所有有意义句子的清单。"
        "寒暄、与主线无关的词语解释和同义重复追问可不列为必保行，但不得把它们改称噪声删除；交换条件、接受或拒绝条件的回应、关键数量、否定、揭晓及最后回应仍必须保留。"
        "start_line到end_line须连续包含这些行，不得跨场景拼接。confidence为识别与事件定位可信度，不是幽默评分。"
        '只输出JSON：{"has_complete_event":true或false,"recognition_uncertain":true或false,'
        '"start_line":1,"end_line":5,"opening_line":1,"closing_line":5,"required_lines":[1,3,5],'
        '"noise_lines":[{"line":2,"reason":"原文依据"}],"other_events":[{"start_line":6,"end_line":9,"reason":"另一个完整事件的依据"}],"confidence":0.9,"source_type":"field|tutorial|mixed","reason":"原文依据"}。',
        json.dumps(payload, ensure_ascii=False) + ("\n上轮校验反馈，不是来源事实：" + feedback[:2500] if feedback else ""),
    )
    complete = llm._response_bool(data, "has_complete_event", "source event")
    uncertain = llm._response_bool(data, "recognition_uncertain", "source event")
    reason = llm._response_reason(data, "reason", "source event")
    confidence = llm._response_score(data, "confidence", "source event")
    if not complete:
        raise llm.SourceRejected("H0c source_unusable: no complete source event: " + reason,
                                 recognition_uncertain=uncertain)
    if confidence < 0.35:
        raise llm.SourceRejected(f"H0c low repair_confidence={confidence:.2f}", recognition_uncertain=True)
    if uncertain:
        raise llm.SourceRejected("H0c source_unusable: critical source facts uncertain: " + reason,
                                 recognition_uncertain=True)
    first = _index(data.get("start_line"), len(lines), "start_line")
    last = _index(data.get("end_line"), len(lines), "end_line")
    opening = _index(data.get("opening_line"), len(lines), "opening_line")
    closing = _index(data.get("closing_line"), len(lines), "closing_line")
    if not first <= opening <= closing <= last:
        raise llm.ModelOutputError("source event anchors outside range")
    required = data.get("required_lines")
    if (not isinstance(required, list) or not required
            or any(type(i) is not int or not first <= i <= last for i in required)
            ):
        raise llm.ModelOutputError("source event invalid required lines")
    required = sorted(set(required) | {opening, closing})
    noise_rows = data.get("noise_lines")
    if not isinstance(noise_rows, list):
        raise llm.ModelOutputError("source event invalid noise lines")
    noise: set[int] = set()
    for row in noise_rows:
        if not isinstance(row, dict):
            raise llm.ModelOutputError("source event invalid noise item")
        idx = _index(row.get("line"), len(lines), "noise index")
        llm._response_reason(row, "reason", "source event noise")
        if idx in required:
            raise llm.ModelOutputError("source event noise removes required evidence: " + str(idx))
        noise.add(idx)
    other_rows = data.get("other_events", [])
    if not isinstance(other_rows, list):
        raise llm.ModelOutputError("source event invalid other events")
    other_lines: set[int] = set()
    excluded_events = []
    ignored_exclusions = []
    for event in other_rows:
        if not isinstance(event, dict):
            raise llm.ModelOutputError("source event invalid other event")
        begin = _index(event.get("start_line"), len(lines), "other event start")
        end = _index(event.get("end_line"), len(lines), "other event end")
        llm._response_reason(event, "reason", "source event other event")
        if begin > end:
            raise llm.ModelOutputError("source event invalid other event range")
        if not (end < first or begin > last):
            # 与所选原文重叠的“其它事件”不能用于删除正文；保留事实并记录冲突标注。
            ignored_exclusions.append(event)
            continue
        excluded_events.append(event)
        other_lines.update(range(begin, end + 1))
    proposed_range = [first, last]
    unexplained = [i for i, text in enumerate(lines, 1)
                   if text.strip() and i not in noise and i not in other_lines]
    if unexplained:
        first, last = min(first, min(unexplained)), max(last, max(unexplained))
    if any(first <= i <= last for i in other_lines):
        outside = [i for i in unexplained if not proposed_range[0] <= i <= proposed_range[1]]
        details = [{"line": i, "text": lines[i - 1][:100]} for i in outside[:20]]
        raise llm.ModelOutputError(
            "source event unexplained context crosses declared other event; "
            "unclassified_source_lines=" + json.dumps(details, ensure_ascii=False)
            + "; classify these original lines explicitly without silently deleting meaningful context"
        )
    source_type = data.get("source_type")
    if source_type not in {"field", "tutorial", "mixed"}:
        raise llm.ModelOutputError("source event invalid source type")
    kept = [i for i in range(first, last + 1) if i not in noise and lines[i - 1].strip()]
    if not kept or any(i not in kept for i in required):
        raise llm.ModelOutputError("source event required line missing")
    plan = {"version": VERSION, "source_hash": hashlib.sha256(source.encode()).hexdigest(),
            "start_line": first, "end_line": last, "proposed_range": proposed_range, "other_events": excluded_events,
            "ignored_overlapping_exclusions": ignored_exclusions,
            "opening_line": opening, "closing_line": closing,
            "required_lines": sorted(set(required)), "kept_lines": kept, "noise_lines": noise_rows,
            "source_type": source_type, "confidence": confidence, "reason": reason}
    return {"lines": [{"speaker": "未知", "text": lines[i - 1].strip(), "source_quote": lines[i - 1],
                       "status": "ok"} for i in kept],
            "speakers": ["未知"], "repair_confidence": confidence,
            "repair_notes": "原文行号选段；正文逐字保留，不生成或修写对白。", "unusable_lines": len(noise),
            "scene_line_indices": kept, "scene_evidence": reason, "event_plan": plan}


def review_event(*, transcript: str, repaired: str, plan: dict[str, Any]) -> dict[str, Any]:
    feedback = ""
    for attempt in range(2):
        try:
            return _review_event_once(transcript=transcript, repaired=repaired, plan=plan, feedback=feedback)
        except llm.ModelOutputError as exc:
            if not str(exc).startswith(("source event review", "source event invalid review", "source event invalid outside", "LLM source event")):
                raise
            if attempt:
                exc.retryable = False
                raise
            feedback = "上次审核JSON字段校验失败：" + str(exc) + "。仅纠正审核索引与两组分类的完整性，原文和候选不变；语义未通过仍应明确否定，不得默认放行。"
    raise AssertionError("unreachable event review retry")


def _review_event_once(*, transcript: str, repaired: str, plan: dict[str, Any], feedback: str) -> dict[str, Any]:
    source = transcript.strip()
    if plan.get("version") != VERSION or plan.get("source_hash") != hashlib.sha256(source.encode()).hexdigest():
        raise llm.ModelOutputError("source event plan evidence mismatch")
    lines = source.splitlines()
    kept = plan.get("kept_lines")
    if not isinstance(kept, list) or not kept:
        raise llm.ModelOutputError("source event plan missing kept lines")
    # 字面正文由代码生成；即使上游缓存被改写也不能继续生成故事。
    expected = "\n".join("未知：" + lines[_index(i, len(lines), "kept line") - 1].strip() for i in kept)
    if repaired.strip() != expected:
        raise llm.ModelOutputError("source event transcript was rewritten")
    review = llm._chat_json(
        "你是独立的原事件覆盖审核员。原文是唯一事实依据，候选只须保留其中一个完整事件。"
        "先从原文辨认候选所属事件，再独立定位该事件起因、关键回应、身份/原因揭晓和最后实际回应的原文行号。"
        "候选当前问题尚未解决时，完成它的后续揭穿和解释不可当成另一场景；不因候选通顺就认可其边界。"
        "候选若只保留找到、看到、哭、要饮料等中间状态，而漏掉原文已有的解释或揭晓，必须event_complete=false。"
        "必要前因指缺少后便无法理解当前问题及回答的事实，不是所有相关背景、伏笔、动机补充或后续影响。"
        "当前问题已经回答并实际收束，另场再发起新的问题，可分别成事；不能只因共用对象或存在因果关系就强制合并。"
        "例如已完整询问并揭晓考试成绩，后场另问某人为何躲房间，可是另一事件；但照片只说找到了而尚未揭晓照片里是谁，仍不能截断。"
        "opening_line和closing_line按完整原文独立判断，不能照抄候选边界；required_lines列出所有不可遗漏的关键发言。"
        "交换条件、对方接受或拒绝的回应以及关键数量均是必保事实；不是只保留要求而省略是否答应。"
        "同一物品争执引发情绪回应、让步、安抚或继续协商仍可能是同一因果链；不能因话题转到情绪又回到物品就当两件事。"
        "单独审核outside_events中每个被排除范围：候选能否只凭自身原话理解起因、关键回应、揭晓及收束。"
        "相关前后场若候选已完整复述所需前因，可自足；未在候选交代的必要事实仍只在被排除段时independent=false。"
        "other_event_checks须逐个返回原范围及独立性理由，不能照抄定位员的排除结论。"
        "另外独立寻找原文中的所有包装和杂质，不限于定位员已标记的excluded_noise。"
        "逐项核查excluded_noise；可理解的请求、回应、同意、数量、具体物品和交易过程即使不直接构成笑点，也不是噪声。"
        "discardable_source_lines列出原文所有确可删除的无义字串、水印、片尾包装行号，包含定位员遗漏但你独立确认的包装。"
        "meaningful_source_lines列出excluded_noise中实为有意义、必须保留的原话行号。"
        "两组须互斥，合计必须覆盖excluded_noise；额外discardable行号可来自原文其他位置。"
        "noise_review_reason分别解释分类依据；可删除行不应出现在required_lines或opening/closing锚点中。"
        "不能把同事件的协商、付款或情绪反应称作噪声；确为另一完整事件也只能走独立事件排除，不能混入噪声。"
        "faithful判断候选是否引入或改写事实；event_complete判断同一事件前因后果是否覆盖。"
        "不同完整事件、明确引流和无义杂质可以省略；不得因少了别的事件或少了来源本来没有的动作而拒绝。"
        '只输出JSON：{"faithful":true或false,"event_complete":true或false,"opening_line":1,'
        '"closing_line":5,"required_lines":[1,3,5],"discardable_source_lines":[],"meaningful_source_lines":[],"noise_review_reason":"两类依据","other_event_checks":[{"start_line":6,"end_line":9,"independent":true或false,"reason":"因果与指代依据"}],"reason":"逐项引用原文说明覆盖或缺失"}。',
        json.dumps({"source_lines": [{"line": i + 1, "text": text} for i, text in enumerate(lines)],
                    "candidate": repaired, "excluded_noise": plan.get("noise_lines", []), "outside_events": [{"start_line": row["start_line"], "end_line": row["end_line"]}
                                                                for row in plan.get("other_events", [])]}, ensure_ascii=False)
        + ("\n【上轮审核协议反馈，不是来源事实】\n" + feedback[:1500] if feedback else ""),
    )
    faithful = llm._response_bool(review, "faithful", "source event review")
    complete = llm._response_bool(review, "event_complete", "source event review")
    reason = llm._response_reason(review, "reason", "source event review")
    opening = _index(review.get("opening_line"), len(lines), "review opening")
    closing = _index(review.get("closing_line"), len(lines), "review closing")
    required = review.get("required_lines")
    if (not isinstance(required, list) or not required or opening > closing
            ):
        raise llm.ModelOutputError("source event review invalid anchors")
    for idx in required:
        _index(idx, len(lines), "review required line")
    needed = set(required) | {opening, closing}
    discardable = review.get("discardable_source_lines")
    meaningful = review.get("meaningful_source_lines")
    excluded_noise = {row["line"] for row in plan.get("noise_lines", [])}
    llm._response_reason(review, "noise_review_reason", "source event noise review")
    if (not isinstance(discardable, list) or not isinstance(meaningful, list)
            or any(type(i) is not int or not 1 <= i <= len(lines) for i in discardable)
            or any(type(i) is not int or i not in excluded_noise for i in meaningful)
            or set(discardable) & set(meaningful)
            or not excluded_noise.issubset(set(discardable) | set(meaningful))):
        details = {"excluded_noise": sorted(excluded_noise), "discardable_source_lines": discardable,
                   "meaningful_source_lines": meaningful}
        raise llm.ModelOutputError("source event review invalid noise partition; "
                                  + json.dumps(details, ensure_ascii=False)
                                  + "; meaningful_source_lines must classify only excluded_noise; "
                                  "both arrays must be disjoint and cover every excluded_noise index")
    if needed & set(discardable):
        raise llm.ModelOutputError("source event review contradictory required vs discardable source lines: " + str(sorted(needed & set(discardable))))
    needed.update(meaningful)
    outside = {(row["start_line"], row["end_line"]) for row in plan.get("other_events", [])}
    if outside:
        checks = review.get("other_event_checks")
        if not isinstance(checks, list) or len(checks) != len(outside):
            raise llm.ModelOutputError("source event review missing outside event checks")
        seen = set()
        for check in checks:
            if not isinstance(check, dict):
                raise llm.ModelOutputError("source event review invalid outside event check")
            span = (_index(check.get("start_line"), len(lines), "outside start"),
                    _index(check.get("end_line"), len(lines), "outside end"))
            if span not in outside or span in seen:
                raise llm.ModelOutputError("source event review invalid outside event range")
            seen.add(span)
            independent = llm._response_bool(check, "independent", "source event boundary")
            why = llm._response_reason(check, "reason", "source event boundary")
            if not independent:
                needed.update(span)
                reason += "；被排除片段与当前事件相连：" + why
    missing = sorted(needed - set(kept))
    if missing or not faithful or not complete:
        details = "\n".join(str(i) + ":" + lines[i - 1] for i in missing)
        raise llm.TranscriptRepairRejected("transcript repair unfaithful: incomplete source event: " + reason
                                          + ("\n必须保留的原文：" + details if details else ""))
    return {**review, "event_plan_version": VERSION, "omitted_event_evidence": [], "required_source_lines": sorted(needed)}
