"""一次声画识别形成稳定来源事实；后续模型只在同一份来源上改编、审核。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any

from . import source_media
from .llm import ModelOutputError, ModelOutputTruncated, SourceRejected

VERSION = "source_facts_v1"
_PROMPT = (
    "你只整理原片的来源事实，不写剧本，不判断结构公式，也不审核候选稿。输入没有其它模型的人物目录。"
    "从视频中选一件完整、自足的小故事；起因、关键回应/揭晓和实际收束都要保留。"
    "可以压缩重复问话、寒暄和旁观反应，不把原片每句台词当成不同事实；不拼接不同事件。"
    "长片可选较短的一场。后场已经完整复述必要前因时可单独选后场；不能截在尚待解释的中间状态。"
    "原片预告或重复字幕只按真实剧情记录一次，按事件发生顺序整理，不照搬剪辑包装顺序。"
    "原始作者标题只用于辨认原片已经存在的关系；夸张标题或人物的指控不等于已证实事实。"
    "角色用S1/S2匿名编号，kind为parent/child/adult_other/unknown。只列所选事件关键事实必需的人物，"
    "同义旁观追问者不需逐人列出，不能为凑人数引入照片或叙述中未真实出现的新人物。"
    "同时判断infant_centered：所选原始故事是否以婴儿为核心人物，围绕婴儿的动作、表情、婴语或与照护者的互动构建；是则true。"
    "这是原始故事主体筛选，不是改编可行性判断；即便笑、哭、亲吻等普通动作能换成学龄孩子，也不能把婴儿主体判为false。"
    "婴儿仅被提及、背景出现或为旁支人物，主事件由其他人物构成时填false；不因宝宝/宝贝昵称、幼儿园孩子或没有台词就猜是婴儿。"
    "infant_centered_reason说明原片中的主体身份和所选事件依据，不凭标题猜年龄。"
    "另按固定家庭背景判断excluded_theme，只选none/pregnancy/adult_romance/adult_accident_rescue/bullying_extortion/family_background_mismatch/non_home_scene。"
    "non_home_scene：核心事件依赖饭店服务、商店交易、医院就诊、学校课堂等家庭以外的场所、工作人员或设施；当前用途只接受自然发生在家中的故事，不准把服务生改家长、改地点名称硬搬。"
    "按实际核心事件地点判断，不按标题关键词或随手拍摄背景猜测；在家谈论外部地点而主线是家中互动的，不因此排除。"
    "pregnancy：所选故事以备孕、怀孕、产检、分娩或月子等为主题；adult_romance：成人初恋表白、相亲、确认恋爱关系等主戏；"
    "adult_accident_rescue：成人车祸、重伤流血、搬运救援等不适合学龄儿童家庭日常的主戏；family_background_mismatch：必须新增婴儿、第三孩或改变固定亲属关系才能成立。"
    "bullying_extortion：校园或社会勒索、围堵威胁索财、抽烟混混、欺凌报复等主戏，不是普通家常拌嘴或玩具互动。"
    "爸爸妈妈是已经成家的父母，昭昭7岁、灿灿10岁是姐弟，不是四名可任意换身份的演员；有孩子旁观或帮忙不改变成人主题。"
    "不得把父母演未成家的恋爱双方、把成人事故救援者硬换成儿童来判断可用。仅普通儿童提问出生、普通磕碰或父母日常关怀不是这些排除主题。"
    "theme_reason引用原片具体事件说明依据；不命中时excluded_theme=none。"
    "每个实体补entity_type=human/animal/object、participation=active/mentioned/background。动物与物品不是人类演员；仅被提及或无独立言行者不得强行出场。"
    "每个事实补performer_ids，明确真正说话或执行的主体，不把物主、受影响者及仅提及对象全部当执行者；电话两端实际不同的发声者必须分别登记。"
    "关键发话者即使不在镜头内也须登记来源人物，并在该事实actor_ids/performer_ids中列出；不能把指令只写成画外音却漏掉发话人。身份不明可用unknown，不推断职业或亲属；主体确实无法分清时记录critical_uncertainties，不强行补人。"
    "source_story与facts都用S编号指代人物，保留各自亲属/功能关系；不要依影视剧记忆猜名字。"
    "事实写事件含义和可核实的角色分工，不凭语式推断主动揭示、试探或此前不知等心理结论；提问后回应或确认可归纳为同一问答确认事实，不把可改写的句式变成新的硬事实。事实的actor_ids表示事情涉及或属于谁，不等于每个字是谁念的。孩子报母亲分数不等于孩子得该分数；"
    "普通转述可归纳为事实，不能混淆请求者与拒绝者、提问者与被问者、物主与索取者。"
    "物件实际检查可能证实此前看似错误的回答；必须按真实揭示分别记录猜测、检查结果及随后状态变化，不凭物品用途或常识改写成预期内容。"
    "同一事实中不同阶段或先否后认不能合并成单一结论；不同答案与实际收束不能因为听起来不合理而省略。"
    "数字、否定、条件、接受/拒绝与最后回应是关键事实。含混短语须结合前后状态归纳完整语义，不只抄字串让后续再猜：没考过可能指没通过，不等于没参加或否认成绩；有人低分不等于现场出现另一张卷子。只有口头要求/答应不能写成已执行。"
    "区分原声、可见动作、明确报告剧情的说明字幕。说明字幕说已购买，可记录其所报告的购买剧情，"
    "不要求另有付款镜头；不能增加价款或付款方式。剪辑内心戏、吐槽、歌词、水印、引流不能当事实或角色原话。"
    "原片有明确手持/接过/喝的状态可以记录；看不清谁主动移交时只记可见结果，不猜杯子身份或主观动机。"
    "不必逐句转写原话，不凭高低声线机械分人。不可确定的非关键措辞或语气不构成critical_uncertainties；"
    "只有影响主体、否定、数量、因果或收束的真实不确定性才列入，不能猜补。"
    "evidence_time_sec只作辅助定位，用当前半速输入局部秒数；无法可靠定位时填null，不猜时间。事实依据可以来自同原片对往事的明确复述。"
    "closing_fact_indices是facts数组中实际收束事实的1起始整数索引。required只标不能省略的不同关键事实。"
    "source_type只选field、tutorial、mixed中的一个；fact.kind只选spoken、observed、reported_narration、allegation、denial中的一个。"
    "类型值不得使用竖线拼接或数组；同一事实同时含说话和可见动作时，按主要依据选一个类型，完整事实文本仍保留。"
    "输出一个完整JSON对象，字段不得省略："
    '{"has_complete_event":true,"confidence":0.9,"source_type":"field",'
    '"infant_centered":false,"infant_centered_reason":"所选事件的主体身份与原片依据",'
    '"excluded_theme":"none","theme_reason":"原片具体主题与固定家庭适配依据",'
    '"source_story":"按原人物S编号写清完整事件，不凑字数",'
    '"actors":[{"id":"S1","kind":"child","entity_type":"human","participation":"active","label":"原片可见外观或原声明确的身份"}],'
    '"facts":[{"actor_ids":["S1"],"performer_ids":["S1"],"text":"原片的具体事实，明确主语、对象及是要求/答应/已发生/指控/否认",'
    '"kind":"observed","required":true,"evidence_time_sec":0}],'
    '"closing_fact_indices":[1],"critical_uncertainties":[],"reason":"完整性与来源依据"}。'
)


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def validate(data: Any, duration_sec: float) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ModelOutputError("source record must be object")
    if type(data.get("has_complete_event")) is not bool:
        raise ModelOutputError("source record has_complete_event missing boolean")
    if "infant_centered" in data:
        if type(data["infant_centered"]) is not bool:
            raise ModelOutputError("source record infant_centered must be boolean")
        if not isinstance(data.get("infant_centered_reason"), str) or not data["infant_centered_reason"].strip():
            raise ModelOutputError("source record infant_centered_reason missing")
    if "excluded_theme" in data:
        if not isinstance(data["excluded_theme"], str) or data["excluded_theme"] not in {"none", "pregnancy", "adult_romance", "adult_accident_rescue", "bullying_extortion", "family_background_mismatch", "non_home_scene"}:
            raise ModelOutputError("source record excluded_theme invalid")
        if not isinstance(data.get("theme_reason"), str) or not data["theme_reason"].strip():
            raise ModelOutputError("source record theme_reason missing")
    confidence=data.get("confidence")
    if not isinstance(confidence,(int,float)) or isinstance(confidence,bool) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ModelOutputError("source record confidence invalid")
    for field in ("source_story","reason"):
        if not isinstance(data.get(field),str) or not data[field].strip():
            raise ModelOutputError("source record missing " + field)
    if not isinstance(data.get("source_type"), str) or data["source_type"] not in {"field","tutorial","mixed"}:
        raise ModelOutputError("source record source_type invalid")
    actors=data.get("actors")
    if not isinstance(actors,list):
        raise ModelOutputError("source record actors missing")
    known=set()
    for actor in actors:
        if (not isinstance(actor,dict) or not isinstance(actor.get("id"),str)
                or not re.fullmatch(r"S[1-9][0-9]*",actor["id"]) or actor["id"] in known
                or not isinstance(actor.get("kind"), str) or actor["kind"] not in {"parent","child","adult_other","unknown"}
                or not isinstance(actor.get("label"),str) or not actor["label"].strip()):
            raise ModelOutputError("source record actor invalid")
        if actor.get("entity_type", "human") not in {"human", "animal", "object"}:
            raise ModelOutputError("source record entity_type invalid")
        if actor.get("participation", "active") not in {"active", "mentioned", "background"}:
            raise ModelOutputError("source record participation invalid")
        known.add(actor["id"])
    facts=data.get("facts")
    if not isinstance(facts,list):
        raise ModelOutputError("source record facts missing")
    for index, fact in enumerate(facts, 1):
        if (not isinstance(fact,dict) or not isinstance(fact.get("text"),str) or not fact["text"].strip()
                or not isinstance(fact.get("kind"), str) or fact["kind"] not in {"spoken","observed","reported_narration","allegation","denial"}
                or type(fact.get("required")) is not bool or not isinstance(fact.get("actor_ids"),list)
                or any(not isinstance(v,str) or v not in known for v in fact["actor_ids"])):
            if not isinstance(fact, dict):
                details = "expected object"
            else:
                invalid = []
                if not isinstance(fact.get("text"), str) or not fact["text"].strip():
                    invalid.append("text must be nonempty string")
                if not isinstance(fact.get("kind"), str) or fact["kind"] not in {"spoken","observed","reported_narration","allegation","denial"}:
                    invalid.append("kind=" + repr(fact.get("kind"))[:100]
                                   + "; choose exactly one of spoken, observed, reported_narration, allegation, denial")
                if type(fact.get("required")) is not bool:
                    invalid.append("required must be boolean")
                if not isinstance(fact.get("actor_ids"), list) or any(not isinstance(v,str) or v not in known for v in fact.get("actor_ids", [])):
                    invalid.append("actor_ids must be a list of declared actor IDs: " + ",".join(sorted(known)))
                details = "; ".join(invalid)
            raise ModelOutputError(f"source record fact invalid at facts[{index}] (1-based): {details}")
        performers = fact.get("performer_ids", fact["actor_ids"])
        if (not isinstance(performers, list) or any(not isinstance(v, str) or v not in fact["actor_ids"] for v in performers)):
            raise ModelOutputError("source record performer_ids invalid")
        at=fact.get("evidence_time_sec")
        if at is None and fact.get("evidence_time_status") == "unverified":
            continue
        if not isinstance(at,(int,float)) or isinstance(at,bool) or not math.isfinite(at) or not 0 <= at <= duration_sec + 1:
            raise ModelOutputError("source record fact timestamp invalid")
    closing=data.get("closing_fact_indices")
    if (not isinstance(closing,list) or any(type(v) is not int or not 1 <= v <= len(facts) for v in closing)
            or (data["has_complete_event"] and (not facts or not closing))):
        raise ModelOutputError("source record closing facts missing or invalid: closing_fact_indices="
                               + repr(closing)[:160] + f"; expected 1-based indices within facts[1..{len(facts)}]"
                               + (" and at least one actual closing fact" if data["has_complete_event"] else ""))
    uncertain=data.get("critical_uncertainties")
    if not isinstance(uncertain,list) or any(not isinstance(v,str) or not v.strip() for v in uncertain):
        raise ModelOutputError("source record uncertainties missing or invalid")
    return data


def _content_hash(record: dict[str, Any]) -> str:
    return _hash({key:record[key] for key in ("version","model","input_video_sha256","event_window","source")})


def _read(path: Path, media: dict[str, Any], descriptor: dict[str, Any]) -> dict[str, Any]:
    record=json.loads(path.read_text())
    if (record.get("version") != VERSION or record.get("model") != source_media.MODEL
            or record.get("input_video_sha256") != media["original_sha256"]
            or record.get("event_window") != descriptor.get("event_window")
            or record.get("record_hash") != _content_hash(record)):
        raise ModelOutputError("source record cached identity mismatch")
    validate(record.get("source"),media["prepared_duration_sec"])
    return record


def _atomic(path: Path, value: dict[str, Any]) -> None:
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2))
    temporary.replace(path)



def _normalize_evidence_times(data: Any, duration_sec: float) -> None:
    """A guessed time is not usable evidence and must not trigger new source facts."""
    if not isinstance(data, dict) or not isinstance(data.get("facts"), list):
        return
    for fact in data["facts"]:
        if not isinstance(fact, dict):
            continue
        value = fact.get("evidence_time_sec")
        valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= duration_sec + 1
        if not valid:
            fact["evidence_time_reported"] = value
            fact["evidence_time_sec"] = None
            fact["evidence_time_status"] = "unverified"


def get_record(descriptor: dict[str, Any], *, force: bool=False) -> dict[str, Any]:
    media=source_media.prepare(descriptor)
    directory=Path(media["prepared_path"]).parent
    path=directory/(VERSION+'.json')
    reviewed=directory/(VERSION+'.reviewed.json')
    if reviewed.exists():
        return _read(reviewed,media,descriptor)
    if path.exists() and not force:
        return _read(path,media,descriptor)
    feedback=''
    for attempt in range(2):
        try:
            data=source_media.chat_json(_PROMPT, "只整理这份原片的来源事实，不输出任何改编稿。" + feedback,
                descriptor=descriptor,operation="gold_source_fact_record")
            _normalize_evidence_times(data, media["prepared_duration_sec"])
            validate(data,media["prepared_duration_sec"])
            if "infant_centered" not in data:
                raise ModelOutputError("source record infant_centered missing boolean; classify original story subject")
            if "excluded_theme" not in data:
                raise ModelOutputError("source record excluded_theme missing; classify original theme against fixed family context")
            _require_declared_speakers(data)
            proof=data.pop("_source_video_evidence")
            record={"version":VERSION,"model":source_media.MODEL,"input_video_sha256":media["original_sha256"],
                    "event_window":descriptor.get("event_window"),"source":data,"evidence":proof}
            record["record_hash"]=_content_hash(record)
            _atomic(path,record)
            return record
        except ModelOutputError as exc:
            if attempt or isinstance(exc,ModelOutputTruncated) or not exc.retryable:
                exc.retryable=False
                raise
            feedback='\n上次仅输出协议校验失败：'+str(exc)+'。修正字段结构，原片不变；不因协议反馈更改剧情或将不确定强行改为确定。'
    raise AssertionError("unreachable source record retry")


def _require_declared_speakers(data: dict[str, Any]) -> None:
    """Do not save a newly claimed usable source while its key voice has no actor."""
    if not data["has_complete_event"] or data["critical_uncertainties"]:
        return  # Genuine uncertainty remains an explicit content rejection.
    for no, fact in enumerate(data["facts"], 1):
        if (fact["required"] and fact["kind"] in {"spoken", "allegation", "denial"}
                and not fact.get("performer_ids", fact["actor_ids"])):
            raise ModelOutputError(
                f"source record required spoken fact[{no}] has no declared speaker; "
                "register the actual voice in actors and actor_ids/performer_ids, "
                "or report genuine identity uncertainty without inventing a role"
            )


def require_usable(record: dict[str, Any]) -> dict[str, Any]:
    data=record["source"]
    if data.get("infant_centered") is True:
        raise SourceRejected("source_infant_centered: 原始故事以婴儿为主体，直接未入选；"
                             + str(data.get("infant_centered_reason") or data.get("reason") or ""))
    if data.get("excluded_theme", "none") != "none":
        raise SourceRejected("source_theme_inapplicable:" + str(data["excluded_theme"]) + "：" + str(data.get("theme_reason") or "原故事主题与固定家庭背景不一致"))
    if not data["has_complete_event"]:
        raise SourceRejected("source_video_no_complete_event: "+data["reason"])
    if data["confidence"] < .35 or data["critical_uncertainties"]:
        raise SourceRejected("source_video_critical_uncertainty: "+';'.join(data["critical_uncertainties"] or [data["reason"]]),
                             recognition_uncertain=True)
    return data


def castable_role(role: dict[str, Any]) -> bool:
    return role.get("entity_type", "human") == "human" and role.get("participation", "active") == "active"


def compile_ledger(record: dict[str, Any]) -> dict[str, Any]:
    data=require_usable(record)
    roles={row["id"]:{"id":row["id"],"kind":row["kind"],"description":row["label"],"appearance":row["label"],
                      "entity_type":row.get("entity_type", "human"), "participation":row.get("participation", "active")}
           for row in data["actors"]}
    required=sorted({i for i,row in enumerate(data["facts"],1) if row["required"]} | set(data["closing_fact_indices"]))
    # Explicit required performers also include an essential passive body (for
    # example a child being carried). Stale participation must not hide it from
    # casting capacity. actor_ids alone still describe affected/mentioned people.
    required_performers={actor for i in required
                         for actor in data["facts"][i-1].get("performer_ids", [])}
    participation_repairs={}
    for actor in sorted(required_performers):
        role=roles[actor]
        if role["entity_type"] == "human" and role["participation"] != "active":
            participation_repairs[actor]=role["participation"]
            role["source_participation"]=role["participation"]
            role["participation"]="active"
    turns=[{"id":i,"source_line":i,"quote":row["text"],"role":"unknown","kind":"narration",
            "literal_only":False,"source_fact_kind":row["kind"],"fact_actor_ids":row["actor_ids"],
            "evidence_time_sec":row["evidence_time_sec"], "performer_ids":row.get("performer_ids",row["actor_ids"])} for i,row in enumerate(data["facts"],1)]
    required_actors=sorted({actor for i in required
        for actor in data["facts"][i-1].get("performer_ids", data["facts"][i-1]["actor_ids"])
        if castable_role(roles[actor])})
    kinds=[roles[actor]["kind"] for actor in required_actors]
    if len(required_actors)>4 or kinds.count("parent")>2 or kinds.count("child")>2:
        raise SourceRejected("source_cast_capacity_unavailable: 固定四人无法一一承接本事件必需人物；不能合并对立方或把家长交给孩子",
            diagnostics={"required_source_actor_ids":required_actors,
                         "explicit_required_performer_ids":sorted(required_performers),
                         "participation_repairs":participation_repairs})
    approved = (record.get("review") or {}).get("casting") or {}
    if approved.get("source_record_hash") != record["record_hash"]:
        approved = {}
    return {"version":VERSION,"source_hash":record["record_hash"],"evidence_hash":record["input_video_sha256"],
        "source_cast_review": approved,
        "roles":roles,"turns":turns,"required_source_lines":required,"closing_turn_ids":data["closing_fact_indices"],
        "source_actor_registry":True,"required_source_actor_ids":required_actors,
        "source_story":story_text(record),
        "reason":data["reason"]}


def format_source(record: dict[str, Any]) -> str:
    """Program-owned fact IDs; raw ASR and generated drafts cannot become a new source."""
    data = require_usable(record)
    actors = "; ".join(row["id"] + "=" + row["label"] + "(" + row["kind"] + ")" for row in data["actors"])
    facts = "\n".join(f"{i}: {row['text']}" for i, row in enumerate(data["facts"], 1))
    return "原片人物：" + actors + "\n来源事实：\n" + facts


def story_text(record: dict[str, Any]) -> str:
    return "\n".join(row["text"] for row in require_usable(record)["facts"])


def save_reviewed(descriptor: dict[str, Any], original: dict[str, Any], corrected: dict[str, Any],
                  *, observations: list[dict[str, Any]], casting: dict[str, str] | None = None,
                  adaptation_notes: str = "", source_age_compatible: bool = False) -> dict[str, Any]:
    """Correct source data once with original-media observations; retain the model proposal and receipt."""
    media = source_media.prepare(descriptor)
    if original.get("input_video_sha256") != media["original_sha256"] or original.get("record_hash") != _content_hash(original):
        raise ValueError("reviewed source does not match original media and base record")
    validate(corrected, media["prepared_duration_sec"])
    _require_declared_speakers(corrected)
    if not observations or any(not isinstance(row, dict) or not isinstance(row.get("observation"), str)
            or not row["observation"].strip() or type(row.get("original_time_sec")) not in (int, float)
            or not math.isfinite(row["original_time_sec"]) or not 0 <= row["original_time_sec"] <= media["original_file_duration_sec"]
            for row in observations):
        raise ValueError("reviewed source needs original-time observations")
    reviewed = {**original, "source": corrected, "review": {
        "reviewer": "codex_source_review", "base_record_hash": original["record_hash"],
        "basis": "original_media_observations", "observations": observations}}
    reviewed["record_hash"] = _content_hash(reviewed)
    if casting is not None:
        from .source_roles import validate_cast
        checked = validate_cast(casting, compile_ledger(reviewed))
        reviewed["review"]["casting"] = {"source_record_hash": reviewed["record_hash"],
            "cast": checked, "notes": adaptation_notes, "basis": "source_media_and_content_review",
            "source_age_compatible": source_age_compatible is True}
    _atomic(Path(media["prepared_path"]).parent / (VERSION + ".reviewed.json"), reviewed)
    return reviewed


def child_dialogue_aliases(ledger: dict[str, Any], cast: dict[str, str]) -> dict[str, str]:
    """A single source child's dialogue can be shared by both product children."""
    if ledger.get("source_actor_registry") is not True:
        return {}
    roles = ledger.get("roles") or {}
    children = [owner for owner, actor in cast.items()
                if actor in {"昭昭", "灿灿"} and owner in roles and castable_role(roles[owner])
                and roles[owner].get("kind") != "parent"]
    original_children = [owner for owner, role in roles.items() if role.get("kind") == "child" and castable_role(role)]
    if len(children) != 1 or len(original_children) > 1:
        return {}
    owner = children[0]
    primary = cast.get(owner)
    if primary not in {"昭昭", "灿灿"}:
        return {}
    other = "灿灿" if primary == "昭昭" else "昭昭"
    if other in cast.values() or not any(
        actor in {"妈妈", "爸爸"} and source in roles and roles[source].get("kind") != "child"
        for source, actor in cast.items()
    ):
        return {}
    return {"昭昭": owner, "灿灿": owner}


