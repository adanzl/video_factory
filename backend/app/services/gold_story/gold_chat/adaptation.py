"""Build explicitly authorized adaptations inside the normal conversion pipeline."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from typing import Any

VERSION = "authorized_adaptation_pipeline_v4"
GENERATE_SYSTEM = (
    "你为现有金故事流水线规划用户明确授权的改编素材，不写最终对话稿，不写检测结论。"
    "根据original_source和approval_note组织可拍的完整小故事。严格遵守授权范围："
    "允许精简的只删重复追问和枝节，保留起因、因果、误会与核心揭晓；"
    "允许画面加评论段子改编的，可以补自然的铺垫问答与反应，但必须说明是戏剧化改编，不称原片真实发言。"
    "不能把两个备选评论拼成原片连续发生的事件，不添加无关活动、证人、重大后果或第二个新段子。"
    "approval_note明确排除的评论、情节和句子一律不得借给任何角色，不能以戏剧化为由重新加入。"
    "不能只摘一句包袱或一问一答就结束，也不能靠重复提问、附和、解释同一个笑点凑长。"
    "须有可表演的情境、不同信息的逐步推进、人物当下反应和有力收束，给正常完整成稿提供足够素材。"
    "两孩为灿灿（姐姐10岁）、昭昭（弟弟7岁），爸爸妈妈是其已成家的父母；这是固定家庭关系，不是四名可任意改身份的演员。"
    "两孩须自然轮流接话，禁止同一儿童连续堆叠多句后让另一孩子只在末尾附和；不能转移私有经历、责任或物权来轮换。"
    "不能让爸爸妈妈重新扮演未确定关系的初恋或相亲双方，不加婴儿或第三个孩子，不把孕产、成人车祸重伤救援、勒索欺凌或抽烟混混情境硬搬成儿童日常。"
    "故事主线须自然发生在家中；依赖饭店服务、商店、医院、课堂等外部地点和人员的核心情节不能通过改地名或改成父母身份硬搬回家。"
    "原角色的普通行为可由儿童承担时，优先让灿灿与昭昭承接核心对手戏，不把主戏主动改给爸妈再凑孩子旁观。"
    "来源中明确是妈妈提问，不要改成爸爸；必需的成年身份仍由家长保留，没有必要的家长不要额外加入。"
    "沿原有活动的信息一项项展开普通问答，每轮须增加不同对象或具体细节，允许设计围绕既有活动的感受与好奇。"
    "核心包袱在最后落地；不要开头先说包袱，再多轮解释或制定规矩，不补截止时间、交作业、报酬或睡觉等新任务新结果。"
    "原片已经发生的实际收束须保留为已经发生，不能改成我要/准备/下次等尚未执行的意愿；别让最后只剩一个计划。"
    "若提供original_observed_closing，必须输出original_actor_cast，将原片必需角色ID绑定到四名家庭角色，保留动作归属。"
    "程序会将这些原片可见收尾动作逐字附在素材后交独立审核，不用另写我要做该动作的台词代替它。"
    "家长只说当场具体的话，不用教/应该/记住等说教句式；示范歌词或一句话可直接示范，不另宣称我要教你。"
    "不能转述式串讲，须由各角色面对现场对象自然接话。"
    "不能用大段画面描写加一句问答代替完整对白素材。普通创作成稿的现有下限是12句，"
    "允许范围仍为12至24句；优先规划18至20个有不同实质信息的对话单元，每句平均15至18字，完整dialogue_material目标270字。"
    "不要先写12个极短句后再拆句补数；从一开始分配完整情境、不同追问与当下反应。每句至多24字。"
    "必须按event_outline覆盖完整主线，不能逐字从原文开头复制。先为核心揭晓和最后回应保留足够句位，"
    "再精简前置重复追问，绝不能写到预算用完就截掉结尾。"
    "对白用来逐步展开原有情境与包袱；不要再加“加班费”“客户”等新职场段子。"
    "年龄和生活场景要相容，不把10岁姐姐和7岁弟弟都放进幼儿园同班，用相容的生活场景承接既有活动。"
    "直接创作原段子所表达的生活场景，不把看原视频、讨论评论、排练段子做成新故事。"
    "原视频来源、网友评论、授权、真假录音等创作方式说明由流水线元数据和导出标签承载，"
    "严禁写进角色对白，不让角色解释这个是评论不是真录音，也不让妈妈指导孩子演一个段子。"
    "除非来源的核心事件本来就是拍摄排练，否则不要新增戏中戏或观看视频作为核心互动。"
    "只输出JSON：setting只写一至两句地点和必要可见动作，不写对白，不复述原片全部剧情。"
    "dialogue_material是唯一的问答素材，必须覆盖完整起因、推进、核心揭晓与收束，不能只给前半段。"
    "精简时将重复问答和旁枝删掉，不允许在setting另藏已删的问答，后续就不会再次膨胀。"
    "两孩须从头到尾实质参与，第二个孩子可承担原有的普通澄清追问，家长仅承担亲属身份必需的反应；"
    "不能让第二孩全程沉默只在最后附和，否则正常双孩规划会被迫增加无意义拍。"
    "dialogue_material为实际改编问答数组，每项只能用speaker与line，speaker必须严格为灿灿、昭昭、爸爸、妈妈之一，不加括号身份。"
    "必须满足原有篇幅门限：至少12个有效句，正文总字数至少216字，目标240至300字；每句绝不超过24字。"
    "普通短问答可以保留，但不能以原片短为由豁免字数；不能只拆原句、重复或补空泛应答凑篇幅。"
    "beat必须是非空字符串数组，每项描述一个有实质推进的拍，不能返回对象。"
    "素材先保留原有核心情节，不按库内旧分类的公式反过来添加剧情。后续正式H3会对实际素材重新分类，再走对应检测。"
    "这些是待审创作素材，最终正文仍由后续正常规划、成稿和检测决定。"
)
REVIEW_SYSTEM = (
    "独立复核用户授权的改编素材，不预设生成者正确，不给最终质量分。"
    "逐项核对original_source、approval_note和candidate：改编是否在授权范围内，"
    "起因情境是否充分、是否有不同信息推动、核心包袱和指代是否正确，是否只是摘一句段子或堆重复话。"
    "原素材画面与评论可以按明确授权戏剧化，不能伪称原片实录，不能借此虚构别的核心事件。"
    "provenance由流水线声明创作方式，fictional_dramatization表示导出会明确标注虚构演绎。"
    "在这种已授权的戏剧化素材里，将评论的母子问答演成家庭对话、角色用第一人称描述改编情境，"
    "正是授权用途，不等于宣称原片真实发生，不能仅以新增发言或第一人称为由否定scope_supported。"
    "完整稿必须有新设计的普通铺垫、追问和情绪反应；只要围绕原有活动和同一包袱，"
    "就不能把多轮家庭问答、表达忙碌或自己的感受本身判为新增核心事件。"
    "区分具体新事件（如原文没有的交作业期限、额外报酬、出行结果）与同一情境的普通接话。"
    "合理的场景落地、普通问答衔接和既有活动的具体呈现可允许；仍须拒绝额外核心事件、"
    "被授权排除的另一版评论、新包袱、重大结果、角色年龄不合或改变原梗含义。"
    "允许精简时不要求保留已授权删除的重复问答；必须保留核心误会、因果、揭晓。"
    "source_scope.optional_to_omit_fact_indices是明确允许省略的枝节，不得因为没保留这些枝节就拒绝；"
    "它们不是必须删除的禁用内容。excluded_version_fact_indices才是本次不采用的其它版本。"
    "按授权让第二孩承接普通澄清、追问、质疑，并不等于冒认原孩子的私有经历；"
    "只有第一人称经历、受伤、责任、物权或父母专属权限真的转移，才是私有事实归属错误。"
    "人物年龄、发话者、第一人称经历和亲属权限必须正确。固定已成家父母和两名学龄孩子的家庭背景也必须成立。"
    "candidate.original_actor_cast用于承接original_observed_closing；核对原片实际动作、参与者、承受者及改编对白的归属一致，不能换人或提前改变结局。"
    "不能把父母当任意成年演员来扮演未成家的恋爱表白双方、孕妇产检，不能新增婴儿或第三孩，不能把成人车祸重伤救援、勒索欺凌或抽烟混混情境当作儿童日常。授权本身不是通过理由。"
    "地点也须适配家庭：原始核心事件依赖饭店服务、商店、医院、课堂等外部场所时应拒绝，不能只替换地点或工作人员称谓硬搬回家；家中主线仅提及外部地点不因此否决。"
    "仅输出JSON：pass、scope_supported、setup_complete、progression_complete、punchline_preserved均为布尔，"
    "issues只列必须修正的阻断问题，不放合规说明或提醒；无阻断问题时必须为空数组。"
    "有任何违反授权范围的问题时pass与对应维度必须为false，不能pass=true却列出违规。"
    "缺乏实质展开、不同信息或无法判断均须拒绝。"
)


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _observed_closing(record: Any, adaptation: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep original visible endings separate from newly authored speech."""
    if not isinstance(record, dict) or adaptation.get("edit_type") == "comment_joke_dramatization":
        return []
    source = record["source"]
    omitted = set(adaptation.get("excluded_original_fact_indices") or [])
    return [{"original_fact_index": index, "fact": deepcopy(fact)}
            for index, fact in enumerate(source["facts"], 1)
            if index in source.get("closing_fact_indices", []) and index not in omitted
            and fact.get("kind") == "observed"]



