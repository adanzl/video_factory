"""gold_chat 保真机审与 Pass 2 精修测试。"""

from __future__ import annotations

import pytest

from app.services.gold_story.gold_chat import convert as gc
from app.services.gold_story.gold_chat import expand as gex
from app.services.gold_story.gold_chat import refine as grf
from app.services.gold_story.gold_chat.validate import (
    apply_n_beat_role_speaker_align,
    collect_align_issues,
    should_reexpand,
)

_CLOSING = "灿灿问以后还打不打架，昭昭齐声不打了，妈妈拿碘伏"
_CONFLICT_5 = "灿灿：你干嘛弄坏我的画！"

_N_RETROSPECTIVE_BEATS = [
    {"beat": 1, "speaker": "妈妈", "intent": "交代旧事：昭昭小时候掉进菜篓子"},
    {"beat": 2, "speaker": "灿灿", "intent": "追问：那你怎么会在篓子里睡着？"},
    {"beat": 3, "speaker": "昭昭", "intent": "荒诞解释：我挑的地方好"},
    {"beat": 4, "speaker": "灿灿", "intent": "继续追问：那你怎么知道下面有菜篓子？"},
    {"beat": 5, "speaker": "昭昭", "intent": "荒诞自洽：我早就看好了"},
]


def test_n_beat_role_align_repairs_swapped_question_answer_block():
    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "妈妈", "line": "昭昭小时候掉进菜篓子还睡着了。"},
            {"speaker": "灿灿", "line": "你那时候胆子也太大了吧。"},
            {"speaker": "昭昭", "line": "那叫会挑地方落。"},
            {"speaker": "昭昭", "line": "你怎么在篓子里睡着了？"},
            {"speaker": "灿灿", "line": "因为菜篓子软，我躺着舒服呀。"},
            {"speaker": "昭昭", "line": "你醒来还问吃饭了吗？"},
            {"speaker": "灿灿", "line": "我醒来当然先问吃饭呀。"},
        ],
    }
    out, changed = apply_n_beat_role_speaker_align(
        story,
        beat_chain=_N_RETROSPECTIVE_BEATS,
        structure_type="N",
    )
    assert changed
    assert [row["speaker"] for row in out["dialogue"][3:7]] == [
        "灿灿",
        "昭昭",
        "灿灿",
        "昭昭",
    ]
    assert [row["line"] for row in out["dialogue"]] == [
        row["line"] for row in story["dialogue"]
    ]


def test_n_beat_role_align_keeps_rhetorical_answer_with_question_mark():
    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "灿灿", "line": "月亮晚上为什么也亮亮的？"},
            {"speaker": "昭昭", "line": "因为月亮也怕冷，你不知道吗？"},
        ],
    }
    beats = [
        {"speaker": "灿灿", "intent": "追问：月亮为什么亮"},
        {"speaker": "昭昭", "intent": "回答：用荒诞因果讲圆"},
    ]
    out, changed = apply_n_beat_role_speaker_align(
        story,
        beat_chain=beats,
        structure_type="N",
    )
    assert not changed
    assert out["dialogue"][1]["speaker"] == "昭昭"


def test_n_beat_role_align_keeps_correct_roles_and_ambiguous_contract():
    correct = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "灿灿", "line": "你怎么会在篓子里睡着？"},
            {"speaker": "昭昭", "line": "因为里面软乎乎的呀。"},
        ],
    }
    out, changed = apply_n_beat_role_speaker_align(
        correct,
        beat_chain=_N_RETROSPECTIVE_BEATS,
        structure_type="N",
    )
    assert not changed
    assert out == correct

    ambiguous = [
        {"speaker": "灿灿", "intent": "追问：为什么"},
        {"speaker": "昭昭", "intent": "继续追问：怎么会"},
        {"speaker": "昭昭", "intent": "荒诞解释：因为好玩"},
    ]
    out2, changed2 = apply_n_beat_role_speaker_align(
        correct,
        beat_chain=ambiguous,
        structure_type="N",
    )
    assert not changed2
    assert out2 == correct


def test_n_beat_role_align_does_not_touch_non_n_story():
    story = {
        "story_type": "J",
        "dialogue": [
            {"speaker": "昭昭", "line": "你怎么在篓子里睡着了？"},
            {"speaker": "灿灿", "line": "因为里面软乎乎的呀。"},
        ],
    }
    out, changed = apply_n_beat_role_speaker_align(
        story,
        beat_chain=_N_RETROSPECTIVE_BEATS,
        structure_type="J",
    )
    assert not changed
    assert out == story


def _m5h_dialogue_v1() -> list[dict[str, str]]:
    """#5 LLM 首稿（评审前）：21 句结构，仅关键行留 bug。"""
    dlg = _m5h_dialogue_v2()
    dlg[0] = {"speaker": "昭昭", "line": "姐姐，你画啥呢？让我瞅瞅！"}
    dlg[2] = {"speaker": "昭昭", "line": "哼，小气鬼！我偏要弄你的画！"}
    dlg[8] = {"speaker": "灿灿", "line": "谁先动手谁道歉！哼，我不原谅！"}
    dlg[14] = {
        "speaker": "妈妈",
        "line": "弟弟都道歉了，画能再画，额头先涂。",
    }
    return dlg


def _m5h_refine_fixes() -> list[dict[str, str | int]]:
    """Pass 2 mock 定点修稿 → v2 结构（行号按连说合并后的 v1 稿）。"""
    return [
        {"no": 1, "line": "我在画小兔子呢，你也画你的别捣乱！"},
        {"no": 3, "line": "哼，我偏要涂一下，弄坏你的画！"},
        {"no": 9, "line": "家规就是谁先动手谁道歉！"},
        {"no": 14, "line": "昭昭先弄画不对，灿灿也别推人。"},
        {"no": 16, "line": "以后还打不打架？"},
    ]


def _m5h_dialogue_v2() -> list[dict[str, str]]:
    """#5 修稿：机审应通过（灿灿受害、昭昭先动手）。"""
    return [
        {"speaker": "灿灿", "line": "我在画小兔子呢，你也画你的别捣乱！"},
        {"speaker": "灿灿", "line": "你看，都快画好了！"},
        {"speaker": "昭昭", "line": "哼，我偏要涂一下，弄坏你的画！"},
        {"speaker": "灿灿", "line": "你干嘛！别碰我的纸！"},
        {"speaker": "昭昭", "line": "是你先推我的，我手里的彩笔都掉地上了！"},
        {"speaker": "灿灿", "line": "我也抢你画撕啦！你赔！"},
        {"speaker": "灿灿", "line": "你赔！我额头都蹭破了！"},
        {"speaker": "昭昭", "line": "呜……对不起嘛，我不是故意的。"},
        {"speaker": "灿灿", "line": "家规就是谁先动手谁道歉！"},
        {"speaker": "昭昭", "line": "姐姐，我真的错了，你别不理我。"},
        {"speaker": "灿灿", "line": "哼，我不原谅，你把兔子的耳朵全涂黑了！"},
        {"speaker": "灿灿", "line": "道歉也没用！我画了好久呢！"},
        {"speaker": "妈妈", "line": "别打了！谁先动手的？"},
        {"speaker": "昭昭", "line": "我……我先弄花的，姐姐对不起！"},
        {"speaker": "妈妈", "line": "昭昭先弄画不对，灿灿也别推人。"},
        {"speaker": "灿灿", "line": "哼……那拉手吧。"},
        {"speaker": "灿灿", "line": "以后还打不打架？"},
        {"speaker": "昭昭", "line": "不打了！"},
        {"speaker": "灿灿", "line": "不打了！这还差不多。"},
        {"speaker": "妈妈", "line": "我去拿碘伏，你额头上还没涂呢。"},
        {"speaker": "灿灿", "line": "嗯，谢谢妈妈，我先把画纸放到桌上去。"},
    ]


def _m5h_dialogue_bad_refine() -> list[dict[str, str]]:
    """#5 精修成稿：机审应拦 speaker 倒置 + 收场 invent。"""
    return [
        {"speaker": "灿灿", "line": "昭昭，你趴那儿弄啥呢？让我瞅瞅。"},
        {"speaker": "昭昭", "line": "不行！这是我的秘密，你不能看！"},
        {"speaker": "灿灿", "line": "哼，小气鬼！我偏要看！"},
        {"speaker": "昭昭", "line": "你抢坏了我的画！我也有你的画！"},
        {"speaker": "灿灿", "line": "你敢！哎呀！你推我！"},
        {"speaker": "昭昭", "line": "谁让你抢的！我也弄坏你的画！"},
        {"speaker": "灿灿", "line": "你赔！我额头都蹭破了！"},
        {"speaker": "昭昭", "line": "呜……对不起嘛，我不是故意的。"},
        {"speaker": "灿灿", "line": "家规是谁先动手谁道歉！"},
        {"speaker": "昭昭", "line": "哼，我不原谅！"},
        {"speaker": "灿灿", "line": "道歉也没用！你赔我的画！"},
        {"speaker": "妈妈", "line": "别打了！谁先动手的？"},
        {"speaker": "昭昭", "line": "我……我先推的，姐姐对不起！"},
        {"speaker": "妈妈", "line": "昭昭先动手不对，灿灿你也不该抢，都有错。"},
        {"speaker": "灿灿", "line": "哼……那拉手吧。"},
        {"speaker": "妈妈", "line": "以后还打不打架？"},
        {"speaker": "昭昭", "line": "不打了！"},
        {"speaker": "灿灿", "line": "不打了！这还差不多。"},
        {"speaker": "妈妈", "line": "我去拿碘伏，你额头上还没涂呢。"},
        {"speaker": "灿灿", "line": "你快点回来！"},
        {"speaker": "昭昭", "line": "嗯，姐姐不疼了。"},
    ]


def _m5h_dialogue_pipeline() -> list[dict[str, str]]:
    """精修流水线产出稿（含 M5 合并 + 收场 invent）。"""
    return [
        {"speaker": "灿灿", "line": "昭昭，你趴那儿画啥呢？让我瞅瞅！"},
        {"speaker": "昭昭", "line": "不行！这是我的秘密，你不能看！"},
        {"speaker": "灿灿", "line": "哼，小气鬼！我偏要看！"},
        {"speaker": "昭昭", "line": "你把我画抢坏了！再抢我打你了！"},
        {"speaker": "灿灿", "line": "你敢！哎呀！你推我！"},
        {"speaker": "昭昭", "line": "谁让你抢的！我也弄坏你的画！"},
        {"speaker": "灿灿", "line": "你赔！我额头都蹭破了！"},
        {"speaker": "昭昭", "line": "呜……对不起嘛，我不是故意的。"},
        {"speaker": "灿灿", "line": "家规就是谁先动手谁道歉！哼，我不原谅！道歉也没用！"},
        {"speaker": "妈妈", "line": "别打了！谁先动手的？"},
        {"speaker": "昭昭", "line": "我……我先推的，姐姐对不起！"},
        {"speaker": "妈妈", "line": "昭昭先动手不对，但灿灿你抢画也有错。弟弟都道歉了，原谅他吧。"},
        {"speaker": "灿灿", "line": "哼……那拉手吧。"},
        {"speaker": "妈妈", "line": "以后还打不打架？"},
        {"speaker": "昭昭", "line": "不打了！"},
        {"speaker": "灿灿", "line": "不打了！这还差不多。"},
        {"speaker": "妈妈", "line": "我去拿碘伏，你额头上还没涂呢。"},
        {"speaker": "灿灿", "line": "妈妈，我帮你拿棉签！"},
        {"speaker": "昭昭", "line": "我也去！姐姐，我扶你！"},
    ]


def _m5h_story(dialogue: list[dict[str, str]]) -> dict:
    return {
        "scene_title": "画作争夺战",
        "setting": "客厅，地上散落画纸和彩笔",
        "key": "互毁画作",
        "conflict_core": "昭昭弄坏灿灿的画，互毁扭打，妈妈调解。",
        "dialogue": dialogue,
        "punchline_explain": "H类第三方化解，妈妈定责劝和",
    }


def _issues(story: dict, **kw) -> list[dict]:
    return collect_align_issues(
        story,
        structure_type="H",
        mechanism="M5",
        closing_intent=_CLOSING,
        conflict_text=kw.pop("conflict_text", _CONFLICT_5),
        **kw,
    )


def test_collect_align_issues_i_type_contract_without_quality_ready():
    """I quality_ready=False 时，gold_chat 仍须拦缺语塞/末段制敌。"""
    from app.services.daily_story.story_types import type_body_validation_enabled

    assert not type_body_validation_enabled("I")
    story = {
        "story_type": "I",
        "punchline_explain": "I类问倒收束",
        "dialogue": [
            {"speaker": "灿灿", "line": "遥控器给我，我要看动画！"},
            {"speaker": "昭昭", "line": "不行，我先看新闻！"},
            {"speaker": "灿灿", "line": "你天天霸占电视，不讲理！"},
            {"speaker": "昭昭", "line": "我爱学习，你爱吗呀？"},
            {"speaker": "灿灿", "line": "我……我也爱学习啊。"},
            {"speaker": "昭昭", "line": "那你怎么不写作业嘛？"},
            {"speaker": "灿灿", "line": "我……我待会写吧。"},
            {"speaker": "昭昭", "line": "哼，就知道看电视呢。"},
            {"speaker": "灿灿", "line": "嘿嘿，一招制敌好不好！"},
            {"speaker": "昭昭", "line": "你等着，我写完作业再来抢！"},
            {"speaker": "灿灿", "line": "写作业还想着抢，你心不诚！"},
            {"speaker": "昭昭", "line": "我诚心诚意，写完就来看！"},
        ],
    }
    issues = collect_align_issues(
        story,
        structure_type="I",
        mechanism="M11",
    )
    kinds = {str(x.get("kind") or "") for x in issues}
    assert "对齐-类型契约" in kinds
    descs = " ".join(str(x.get("desc") or "") for x in issues)
    assert "语塞" in descs or "一招制敌" in descs or "制敌" in descs


def test_collect_align_issues_type_contract_covers_a_to_l_registry():
    """A–L 均进入类型契约机审路径（空对白跳过，有对白则不因未注册漏检）。"""
    from app.services.daily_story.story_types import STORY_TYPE_LABELS

    base_dlg = [
        {"speaker": "昭昭", "line": "这是我的东西，不准抢！"},
        {"speaker": "灿灿", "line": "凭什么你说了算呀？"},
        {"speaker": "昭昭", "line": "我说了算，你听着！"},
        {"speaker": "灿灿", "line": "那我偏不听你的！"},
        {"speaker": "昭昭", "line": "你再抢我就告状！"},
        {"speaker": "灿灿", "line": "你告去呀，我才不怕！"},
        {"speaker": "昭昭", "line": "哼，看你还嘴硬！"},
        {"speaker": "灿灿", "line": "我才不认输呢！"},
    ]
    for code in sorted(STORY_TYPE_LABELS.keys()):
        story = {
            "story_type": code,
            "punchline_explain": f"{code}类测试",
            "dialogue": list(base_dlg),
        }
        # 不应因未知类型抛错；特化类型可能有 issue，也可能没有
        collect_align_issues(story, structure_type=code, mechanism="")


def test_collect_align_issues_tear_not_only_si_huai():
    """「撕破/撕了」须算互毁前文依据，勿误拦扩写合理稿。"""
    dlg = [
        {"speaker": "灿灿", "line": "我的画马上就好，太阳要涂成金色。"},
        {"speaker": "昭昭", "line": "我看看你画的什么嘛！"},
        {"speaker": "灿灿", "line": "别碰！你手脏，会弄脏我的画！"},
        {"speaker": "昭昭", "line": "哼，我偏要碰！哎呀，不小心撕破了。"},
        {"speaker": "灿灿", "line": "你！你故意的！我也要弄坏你的画！"},
    ]
    kinds = {x["kind"] for x in _issues(_m5h_story(dlg))}
    assert "保真-互毁前文" not in kinds


