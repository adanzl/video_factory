"""gold_chat 保真机审与 Pass 2 精修测试。"""

from __future__ import annotations

import pytest

from app.services.gold_story.gold_chat import expand as gex
from app.services.gold_story.gold_chat.validate import (
    collect_align_issues,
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


def test_collect_align_issues_bad_refine_flags_speaker_and_invent():
    kinds = {x["kind"] for x in _issues(_m5h_story(_m5h_dialogue_bad_refine()))}
    assert "保真-M5拒和speaker" in kinds
    assert "保真-对象持有补丁" in kinds or "保真-互毁前文" in kinds
    assert "保真-收场Invent" in kinds


_AUTH_BEAT_CHAIN = [
    {"beat": 1, "speaker": "妈妈", "intent": "立规：谁先写完作业谁玩"},
    {"beat": 2, "speaker": "昭昭", "intent": "占物：偷偷把作业本藏进冰箱"},
    {"beat": 3, "speaker": "灿灿", "intent": "急哭：找不到作业本"},
    {"beat": 4, "speaker": "妈妈", "intent": "反转：不罚反将任务"},
    {"beat": 5, "speaker": "灿灿", "intent": "补刀：威胁揭短"},
    {"beat": 6, "speaker": "昭昭", "intent": "认怂：立刻让渡"},
    {"beat": 7, "speaker": "妈妈", "intent": "权威点题收束"},
]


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


_HOMEWORK_OPENING_BEAT = [
    {"beat": 1, "speaker": "妈妈", "intent": "责备：作业还没写"},
    {"beat": 2, "speaker": "灿灿", "intent": "辩解：忘了本来就要写"},
    {"beat": 3, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
]


_N_RETROSPECTIVE_PARENT_Q_BEATS = [
    {"beat": 1, "speaker": "妈妈", "intent": "交代旧事：又讲昭昭小时候摔进软垫，一点没伤还睡着"},
    {"beat": 2, "speaker": "昭昭", "intent": "质疑：嘴硬反驳，说那不是运气好，是自己会挑软地方落"},
    {"beat": 3, "speaker": "妈妈", "intent": "追问：软垫又不是你摆的，你怎么挑"},
]


_MOM_ZHAO_MOM_OPENING_BEAT = [
    {"beat": 1, "speaker": "妈妈", "intent": "责备：作业还没写"},
    {"beat": 2, "speaker": "昭昭", "intent": "插嘴：离谱请求解围"},
    {"beat": 3, "speaker": "妈妈", "intent": "愣住：接不住离谱话"},
]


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


@pytest.mark.parametrize("count,length,minimum,accepted", [
    (12, 17, 216, False),
    (12, 18, 216, True),
    (11, 21, 240, False),
    (11, 22, 240, True),
    (20, 2, 240, False),
])
def test_source_dialogue_length_boundary(count, length, minimum, accepted):
    from app.services.gold_story.gold_chat.validate import (
        gold_chat_body_length_errors,
        gold_chat_effective_min_chars,
    )

    dialogue = _hard_lines(count, length=length)
    story = {"gold_source_grounded": True, "source_raw": "原有事件", "dialogue": dialogue}
    assert gold_chat_effective_min_chars(dialogue, story=story) == minimum
    assert (not gold_chat_body_length_errors(story)) is accepted


def test_length_card_blocks_excess_empty_replies():
    """空应答占行超过两成时判硬伤（末句豁免）。"""
    from app.services.gold_story.gold_chat.validate import validate_chat_hard
    dialogue = _hard_lines(14, length=22, filler=5)
    story = {"story_type": "K", "dialogue": dialogue}
    errors = validate_chat_hard(story, mom_lines_max=0)
    assert [e for e in errors if "空应答占行须≤3句，当前4（第" in e], errors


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