def _material_style_errors(material: list[dict[str, Any]]) -> list[str]:
    from app.services.gold_story.scene import collect_voice_errors, collect_narration_dialogue_errors, parent_line_looks_preachy
    errors = collect_voice_errors(material) + collect_narration_dialogue_errors(material)
    for index, unit in enumerate(material):
        if unit.get("speaker") in {"妈妈", "爸爸"} and parent_line_looks_preachy(str(unit.get("line") or "")):
            errors.append(f"dialogue[{index}] 家长台词像说教，须保留原意改为具体当场对白")
    return errors


def _repair_material_lines(material: list[dict[str, Any]], errors: list[str], original: str) -> list[dict[str, Any]] | None:
    import re
    from app.services.gold_story.collect import llm
    targets = {int(no) + 1 for error in errors for no in re.findall(r"dialogue\[(\d+)\]", error)}
    targets.update(index for index, unit in enumerate(material, 1) if not 1 <= len(str(unit.get("line") or "").strip()) <= 24)
    if not targets:
        return None
    response = llm._chat_json(
        "只定点修正指定行的长度或口语格式，不新增、删除、移动行，不换speaker，不改核心事实和收束。"
        "超长行压到20至22字，家长示范/回应改为具体现场对白，不使用教/应该/记住等说教表达；不要转述串讲。"
        "保留未指定行和全稿篇幅，不以截断句子修字数。仅输出JSON fixes数组，每项为no（1起始行号）和line。",
        json.dumps({"original_source":original,"material":material,"editable_lines":sorted(targets),"errors":errors},ensure_ascii=False))
    fixes = response.get("fixes")
    if not isinstance(fixes, list) or not fixes:
        return None
    result=deepcopy(material);seen=set()
    for fix in fixes:
        if not isinstance(fix,dict) or type(fix.get("no")) is not int or fix["no"] not in targets or fix["no"] in seen:
            return None
        line=fix.get("line")
        if not isinstance(line,str) or not 1<=len(line.strip())<=24:
            return None
        result[fix["no"]-1]["line"]=line.strip();seen.add(fix["no"])
    return result if seen == targets else None