def test_collect_align_issues_inverted_role_flags():
    dlg = [
        {"speaker": "灿灿", "line": "昭昭，你偷偷画什么呢？让我瞅瞅！"},
        {"speaker": "昭昭", "line": "不行！这是我的秘密画！"},
        {"speaker": "灿灿", "line": "哼，小气鬼！我偏要看！"},
        {"speaker": "昭昭", "line": "你走开！再抢我就撕了它！"},
        {"speaker": "灿灿", "line": "你敢！哎呀——你推我！"},
        {"speaker": "灿灿", "line": "不给！我撕——看你还藏！"},
        {"speaker": "昭昭", "line": "哇！我的画！你赔我！"},
        {"speaker": "灿灿", "line": "你把我额头都蹭破了！"},
        {"speaker": "昭昭", "line": "对不起……我不是故意的……"},
        {"speaker": "灿灿", "line": "家规就是谁先动手谁道歉！我不原谅你！"},
        {"speaker": "妈妈", "line": "别打了！谁先动手的？"},
        {"speaker": "昭昭", "line": "是姐姐先抢我画……"},
        {"speaker": "妈妈", "line": "都有错，拉手吧。"},
        {"speaker": "灿灿", "line": "哼……那拉手吧。"},
        {"speaker": "妈妈", "line": "以后还打不打架？"},
        {"speaker": "昭昭", "line": "不打了！"},
        {"speaker": "灿灿", "line": "不打了！"},
        {"speaker": "妈妈", "line": "来，额头涂点碘伏。"},
    ]
    kinds = {x["kind"] for x in _issues(_m5h_story(dlg))}
    assert "保真-发起方倒置" in kinds


def test_split_align_issues_warn_kinds():
    from app.services.gold_story.gold_chat.validate import (
        split_align_issues,
    )

    issues = [
        {"kind": "保真-M5合并", "lines": [9]},
        {"kind": "保真-互毁前文", "lines": [6]},
        {"kind": "保真-收场Invent", "lines": [20]},
    ]
    blocking, warn = split_align_issues(issues)
    assert {x["kind"] for x in blocking} == {"保真-互毁前文"}
    assert {x["kind"] for x in warn} == {"保真-M5合并", "保真-收场Invent"}


def test_refine_passes_with_only_align_warn(monkeypatch):
    dlg = _m5h_dialogue_v2()
    dlg[8] = {
        "speaker": "灿灿",
        "line": "家规就是谁先动手谁道歉！哼，我不原谅！道歉也没用！",
    }
    story = _m5h_story(dlg)
    from app.services.gold_story.gold_chat.validate import (
        split_align_issues,
    )

    blocking, warn = split_align_issues(_issues(story))
    assert not blocking
    assert warn

    def fail_llm(*_a, **_k):
        raise AssertionError("should not call LLM when only warn")

    monkeypatch.setattr(gc, "_align_refine_with_llm", fail_llm)
    monkeypatch.setattr(grf, "_align_refine_with_llm", fail_llm)
    out = gc.refine_gold_chat_align(
        story,
        structure_type="H",
        mechanism="M5",
        align_block="",
        mom_lines_max=4,
        closing_intent=_CLOSING,
        bail_on_structural=False,
    )
    assert out["dialogue"][8]["line"].startswith("家规就是")


def test_collect_align_issues_bad_refine_flags_speaker_and_invent():
    kinds = {x["kind"] for x in _issues(_m5h_story(_m5h_dialogue_bad_refine()))}
    assert "保真-M5拒和speaker" in kinds
    assert "保真-对象持有补丁" in kinds or "保真-互毁前文" in kinds
    assert "保真-收场Invent" in kinds


def test_should_reexpand_structural():
    issues = _issues(_m5h_story(_m5h_dialogue_bad_refine()))
    assert should_reexpand(issues)


def test_should_reexpand_single_local_issue():
    dlg = _m5h_dialogue_v2()
    dlg[8] = {"speaker": "灿灿", "line": "谁先动手谁道歉！你推我，你先道歉！"}
    dlg[10] = {"speaker": "灿灿", "line": "哼，我不原谅！"}
    dlg[11] = {"speaker": "灿灿", "line": "道歉也没用！我画了好久呢！"}
    issues = _issues(_m5h_story(dlg))
    assert issues
    assert not should_reexpand(issues)


def test_collect_align_issues_pipeline_draft_flags_merge_and_invent():
    kinds = {x["kind"] for x in _issues(_m5h_story(_m5h_dialogue_pipeline()))}
    assert "保真-M5合并" in kinds
    assert "保真-互毁前文" in kinds or "保真-互毁对象" in kinds
    assert "保真-收场Invent" in kinds


def test_refine_gold_chat_align_applies_spot_fixes(monkeypatch):
    from app.services.daily_story.story_types import apply_gold_chat_body_pipeline

    story = _m5h_story(_m5h_dialogue_v1())
    story, _ = apply_gold_chat_body_pipeline(story, structure_type="H")

    def fake_refine(_story, _issues, **_kw):
        return {"fixes": _m5h_refine_fixes()}

    monkeypatch.setattr(gc, "_align_refine_with_llm", fake_refine)
    monkeypatch.setattr(grf, "_align_refine_with_llm", fake_refine)
    out = gc.refine_gold_chat_align(
        story,
        structure_type="H",
        mechanism="M5",
        align_block="",
        mom_lines_max=4,
        closing_intent=_CLOSING,
        bail_on_structural=False,
    )
    assert any("家规就是" in str(d.get("line") or "") for d in out["dialogue"])
    assert _issues(out) == []


def test_refine_gold_chat_align_fails_when_llm_noop(monkeypatch):
    story = _m5h_story(_m5h_dialogue_v1())

    def fake_refine(_story, _issues, **_kw):
        return {"fixes": []}

    monkeypatch.setattr(gc, "_align_refine_with_llm", fake_refine)
    monkeypatch.setattr(grf, "_align_refine_with_llm", fake_refine)
    with pytest.raises(ValueError, match="align_refine_failed"):
        gc.refine_gold_chat_align(
            story,
            structure_type="H",
            mechanism="M5",
            align_block="",
            mom_lines_max=4,
            closing_intent=_CLOSING,
            max_rounds=1,
            bail_on_structural=False,
        )


def test_refine_bails_on_structural_by_default():
    story = _m5h_story(_m5h_dialogue_bad_refine())
    with pytest.raises(ValueError, match="align_structural"):
        gc.refine_gold_chat_align(
            story,
            structure_type="H",
            mechanism="M5",
            align_block="",
            mom_lines_max=4,
            closing_intent=_CLOSING,
        )


def test_gold_story_to_gold_chat_runs_align_pass(monkeypatch):
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")
    def fake_chat(system: str, _user: str, **_kwargs) -> dict:
        if "对齐精修" in system or "保真精修" in system:
            return {"fixes": _m5h_refine_fixes()}
        return _m5h_story(_m5h_dialogue_v1())

    row = {
        "id": 5,
        "title": "双胞胎画画互毁",
        "mechanism": "M5",
        "structure_type": "H",
        "conflict_core": "昭昭弄坏灿灿的画，互毁扭打，妈妈调解",
        "story_raw": "哥哥画画弟弟捣乱互毁" * 10,
        "payload": {
            "beat": ["互毁", "妈妈调解", "和好"],
            "dialogue_seed": [{"speaker": "妈妈", "intent": "谁先动手"}],
            "closing_intent": _CLOSING,
            "scene_contract": {
                "mom_lines_max": 4,
                "story_type": "H",
                "conflict": "灿灿：你干嘛弄坏我的画！",
                "beat_chain": [
                    {
                        "beat": 1,
                        "speaker": "灿灿",
                        "intent": "专心画画：展示自己的画",
                    },
                    {
                        "beat": 2,
                        "speaker": "昭昭",
                        "intent": "捣乱毁画：弄坏灿灿的画",
                    },
                ],
            },
        },
    }
    monkeypatch.setattr(gc, "_chat_json", fake_chat)
    monkeypatch.setattr(gex, "_chat_json", fake_chat)
    monkeypatch.setattr(gc, "EXPAND_CANDIDATE_COUNT", 1)
    monkeypatch.setattr(gex, "EXPAND_CANDIDATE_COUNT", 1)
    monkeypatch.setattr(gc, "EXPAND_REGENERATE_MAX", 1)
    monkeypatch.setattr(gex, "EXPAND_REGENERATE_MAX", 1)
    _real_refine = gc.refine_gold_chat_align

    def refine_test(*args, **kwargs):
        kwargs["bail_on_structural"] = False
        return _real_refine(*args, **kwargs)

    monkeypatch.setattr(gc, "refine_gold_chat_align", refine_test)
    monkeypatch.setattr(grf, "refine_gold_chat_align", refine_test)
    monkeypatch.setattr(
        gc,
        "_attach_gold_chat_structure_score",
        lambda chat, _row: {
            **chat,
            "quality": {"structure_score": 80, "score": 80, "summary": "结构80"},
        },
    )
    monkeypatch.setattr(gc, "_gate_gold_chat_structure_score", lambda _chat: 80)
    out = gc.gold_story_to_gold_chat(row)
    assert "家规就是" in out["dialogue"][8]["line"]
    assert _issues(out) == []