def cast_note(ledger: dict[str, Any], cast: dict[str, str]) -> str:
    """Render only the validated actor assignment; prose cannot contradict the cast graph."""
    rows = []
    for owner, actor in cast.items():
        role = ledger["roles"][owner]
        age = "成年演员" if actor in {"爸爸", "妈妈"} else "儿童演员"
        identity = f"来源类型{role['kind']}"
        if role['kind'] == 'adult_other':
            identity += "，普通成年功能角色，不能据演员名新增父母关系"
        rows.append(f"{owner}（{role.get('description') or role.get('appearance') or role['kind']}；{identity}）由{actor}（{age}）承接")
    note = "实际演员绑定：" + "；".join(rows) + "。演员标签不改变来源身份及亲属权限，不另加站外演员或原片未发生的发言。"
    aliases = child_dialogue_aliases(ledger, cast)
    if aliases:
        note += "单一儿童功能角色的已有不同对白可在正式生成时按原序分给两孩，不增加新问答；素材阶段可保留单孩。"
        note += "双孩对白来源映射（仅共享一个原儿童功能角色）：" + "，".join(
            actor + "→" + owner for actor, owner in aliases.items()) + "。"
        note += "同一具体事件的行动者、受问者、责任、伤情及物权仍须在成稿中前后一致，不能扩成两人各有一段私有经历。"
    return note