def prepare_authorized_adaptation(row: dict[str, Any]) -> dict[str, Any]:
    """Generate and independently review input; never install a handwritten plan or acceptance."""
    from app.repositories import repo_gold_story
    from app.services.gold_story.collect import llm, source_record
    from .status import gold_chat_source_text
    from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN, chat_line_cap

    payload = row.get("payload") or {}
    adaptation = payload.get("gold_chat_adaptation")
    if adaptation is None:
        return row
    gold_chat_source_text(row)  # Validate authorization, source ID and original text digest first.
    if not isinstance(adaptation, dict):
        raise llm.ModelOutputError("授权改编记录无效")
    record = payload.get("source_fact_record")
    # Earlier editorial trials installed derived facts. Recover their preserved
    # originals in code, and keep that source immutable from this point on.
    if isinstance(record, dict) and record.get("model") == "user_authorized_editorial_adaptation":
        record = payload.get("source_fact_record_original") or adaptation.get("original_source_fact_record")
        if not isinstance(record, dict):
            raise llm.ModelOutputError("授权改编缺少保留的原始事实")
    if isinstance(record, dict):
        if record.get("record_hash") != source_record._content_hash(record):
            raise llm.ModelOutputError("授权改编的原始事实校验失败")
        original_source = source_record.format_source(record)
    else:
        original_source = str(row.get("story_raw") or payload.get("story_raw") or "")
    omitted = adaptation.get("excluded_original_fact_indices") or []
    scope = {"edit_type": adaptation.get("edit_type"),
             "optional_to_omit_fact_indices": omitted if adaptation.get("edit_type") == "source_condensation" else [],
             "excluded_version_fact_indices": omitted if adaptation.get("edit_type") == "comment_joke_dramatization" else []}
    observed_closing = _observed_closing(record, adaptation)
    signature = _hash({"version": VERSION, "source_id": row.get("source_id"),
                       "original_source": original_source, "original_sha256": adaptation["original_sha256"],
                       "approval_note": adaptation["approval_note"], "source_scope": scope,
                       "generate_policy": GENERATE_SYSTEM, "review_policy": REVIEW_SYSTEM})
    prepared = adaptation.get("pipeline_preparation") or {}
    if (isinstance(prepared, dict) and prepared.get("input_signature") == signature
            and prepared.get("candidate_hash") == _hash({"story_raw": adaptation.get("story_raw"),
                                                         "beat": prepared.get("beat")})
            and _review_passes(prepared.get("review"))
            and prepared.get("version") == VERSION
            and isinstance(prepared.get("classification"), dict)
            and prepared.get("classified_material_hash") == _hash(adaptation.get("story_raw"))):
        return row
    context = {"original_source": original_source, "approval_note": adaptation["approval_note"],
               "title": row.get("title"), "source_scope": scope,
               "original_observed_closing": observed_closing,
               "provenance": {"kind": "fictional_dramatization", "claims_original_recording": False,
                              "export_labels_authorized_adaptation": True}}
    # Use the normal H3 stage to read the whole event before writing a bounded
    # script. Otherwise the model tends to copy the long transcript from its
    # beginning and runs out of line slots before the reveal.
    outline = llm.structurize_story(
        title=str(row.get("title") or ""), story_raw=original_source, reviewed_material=True,
        source_role_ledger=source_record.compile_ledger(record) if isinstance(record, dict) else None,
        source_feedback=("本次为用户已授权的精简/改编选材。先看完整事件，归纳起因、必要升级、核心揭晓和最后实际回应。"
                         "不是逐条保留原片每个重复追问；不猜故意撒谎等动机，不增加剧情。授权："
                         + str(adaptation["approval_note"]) + "；删减范围：" + json.dumps(scope, ensure_ascii=False)),
    )
    generation_context = {**context, "event_outline": outline,
        "previous_native_failure": (payload.get("gold_chat_length_repair") or {}).get("previous_error"),
        "dialogue_budget": {"preferred_lines": [18, 20], "min_chars": 216, "target_chars": 270, "max_line_chars": 24,
                            "requirements": "每轮增加不同的已有情境信息，不硬拆句、不重复、不新增核心事实"}}
    if isinstance(record, dict):
        facts = record["source"]["facts"]
        omitted_ids = set(scope["optional_to_omit_fact_indices"] + scope["excluded_version_fact_indices"])
        generation_context["original_source"] = (
            "原片角色：" + json.dumps(record["source"]["actors"], ensure_ascii=False)
            + "\n本次选材视图（已按授权省略枝节；完整原文由独立审核保管）：\n"
            + "\n".join(f"{index}: {fact['text']}" for index, fact in enumerate(facts, 1) if index not in omitted_ids)
        )
    attempts: list[dict[str, Any]] = []
    feedback: dict[str, Any] = {}
    candidate: dict[str, Any] = {}
    reviewed: dict[str, Any] = {}
    format_repairs = 0
    semantic_failures = 0
    for attempt in range(4):
        candidate = llm._chat_json(GENERATE_SYSTEM, json.dumps({**generation_context, **feedback}, ensure_ascii=False))
        raw, beats = candidate.get("setting"), candidate.get("beat")
        material = candidate.get("dialogue_material")
        shape_issues: list[str] = []
        original_cast: dict[str, str] = {}
        if observed_closing:
            from app.services.gold_story.collect.source_roles import validate_cast
            try:
                original_cast = validate_cast(candidate.get("original_actor_cast"), source_record.compile_ledger(record))
            except llm.ModelOutputError as exc:
                shape_issues.append(str(exc))
        if not isinstance(raw, str) or not raw.strip():
            shape_issues.append("setting必须提供非空场景文字；所有问答只在dialogue_material中提供")
        if (not isinstance(beats, list) or not beats
                or any(not isinstance(item, str) or not item.strip() for item in beats)):
            shape_issues.append("beat必须为非空字符串数组，不是对象数组或其他字段名")
        cap = chat_line_cap(str(row.get("structure_type") or ""))
        if not isinstance(material, list):
            shape_issues.append("完整问答素材dialogue_material必须是数组")
        else:
            if not CHAT_LINE_COUNT_MIN <= len(material) <= cap:
                shape_issues.append(f"完整问答素材须满足现有{CHAT_LINE_COUNT_MIN}至{cap}句范围，当前{len(material)}句")
            for index, unit in enumerate(material, 1):
                if not isinstance(unit, dict):
                    shape_issues.append(f"第{index}条素材必须是speaker/line对象")
                    continue
                if unit.get("speaker") not in {"灿灿", "昭昭", "爸爸", "妈妈"}:
                    shape_issues.append(f"第{index}条speaker无效：{unit.get('speaker')}")
                line = unit.get("line")
                if not isinstance(line, str) or not 1 <= len(line.strip()) <= 24:
                    shape_issues.append(f"第{index}条line须1至24字，当前{len(line.strip()) if isinstance(line, str) else '非字符串'}")
        if isinstance(material, list) and all(isinstance(unit,dict) and isinstance(unit.get("line"),str) for unit in material):
            style_errors = _material_style_errors(material)
            localized_errors = shape_issues + style_errors
            if localized_errors:
                repaired = _repair_material_lines(material, localized_errors, original_source)
                if repaired is not None:
                    material = repaired
                    candidate["dialogue_material"] = repaired
                    shape_issues = [error for error in shape_issues if "条line须1至24字" not in error]
                    style_errors = _material_style_errors(material)
                    attempts.append({"attempt":attempt+1,"phase":"material_line_format_repair","remaining_errors":style_errors})
            shape_issues.extend(style_errors)
        if isinstance(material, list) and not shape_issues:
            from app.services.gold_story.gold_chat.validate import gold_chat_body_length_errors
            shape_issues.extend(gold_chat_body_length_errors({"dialogue": material}))
        if shape_issues:
            format_repairs += 1
            reviewed = {"pass": False, "issues": shape_issues}
            attempts.append({"attempt": attempt + 1, "candidate_hash": _hash(candidate), "review": reviewed})
            current_chars = sum(len(str(unit.get("line") or "").strip()) for unit in material if isinstance(unit, dict)) if isinstance(material, list) else 0
            feedback = {"previous_candidate": candidate, "required_corrections": reviewed,
                        "body_length_feedback": {"current_chars": current_chars, "minimum_chars": 216,
                            "missing_chars": max(0, 216-current_chars), "target_chars": 270},
                        "repair_instruction": "修正字段与篇幅：优先18至20句，每句平均15至18字，总目标270字；不能只多补一两字，不能重复、硬拆或新增核心事实。"}
            if format_repairs > 2:
                break
            continue
        assert isinstance(material, list) and isinstance(raw, str) and isinstance(beats, list)
        material_text = "\n".join(unit["speaker"] + "：" + unit["line"].strip() for unit in material)
        candidate = {"story_raw": raw.strip() + "\n\n【经审核后供正常成稿的改编问答素材】\n" + material_text, "beat": beats}
        if observed_closing:
            candidate["original_actor_cast"] = original_cast
            candidate["story_raw"] += ("\n\n【原片已发生的可见收尾，保留原参与者】\n角色绑定："
                + json.dumps(original_cast, ensure_ascii=False)
                + "\n" + "\n".join(item["fact"]["text"] for item in observed_closing))
        reviewed = llm._chat_json(REVIEW_SYSTEM, json.dumps({**context, "candidate": candidate}, ensure_ascii=False))
        attempts.append({"attempt": attempt + 1, "candidate_hash": _hash(candidate), "review": reviewed})
        if _review_passes(reviewed):
            break
        semantic_failures += 1
        feedback = {"previous_candidate": candidate, "required_corrections": reviewed,
                    "repair_instruction": "按独立复核修正全部问题，尤其补足核心揭晓并按授权精简可删枝节。仍保留有实质推进的完整故事，不补新包袱。"}
        if semantic_failures >= 2:
            break
    if not _review_passes(reviewed):
        raise llm.ModelOutputError("授权改编规划复核未通过：" + json.dumps(reviewed, ensure_ascii=False))
    beats = candidate["beat"]
    classification = llm.structurize_story(
        title=str(row.get("title") or ""), story_raw=candidate["story_raw"], reviewed_material=True,
        source_feedback="这是已独立审核的授权改编实际素材。按实际事件分类，不沿用旧分类，不为匹配某个类型补剧情；仍执行正常分类置信度与后续H4检测。",
    )
    if not classification.get("mechanism") or not classification.get("structure_type"):
        raise llm.ModelOutputError("授权改编实际素材缺少正常H3分类结果")
    execution_record = None
    assert isinstance(material, list)
    if isinstance(record, dict):
        names = list(dict.fromkeys(unit["speaker"] for unit in material))
        names = list(dict.fromkeys(names + list(original_cast.values())))
        actor_ids = {name: f"S{index}" for index, name in enumerate(names, 1)}
        execution_record = {
            "version": source_record.VERSION, "model": source_record.EXECUTION_MATERIAL_MODEL,
            "input_video_sha256": record.get("input_video_sha256"), "event_window": record.get("event_window"),
            "source": {"has_complete_event": True, "confidence": 1.0, "source_type": "mixed",
                "source_story": candidate["story_raw"], "material_text_hash": _hash(candidate["story_raw"]),
                "actors": [{"id": actor_ids[name], "kind": "child" if name in {"灿灿", "昭昭"} else "parent",
                            "label": name + "（授权改编中的演员角色）"} for name in names],
                "facts": [{"actor_ids": [actor_ids[unit["speaker"]]], "performer_ids": [actor_ids[unit["speaker"]]],
                           "text": unit["speaker"] + "：" + unit["line"].strip(), "kind": "spoken", "required": True,
                           "evidence_time_sec": None, "evidence_time_status": "reviewed_adaptation_not_original_av"}
                          for unit in material],
                "closing_fact_indices": [len(material)], "critical_uncertainties": [],
                "reason": "程序逐字投影已独立审核的授权改编素材；不是新的原片声画识别结果。"},
            "evidence": {"kind": "reviewed_authorized_material", "original_record_hash": record["record_hash"],
                         "claims_original_recording": False, "review": deepcopy(reviewed)},
        }
        for item in observed_closing:
            fact = deepcopy(item["fact"])
            def mapped_ids(key: str) -> list[str]:
                return [actor_ids[original_cast[owner]] for owner in fact.get(key, [])]
            # Actor IDs belong to the execution registry; keep the exact source
            # text and its index as provenance rather than inventing an action.
            original_text = fact["text"]
            fact["text"] = re.sub(r"(?<![A-Za-z0-9_])S\d+(?![A-Za-z0-9_])", lambda match: actor_ids[original_cast[match[0]]]
                                  if match[0] in original_cast else match[0], original_text)
            fact["actor_ids"] = mapped_ids("actor_ids")
            if "performer_ids" in fact:
                fact["performer_ids"] = mapped_ids("performer_ids")
            fact.update(original_text=original_text, original_fact_index=item["original_fact_index"],
                        original_record_hash=record["record_hash"], required=True)
            execution_record["source"]["facts"].append(fact)
        if observed_closing:
            execution_record["source"]["closing_fact_indices"] = list(range(len(material) + 1,
                len(execution_record["source"]["facts"]) + 1))
        execution_record["record_hash"] = source_record._content_hash(execution_record)
    updated = {**deepcopy(adaptation), "story_raw": candidate["story_raw"],
               "pipeline_preparation": {"version": VERSION, "input_signature": signature,
                   "candidate_hash": _hash({"story_raw": candidate["story_raw"], "beat": beats}), "beat": beats, "review": reviewed, "attempts": attempts,
                   "classification": classification, "classified_material_hash": _hash(candidate["story_raw"]),
                   "execution_source_record": execution_record, "source_event_outline": outline}}
    patch = {"gold_chat_adaptation": updated, "scene_contract": None, "dialogue_seed": [],
             "beat": classification.get("beat") or beats, "gold_chat_rebuilt_source_audit": None,
             "structure_confidence": classification.get("structure_confidence"),
             "structure_mapping_note": classification.get("structure_mapping_note"),
             "funny_why": classification.get("funny_why"),
             "gold_chat_adaptation_contract_sha256": None, "source_execution_plan_alignment": None,
             "gold_chat_stale": True}
    if record is not None:
        patch["source_fact_record"] = deepcopy(record)
    gid = int(row.get("id") or 0)
    core = str(classification.get("conflict_core") or row.get("conflict_core") or "")
    if gid:
        repo_gold_story.patch_story_payload(gid, patch)
        repo_gold_story.update_mechanism_and_structure(gid, mechanism=classification["mechanism"], structure_type=classification["structure_type"])
        repo_gold_story.update_conflict_core(gid, core)
    return {**row, "mechanism": classification["mechanism"], "structure_type": classification["structure_type"],
            "conflict_core": core, "payload": {**deepcopy(payload), **patch}}


def _review_passes(review: Any) -> bool:
    return (isinstance(review, dict)
            and all(review.get(key) is True for key in ("pass", "scope_supported", "setup_complete",
                                                       "progression_complete", "punchline_preserved"))
            and review.get("issues") == [])