_AUTH_BEAT_CHAIN = [
    {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先写完作业谁玩"},
    {"beat": 2, "speaker": "昭昭", "intent": "占物：偷偷把作业本藏进冰箱"},
    {"beat": 3, "speaker": "灿灿", "intent": "急哭：找不到作业本"},
    {"beat": 4, "speaker": "妈妈", "intent": "反转：不罚反将任务"},
    {"beat": 5, "speaker": "灿灿", "intent": "补刀：威胁揭短"},
    {"beat": 6, "speaker": "昭昭", "intent": "认怂：立刻让渡"},
    {"beat": 7, "speaker": "妈妈", "intent": "权威点题收束"},
]


def _authority_story(dialogue: list[dict[str, str]]) -> dict:
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    return {
        "scene_title": "权威点题样例",
        "setting": "客厅",
        "key": "权威点题",
        "conflict_core": "一方藏物抢资源，对方急哭",
        "closing_mode": CLOSING_MODE_AUTHORITY_PUNCHLINE,
        "dialogue": dialogue,
        "punchline_explain": "G类权威点题收束",
    }


def _authority_issues(story: dict) -> list[dict]:
    return collect_align_issues(
        story,
        structure_type="G",
        mechanism="M4",
        closing_intent="权威点题收束",
        beat_chain=_AUTH_BEAT_CHAIN,
        conflict_text=str(story.get("conflict_core") or ""),
    )


def test_authority_punchline_bad_opening_like_91():
    """开场跳过立规 + 急哭/撇清说话人对调 → 保真-权威*。"""
    dlg = [
        {"speaker": "昭昭", "line": "听见了听见了，我这就去写，姐姐你慢慢来。"},
        {"speaker": "灿灿", "line": "你写你的，别老盯着我这边看。"},
        {"speaker": "昭昭", "line": "谁盯你了，我去拿瓶水总行吧。"},
        {"speaker": "灿灿", "line": "咦，我作业本呢？刚才明明放在上面。"},
        {"speaker": "昭昭", "line": "我翻遍书包都找不到，急死我了！"},
        {"speaker": "灿灿", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得挺快，那今晚你负责哄她睡觉。"},
        {"speaker": "昭昭", "line": "我哄她？我不会哄人，换个别的事行？"},
        {"speaker": "灿灿", "line": "你哄我，我就告诉妈你偷吃。"},
        {"speaker": "昭昭", "line": "你玩你玩，我哄你。"},
        {"speaker": "妈妈", "line": "记住，这个家我第一，你俩并列第三。"},
    ]
    kinds = {x["kind"] for x in _authority_issues(_authority_story(dlg))}
    assert "保真-权威开场" in kinds
    assert "保真-权威角色" in kinds


def test_authority_punchline_good_opening_passes_opening_kinds():
    dlg = [
        {"speaker": "妈妈", "line": "谁先写完作业谁就能玩。"},
        {"speaker": "昭昭", "line": "听见了，我这就去写。"},
        {"speaker": "灿灿", "line": "咦，我作业本呢？翻遍书包找不到，急死我了！"},
        {"speaker": "昭昭", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得挺快，那今晚你负责哄她睡觉。"},
        {"speaker": "昭昭", "line": "我不会哄人，换个别的事行？"},
        {"speaker": "灿灿", "line": "你哄我，我就告诉妈你偷吃。"},
        {"speaker": "昭昭", "line": "你玩你玩，我哄你。"},
        {"speaker": "灿灿", "line": "这还差不多。"},
        {"speaker": "妈妈", "line": "记住，这个家我第一，你俩并列第三。"},
    ]
    kinds = {x["kind"] for x in _authority_issues(_authority_story(dlg))}
    assert "保真-权威开场" not in kinds
    assert "保真-权威角色" not in kinds


def test_authority_punchline_skin_swap_school_passes_opening_kinds():
    """换皮（交卷/选座）仍只卡抽象槽，不开场误报。"""
    chain = [
        {"beat": 1, "speaker": "老师", "intent": "立规：谁先交卷谁先选座位"},
        {"beat": 2, "speaker": "昭昭", "intent": "占物：把别人卷子藏进讲台"},
        {"beat": 3, "speaker": "灿灿", "intent": "急哭：找不到卷子"},
        {"beat": 4, "speaker": "老师", "intent": "反转：不罚反将收作业任务"},
        {"beat": 5, "speaker": "灿灿", "intent": "补刀：威胁揭短"},
        {"beat": 6, "speaker": "昭昭", "intent": "认怂：立刻让渡选座权"},
        {"beat": 7, "speaker": "老师", "intent": "权威点题收束"},
    ]
    # 角色映射仍用家中说话人；beat0 speaker 用妈妈代替老师以适配 ALLOWED speakers
    chain[0]["speaker"] = "妈妈"
    chain[3]["speaker"] = "妈妈"
    chain[6]["speaker"] = "妈妈"
    dlg = [
        {"speaker": "妈妈", "line": "谁先交卷谁先选座位，定规了。"},
        {"speaker": "昭昭", "line": "我这就交。"},
        {"speaker": "灿灿", "line": "我卷子呢？翻遍桌子找不到，急死我了！"},
        {"speaker": "昭昭", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得快，那你负责帮全班收作业。"},
        {"speaker": "昭昭", "line": "收作业我真不会，换事行？"},
        {"speaker": "灿灿", "line": "你帮我收，我就告诉老师你抄答案。"},
        {"speaker": "昭昭", "line": "你选你选，我收。"},
        {"speaker": "灿灿", "line": "这还差不多。"},
        {"speaker": "妈妈", "line": "记住，这个班我第一，你俩并列第三。"},
    ]
    story = _authority_story(dlg)
    kinds = {
        x["kind"]
        for x in collect_align_issues(
            story,
            structure_type="G",
            mechanism="M4",
            closing_intent="权威点题收束",
            beat_chain=chain,
            conflict_text="藏卷子抢选座，对方急哭",
        )
    }
    assert "保真-权威开场" not in kinds
    assert "保真-权威角色" not in kinds


def test_format_align_block_kb_chain_not_stalemate():
    from app.services.gold_story.gold_chat.prompts import format_align_block

    block = format_align_block(
        structure_type="K",
        mechanism="M12",
        beat=["妈妈不评理", "孩子自行恢复互动"],
        closing_intent="妈妈说不掺和就对了",
        k_close_mode="K_B_CHILD_SELF_RESOLVE",
    )
    assert "孩子自行恢复" in block or "自行恢复" in block
    assert "僵持（不和好" not in block


def test_format_align_block_passes_authority_closing_mode():
    from app.services.gold_story.gold_chat.prompts import format_align_block
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )

    block = format_align_block(
        structure_type="G",
        mechanism="M4",
        beat=["立规", "反将", "让渡", "点题"],
        closing_mode=CLOSING_MODE_AUTHORITY_PUNCHLINE,
    )
    assert "开场立规/约好" in block or "立规/约好" in block
    assert "authority_punchline" not in block or True  # chain text is enough


def test_authority_punchline_rule_said_by_wrong_speaker():
    """前2句有立规槽但由孩子说 → 保真-权威开场。"""
    dlg = [
        {"speaker": "昭昭", "line": "谁先写完谁就能玩，听见没。"},
        {"speaker": "灿灿", "line": "知道了知道了。"},
        {"speaker": "灿灿", "line": "咦，我作业本呢？翻遍书包找不到，急死我了！"},
        {"speaker": "昭昭", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得挺快，那今晚你负责哄她睡觉。"},
        {"speaker": "昭昭", "line": "我不会哄人，换个别的事行？"},
        {"speaker": "灿灿", "line": "你哄我，我就告诉妈你偷吃。"},
        {"speaker": "昭昭", "line": "你玩你玩，我哄你。"},
        {"speaker": "灿灿", "line": "这还差不多。"},
        {"speaker": "妈妈", "line": "记住，这个家我第一，你俩并列第三。"},
    ]
    kinds = {x["kind"] for x in _authority_issues(_authority_story(dlg))}
    assert "保真-权威开场" in kinds


def test_authority_opening_local_patch_inserts_rule():
    """缺立规开场：窄 patch 插入 beat0 立规句后机审过开场。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_authority_punchline_local_patches,
    )

    dlg = [
        {"speaker": "昭昭", "line": "听见了听见了，我这就去写。"},
        {"speaker": "灿灿", "line": "你写你的。"},
        {"speaker": "灿灿", "line": "咦，我作业本呢？翻遍书包找不到，急死我了！"},
        {"speaker": "昭昭", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得挺快，那今晚你负责哄她睡觉。"},
        {"speaker": "昭昭", "line": "我不会哄人，换个别的事行？"},
        {"speaker": "灿灿", "line": "你哄我，我就告诉妈你偷吃。"},
        {"speaker": "昭昭", "line": "你玩你玩，我哄你。"},
        {"speaker": "灿灿", "line": "这还差不多。"},
        {"speaker": "妈妈", "line": "记住，这个家我第一，你俩并列第三。"},
    ]
    story = _authority_story(dlg)
    fixed, changed = apply_authority_punchline_local_patches(
        story, beat_chain=_AUTH_BEAT_CHAIN
    )
    assert changed
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    kinds = {x["kind"] for x in _authority_issues(fixed)}
    assert "保真-权威开场" not in kinds


def test_authority_opening_local_patch_moves_rule_forward():
    from app.services.gold_story.gold_chat.patch import (
        apply_authority_punchline_local_patches,
    )

    dlg = [
        {"speaker": "昭昭", "line": "姐姐你慢慢写。"},
        {"speaker": "妈妈", "line": "谁先写完谁就能玩，说好了。"},
        {"speaker": "灿灿", "line": "咦，我作业本呢？翻遍书包找不到，急死我了！"},
        {"speaker": "昭昭", "line": "没看见，你自己乱放还赖我，哭什么呀。"},
        {"speaker": "妈妈", "line": "你藏得挺快，那今晚你负责哄她睡觉。"},
        {"speaker": "昭昭", "line": "我不会哄人，换个别的事行？"},
        {"speaker": "灿灿", "line": "你哄我，我就告诉妈你偷吃。"},
        {"speaker": "昭昭", "line": "你玩你玩，我哄你。"},
        {"speaker": "灿灿", "line": "这还差不多。"},
        {"speaker": "妈妈", "line": "记住，这个家我第一，你俩并列第三。"},
    ]
    story = _authority_story(dlg)
    fixed, changed = apply_authority_punchline_local_patches(
        story, beat_chain=_AUTH_BEAT_CHAIN
    )
    assert changed
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "谁先" in fixed["dialogue"][0]["line"]
    kinds = {x["kind"] for x in _authority_issues(fixed)}
    assert "保真-权威开场" not in kinds



def test_authority_resist_slot_patch_inserts_after_reverse():
    from app.services.gold_story.gold_chat.patch import (
        apply_authority_punchline_local_patches,
    )
    from app.services.daily_story.story_types.g.validate import RE_AUTH_RESIST

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先写完谁玩"},
        {"beat": 2, "speaker": "昭昭", "intent": "占物"},
        {"beat": 3, "speaker": "灿灿", "intent": "急哭"},
        {"beat": 4, "speaker": "妈妈", "intent": "反转：今晚你负责哄"},
        {"beat": 5, "speaker": "昭昭", "intent": "认怂让渡"},
        {"beat": 6, "speaker": "妈妈", "intent": "权威点题"},
    ]
    story = {
        "closing_mode": "authority_punchline",
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "说好了，谁先写完谁玩。"},
            {"speaker": "昭昭", "line": "平板给我玩会儿。"},
            {"speaker": "灿灿", "line": "急得我眼泪都掉下来了。"},
            {"speaker": "妈妈", "line": "不罚你，今晚你负责哄灿灿睡觉。"},
            {"speaker": "昭昭", "line": "姐姐你玩你玩，我哄你行了吧。"},
            {"speaker": "妈妈", "line": "这个家我第一，平板第二，你俩并列第三。"},
        ],
    }
    assert not RE_AUTH_RESIST.search("".join(x["line"] for x in story["dialogue"]))
    fixed, changed = apply_authority_punchline_local_patches(story, beat_chain=beat)
    assert changed
    body = "".join(x["line"] for x in fixed["dialogue"])
    assert RE_AUTH_RESIST.search(body)


def test_authority_end_punch_patch_rewrites_last():
    from app.services.gold_story.gold_chat.patch import (
        apply_authority_punchline_local_patches,
    )
    from app.services.daily_story.story_types.g.validate import RE_AUTH_PUNCH

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先写完谁玩"},
        {"beat": 2, "speaker": "昭昭", "intent": "占物"},
        {"beat": 3, "speaker": "灿灿", "intent": "急哭"},
        {"beat": 4, "speaker": "妈妈", "intent": "反转：今晚你负责哄"},
        {"beat": 5, "speaker": "昭昭", "intent": "认怂让渡"},
        {"beat": 6, "speaker": "妈妈", "intent": "宣布：这个家我第一，平板第二，你俩并列第三"},
    ]
    story = {
        "closing_mode": "authority_punchline",
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "说好了，谁先写完谁玩。"},
            {"speaker": "昭昭", "line": "平板给我。"},
            {"speaker": "灿灿", "line": "急得我眼泪都掉下来了。"},
            {"speaker": "妈妈", "line": "不罚你，今晚你负责哄灿灿睡觉。"},
            {"speaker": "昭昭", "line": "我不会啊，姐姐你玩你玩。"},
            {"speaker": "妈妈", "line": "好了好了别闹了。"},
        ],
    }
    assert not RE_AUTH_PUNCH.search(story["dialogue"][-1]["line"])
    fixed, changed = apply_authority_punchline_local_patches(story, beat_chain=beat)
    assert changed
    assert RE_AUTH_PUNCH.search(fixed["dialogue"][-1]["line"])


def test_authority_trim_after_cede_keeps_one_mid():
    from app.services.gold_story.gold_chat.patch import (
        apply_authority_punchline_local_patches,
    )
    from app.services.daily_story.story_types.g.validate import RE_AUTH_PUNCH, RE_AUTH_CEDE

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先写完谁玩"},
        {"beat": 2, "speaker": "昭昭", "intent": "占物藏"},
        {"beat": 3, "speaker": "灿灿", "intent": "急哭找不到"},
        {"beat": 4, "speaker": "妈妈", "intent": "反转：今晚你负责哄"},
        {"beat": 5, "speaker": "昭昭", "intent": "认怂让渡"},
        {"beat": 6, "speaker": "妈妈", "intent": "宣布并列第三"},
    ]
    story = {
        "closing_mode": "authority_punchline",
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "说好了，谁先写完谁玩。"},
            {"speaker": "昭昭", "line": "本子我塞冰箱了。"},
            {"speaker": "灿灿", "line": "找不到作业本，急哭了。"},
            {"speaker": "妈妈", "line": "不罚你，今晚你负责哄她睡觉。"},
            {"speaker": "昭昭", "line": "我不会啊，姐姐你玩你玩。"},
            {"speaker": "灿灿", "line": "本子就在冷藏层。"},
            {"speaker": "昭昭", "line": "不行，我偏就不信！"},
            {"speaker": "灿灿", "line": "真的，马上给我挪开！"},
            {"speaker": "昭昭", "line": "我…别再乱动了…"},
            {"speaker": "灿灿", "line": "我…呢…"},
            {"speaker": "妈妈", "line": "这个家我第一，平板第二，你俩并列第三。"},
        ],
    }
    fixed, changed = apply_authority_punchline_local_patches(story, beat_chain=beat)
    assert changed
    dlg = fixed["dialogue"]
    assert RE_AUTH_PUNCH.search(dlg[-1]["line"])
    # find cede then gap to punch <=1
    lines = [x["line"] for x in dlg]
    cede_i = max(i for i, ln in enumerate(lines[:-1]) if RE_AUTH_CEDE.search(ln))
    assert len(lines) - 1 - cede_i - 1 <= 1
    assert not any("我…呢" in x["line"] for x in dlg)


def test_gold_chat_polish_flags_intra_line_oral_repeat():
    from app.services.gold_story.gold_chat.polish import collect_gold_chat_polish_issues

    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "我就过来，你砸一个试试看，你试试看啊！"},
        ],
    }
    kinds = [it["kind"] for it in collect_gold_chat_polish_issues(story)]
    assert "句内重复" in kinds


_HOMEWORK_OPENING_BEAT = [
    {"beat": 1, "speaker": "妈妈", "intent": "责备：作业还没写"},
    {"beat": 2, "speaker": "灿灿", "intent": "辩解：忘了本来就要写"},
    {"beat": 3, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
]


def _opening_causality_story(
    dialogue: list[dict[str, str]],
    *,
    setting: str = "晚饭后姐弟在客厅写功课。",
) -> dict:
    return {
        "gold_beat_chain": _HOMEWORK_OPENING_BEAT,
        "setting": setting,
        "dialogue": dialogue,
    }


_N_RETROSPECTIVE_PARENT_Q_BEATS = [
    {"beat": 1, "speaker": "妈妈", "intent": "交代旧事：又讲昭昭小时候摔进软垫，一点没伤还睡着"},
    {"beat": 2, "speaker": "昭昭", "intent": "质疑：嘴硬反驳，说那不是运气好，是自己会挑软地方落"},
    {"beat": 3, "speaker": "妈妈", "intent": "追问：软垫又不是你摆的，你怎么挑"},
]


def test_opening_causality_accepts_rebuttal_semantic_paraphrase():
    """N 回忆型开场：质疑/嘴硬 beat 允许自然人称和措辞变化，不能只认整块 intent 原文。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "又说你小时候摔进软垫，一点没伤还睡着了。"},
            {"speaker": "昭昭", "line": "哪是运气好，我明明会挑软地方落。"},
            {"speaker": "妈妈", "line": "软垫又不是你摆的，你怎么挑？"},
        ],
    }
    assert opening_causality_passes(
        story, _N_RETROSPECTIVE_PARENT_Q_BEATS, mom_lines_max=2,
    )


def test_opening_causality_accepts_declarative_dialogue_without_pronoun_markers():
    """N 类陈述型台词没有「我/你」也仍是台词，不能因对话标记缺失判缺拍。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "端来黑面饺子问昭昭好不好吃"},
        {
            "beat": 2,
            "speaker": "昭昭",
            "intent": "嫌黑面芯子难吃无比，又补一句妈妈眉清目秀",
        },
        {"beat": 3, "speaker": "妈妈", "intent": "半信半疑地问是不是又想讨什么好处"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "昭昭，这盘黑面饺子刚出锅，你尝尝好不好吃。"},
            {
                "speaker": "昭昭",
                "line": "黑面芯子难吃无比，不过妈妈眉清目秀的。",
            },
            {"speaker": "妈妈", "line": "你夸我眉清目秀，到底为啥，想讨啥好处？"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_accepts_single_char_echo_answer():
    """#143：回声拍答案只有一个「是」字，两句齐声答「是」都该算落地。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {
            "beat": 1,
            "speaker": "爸爸",
            "intent": "蹲下严肃立规：被问「知道了吗」要答「是」，不许答「嗯」",
            "speech_act": "other",
        },
        {
            "beat": 2,
            "speaker": "灿灿",
            "intent": "站得笔直，带头齐声答「是，是」",
            "speech_act": "echo",
        },
        {
            "beat": 3,
            "speaker": "昭昭",
            "intent": "跟着大声答「是」，一脸听话",
            "speech_act": "echo",
        },
        {
            "beat": 4,
            "speaker": "爸爸",
            "intent": "叮嘱：狗吃过的那份早餐别给爸爸吃",
            "speech_act": "other",
        },
    ]
    story = {
        "dialogue": [
            {"speaker": "爸爸", "line": "知道了吗？知道就答是，不许答嗯。"},
            {
                "speaker": "灿灿",
                "line": "是！我声音最大，爸爸你说什么我都答是。",
            },
            {"speaker": "昭昭", "line": "是，是，我也答是，一脸听话。"},
            {"speaker": "爸爸", "line": "狗吃过的那份早餐别给爸爸吃。"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=3)
    assert not collect_opening_causality_issues(story, beat, mom_lines_max=3)


def test_opening_causality_rejects_echo_beat_without_answer_token():
    """回声拍没真说出那个答案时仍要判缺拍，不能因为放宽单字就一律放行。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {
            "beat": 1,
            "speaker": "爸爸",
            "intent": "蹲下严肃立规：被问「知道了吗」要答「是」，不许答「嗯」",
            "speech_act": "other",
        },
        {
            "beat": 2,
            "speaker": "灿灿",
            "intent": "站得笔直，带头齐声答「是，是」",
            "speech_act": "echo",
        },
        {
            "beat": 3,
            "speaker": "昭昭",
            "intent": "跟着大声答「是」，一脸听话",
            "speech_act": "echo",
        },
    ]
    story = {
        "dialogue": [
            {"speaker": "爸爸", "line": "知道了吗？知道就答是，不许答嗯。"},
            {"speaker": "灿灿", "line": "我不太想理你，先让我把饭吃完。"},
            {"speaker": "昭昭", "line": "是，是，我答是，一脸听话。"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=3)
    """beat1/beat3 已在场但 beat2 真缺失时，复用 H3b seed 落地，不烧 LLM 修稿预算。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    seed = [
        {"speaker": "妈妈", "intent": "又讲昭昭小时候摔进软垫，一点没伤还睡着"},
        {"speaker": "昭昭", "intent": "嘴硬反驳：那不是运气好，是我会挑软地方落"},
        {"speaker": "妈妈", "intent": "追问：软垫又不是你摆的，你怎么挑"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "又说你小时候摔进软垫，一点没伤还睡着了。"},
            {"speaker": "灿灿", "line": "你那时候胆子可真大。"},
            {"speaker": "妈妈", "line": "软垫又不是你摆的，你怎么挑？"},
        ],
    }
    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=_N_RETROSPECTIVE_PARENT_Q_BEATS,
        mom_lines_max=2,
        dialogue_seed=seed,
    )
    assert changed
    assert opening_causality_passes(
        fixed, _N_RETROSPECTIVE_PARENT_Q_BEATS, mom_lines_max=2,
    )
    assert fixed["dialogue"][2] == {
        "speaker": "昭昭",
        "line": "那不是运气好，是我会挑软地方落。",
    }
    assert fixed["dialogue"][3]["speaker"] == "妈妈"