def audit_payload(payload: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
    """Canonical source IDs make actor ownership directly comparable, without a new inference."""
    ledger = contract["source_role_ledger"]
    source_cast = contract.get("source_role_cast") or {}
    inverse = {actor: owner for owner, actor in source_cast.items()}
    child_aliases = child_dialogue_aliases(ledger, source_cast)
    present_children = {row.get("speaker") for row in payload.get("dialogue_seed", []) if isinstance(row, dict)}
    if not {"昭昭", "灿灿"}.issubset(present_children):
        child_aliases = {}
    inverse.update(child_aliases)
    effective_cast: dict[str, Any] = dict(source_cast)
    for owner in set(child_aliases.values()):
        effective_cast[owner] = [name for name, source in child_aliases.items() if source == owner]
    adaptation=[]
    for name in ("昭昭","灿灿"):
        rows=[row for row in payload.get("dialogue_seed",[]) if isinstance(row,dict) and row.get("speaker")==name]
        if name not in inverse and rows:
            actor="W"+str(len(adaptation)+1)
            inverse[name]=actor
            adaptation.append({"id":actor,"name":name,"kind":"child","source_origin":"synthetic",
                "policy":"witness_only: 可跟随原角色已经完成的问答和收束作无新事实反应，不能首次举证或替代原角色"})
    # Expose changes in the physical recipient without declaring them wrong:
    # an ordinary interjection is allowed, taking another child's blame is not.
    reply_transitions = []
    seed = payload.get("dialogue_seed") or []
    for no, (previous, current) in enumerate(zip(seed, seed[1:]), 2):
        if not isinstance(previous, dict) or not isinstance(current, dict):
            continue
        target, speaker = previous.get("addressee"), current.get("speaker")
        if (isinstance(target, str) and isinstance(speaker, str) and target != speaker
                and target in child_aliases and speaker in child_aliases
                and child_aliases[target] == child_aliases[speaker]):
            reply_transitions.append({"previous_seed_id": no - 1, "reply_seed_id": no,
                "source_actor_id": child_aliases[speaker],
                "previous_target_actor": previous.get("speaker"), "previous_target_addressee": target,
                "previous_intent": previous.get("intent"),
                "reply_target_actor": speaker, "reply_intent": current.get("intent"),
                "source_refs": current.get("source_refs") or []})
    # Fixed product identities: Zhaozhao is the younger boy; Cancan the older girl.
    # Canonicalize their kinship addresses too, so the comparator cannot veto allowed surface casting.
    for address, actor in (("姐姐", "灿灿"), ("弟弟", "昭昭")):
        if actor in inverse:
            inverse[address] = inverse[actor]
    def canonical(value: Any, field: str | None = None) -> Any:
        if isinstance(value, str):
            # Align actor identity, never rewrite the actual words being audited.
            return inverse.get(value,value) if field in {"speaker","addressee","characters"} else value
        if isinstance(value, list):
            return [canonical(row,field) for row in value]
        if isinstance(value, dict):
            output = {("actor" if key == "speaker" else "intent_or_action" if key == "intent" else key): canonical(item,key) for key, item in value.items()
                    if key not in {"source_role_ledger", "source_role_cast", "source_video_evidence", "fact_ref", "claim_role", "speech_act",
                                    "mom_lines_max", "dad_lines_max", "source_parent_budget", "contract_confidence",
                                    "source_grounded", "source_type", "story_type", "banned_literals"}}
            if "speaker" in value:
                output["target_actor"] = value["speaker"]
            if "addressee" in value:
                output["target_addressee"] = value["addressee"]
            return output
        return value
    from copy import deepcopy
    split_actor_units = []
    turns_by_id = {turn["id"]: turn for turn in ledger["turns"]}
    for no, unit in enumerate(seed, 1):
        if not isinstance(unit, dict):
            continue
        target = unit.get("speaker")
        owner = child_aliases.get(target) if isinstance(target, str) else None
        primary = source_cast.get(owner) if owner else None
        if owner and primary and target != primary:
            split_actor_units.append({"seed_id": no, "source_actor_id": owner,
                "source_primary_target": primary, "target_actor": target,
                "intent_or_action": unit.get("intent") or unit.get("text") or "",
                "material_kind": unit.get("material_kind") or "speech",
                "source_refs": unit.get("source_refs") or [],
                "preceding_unit": deepcopy(seed[no - 2]) if no > 1 else None,
                "referenced_source_facts": [{"id": ref, "text": turns_by_id[ref]["quote"],
                    "source_fact_kind": turns_by_id[ref].get("source_fact_kind")}
                    for ref in (unit.get("source_refs") or []) if type(ref) is int and ref in turns_by_id]})
    return {"source_actors": ledger["roles"], "adaptation_actors":adaptation, "actor_aliases":inverse,
            "split_actor_units":split_actor_units,
            "shared_child_reply_transitions":reply_transitions,
            "child_dialogue_split": {"actor_aliases": child_aliases,
                "policy": "同一来源儿童可对应两个不同目标演员；同S编号不等于两目标演员是同一身体或在对自己说话，以target_actor/target_addressee判目标人物。只共享已有对白意图，不新增事实、姐弟对立、物品数量或转移家长行为。"} if child_aliases else {},
            "source_actor_usage": "actor_ids/performer_ids保留来源角色与参与者标号，不直接规定候选每句只能由主演员发话。逐分句区分发话人、句中身体/责任/伤情/物权/实际执行主体；原话原文及source_primary_cast均未改写。",
            "source_facts": [{"id":row["id"], "text":row["quote"],
                              "source_fact_kind":row.get("source_fact_kind"),
                              "claim_status":row.get("source_fact_kind") if row.get("source_fact_kind") in {"allegation", "denial"} else "source_event",
                              "actor_ids":row.get("fact_actor_ids", []), "performer_ids":row.get("performer_ids",row.get("fact_actor_ids", [])),
                              "required":row["source_line"] in ledger["required_source_lines"] or row["id"] in ledger["closing_turn_ids"],
                              "closing":row["id"] in ledger["closing_turn_ids"]} for row in ledger["turns"]],
            "required_fact_ids":ledger["required_source_lines"], "closing_fact_ids":ledger["closing_turn_ids"],
            "candidate":canonical({key:value for key,value in payload.items() if key not in {"transcript", "story_raw"}}),
            "actor_cast":effective_cast, "source_primary_cast":dict(source_cast),
            "source_cast_review":ledger.get("source_cast_review") or {},
            "target_profiles": {"昭昭": {"age_group": "child", "age": 7}, "灿灿": {"age_group": "child", "age": 10},
                                "妈妈": {"age_group": "adult"}, "爸爸": {"age_group": "adult"}},
            "cast_policy": "目标名字为固定演员标签。成年演员可饰来源成人店员/裁判/长辈等角色；标签不新增源中不存在的亲属关系，来源原亲属权限仍保留。"}


def repair_scope(findings: dict[str, Any]) -> str:
    """Choose the earliest actual output path; do not let prose scope preserve an already wrong plan."""
    rank = {"seed":0,"contract":1,"structure":2}
    scopes=[]
    for key in ("missing_source_facts", "unsupported_output_facts"):
        for item in findings.get(key, []):
            path = item.get("output_path", "") if isinstance(item, dict) else ""
            if path.startswith("candidate."):
                path=path[len("candidate."):]
            root=path.split(".",1)[0].split("[",1)[0]
            scopes.append("seed" if root=="dialogue_seed" else "contract" if root=="scene_contract" else "structure")
    return max(scopes,key=rank.__getitem__) if scopes else "structure"


def without_legacy_attribution(value: Any) -> Any:
    """Source facts supersede generated secret/accuser slots; ordinary agreement is not guilt."""
    if isinstance(value, dict):
        return {key:without_legacy_attribution(item) for key,item in value.items()
                if key not in {"fact_ref", "claim_role", "speech_act"}}
    if isinstance(value, list):
        return [without_legacy_attribution(item) for item in value]
    return value


EXECUTION_PLAN_VERSION = "seed_execution_v1"


def _execution_beats(seed: list[Any]) -> list[dict[str, Any]]:
    from copy import deepcopy
    from .llm import ModelOutputError
    if not seed:
        raise ModelOutputError("source execution plan requires nonempty seed")
    beats = []
    for no, unit in enumerate(seed, 1):
        if (not isinstance(unit, dict) or not isinstance(unit.get("speaker"), str)
                or not str(unit.get("intent") or "").strip()
                or unit.get("material_kind", "speech") not in {"speech", "action"}):
            raise ModelOutputError("source execution plan invalid seed unit")
        beat = {"beat": no, "speaker": unit["speaker"], "intent": unit["intent"],
                "min_turns": 1, "material_kind": unit.get("material_kind", "speech")}
        for key in ("addressee", "source_refs", "source_origin", "witness_only"):
            if key in unit:
                beat[key] = deepcopy(unit[key])
        beats.append(beat)
    return beats


def align_execution_plan(contract: dict[str, Any], seed: list[Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Project the final units once; the canonical source audit must still approve the result."""
    from copy import deepcopy
    ledger = contract.get("source_role_ledger")
    if (contract.get("source_grounded") is not True or contract.get("material_plan") is True
            or not isinstance(ledger, dict) or ledger.get("source_actor_registry") is not True):
        return contract, None
    beats = _execution_beats(seed)
    aligned = {**contract, "beat_chain": beats, "source_execution_plan_version": EXECUTION_PLAN_VERSION,
               "source_execution_seed_hash": _hash(seed)}
    if aligned == contract:
        return contract, None
    # Diagnostic outline is returned separately; it must never become another normative plan.
    diagnostic = {"version": EXECUTION_PLAN_VERSION, "diagnostic_only": True,
                  "previous_beat_chain": deepcopy(contract.get("beat_chain") or []), "seed_count": len(seed)}
    return aligned, diagnostic


def validate_execution_plan(contract: dict[str, Any], seed: list[Any]) -> None:
    from .llm import ModelOutputError
    if "source_execution_plan_version" not in contract:
        return  # Existing unprojected legacy plans retain their independent source audit.
    ledger = contract.get("source_role_ledger")
    if (contract.get("source_execution_plan_version") != EXECUTION_PLAN_VERSION
            or contract.get("source_grounded") is not True or contract.get("material_plan") is True
            or not isinstance(ledger, dict) or ledger.get("source_actor_registry") is not True
            or contract.get("source_execution_seed_hash") != _hash(seed)
            or contract.get("beat_chain") != _execution_beats(seed)):
        raise ModelOutputError("source execution plan differs from actual seed")


EXECUTION_MATERIAL_MODEL = "reviewed_authorized_material"

def execution_source_record(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Original AV facts stay immutable; reviewed adaptations bind a separate execution source."""
    payload = (row or {}).get("payload") or {}
    original = payload.get("source_fact_record")
    if isinstance(original, dict) and ((original.get("source") or {}).get("infant_centered") is True
            or (original.get("source") or {}).get("excluded_theme", "none") != "none"):
        require_usable(original)
    adaptation = payload.get("gold_chat_adaptation")
    prepared = adaptation.get("pipeline_preparation") if isinstance(adaptation, dict) else None
    record = prepared.get("execution_source_record") if isinstance(prepared, dict) else None
    if record is None:
        return original if isinstance(original, dict) else None
    from app.services.gold_story.gold_chat.status import gold_chat_source_text
    from app.services.gold_story.gold_chat.adaptation import _review_passes
    actual_text = gold_chat_source_text(row or {})
    if (not isinstance(record, dict) or not isinstance(original, dict)
            or record.get("version") != VERSION or record.get("model") != EXECUTION_MATERIAL_MODEL
            or original.get("record_hash") != _content_hash(original)
            or record.get("record_hash") != _content_hash(record)
            or (record.get("evidence") or {}).get("original_record_hash") != original.get("record_hash")
            or record.get("input_video_sha256") != original.get("input_video_sha256")
            or (record.get("source") or {}).get("material_text_hash") != _hash(actual_text)
            or not isinstance(prepared, dict) or not _review_passes(prepared.get("review"))
            or prepared.get("candidate_hash") != _hash({"story_raw": actual_text, "beat": prepared.get("beat")})):
        raise ModelOutputError("授权改编执行来源未绑定当前原始事实、授权正文及独立审核")
    return record