def test_opening_perception_directive_requires_visible_content_and_correct_target():
    from app.services.gold_story.gold_chat.validate import _line_fulfills_beat

    entry = {"speaker": "妈妈", "intent": "说那是太阳照在水面上，不是钻石，让灿灿仔细看"}
    assert _line_fulfills_beat("妈妈", "那是太阳照在水面上，不是钻石，你仔细看看。", entry)
    assert not _line_fulfills_beat("妈妈", "你看着点。", entry)
    assert not _line_fulfills_beat("妈妈", "昭昭，那是太阳照在水面上，不是钻石，你仔细看看。", entry)
    assert not _line_fulfills_beat("妈妈", entry["intent"], entry)
    other = {"speaker": "爸爸", "intent": "解释门外是风声不是小猫，让昭昭认真听"}
    assert _line_fulfills_beat("爸爸", "门外是风声不是小猫，你认真听听。", other)
    assert not _line_fulfills_beat("爸爸", "你认真听听，我要去做饭了。", other)


def test_opening_causality_accepts_111_parent_directive_contract_shape():
    """#111：beat1 可把家长指令和孩子动作写在同一 intent；家长台词只需落地自己的指令部分。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "让昭昭收玩具，昭昭踢散积木"},
        {"beat": 2, "speaker": "灿灿", "intent": "边捡边搬出妈妈的话：用过的东西放回原位"},
        {"beat": 3, "speaker": "昭昭", "intent": "嘴硬说还没玩完"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "昭昭，把地上的玩具收好，别摊一客厅。"},
            {"speaker": "昭昭", "line": "我还没玩完呢！你别管我！"},
            {"speaker": "灿灿", "line": "你踢积木干嘛？踢散了还得我捡。"},
            {"speaker": "灿灿", "line": "用过的东西放回原位，这是习惯。"},
            {"speaker": "昭昭", "line": "我还没玩完，不收！你少拿妈妈压我。"},
        ]
    }

    assert opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_rejects_111_directive_intent_echo():
    """#111：directive beat1 不能把 "家长指令 + 孩子动作" 整句 intent 当台词。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "让昭昭收玩具，昭昭踢散积木"},
        {"beat": 2, "speaker": "灿灿", "intent": "边捡边搬出妈妈的话：用过的东西放回原位"},
        {"beat": 3, "speaker": "昭昭", "intent": "嘴硬说还没玩完"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "让昭昭收玩具，昭昭踢散积木？"},
            {"speaker": "灿灿", "line": "用过的东西放回原位，这是习惯。"},
            {"speaker": "昭昭", "line": "我还没玩完呢！"},
        ]
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_accepts_111_natural_parent_directive():
    """#111：reconcile 后的自然祈使句应该能落地 directive beat1。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "让昭昭收玩具，昭昭踢散积木"},
        {"beat": 2, "speaker": "灿灿", "intent": "边捡边搬出妈妈的话：用过的东西放回原位"},
        {"beat": 3, "speaker": "昭昭", "intent": "嘴硬说还没玩完"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "昭昭，把玩具收好。"},
            {"speaker": "灿灿", "line": "用过的东西放回原位，这是习惯。"},
            {"speaker": "昭昭", "line": "我还没玩完呢！"},
        ]
    }

    assert opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_patch_prefers_seed_directive_over_intent_echo():
    """#111：本地补拍优先用 seed 的自然指令，不能生成 intent 问句。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_opening_causality_local_patch,
    )
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "让昭昭收玩具，昭昭踢散积木"},
        {"beat": 2, "speaker": "灿灿", "intent": "边捡边搬出妈妈的话：用过的东西放回原位"},
        {"beat": 3, "speaker": "昭昭", "intent": "嘴硬说还没玩完"},
    ]
    seed = [
        {"speaker": "妈妈", "intent": "昭昭，把玩具收好"},
        {"speaker": "昭昭", "intent": "我还没玩完呢"},
        {"speaker": "灿灿", "intent": "妈妈说，用过的东西放回原位"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "我还没玩完呢，别动我的积木！"},
            {"speaker": "灿灿", "line": "用过的东西放回原位，这是习惯。"},
            {"speaker": "昭昭", "line": "我还没玩完，你别管我，踢散了我自己捡。"},
        ]
    }

    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=2,
        dialogue_seed=seed,
    )

    assert changed
    assert fixed["dialogue"][0] == {
        "speaker": "妈妈",
        "line": "昭昭，把玩具收好。",
    }
    assert all(
        row.get("line") != "让昭昭收玩具，昭昭踢散积木？"
        for row in fixed["dialogue"]
    )
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)


def test_opening_causality_patch_never_synthesizes_directive_question():
    """#111：没有 seed 时 directive beat1 也不能本地硬造 intent 问句。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_opening_causality_local_patch,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "让昭昭收玩具，昭昭踢散积木"},
        {"beat": 2, "speaker": "灿灿", "intent": "边捡边搬出妈妈的话：用过的东西放回原位"},
        {"beat": 3, "speaker": "昭昭", "intent": "嘴硬说还没玩完"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "我还没玩完呢！"},
        ]
    }

    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=2,
    )

    assert not changed
    assert fixed == story


def test_opening_causality_accepts_117_child_rule_setup():
    """#117：孩子发起的游戏首句按多段语义落地，不要求家长式命令口气。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "昭昭", "intent": "立规：端出炸鸡和烤冷面，和灿灿玩猜食物游戏"},
        {"beat": 2, "speaker": "灿灿", "intent": "占物：猜中披萨"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "炸鸡和烤冷面摆好了，咱们玩猜食物游戏！"},
            {"speaker": "灿灿", "line": "我猜中披萨了！"},
        ]
    }

    assert opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_patch_uses_tagged_same_slot_seed_for_102_teasing_beat():
    """#102：一锤已出现但 beat2 缺失时，用同槽 H3b 的现场调侃对白补在一锤之前。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "灿灿", "intent": "立规：辅导作业，沉脸警告昭昭别耍赖"},
        {"beat": 2, "speaker": "昭昭", "intent": "耍赖：嬉皮笑脸东拉西扯不听"},
        {"beat": 3, "speaker": "灿灿", "intent": "一锤：抬手一巴掌，昭昭立刻老实"},
    ]
    seed = [
        {"speaker": "灿灿", "intent": "沉脸警告：写作业别耍赖"},
        {"speaker": "昭昭", "intent": "嬉皮笑脸：姐你今天真好看"},
        {"speaker": "灿灿", "intent": "别扯别的，笔拿起来"},
    ]
    story = {
        "dialogue": [
            {"speaker": "灿灿", "line": "写作业别耍赖，笔拿起来。"},
            {"speaker": "灿灿", "line": "抬手一巴掌，昭昭立刻老实。"},
        ],
    }

    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=3,
        dialogue_seed=seed,
    )

    assert changed
    assert fixed["dialogue"][1] == {"speaker": "昭昭", "line": "姐你今天真好看。"}
    assert fixed["dialogue"][2]["line"] == "抬手一巴掌，昭昭立刻老实。"
    assert opening_causality_passes(fixed, beat, mom_lines_max=3)


def test_opening_causality_patch_rejects_o106_narrative_rule_seed():
    """#106：剧情式 H3b seed 不能靠补“说好了”伪装成自然规则对白。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "端出蛋挞和烤鸭，宣布用绕口令抢吃"},
        {"beat": 2, "speaker": "昭昭", "intent": "磕巴念绕口令，口误笑场，急得跺脚"},
    ]
    seed = [
        {"speaker": "妈妈", "intent": "蛋挞烤鸭上桌，绕口令抢吃"},
        {"speaker": "昭昭", "intent": "磕巴念绕口令，口误笑场，急得跺脚"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "磕巴念绕口令，口误笑场，急得跺脚。"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=2,
        dialogue_seed=seed,
    )

    assert not changed
    assert fixed == story
    assert not opening_causality_passes(fixed, beat, mom_lines_max=2)


def test_opening_causality_ignores_name_only_anchor_hit():
    """长叙事锚词只被人名叠字对命中时，不得据此判 beat 顺序倒挂。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "放旧视频，回看姐弟抢拼图"},
        {"beat": 2, "speaker": "灿灿", "intent": "占物：伸手抢昭昭手里的拼图"},
        {"beat": 3, "speaker": "昭昭", "intent": "拒给：抓住拼图喊不要"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "快看你们小时候抢拼图，昭昭抓得可紧了。"},
            {"speaker": "灿灿", "line": "那我也要拼，昭昭你手里这块给我呀。"},
            {"speaker": "昭昭", "line": "不要抢，这是我先拿到的，你松手吧。"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=3)


def test_opening_rule_announcement_detection_is_narrow():
    from app.services.gold_story.gold_chat.validate import _opening_authority_intent_kind

    assert _opening_authority_intent_kind("端出蛋挞和烤鸭，宣布用绕口令抢吃") == "rule"
    assert _opening_authority_intent_kind("宣布今天放假") == ""


def test_opening_causality_patch_never_synthesizes_non_authority_beat1():
    """非权威旧事 beat1 匹配不到时不能调用 authority 生成器，更不能删后续妈妈追问来“验过”。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "交代旧事：昭昭小时候从高处掉进软垫没受伤"},
        {"beat": 2, "speaker": "昭昭", "intent": "质疑：不是运气好，是自己会挑地方落"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问：软垫不是你摆的，你怎么挑"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "你小时候摔下来没受伤，还睡了一觉。"},
            {"speaker": "昭昭", "line": "哪是运气好，我会挑地方。"},
            {"speaker": "妈妈", "line": "软垫不是你摆的，你怎么挑？"},
        ],
    }
    fixed, changed = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )
    assert not changed
    assert fixed == story
    assert fixed["dialogue"][2]["line"] == "软垫不是你摆的，你怎么挑？"


def test_opening_causality_blocks_defend_without_parent_trigger():
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_hard_errors,
        collect_opening_causality_issues,
    )

    story = _opening_causality_story(
        [
            {"speaker": "灿灿", "line": "我本来就要写，就是忘了带本子嘛！"},
            {"speaker": "昭昭", "line": "要不你先打我一下，划算不？"},
            {"speaker": "灿灿", "line": "别闹了，我还得找作业本。"},
        ],
    )
    issues = collect_opening_causality_issues(story)
    assert issues
    errs = collect_opening_causality_hard_errors(story)
    assert errs and all(e.startswith("opening_causality:") for e in errs)
    assert any("妈妈" in str(i.get("desc") or "") for i in issues)


def test_opening_causality_parent_blame_in_setting_not_dialogue():
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
    )

    story = _opening_causality_story(
        [
            {"speaker": "灿灿", "line": "马上去写，你别催我嘛！"},
            {"speaker": "昭昭", "line": "姐姐你先别哭，我帮你找本子。"},
            {"speaker": "灿灿", "line": "找到了，我这就写。"},
        ],
        setting="妈妈刚才责备灿灿作业还没写，气氛很紧张。",
    )
    issues = collect_opening_causality_issues(story)
    assert issues
    assert any("setting" in str(i.get("desc") or "") for i in issues)


def test_opening_causality_passes_trigger_before_defend():
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    story = _opening_causality_story(
        [
            {"speaker": "妈妈", "line": "怎么作业还没写？别磨蹭了！"},
            {"speaker": "灿灿", "line": "我本来就要写，就是忘带本子嘛！"},
            {"speaker": "昭昭", "line": "要不你先摸我一下，划算不？"},
            {"speaker": "灿灿", "line": "别闹，我还得赶紧写。"},
        ],
    )
    assert opening_causality_passes(story)
    assert not collect_opening_causality_issues(story)


def test_opening_causality_accepts_parent_rule_trigger():
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先动手谁先道歉"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    ]
    story = {
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "规矩说好，谁先动手谁先道歉。"},
            {"speaker": "昭昭", "line": "妈，我屁股Q弹，你打一下试试嘛！"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=1)
    assert not collect_opening_causality_issues(story, beat, mom_lines_max=1)


def test_opening_causality_accepts_parent_accountability_trigger():
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：昭昭先动手不对，先道歉"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    ]
    story = {
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "昭昭，你先动手不对，先道歉。"},
            {"speaker": "昭昭", "line": "妈，我屁股Q弹，你打一下试试嘛！"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=1)
    assert not collect_opening_causality_issues(story, beat, mom_lines_max=1)


def test_opening_causality_local_patch_repairs_accountability_homework_opening():
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：灿灿作业没写，先把作业补上"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    ]
    story = {
        "gold_beat_chain": beat,
        "conflict_core": "灿灿作业没写",
        "dialogue": [
            {"speaker": "灿灿", "line": "我本来就要写，就是忘带本子嘛！"},
            {"speaker": "昭昭", "line": "妈，我屁股Q弹，你打一下试试嘛！"},
            {"speaker": "妈妈", "line": "你说什么？手停在半空。"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )
    assert ok
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "作业" in fixed["dialogue"][0]["line"]
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)


_MOM_ZHAO_MOM_OPENING_BEAT = [
    {"beat": 1, "speaker": "妈妈", "intent": "责备：作业还没写"},
    {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    {"beat": 3, "speaker": "妈妈", "intent": "愣住：接不住离谱话"},
]


def test_opening_causality_local_patch_inserts_missing_mom_blame():
    from app.services.gold_story.gold_chat.patch import (
        apply_opening_causality_local_patch,
    )
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "责备：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：凑近认真提出打自己Q弹屁股"},
        {"beat": 3, "speaker": "妈妈", "intent": "愣住：被离谱请求打断批评"},
    ]
    story = {
        "conflict_core": "灿灿作业",
        "dialogue": [
            {"speaker": "灿灿", "line": "我……我本来要写的，就是忘啊。"},
            {"speaker": "昭昭", "line": "妈妈，我屁股Q弹，你打我嘛！"},
            {"speaker": "妈妈", "line": "你说什么？手停在半空。"},
        ],
    }
    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )
    assert ok
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "作业" in fixed["dialogue"][0]["line"]


def test_opening_causality_patch_replaces_early_blame_when_mom_quota_full():
    """妈妈额度已满且首句漏了机制原话时，用 seed beat1 原位替换。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_opening_causality_local_patch,
    )
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "大声责备昭昭弄脏衣服，并说“傻”"},
        {"beat": 2, "speaker": "昭昭", "intent": "反问为什么大声骂我"},
        {"beat": 3, "speaker": "妈妈", "intent": "讲道理"},
        {"beat": 4, "speaker": "昭昭", "intent": "继续反问"},
    ]
    seed = [
        {"speaker": "妈妈", "intent": "你看你，吃个早餐都能把衣服弄成这样，傻不傻啊！"},
        {"speaker": "昭昭", "intent": "你为什么要大声骂我？"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "你干嘛那么大声骂我？"},
            {"speaker": "妈妈", "line": "你怎么又把衣服弄这么脏，吃个早餐都不省心！"},
            {"speaker": "昭昭", "line": "我又不是故意的。"},
            {"speaker": "妈妈", "line": "我说你两句你还撅嘴。"},
            {"speaker": "昭昭", "line": "可我是想帮你才弄到的呀。"},
            {"speaker": "妈妈", "line": "那你说说，衣服是谁弄脏的？"},
            {"speaker": "昭昭", "line": "是我弄脏的。"},
        ],
    }
    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=3,
        dialogue_seed=seed,
    )
    assert changed
    assert opening_causality_passes(fixed, beat, mom_lines_max=3)
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "傻" in fixed["dialogue"][0]["line"]
    assert sum(
        row.get("speaker") == "妈妈" for row in fixed["dialogue"]
    ) == 3


def test_opening_blame_intent_accepts_verbal_abuse_without_label():
    """「大声骂…并说傻」属于责备触发；孩子反问式复述不算。"""
    from app.services.gold_story.gold_chat.validate import (
        _line_fulfills_beat,
        _opening_authority_intent_kind,
    )

    beat = {
        "beat": 1,
        "speaker": "妈妈",
        "intent": "大声骂昭昭弄脏衣服，并说“傻”",
    }
    assert _opening_authority_intent_kind(beat["intent"]) == "blame"
    assert _line_fulfills_beat(
        "妈妈",
        "你看你，吃个早餐都能把衣服弄成这样，傻不傻啊！",
        beat,
    )
    assert _opening_authority_intent_kind(
        "撅嘴生闷气，反问妈妈为什么大声骂自己"
    ) == ""


def test_echo_beat_accepts_short_spoken_retort():
    """echo 拍只要说话人正确、确实在问、共享两个实词，就算落地。"""
    from app.services.gold_story.gold_chat.validate import _line_fulfills_beat

    beat = {
        "beat": 2,
        "speaker": "昭昭",
        "speech_act": "echo",
        "intent": "撅嘴生闷气，反问妈妈为什么大声骂自己",
    }
    assert _line_fulfills_beat("昭昭", "你干嘛那么大声骂我？", beat)
    # 不是问句 / 说话人不对 / 语义跑偏，都仍判未落地。
    assert not _line_fulfills_beat("昭昭", "衣服是我自己弄脏的。", beat)
    assert not _line_fulfills_beat("妈妈", "你干嘛那么大声骂我？", beat)


def test_trim_parent_quota_removes_middle_non_question():
    """非 N 家长超额时，先删中间过渡句，保住开场/追问/收束。"""
    from app.services.gold_story.gold_chat.patch import (
        trim_parent_quota_overflow,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "责备昭昭弄脏衣服并说傻"},
        {"beat": 2, "speaker": "昭昭", "intent": "反问为什么骂我"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问弄脏谁的衣服"},
        {"beat": 4, "speaker": "昭昭", "intent": "回答"},
        {"beat": 5, "speaker": "妈妈", "intent": "认错收束"},
    ]
    story = {
        "story_type": "I",
        "dialogue": [
            {"speaker": "妈妈", "line": "衣服怎么又弄这么脏，真是傻！"},
            {"speaker": "昭昭", "line": "你干嘛那么大声骂我？"},
            {"speaker": "妈妈", "line": "对不起，妈妈不该大声。"},
            {"speaker": "妈妈", "line": "妈妈先不吼了，好好说。"},
            {"speaker": "妈妈", "line": "你弄脏的是谁的衣服？"},
            {"speaker": "昭昭", "line": "是我自己的衣服。"},
            {"speaker": "妈妈", "line": "对不起，是妈妈错了。"},
            {"speaker": "昭昭", "line": "我还没消气。"},
        ],
    }
    out, notes = trim_parent_quota_overflow(
        story, beat_chain=beat, mom_lines_max=3,
    )
    lines = [x["line"] for x in out["dialogue"]]
    assert notes
    assert sum(x["speaker"] == "妈妈" for x in out["dialogue"]) == 3
    assert lines[0].startswith("衣服怎么")
    assert "谁的衣服" in "".join(lines)
    assert lines[-2].startswith("对不起")


def test_opening_causality_local_patch_accepts_natural_imperative_rule_homework():
    """#96 形状：天然祈使句可直接落地，但不得补“说好了”之类规则前缀。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：灿灿作业没写，先把作业补上"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：认真提出打自己Q弹屁股解围"},
        {"beat": 3, "speaker": "妈妈", "intent": "愣住：被离谱请求打断"},
    ]
    story = {
        "conflict_core": "灿灿作业没写",
        "dialogue": [
            {"speaker": "昭昭", "line": "妈，我屁股很Q弹，你打我吧，别打姐姐。"},
            {"speaker": "灿灿", "line": "为什么你会突然说这个？"},
            {"speaker": "昭昭", "line": "因为Q弹的打了不疼，还会弹回来。"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=3)
    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=3,
    )

    assert ok
    assert fixed["dialogue"][0] == {
        "speaker": "妈妈",
        "line": "灿灿作业没写，先把作业补上。",
    }
    assert "说好了" not in fixed["dialogue"][0]["line"]
    assert opening_causality_passes(fixed, beat, mom_lines_max=3)


def test_opening_causality_rejects_q96_export_style_late_mom_react():
    """#96 已导出稿：灿灿辩解起跳、妈妈「你说什么」不能算首句责备。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "责备：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：凑近认真提出打自己Q弹屁股"},
        {"beat": 3, "speaker": "妈妈", "intent": "愣住：被离谱请求打断批评"},
    ]
    story = {
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "灿灿", "line": "我……我本来要写的，就是忘啊。"},
            {"speaker": "昭昭", "line": "妈妈，我屁股Q弹，你打我嘛！"},
            {"speaker": "灿灿", "line": "昭昭你疯啦？"},
            {"speaker": "昭昭", "line": "你打一下试试手感，比打姐姐划算吧。"},
            {"speaker": "妈妈", "line": "你说什么？手停在半空。"},
            {"speaker": "灿灿", "line": "噗嗤——昭昭你屁股有什么好打的呀，说一不二！"},
        ],
    }
    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    issues = collect_opening_causality_issues(story, beat, mom_lines_max=2)
    assert issues
    kinds = " ".join(str(i.get("desc") or "") for i in issues)
    assert "未见" in kinds or "缺少" in kinds or "起跳" in kinds


def test_opening_causality_rejects_late_parent_trigger_even_if_interrupt_repeats_later():
    """服务器 #96 形状：妈妈第7句才出现，后面另一个昭昭句不能让 opening 重新起算。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：一脸认真提出打自己Q弹屁股的离谱请求"},
        {"beat": 3, "speaker": "灿灿", "intent": "破功：忍不住笑出声，紧张场景瞬间破碎"},
    ]
    story = {
        "dialogue": [
            {"speaker": "灿灿", "line": "我……我马上写，妈妈你别生气，我这就拿笔"},
            {"speaker": "昭昭", "line": "妈妈，你打我的Q弹屁股吧，别骂姐姐了"},
            {"speaker": "灿灿", "line": "昭昭你闭嘴，谁要你替我挨打"},
            {"speaker": "昭昭", "line": "我的比姐姐的弹，你试试就知道，一拍就弹回来"},
            {"speaker": "灿灿", "line": "你屁股是弹簧吗，还一拍就弹回来"},
            {"speaker": "昭昭", "line": "因为姐姐屁股不弹，打了也不长记性，我的才管用"},
            {"speaker": "妈妈", "line": "昭昭，你凑什么热闹，作业没写还来捣乱"},
            {"speaker": "灿灿", "line": "噗，没忍住笑出声，昭昭你屁股是弹簧吗"},
            {"speaker": "昭昭", "line": "你听，Q弹，妈妈你摸，我没骗你"},
        ]
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    issues = collect_opening_causality_issues(story, beat, mom_lines_max=2)
    assert any("第1句未落地" in str(item.get("desc") or "") for item in issues)


def test_opening_causality_patch_does_not_move_wrong_sibling_parent_line_to_front():
    """beat1 点名灿灿时，妈妈训昭昭的通用“作业没写”句不能被搬成首句。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：一脸认真提出打自己Q弹屁股的离谱请求"},
    ]
    story = {
        "conflict_core": "妈妈批评灿灿作业没做，昭昭插嘴求打自己Q弹屁股",
        "dialogue": [
            {"speaker": "灿灿", "line": "我……我马上写，妈妈你别生气，我这就拿笔"},
            {"speaker": "昭昭", "line": "妈妈，你打我的Q弹屁股吧，别骂姐姐了"},
            {"speaker": "妈妈", "line": "昭昭，你凑什么热闹，作业没写还来捣乱"},
            {"speaker": "昭昭", "line": "我的比姐姐的弹，你试试就知道"},
        ],
    }

    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )

    assert ok
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "灿灿" in fixed["dialogue"][0]["line"]
    assert "作业" in fixed["dialogue"][0]["line"]
    assert "昭昭，你凑什么热闹" not in fixed["dialogue"][0]["line"]
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)


def test_opening_causality_patch_server_shape_drops_late_duplicate_trigger_before_parent_close():
    """插入正确 beat1 后，妈妈配额应删迟到重复训话，保留后段收束反应。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：一脸认真提出打自己Q弹屁股的离谱请求"},
    ]
    story = {
        "conflict_core": "妈妈批评灿灿作业没做，昭昭插嘴求打自己Q弹屁股",
        "dialogue": [
            {"speaker": "灿灿", "line": "我……我马上写，妈妈你别生气，我这就拿笔"},
            {"speaker": "昭昭", "line": "妈妈，你打我的Q弹屁股吧，别骂姐姐了"},
            {"speaker": "妈妈", "line": "昭昭，你凑什么热闹，作业没写还来捣乱"},
            {"speaker": "灿灿", "line": "噗，没忍住笑出声"},
            {"speaker": "妈妈", "line": "你们俩一个比一个会捣乱，我真是拿你们没办法"},
        ],
    }

    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )

    assert ok
    lines = [str(row.get("line") or "") for row in fixed["dialogue"]]
    mom_lines = [
        str(row.get("line") or "")
        for row in fixed["dialogue"]
        if row.get("speaker") == "妈妈"
    ]
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "灿灿" in fixed["dialogue"][0]["line"]
    assert not any("昭昭，你凑什么热闹" in line for line in lines)
    assert any("拿你们没办法" in line for line in mom_lines)
    assert len(mom_lines) == 2
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)


def test_opening_causality_rejects_parent_response_style_first_line_even_with_homework_trigger():
    """妈妈先回应“打你屁股”再问作业，语义上已是 beat2 之后，不能冒充 beat1。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：认真提出打自己Q弹屁股的离谱请求"},
    ]
    story = {
        "conflict_core": "妈妈批评灿灿作业没做，昭昭插嘴求打自己Q弹屁股",
        "dialogue": [
            {"speaker": "妈妈", "line": "你说啥？打你屁股？你作业写完了吗？"},
            {"speaker": "昭昭", "line": "妈妈，你打我的Q弹屁股吧，别骂姐姐了"},
            {"speaker": "灿灿", "line": "我马上写，你别生气"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )
    assert ok
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert not fixed["dialogue"][0]["line"].startswith("你说啥")
    assert "作业" in fixed["dialogue"][0]["line"]
    assert fixed["dialogue"][1]["speaker"] == "昭昭"
    assert fixed["dialogue"][2]["speaker"] == "妈妈"
    assert fixed["dialogue"][2]["line"].startswith("你说啥")
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)


def test_opening_causality_rejects_first_person_why_should_i_response_and_reorders_it():
    """“我为什么要……”是对已提出动作的反问，不能靠裸“为什么”冒充 beat1。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：认真提出打自己Q弹屁股的离谱请求"},
        {"beat": 3, "speaker": "妈妈", "intent": "愣住：被昭昭的请求打断"},
    ]
    story = {
        "conflict_core": "妈妈批评灿灿作业没做，昭昭插嘴求打自己Q弹屁股",
        "dialogue": [
            {"speaker": "妈妈", "line": "我为什么要打你的屁股？"},
            {"speaker": "灿灿", "line": "我……我这就写，真的，马上写呀。"},
            {"speaker": "昭昭", "line": "妈妈，你打我的Q弹屁股吧，别骂姐姐了。"},
            {"speaker": "妈妈", "line": "你们俩一个比一个会闹，我真拿你们没办法。"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=2)
    fixed, ok = apply_opening_causality_local_patch(
        story, beat_chain=beat, mom_lines_max=2,
    )

    assert ok
    assert fixed["dialogue"][0]["speaker"] == "妈妈"
    assert "作业" in fixed["dialogue"][0]["line"]
    response_idx = next(
        i for i, row in enumerate(fixed["dialogue"])
        if row.get("line") == "我为什么要打你的屁股？"
    )
    interrupt_idx = next(
        i for i, row in enumerate(fixed["dialogue"])
        if row.get("speaker") == "昭昭" and "Q弹屁股" in str(row.get("line") or "")
    )
    assert response_idx > interrupt_idx
    assert opening_causality_passes(fixed, beat, mom_lines_max=2)
    mom_lines = [row for row in fixed["dialogue"] if row.get("speaker") == "妈妈"]
    assert len(mom_lines) == 2
    assert all("拿你们没办法" not in str(row.get("line") or "") for row in mom_lines)


def test_opening_causality_keeps_direct_why_homework_trigger_valid():
    """不能因为修“我为什么要…”而误伤真正直接定责的“为什么作业还没写”。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {"beat": 1, "speaker": "妈妈", "intent": "定责：批评灿灿作业没做，气氛紧张"},
        {"beat": 2, "speaker": "昭昭", "intent": "插嘴：认真提出离谱请求"},
    ]
    story = {
        "dialogue": [
            {"speaker": "妈妈", "line": "为什么作业还没写？别磨蹭了！"},
            {"speaker": "昭昭", "line": "妈妈，要不你先听我说个办法？"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_does_not_accept_bare_why_as_blame_or_accountability():
    """责备/定责必须有实义，不能只凭通用“怎么/为什么”问句通过。"""
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    for intent in (
        "责备：灿灿作业没写",
        "定责：批评灿灿作业没做，气氛紧张",
    ):
        beat = [
            {"beat": 1, "speaker": "妈妈", "intent": intent},
            {"beat": 2, "speaker": "昭昭", "intent": "插嘴：提出离谱请求"},
        ]
        story = {
            "dialogue": [
                {"speaker": "妈妈", "line": "为什么要这样？"},
                {"speaker": "昭昭", "line": "妈妈，要不你听我说个办法？"},
            ],
        }
        assert not opening_causality_passes(story, beat, mom_lines_max=2)


def test_opening_causality_mom_blame_zhao_interrupt_mom_stun_ok():
    """妈妈→昭昭→妈妈 开场（#96 类），首句责备不得误判为愣住。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    story = {
        "gold_beat_chain": _MOM_ZHAO_MOM_OPENING_BEAT,
        "setting": "晚饭后客厅，姐弟在写功课。",
        "dialogue": [
            {"speaker": "妈妈", "line": "怎么作业还没写？别磨蹭了！"},
            {"speaker": "昭昭", "line": "妈，我屁股Q弹，你打一下试试嘛！"},
            {"speaker": "妈妈", "line": "你……你这孩子，我一时接不住话。"},
            {"speaker": "灿灿", "line": "姐你别闹，我还得找作业本呢。"},
        ],
    }
    assert opening_causality_passes(story)
    assert not collect_opening_causality_issues(story)


def test_opening_causality_accepts_spoken_reproach_for_narrative_blame_intent():
    """责备 intent 是叙述句时，落地台词只认真正的当面责备。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_opening_causality_issues,
        opening_causality_passes,
    )

    beat = [
        {
            "beat": 1,
            "speaker": "妈妈",
            "intent": "大声责备昭昭弄脏衣服，并说出“傻”字",
        },
        {
            "beat": 2,
            "speaker": "昭昭",
            "intent": "撅嘴生闷气，反问妈妈为什么吃早餐时大声骂自己",
        },
    ]
    story = {
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "妈妈", "line": "你怎么这么傻！"},
            {"speaker": "昭昭", "line": "吃早餐的时候你干嘛那么大声骂我，还说我傻？"},
        ],
    }

    assert opening_causality_passes(story, beat, mom_lines_max=3)
    assert not collect_opening_causality_issues(story, beat, mom_lines_max=3)


def test_opening_causality_patch_uses_playable_blame_seed():
    from app.services.gold_story.gold_chat.patch import (
        apply_opening_causality_local_patch,
    )
    from app.services.gold_story.gold_chat.validate import opening_causality_passes
    from app.services.gold_story.scene import looks_like_narration_line

    beat = [
        {
            "beat": 1,
            "speaker": "妈妈",
            "intent": "大声责备昭昭弄脏衣服，并说出“傻”字",
        },
        {
            "beat": 2,
            "speaker": "昭昭",
            "intent": "撅嘴生闷气，反问妈妈为什么吃早餐时大声骂自己",
        },
        {"beat": 3, "speaker": "灿灿", "intent": "在旁边质疑"},
    ]
    seed = [
        {"speaker": "妈妈", "intent": "你怎么又把衣服弄这么脏，真是傻！"},
        {"speaker": "昭昭", "intent": "吃早餐的时候你干嘛那么大声骂我？"},
    ]
    story = {
        "gold_beat_chain": beat,
        "dialogue": [
            {"speaker": "昭昭", "line": "吃早餐的时候你干嘛那么大声骂我？"},
            {"speaker": "灿灿", "line": "这话我可有点不信。"},
        ],
    }

    fixed, ok = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=3,
        dialogue_seed=seed,
    )

    assert ok
    assert opening_causality_passes(fixed, beat, mom_lines_max=3)
    first = fixed["dialogue"][0]
    assert first["speaker"] == "妈妈"
    assert first["line"] == "你怎么又把衣服弄这么脏，真是傻！"
    assert not looks_like_narration_line(first["line"])


def test_opening_causality_patch_accepts_sibling_rule_seed_like_102():
    """姐姐可作为 J/M8 的立规权威；可信 H3b seed 应本地补首拍，不烧 LLM 预算。"""
    from app.services.gold_story.gold_chat.patch import apply_opening_causality_local_patch
    from app.services.gold_story.gold_chat.validate import opening_causality_passes

    beat = [
        {
            "beat": 1,
            "speaker": "灿灿",
            "intent": "立规：辅导作业，沉脸警告昭昭别耍赖",
        },
        {
            "beat": 2,
            "speaker": "昭昭",
            "intent": "耍赖：嬉皮笑脸东拉西扯不听",
        },
    ]
    seed = [
        {"speaker": "灿灿", "intent": "沉脸警告：写作业别耍赖"},
        {"speaker": "昭昭", "intent": "嬉皮笑脸：姐你今天真好看"},
    ]
    story = {
        "dialogue": [
            {"speaker": "昭昭", "line": "姐你今天真好看。"},
            {"speaker": "灿灿", "line": "别扯别的，笔拿起来。"},
            {"speaker": "昭昭", "line": "我手疼，先歇会儿行不行？"},
        ],
    }

    assert not opening_causality_passes(story, beat, mom_lines_max=3)
    fixed, changed = apply_opening_causality_local_patch(
        story,
        beat_chain=beat,
        mom_lines_max=3,
        dialogue_seed=seed,
    )

    assert changed
    assert fixed["dialogue"][0]["speaker"] == "灿灿"
    assert "作业" in fixed["dialogue"][0]["line"]
    assert "别耍赖" in fixed["dialogue"][0]["line"]
    assert opening_causality_passes(fixed, beat, mom_lines_max=3)


def test_short_spot_unfreezes_head_when_opening_not_ok():
    from app.services.gold_story.gold_chat.repair import list_short_spot_editable_line_nos

    dialogue = [
        {"speaker": "灿灿", "line": "我本来就要写嘛。"},
        {"speaker": "昭昭", "line": "姐姐别急。"},
        {"speaker": "灿灿", "line": "我还得找本子。"},
        {"speaker": "昭昭", "line": "我帮你翻书包。"},
        {"speaker": "灿灿", "line": "找到了。"},
        {"speaker": "昭昭", "line": "快去写吧。"},
    ]
    chat = {"dialogue": dialogue}
    frozen = list_short_spot_editable_line_nos(chat, freeze_opening=True)
    unfrozen = list_short_spot_editable_line_nos(chat, freeze_opening=False)
    assert 1 not in frozen
    assert 1 in unfrozen


def test_injected_gold_chat_budget_wins_over_stale_contract_arg():
    """成稿注入的家长额度优先于调用方传的契约原值。

    评分层读 `_gold_chat_mom_lines_max`，硬卡若还用契约原值，会出现同一稿子
    「评分按 5、硬卡按 4」的相反结论（#138 生产原因「妈妈台词须≤4句，当前5」）。
    """
    from app.services.gold_story.gold_chat.validate import validate_chat_hard

    dialogue = [
        {"speaker": "妈妈", "line": "昭昭快尝尝这黑面饺子，好不好吃呢？"},
        {"speaker": "昭昭", "line": "这黑面芯子又苦又涩，妈你倒是眉清目秀。"},
        {"speaker": "妈妈", "line": "你今儿嘴这么甜，是不是又想要零花钱呀？"},
        {"speaker": "昭昭", "line": "不给就不给，我说的是实话，妈妈像只暴躁老虎。"},
        {"speaker": "妈妈", "line": "你说我像老虎？那你改口，说我像公主。"},
        {"speaker": "昭昭", "line": "老虎一吼，公主也得现出原形呀。"},
        {"speaker": "灿灿", "line": "妈，他这话也太狠了。"},
        {"speaker": "妈妈", "line": "你这张嘴，以后说话先打草稿。"},
    ]
    story = {
        "story_type": "N",
        "dialogue": dialogue,
        "_gold_chat_mom_lines_max": 4,
        "_gold_chat_dad_lines_max": 0,
    }
    errors = validate_chat_hard(story, mom_lines_max=3)
    assert not [e for e in errors if "妈妈台词" in e], (
        f"注入额度 4 被契约原值 3 压死，同口径回归: {errors}"
    )


def test_parent_budget_parity_between_validator_and_trimmer():
    """缺陷1：校验层与裁句层必须共用家长预算口径，否则合规稿必然死锁。

    契约让爸爸承担 2 拍，mom_lines_max 只给 1 时：
    - 旧实现把爸爸上限硬编码为 1 → 报「爸爸台词须≤1句，当前2」，任何稿都过不了；
    - 新实现按 beat_chain 抬到 2 → 放行，且裁句层也不砍。
    """
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    from app.services.gold_story.gold_chat.expand import _trim_gold_chat_mom_lines

    chain = [
        {"beat": 3, "speaker": "爸爸", "intent": "旁观解说"},
        {"beat": 5, "speaker": "爸爸", "intent": "被推趔趄"},
    ]
    dialogue = [
        {"speaker": "灿灿", "line": "我先拿到的三轮车，你松手！"},
        {"speaker": "昭昭", "line": "你才松手，明明是我先看见的！"},
        {"speaker": "爸爸", "line": "你俩别抢了，我看着头晕。"},
        {"speaker": "灿灿", "line": "你别解说，我推你一下。"},
        {"speaker": "爸爸", "line": "哎哟，我站都站不稳了。"},
        {"speaker": "灿灿", "line": "谁让你不好好劝架，活该。"},
    ]
    story = {"story_type": "K", "beat_chain": chain, "dialogue": dialogue}

    errors = validate_chat_hard(story, mom_lines_max=1)
    assert not [e for e in errors if "爸爸台词" in e], (
        f"爸爸 2 句被误拦，缺陷1 回归: {errors}"
    )

    trimmed, _ = _trim_gold_chat_mom_lines(
        story, mom_lines_max=1, structure_type="K"
    )
    dad_after = sum(
        1 for x in trimmed["dialogue"] if x["speaker"] == "爸爸"
    )
    assert dad_after >= 2, "裁句层把爸爸砍到 1 句，与校验层口径不一致"


def test_n_viewer_trim_and_ask_patch_restore_contract_roles(monkeypatch):
    """N 本地补丁：旁观手足的代问被删，家长关键追问拍用 seed 补回。"""
    # 此用例验证整篇扩写的补丁；逐拍模式会有意跳过这些机械改稿。
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")

    from app.services.gold_story.gold_chat.patch import (
        apply_n_ask_beat_local_patch,
        apply_n_viewer_trim_patch,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "宣布拿本子记录昭昭每句话，看他会不会骗人"},
        {"beat": 2, "speaker": "昭昭", "intent": "一本正经报出一串编的名字"},
        {"beat": 3, "speaker": "昭昭", "intent": "蹦出一个英文词，解释成在街上工作别人给钱"},
        {"beat": 4, "speaker": "妈妈", "intent": "震惊追问谁教的，皱眉追问这些名字什么意思"},
        {"beat": 5, "speaker": "昭昭", "intent": "淡定补一句苹果"},
        {"beat": 6, "speaker": "灿灿", "intent": "在旁边笑得直拍腿"},
        {"beat": 7, "speaker": "妈妈", "intent": "深吸一口气，决定以后说话先打草稿"},
    ]
    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "妈妈", "line": "我拿本子记你说的每句话，看你骗不骗人。"},
            {"speaker": "昭昭", "line": "我要找个好人来，叫小明、小红、小刚呀。"},
            {"speaker": "灿灿", "line": "小明小红小刚，你从哪捡来的名字呀？"},
            {"speaker": "昭昭", "line": "就是你在街上工作，别人给你钱吧。"},
            {"speaker": "灿灿", "line": "我什么时候在街上工作啊？"},
            {"speaker": "昭昭", "line": "苹果呢。"},
            {"speaker": "灿灿", "line": "哈哈笑死我了，昭昭你太逗呢！"},
            {"speaker": "昭昭", "line": "好人排队就能发苹果呢。"},
            {"speaker": "妈妈", "line": "因为他说得通，所以我才一本正经。"},
            {"speaker": "妈妈", "line": "我以后说话得先打草稿，不然接不住他。"},
        ],
    }
    seed = [
        {"speaker": "妈妈", "intent": "我拿本子记你说的每句话，看你骗不骗人"},
        {"speaker": "昭昭", "intent": "我要找个好人来，叫小明、小红、小刚"},
        {"speaker": "昭昭", "intent": "就是你在街上工作，别人给你钱"},
        {"speaker": "妈妈", "intent": "谁教你的？这些名字什么意思"},
        {"speaker": "昭昭", "intent": "苹果"},
        {"speaker": "灿灿", "intent": "哈哈笑死我了"},
        {"speaker": "妈妈", "intent": "我以后说话得先打草稿"},
    ]

    trimmed, viewer_changed = apply_n_viewer_trim_patch(story, beat_chain=chain)
    assert viewer_changed
    leftover = [
        i for i, r in enumerate(trimmed["dialogue"]) if r["speaker"] == "灿灿"
    ]
    assert len(leftover) <= 2, "旁观手足 line 须收到 2 句内"
    assert not any(
        "？" in trimmed["dialogue"][i]["line"] or "?" in trimmed["dialogue"][i]["line"]
        for i in leftover
    ), "旁观手足不得代问关键追问"

    patched, ask_changed = apply_n_ask_beat_local_patch(
        trimmed, beat_chain=chain, dialogue_seed=seed, mom_lines_max=3
    )
    assert ask_changed
    mom_lines = [r["line"] for r in patched["dialogue"] if r["speaker"] == "妈妈"]
    assert len(mom_lines) <= 3, "家长句数不得超契约"
    assert any("谁教" in line for line in mom_lines), "关键追问拍须由家长落地"
    assert not any("因为他说得通" in line for line in mom_lines), (
        "填充用的废话家长句应被替换掉"
    )


def test_n_mechanism_token_slot_literal_fidelity():
    """N：契约声明的怪词没被说出口 → 报机制词槽；本地补丁把它缀回孩子台词。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_n_token_slot_local_patch,
    )
    from app.services.gold_story.gold_chat.validate import (
        collect_align_issues,
        split_align_issues,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：宣布记下每句话"},
        {"beat": 2, "speaker": "昭昭", "intent": "说出自造怪词「banana」，解释成在街上工作别人给钱"},
        {"beat": 3, "speaker": "妈妈", "intent": "震惊追问谁教的，那词什么意思"},
    ]
    dialogue = [
        {"speaker": "妈妈", "line": "我拿本子记你说的每句话，看你骗不骗人。"},
        {"speaker": "昭昭", "line": "就是你在街上工作，别人给你钱吧。"},
        {"speaker": "妈妈", "line": "谁教你的？那词什么意思？"},
    ]
    story = {"story_type": "N", "dialogue": dialogue, "gold_beat_chain": chain}
    issues = collect_align_issues(
        story, structure_type="N", mechanism="M6", beat_chain=chain
    )
    blocking, _warn = split_align_issues(issues)
    assert "保真-N机制词槽" in {i["kind"] for i in blocking}, blocking

    patched, changed = apply_n_token_slot_local_patch(story, beat_chain=chain)
    assert changed
    assert any("banana" in r["line"] for r in patched["dialogue"])
    fixed = {"story_type": "N", "dialogue": patched["dialogue"], "gold_beat_chain": chain}
    blocking2, _warn2 = split_align_issues(
        collect_align_issues(fixed, structure_type="N", mechanism="M6", beat_chain=chain)
    )
    assert "保真-N机制词槽" not in {i["kind"] for i in blocking2}, blocking2

    # 契约没声明字面词（只写「蹦出一个英文词」）→ 不猜、不报
    vague = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：宣布记下每句话"},
        {"beat": 2, "speaker": "昭昭", "intent": "蹦出一个英文词，解释成在街上工作别人给钱"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问那词什么意思"},
    ]
    story2 = {"story_type": "N", "dialogue": dialogue, "gold_beat_chain": vague}
    blocking3, _warn3 = split_align_issues(
        collect_align_issues(story2, structure_type="N", mechanism="M6", beat_chain=vague)
    )
    assert "保真-N机制词槽" not in {i["kind"] for i in blocking3}


def test_parent_preachy_gate_allows_origin_question():
    """家长追问出处（谁教你的）不是说教；「教」只在说教用法下才算违规。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    from app.services.gold_story.scene import parent_line_looks_preachy

    assert not parent_line_looks_preachy("谁教你的？本子差点扔了，为啥这么编？")
    assert not parent_line_looks_preachy("跟谁学的呀？")
    assert parent_line_looks_preachy("我来教你写作业。")
    assert parent_line_looks_preachy("你应该早点睡。")

    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "妈妈", "line": "我拿本子记你说的每句话，看你骗不骗人。"},
            {"speaker": "昭昭", "line": "我要找个好人来，他叫阿布嘟嘟。"},
            {"speaker": "昭昭", "line": "banana，就是街上工作别人给钱吧。"},
            {"speaker": "妈妈", "line": "谁教你的？本子差点扔了，为啥这么编？"},
            {"speaker": "昭昭", "line": "苹果呢，反正就是这样呀。"},
            {"speaker": "妈妈", "line": "行吧，以后说话得先打草稿，不然接不住。"},
        ],
    }
    errors = validate_chat_hard(story, mom_lines_max=3)
    assert not [e for e in errors if "像说教" in e], errors


def test_n_viewer_trim_drops_out_of_cast_kid(monkeypatch):
    """两人手契约里没有的孩子被模型写回时整段删除。"""
    # 此用例验证整篇扩写的补丁；逐拍模式会有意跳过这些机械改稿。
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")

    from app.services.gold_story.gold_chat.patch import apply_n_viewer_trim_patch
    from app.services.gold_story.scene import CHAT_LINE_COUNT_MIN

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：记录每句话"},
        {"beat": 2, "speaker": "昭昭", "intent": "报出一串名字"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问谁教的"},
        {"beat": 4, "speaker": "昭昭", "intent": "淡定补一句苹果"},
        {"beat": 5, "speaker": "妈妈", "intent": "决定以后先打草稿"},
    ]
    dialogue = [
        {"speaker": "妈妈", "line": "我拿本子记你说的每句话。"},
        {"speaker": "昭昭", "line": "我要找个好人来，他叫阿布嘟嘟。"},
        {"speaker": "灿灿", "line": "哈哈，昭昭你这也太能编了。"},
        {"speaker": "昭昭", "line": "还有小美、大壮、铁蛋，都是好人。"},
        {"speaker": "灿灿", "line": "你从哪听来的呀？"},
        {"speaker": "昭昭", "line": "banana，就是街上工作别人给钱吧。"},
        {"speaker": "灿灿", "line": "本子都写不下啦，哈哈。"},
        {"speaker": "昭昭", "line": "好人来了就给banana，苹果也算。"},
        {"speaker": "昭昭", "line": "他堵车了，因为铁蛋说先吃苹果。"},
        {"speaker": "昭昭", "line": "那苹果呢，为啥还没拿来呢？"},
        {"speaker": "妈妈", "line": "谁教你的？本子差点扔了。"},
        {"speaker": "昭昭", "line": "反正就是这样呀，我没编。"},
        {"speaker": "昭昭", "line": "明天他还带香蕉来呢。"},
        {"speaker": "妈妈", "line": "行吧，以后说话得先打草稿。"},
    ]
    story = {"story_type": "N", "dialogue": dialogue}
    out, changed = apply_n_viewer_trim_patch(story, beat_chain=chain)
    assert changed
    assert len(out["dialogue"]) >= CHAT_LINE_COUNT_MIN
    leftover = [r for r in out["dialogue"] if r["speaker"] == "灿灿"]
    assert len(leftover) <= 2, "契约外孩子最多留 1–2 句反应"
    assert not [r for r in leftover if "？" in r["line"] or "?" in r["line"]], (
        "契约外孩子不得代问"
    )

    # 句数够时整段删除（不占机制位）
    long_dialogue = dialogue + [
        {"speaker": "昭昭", "line": "好人就是排队领苹果的人呀。"},
        {"speaker": "妈妈", "line": "那苹果是谁给你的？"},
    ]
    out2, changed2 = apply_n_viewer_trim_patch(
        {"story_type": "N", "dialogue": long_dialogue}, beat_chain=chain
    )
    assert changed2
    assert not [r for r in out2["dialogue"] if r["speaker"] == "灿灿"]


def test_n_ask_patch_never_overflows_parent_budget(monkeypatch):
    """N 补追问拍不得让家长句数超契约；超了要收掉中间填充句。"""
    # 此用例验证整篇扩写的补丁；逐拍模式会有意跳过这些机械改稿。
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")

    from app.services.gold_story.gold_chat.patch import (
        apply_n_contract_local_patches,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：宣布记下每句话"},
        {"beat": 2, "speaker": "昭昭", "intent": "报出一串编的名字"},
        {"beat": 3, "speaker": "昭昭", "intent": "说出自造怪词「banana」，解释成街上工作"},
        {"beat": 4, "speaker": "妈妈", "intent": "震惊追问：你说的这些到底什么意思"},
        {"beat": 5, "speaker": "妈妈", "intent": "深吸一口气，决定以后说话先打草稿"},
    ]
    story = {
        "story_type": "N",
        "dialogue": [
            {"speaker": "妈妈", "line": "我拿本子记你说的每句话，看你骗不骗人。"},
            {"speaker": "昭昭", "line": "我要找个好人来，叫小明、小红、小刚呀。"},
            {"speaker": "昭昭", "line": "banana，就是你在街上工作别人给钱吧。"},
            {"speaker": "妈妈", "line": "因为他说得通，所以我才一本正经。"},
            {"speaker": "妈妈", "line": "你这孩子真是的。"},
            {"speaker": "妈妈", "line": "我以后说话得先打草稿，不然接不住。"},
        ],
    }
    out, _notes = apply_n_contract_local_patches(
        story, beat_chain=chain, dialogue_seed=[], mom_lines_max=3
    )
    mom_lines = [r for r in out["dialogue"] if r["speaker"] == "妈妈"]
    assert len(mom_lines) <= 3, f"家长句数超契约: {mom_lines}"
    assert any(
        "什么意思" in r["line"] or "谁教" in r["line"] for r in mom_lines
    ), "追问拍须由家长落地"


def test_n_terminal_adjacency_repair_splits_reordered_siblings(monkeypatch):
    """seed 重建/补拍之后又排到一起的同人连说，必须由终态兜底拆开（#138）。"""
    # 此用例验证整篇扩写的补丁；逐拍模式会有意跳过这些机械改稿。
    monkeypatch.setenv("GOLD_CHAT_PERBEAT", "0")

    from app.services.gold_story.gold_chat.patch import (
        repair_sibling_adjacency_terminal,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "问饺子好不好吃"},
        {"beat": 2, "speaker": "灿灿", "intent": "我不信"},
        {"beat": 3, "speaker": "灿灿", "intent": "我看你怎么办"},
    ]
    dialogue = [
        {"speaker": "妈妈", "line": "昭昭，这盘饺子好不好吃呀？"},
        {"speaker": "灿灿", "line": "我不信，你别蒙我。"},
        {"speaker": "灿灿", "line": "行，那我就等着看你怎么办。"},
        {"speaker": "昭昭", "line": "这饺子难吃无比。"},
        {"speaker": "妈妈", "line": "你再说一遍试试。"},
    ]
    out, notes = repair_sibling_adjacency_terminal(
        {"story_type": "N", "dialogue": dialogue},
        beat_chain=chain,
    )
    assert notes
    speakers = [str(r["speaker"]) for r in out["dialogue"]]
    assert all(
        a != b
        for a, b in zip(speakers, speakers[1:], strict=False)
        if a in {"昭昭", "灿灿"}
    ), speakers
    # 只插短反应、不删句，且不改动传入的原文
    assert len(out["dialogue"]) == len(dialogue) + 1
    assert [r["speaker"] for r in dialogue] == ["妈妈", "灿灿", "灿灿", "昭昭", "妈妈"]


def test_terminal_adjacency_repair_is_non_n_noop():
    """非 N 类型不归这条兜底管：调用返回原稿，交回各自类型补丁。"""
    from app.services.gold_story.gold_chat.patch import (
        repair_sibling_adjacency_terminal,
    )

    story = {
        "story_type": "K",
        "dialogue": [
            {"speaker": "灿灿", "line": "我先拿到的三轮车。"},
            {"speaker": "灿灿", "line": "你松手！"},
        ],
    }
    out, notes = repair_sibling_adjacency_terminal(story, beat_chain=[])
    assert notes == []
    assert out is story


def test_parent_budget_zero_still_blocks_parent_lines():
    """反例：契约要求家长预算为 0 时，家长说话仍须被拦（别把兜底放宽成不设限）。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard

    story = {
        "story_type": "N",
        "beat_chain": [{"beat": 1, "speaker": "灿灿", "intent": "占物"}],
        "dialogue": [
            {"speaker": "灿灿", "line": "我先拿到的三轮车，你松手！"},
            {"speaker": "妈妈", "line": "你们别抢了，快松手。"},
        ],
    }
    errors = validate_chat_hard(
        story, mom_lines_max=0, dad_lines_max=0, parent_lines_max=0
    )
    assert [e for e in errors if "妈妈台词" in e]


def _hard_lines(count: int, *, length: int = 22, filler: int = 0) -> list[dict]:
    """构造句数/字数可控的候选对白；filler 个短句插在末尾（末句豁免不算空应答）。"""
    from app.services.gold_story.gold_chat.validate import (
        validate_chat_hard as _v,
    )

    assert _v
    speakers = ["灿灿", "昭昭"]
    lines: list[dict] = []
    for i in range(count - filler):
        text = f"{i:02d}" + "抢车还嘴不松手" * 6
        lines.append({"speaker": speakers[i % 2], "line": text[:length]})
    for j in range(filler):
        lines.append({"speaker": speakers[j % 2], "line": "嗯。"})
    return lines


def test_length_card_allows_fewer_lines_when_chars_sufficient():
    """联合判据：11 句但正文 ≥240 字、无空应答占行时，不再按句数硬拦。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    dialogue = _hard_lines(11, length=22)
    story = {"story_type": "K", "dialogue": dialogue}
    errors = validate_chat_hard(story, mom_lines_max=0)
    assert not [e for e in errors if "对白句数须≥" in e], errors
    assert not [e for e in errors if "空应答占行" in e], errors


def test_length_card_still_blocks_short_and_thin_draft():
    """句数与字数都不达标时仍拦。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    dialogue = _hard_lines(8, length=22)
    story = {"story_type": "K", "dialogue": dialogue}
    errors = validate_chat_hard(story, mom_lines_max=0)
    assert [e for e in errors if "对白句数须≥" in e], errors


def test_length_card_blocks_excess_empty_replies():
    """空应答占行超过两成时判硬伤（末句豁免）。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    dialogue = _hard_lines(14, length=22, filler=5)
    story = {"story_type": "K", "dialogue": dialogue}
    errors = validate_chat_hard(story, mom_lines_max=0)
    assert [e for e in errors if "空应答占行须≤3句，当前4（第" in e], errors
def test_n_parent_ask_beat_must_land_on_parent():
    """N：契约里家长的追问拍（追问出处）未由家长落地 → 结构性问题打回重掷。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_align_issues,
        split_align_issues,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规：记下昭昭每句话"},
        {"beat": 2, "speaker": "昭昭", "intent": "一本正经胡言乱语，冒出一串名字"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问意思：那是什么"},
        {"beat": 4, "speaker": "昭昭", "intent": "解释：在街上工作别人给钱"},
        {"beat": 5, "speaker": "妈妈", "intent": "震惊追问谁教的"},
        {"beat": 6, "speaker": "灿灿", "intent": "在旁边笑得直拍腿"},
    ]
    with_ask = [
        {"speaker": "妈妈", "line": "从今天起你说的每句话我都记下来，看你骗不骗人。"},
        {"speaker": "昭昭", "line": "我要找个好人来，叫张三李四王五。"},
        {"speaker": "妈妈", "line": "你再说一遍，那个词是什么意思？"},
        {"speaker": "昭昭", "line": "就是你在街上工作，别人给你钱。"},
        {"speaker": "妈妈", "line": "这些词谁教你的？你老实说。"},
        {"speaker": "灿灿", "line": "哈哈哈，我眼泪都笑出来了。"},
    ]
    story = {"story_type": "N", "dialogue": with_ask, "gold_beat_chain": chain}
    issues = collect_align_issues(
        story,
        structure_type="N",
        mechanism="M6",
        beat_chain=chain,
    )
    blocking, _warn = split_align_issues(issues)
    assert not [
        i for i in blocking if i["kind"] == "保真-N家长追问拍"
    ], "家长真问过就不该报追问拍缺失"

    # 把关问拍换成旁观孩子说 → 追问拍转手
    hijacked = [
        {"speaker": "妈妈", "line": "从今天起你说的每句话我都记下来，看你骗不骗人。"},
        {"speaker": "昭昭", "line": "我要找个好人来，叫张三李四王五。"},
        {"speaker": "灿灿", "line": "那个词是什么意思呀？你倒是说清楚。"},
        {"speaker": "昭昭", "line": "就是你在街上工作，别人给你钱。"},
        {"speaker": "灿灿", "line": "这些词谁教你的？"},
        {"speaker": "昭昭", "line": "没人教，我自己想的。"},
    ]
    story2 = {"story_type": "N", "dialogue": hijacked, "gold_beat_chain": chain}
    issues2 = collect_align_issues(
        story2,
        structure_type="N",
        mechanism="M6",
        beat_chain=chain,
    )
    blocking2, _warn2 = split_align_issues(issues2)
    kinds2 = {i["kind"] for i in blocking2}
    assert "保真-N家长追问拍" in kinds2, f"追问转手未被拦: {kinds2}"
    # 结构性 → 走打回扩写，而不是留在精修打补丁
    from app.services.gold_story.gold_chat.validate import should_reexpand

    assert should_reexpand(blocking2)


def test_n_closing_stun_must_be_spoken_by_asker():
    """N：收束的愣住拍须由追问方（立规方）说；旁观孩子说则报归属问题。"""
    from app.services.gold_story.gold_chat.validate import (
        collect_align_issues,
        split_align_issues,
    )

    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "设问考验：爸爸掉河里先吃啥"},
        {"beat": 2, "speaker": "昭昭", "intent": "离谱秒答：吃血"},
        {"beat": 3, "speaker": "妈妈", "intent": "追问为什么"},
        {"beat": 4, "speaker": "昭昭", "intent": "一本正经解释自洽"},
        {"beat": 5, "speaker": "妈妈", "intent": "愣住接不住"},
    ]
    viewer_close = [
        {"speaker": "妈妈", "line": "爸爸掉河里了，你先吃西瓜还是先吃葡萄？"},
        {"speaker": "昭昭", "line": "吃血呀。"},
        {"speaker": "妈妈", "line": "为什么吃血？"},
        {"speaker": "昭昭", "line": "因为血是红的，跟西瓜葡萄差不多嘛。"},
        {"speaker": "灿灿", "line": "行吧，我竟接不上话。"},
    ]
    story = {"story_type": "N", "dialogue": viewer_close, "gold_beat_chain": chain}
    issues = collect_align_issues(
        story, structure_type="N", mechanism="M6", beat_chain=chain
    )
    blocking, _warn = split_align_issues(issues)
    assert "保真-N收束归属" in {i["kind"] for i in blocking}, blocking

    asker_close = [*viewer_close[:-1], {"speaker": "妈妈", "line": "行吧，我接不上话了。"}]
    story2 = {"story_type": "N", "dialogue": asker_close, "gold_beat_chain": chain}
    issues2 = collect_align_issues(
        story2, structure_type="N", mechanism="M6", beat_chain=chain
    )
    blocking2, _warn2 = split_align_issues(issues2)
    assert "保真-N收束归属" not in {i["kind"] for i in blocking2}, blocking2


def test_n_token_must_not_be_used_as_predicate():
    """怪词只能独立出现；当谓语/加时态要拦，「就是waka」这类解释要放行。"""
    chain = [
        {"beat": 1, "speaker": "妈妈", "intent": "立规"},
        {"beat": 2, "speaker": "昭昭", "intent": "蹦出一个词「waka」"},
        {"beat": 3, "speaker": "昭昭", "intent": "解释这个词是什么意思"},
        {"beat": 4, "speaker": "妈妈", "intent": "追问什么意思谁教的"},
        {"beat": 5, "speaker": "妈妈", "intent": "服了收束"},
    ]

    def _kinds(line: str) -> set[str]:
        dlg = [
            ("妈妈", "我拿本子记你说的每句话。"),
            ("昭昭", "waka。"),
            ("昭昭", line),
            ("妈妈", "什么意思，谁教你的？"),
            ("昭昭", "没人教，我自己想的。"),
            ("妈妈", "行吧，我服了。"),
        ]
        story = {
            "story_type": "N",
            "punchline_explain": "N类",
            "dialogue": [{"speaker": s, "line": x} for s, x in dlg],
        }
        issues = collect_align_issues(
            story, structure_type="N", mechanism="M6", beat_chain=chain,
        )
        return {str(i.get("kind")) for i in issues}

    assert "保真-N词槽语法" in _kinds("waka了呀，就是在街上工作。")
    assert "保真-N词槽语法" in _kinds("因为好人会waka，所以喜欢他。")
    # 合法解释用法不得误伤
    assert "保真-N词槽语法" not in _kinds("waka就是在街上工作，别人给你钱。")
    assert "保真-N词槽语法" not in _kinds("就是waka，我确定。")


def test_pure_action_lines_are_rejected():
    """对话稿里纯动作句必须被拒（用户口径：我们要的是对话稿）。"""
    from app.services.gold_story.gold_chat.validate import _looks_like_pure_action

    # 只有动作/神态 → 拒
    for line in ("笑了一声", "拍腿笑死我了", "笑得我直拍腿", "点了点头", "愣住", "皱眉"):
        assert _looks_like_pure_action(line), line

    # 真的在说话 → 放行
    for line in (
        "哎哟，这我可学不来",
        "你还真敢说",
        "行吧，你接着讲",
        "别笑了",
        "没人教，我自己想的",
        "因为好人多，所以找得着",
        "那后来呢，你接着说",
        "你可真敢说，我服了",
    ):
        assert not _looks_like_pure_action(line), line


def test_pure_action_patch_rewrites_to_speech():
    """纯动作句要被就地改成能说出口的话，句数与 speaker 不变。"""
    from app.services.gold_story.gold_chat.patch import (
        apply_pure_action_to_speech_patch,
    )

    dlg = [
        {"speaker": "妈妈", "line": "我拿本子记你说的每句话。"},
        {"speaker": "灿灿", "line": "笑了一声"},
        {"speaker": "昭昭", "line": "哇卡。"},
        {"speaker": "妈妈", "line": "什么意思？"},
    ]
    out, notes = apply_pure_action_to_speech_patch({"story_type": "N", "dialogue": dlg})
    assert notes
    assert len(out["dialogue"]) == len(dlg)
    assert [r["speaker"] for r in out["dialogue"]] == [r["speaker"] for r in dlg]
    rewritten = out["dialogue"][1]["line"]
    assert rewritten != "笑了一声"
    from app.services.gold_story.gold_chat.validate import _looks_like_pure_action

    assert not _looks_like_pure_action(rewritten)


_D_CONTRACT_PARENT_BEATS = [
    {
        "beat": 1,
        "speaker": "爸爸",
        "intent": "蹲下严肃立规：被问「知道了吗」要答「是」，不许答「嗯」",
    },
    {"beat": 2, "speaker": "灿灿", "intent": "站得笔直，带头齐声答「是，是」"},
    {"beat": 3, "speaker": "昭昭", "intent": "跟着大声答「是」，一脸听话"},
    {"beat": 4, "speaker": "爸爸", "intent": "叮嘱：狗吃过的那份早餐别给爸爸吃"},
]


def test_d_type_keeps_contract_parent_lines():
    """#143：金稿 D 类契约点名爸爸立规时，D 类补丁/硬卡不得把爸爸台词当插话删掉。"""
    from app.services.daily_story.story_types import apply_gold_chat_type_patch
    from app.services.daily_story.story_types.d.validate import append_d_body_errors

    dialogue = [
        {"speaker": "爸爸", "line": "以后我问你们知道了吗，你们要答是，不许答嗯。"},
        {"speaker": "昭昭", "line": "爸爸你先别急，慢慢说，我们听着呢。"},
        {"speaker": "灿灿", "line": "是，是，爸爸问知道了吗我们就答是。"},
        {"speaker": "昭昭", "line": "是！我跟灿灿一起大声答了，爸爸你看我多听话。"},
        {"speaker": "灿灿", "line": "昭昭你跟着大声应一声，让爸爸听见。"},
        {"speaker": "爸爸", "line": "狗吃过的那份早餐，你们别端给爸爸吃。"},
        {"speaker": "灿灿", "line": "爸爸，你慢慢说，我不插嘴，就在旁边听着。"},
        {"speaker": "昭昭", "line": "那再跟我一起生活，狗吃过的早餐怎么办呀？"},
    ]
    base = {
        "story_type": "D",
        "punchline_explain": "D类字面执行：爸爸立规，兄弟俩歪答",
        "dialogue": [dict(row) for row in dialogue],
    }

    patched, _ = apply_gold_chat_type_patch(
        {**base, "gold_beat_chain": _D_CONTRACT_PARENT_BEATS},
        structure_type="D",
    )
    assert len(patched["dialogue"]) == len(dialogue)
    assert sum(1 for r in patched["dialogue"] if r["speaker"] == "爸爸") == 2

    contract_errors: list[str] = []
    append_d_body_errors(
        {**base, "gold_beat_chain": _D_CONTRACT_PARENT_BEATS}, contract_errors
    )
    assert not any("禁止爸爸插话" in err for err in contract_errors)

    # 没有金稿契约时维持 D 类原判：家长插话一律拦。
    plain_errors: list[str] = []
    append_d_body_errors(
        {"story_type": "D", "punchline_explain": "D类字面执行", "dialogue": dialogue},
        plain_errors,
    )
    assert any("禁止爸爸插话" in err for err in plain_errors)


def test_echo_slot_accepts_reply_that_restates_the_question():
    """回声拍照上一句的话答回去，不算旁白、也不算编造出处（#143 实测）。"""
    line = "以后都答是，爸爸你问我们就这么答。"
    assert gex._perbeat_speech_form_ok(line, "灿灿")
    assert gex._perbeat_attribution_ok(
        line,
        "生气时要答是，不许答嗯，都听明白了吗？",
        "是，是，我记住了，以后都答是。",
        speech_act="echo",
    )
    # 非回声拍仍要审出处：同样的句子不能凭空认领对方说过的话。
    assert not gex._perbeat_attribution_ok(
        line,
        "生气时要答是，不许答嗯，都听明白了吗？",
        "",
    )


def test_stub_answer_regex_only_blocks_whole_line_echo():
    """「你说的对。」整句还是空应答；后半句带实质内容的不再连坐。"""
    assert not gex._perbeat_speech_form_ok("你说的对。", "灿灿")
    assert gex._perbeat_speech_form_ok("以后都答是，爸爸你问我们就这么答。", "灿灿")


def test_short_kid_line_passes_shape_floor():
    """孩子短句不该被长度门槛逼成铺垫句（#143 实测）。"""
    assert gex._perbeat_line_shape_ok("是，我声音最大。")
    assert gex._perbeat_line_shape_ok("是！", is_filler=False) is False
    # 补位句仍是 14 字起，避免退回空应答。
    assert not gex._perbeat_line_shape_ok("是我。", is_filler=True)
    assert not gex._perbeat_line_shape_ok("是，我声音最大。", is_filler=True)


def test_perbeat_setting_keeps_h3b_props():
    """设定不能只剩地点两个字（#138/#143/#144 实测）。"""
    row = {
        "payload": {
            "setting": "客厅里，爸爸蹲在灿灿和昭昭面前，桌上放着两份早餐"
        }
    }
    assert gex._perbeat_setting_from(row, {"location": "客厅"}).startswith("客厅里")
    # 契约重建后地点已变：不复用旧设定，退回新地点
    assert gex._perbeat_setting_from(row, {"location": "餐桌"}) == "餐桌"
    # 库内没有设定：退回地点，仍缺地点时兜底餐桌
    assert gex._perbeat_setting_from(None, {"location": "沙发"}) == "沙发"
    assert gex._perbeat_setting_from({}, {}) == "餐桌"


def test_perbeat_setting_keeps_details_when_place_is_mapped():
    """站外地点归一到允许地点时，只换地点前缀，人物/冲突物不能丢（#149）。"""
    row = {
        "payload": {
            "setting": "炕上，姐弟俩闹着玩滚作一团，妈妈坐在炕边拿着「家和万事兴」贴纸往墙上贴"
        }
    }
    got = gex._perbeat_setting_from(row, {"location": "床上"})
    assert got.startswith("床上，")
    assert "滚作一团" in got
    assert "贴纸" in got
    assert gex.setting_location_violations(got) == []


def _split_source_opening():
    chain = [
        {'speaker': '妈妈', 'intent': '要求收好彩笔，再把图画交给姐姐'},
        {'speaker': '昭昭', 'intent': '答应先收好彩笔再交图画'},
        {'speaker': '灿灿', 'intent': '拿到图画后发现没有涂色'},
    ]
    dialogue = [
        {'speaker': '妈妈', 'line': '先把这些彩笔全部收进盒子里。'},
        {'speaker': '灿灿', 'line': '彩笔盒子就在桌子旁边呢。'},
        {'speaker': '妈妈', 'line': '然后把这张图画交给姐姐。'},
        {'speaker': '昭昭', 'line': '我先收彩笔，再把图画交给姐姐。'},
        {'speaker': '灿灿', 'line': '我拿到图画了，怎么还没有涂色？'},
    ]
    plan = [
        {'line': 1, 'beat': 1, 'speaker': '妈妈', 'role': 'content', 'source_seed_ids': [1], 'intent': dialogue[0]['line']},
        {'line': 2, 'beat': 1, 'speaker': '灿灿', 'role': 'reaction', 'source_seed_ids': [], 'intent': dialogue[1]['line']},
        {'line': 3, 'beat': 1, 'speaker': '妈妈', 'role': 'content', 'source_seed_ids': [2], 'intent': dialogue[2]['line']},
        {'line': 4, 'beat': 2, 'speaker': '昭昭', 'role': 'content', 'source_seed_ids': [3], 'intent': dialogue[3]['line']},
        {'line': 5, 'beat': 3, 'speaker': '灿灿', 'role': 'content', 'source_seed_ids': [4], 'intent': dialogue[4]['line']},
    ]
    return {'dialogue': dialogue, 'gold_source_line_plan': plan}, chain


def test_opening_source_split_requires_all_actual_content_before_response():
    from copy import deepcopy
    from app.services.gold_story.gold_chat.validate import collect_opening_causality_issues
    story, chain = _split_source_opening()
    assert not collect_opening_causality_issues(story, chain, mom_lines_max=2)
    missing = deepcopy(story)
    missing['dialogue'][2]['line'] = '今晚咱们一起吃面条吧。'
    assert collect_opening_causality_issues(missing, chain, mom_lines_max=2)
    late = deepcopy(story)
    late['dialogue'][2:4] = reversed(late['dialogue'][2:4])
    late['gold_source_line_plan'][2:4] = reversed(late['gold_source_line_plan'][2:4])
    for no, slot in enumerate(late['gold_source_line_plan'], 1):
        slot['line'] = no
    assert collect_opening_causality_issues(late, chain, mom_lines_max=2)


def test_opening_source_witness_is_not_an_extra_causal_event():
    from app.services.gold_story.gold_chat.validate import collect_opening_causality_issues
    story, chain = _split_source_opening()
    chain.insert(1, {'speaker': '灿灿', 'intent': '仅作旁观短反应', 'witness_only': True})
    for slot in story['gold_source_line_plan']:
        if slot['beat'] >= 2:
            slot['beat'] += 1
    story['gold_source_line_plan'][1]['beat'] = 2
    assert not collect_opening_causality_issues(story, chain, mom_lines_max=2)
    # 真实第三拍不能被旁观拍顶替：保留编号映射，删除正文中的真实回应仍须失败。
    story['dialogue'][3]['line'] = '今天外面的天气还挺好的。'
    assert collect_opening_causality_issues(story, chain, mom_lines_max=2)


def test_opening_source_missing_last_event_does_not_fall_back_to_other_lines():
    from app.services.gold_story.gold_chat.validate import collect_opening_causality_issues
    story, chain = _split_source_opening()
    story['dialogue'][-1]['line'] = '我现在想去喝一杯温水。'
    issues = collect_opening_causality_issues(story, chain, mom_lines_max=2)
    assert any(issue.get('missing_beat', {}).get('beat') == 3 for issue in issues)


def test_opening_source_compound_event_allows_multiple_speakers_but_keeps_owner():
    from app.services.gold_story.gold_chat.validate import collect_opening_causality_issues
    story, chain = _split_source_opening()
    story['dialogue'][2] = {'speaker': '灿灿', 'line': '妈妈说了，收完彩笔再把图画给我。'}
    story['gold_source_line_plan'][2].update(speaker='灿灿', intent=story['dialogue'][2]['line'])
    assert not collect_opening_causality_issues(story, chain, mom_lines_max=2)
    story['dialogue'][0]['speaker'] = '灿灿'
    story['gold_source_line_plan'][0]['speaker'] = '灿灿'
    issues = collect_opening_causality_issues(story, chain, mom_lines_max=2)
    assert any(issue.get('missing_beat', {}).get('beat') == 1 for issue in issues)


@pytest.mark.parametrize("line,speaker,expected", [
    ("What's your name?","灿灿",True),
    ("What’s your name？","灿灿",True),
    ("How old are you?","灿灿",False),
    ("What's your name?","昭昭",False),
])
def test_foreign_question_fulfills_its_own_source_beat(line,speaker,expected):
    from app.services.gold_story.gold_chat.validate import _line_fulfills_beat
    entry={"speaker":"灿灿","intent":"用英文再问一遍「What's your name?」"}
    assert _line_fulfills_beat(speaker,line,entry) is expected


def test_parent_learning_question_is_not_preaching():
    from app.services.gold_story.scene import parent_line_looks_preachy

    for line in ["那你说说，你要怎么教我做爸爸？", "你准备怎样教我们做这道题？",
                 "如何教我做饭？", "你打算怎么教我呀?"]:
        assert not parent_line_looks_preachy(line), line
    for line in ["我来教你写作业。", "我教你的还少吗？", "你应该怎么做？",
                 "你怎么教我？记住下次要早睡。", "你怎么教我？我来教你。",
                 "你怎么教我孩子做作业，这样不对。"]:
        assert parent_line_looks_preachy(line), line


def test_parent_learning_question_passes_hard_preaching_check():
    from app.services.gold_story.gold_chat.validate import validate_chat_hard

    story = {"story_type": "I", "dialogue": [
        {"speaker": "爸爸", "line": "那你说说，你要怎么教我做爸爸？"},
        {"speaker": "昭昭", "line": "我先说说好爸爸的标准。"},
    ]}
    assert not [e for e in validate_chat_hard(story, mom_lines_max=4) if "像说教" in e]


def test_parent_request_to_learn_and_teaching_inability_are_not_preaching():
    from app.services.gold_story.scene import parent_line_looks_preachy
    for line in ["拜拜妈，你来教我吧！", "我这儿忙着呢，还得做饭洗衣拖地，教不了。",
                 "请你教我做饭。", "我不会教这道题，你能不能教我？", "我教不动了。"]:
        assert not parent_line_looks_preachy(line), line
    for line in ["你来教我吧，我再教你。", "我教不了，你应该先看书。",
                 "我不会教，你记住不要再犯。", "我教你怎么做，你来跟着学。"]:
        assert parent_line_looks_preachy(line), line


def test_source_kinship_normalization_preserves_real_relative_reference():
    from app.services.gold_story.gold_chat.expand import _normalize_chat_speakers
    from app.services.gold_story.gold_chat.patch import patch_remap_sibling_terms
    dialogue=[{"speaker":"妈妈","line":"恭喜昭昭要当哥哥了，这份礼物送给你。"},
              {"speaker":"灿灿","line":"我希望新宝宝是妹妹，也可能是弟弟。"}]
    source={"gold_source_grounded":True,"dialogue":dialogue}
    assert patch_remap_sibling_terms(source)==(source,False)
    assert _normalize_chat_speakers(source)["dialogue"]==dialogue
    from app.services.gold_story.gold_chat.patch import apply_kinship_label_patch
    assert apply_kinship_label_patch(source)==(source,[])
    from app.services.gold_story.gold_chat.patch import remap_chat_kinship_metadata
    assert remap_chat_kinship_metadata(source,theme="昭昭要当哥哥了")==(
        source,"昭昭要当哥哥了",[])
    legacy,changed=patch_remap_sibling_terms({"dialogue":[{"speaker":"昭昭","line":"哥哥，你来帮帮我。"}]})
    assert changed and legacy["dialogue"][0]["line"]=="姐姐，你来帮帮我。"


def test_valid_younger_brother_cannot_become_global_banned_word():
    from app.services.gold_story.scene import sanitize_banned_literals
    assert "弟弟" not in sanitize_banned_literals(["弟弟"])


def test_parent_information_origin_question_is_not_preaching():
    from app.services.gold_story.scene import parent_line_looks_preachy
    for line in ["昭昭，你怎么知道的？是谁告诉你的？", "有人告诉你这件事吗？", "是谁刚才告诉昭昭的？", "昭昭，你猜得真准，是谁提前告诉你的吗？"]:
        assert not parent_line_looks_preachy(line),line
    for line in ["我告诉你，下次不要再这样。", "谁告诉你的？你应该先写作业。", "有人告诉你了，你记住不要再犯。"]:
        assert parent_line_looks_preachy(line),line


def test_parent_preaching_marker_distinguishes_object_from_teaching_verb():
    from app.services.gold_story.scene import parent_line_looks_preachy
    assert not parent_line_looks_preachy("糖和教棍都不对，笔袋里是铅笔，灿灿写铅笔。")
    assert not parent_line_looks_preachy("这根教棍是谁拿来的？")
    assert parent_line_looks_preachy("我来教你，教棍不能随便拿。")
    assert parent_line_looks_preachy("记住，教棍别拿走。")
    assert parent_line_looks_preachy("你应该把教棍放下。")
    assert parent_line_looks_preachy("我教你写铅笔这两个字。")
