"""金故事结构纠偏测试。"""

from __future__ import annotations

from app.services.gold_story.collect import llm as llm_steps
from app.services.gold_story.gold_chat.type_bridge import (
    resolve_gold_chat_structure_row,
)
from app.services.gold_story.structure_resolve import (
    resolve_h3_structure,
    should_reclassify_m2_c_to_m8_j,
    suggests_c_fairness_boomerang,
    suggests_m8_j_domination,
)

_STORY_28_RAW = (
    "幼儿园的午休时间，两个胖乎乎的小家伙在垫子上扭打起来。"
    "弟弟先发制人，一拳打在姐姐脸上，姐姐懵了一下，随即用肉乎乎的手臂锁住弟弟的脖子，"
    "把他按倒在地。弟弟挣扎着喊：「拿出你的最强形态吧老姐！」"
    "姐姐咧嘴一笑，露出缺了门牙的牙床：「如你所愿！」"
    "然后使出绝技「草莓熊肘击」，轻轻顶在弟弟肚子上。"
    "弟弟立刻夸张地滚到一边，捂着肚子喊：「我输了！我输了！」"
    "姐姐得意地爬起来，叉着腰说：「以后幼儿园的单子都归我接！」"
    "弟弟翻个白眼，小声嘀咕：「等我长大了再跟你算账。」"
)

_M2_C_FAIR_RAW = (
    "姐弟分肉，灿灿说谁吃得多谁洗碗，昭昭说谁先夹谁赢。"
    "灿灿引用昭昭刚说的「公平」堵他，昭昭又搬出妈妈说过每人一块。"
    "最后灿灿被回旋镖：你刚说公平，凭什么你多夹两块？"
    "灿灿末句嘴硬：那不一样。"
)


def test_suggests_m8_j_for_story_28():
    assert suggests_m8_j_domination(_STORY_28_RAW)
    assert not suggests_c_fairness_boomerang(_STORY_28_RAW)
    assert should_reclassify_m2_c_to_m8_j(
        mechanism="M2",
        structure_type="C",
        blob=_STORY_28_RAW,
    )


def test_keeps_m2_c_for_dual_rule_fairness():
    assert suggests_c_fairness_boomerang(_M2_C_FAIR_RAW)
    assert not should_reclassify_m2_c_to_m8_j(
        mechanism="M2",
        structure_type="C",
        blob=_M2_C_FAIR_RAW,
    )


def test_resolve_h3_structure_story_28():
    h3 = {
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "姐姐用武力压制弟弟",
        "beat": [
            "弟弟先动手，姐姐反击",
            "姐姐立规谁赢了谁说了算",
            "姐姐草莓熊肘击取胜",
            "弟弟认输并嘀咕长大再算账",
        ],
        "structure_mapping_note": "保持双规则与回旋镖结构",
        "structure_confidence": 0.8,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_28_RAW)
    assert fixed["mechanism"] == "M8"
    assert fixed["structure_type"] == "J"
    assert notes
    assert "domination-not-fairness" in notes[0]


def test_resolve_gold_chat_structure_row_m2_c_to_m8_j():
    row = {
        "id": 28,
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "姐姐用武力压制弟弟",
        "payload": {
            "story_raw": _STORY_28_RAW,
            "beat": [
                "弟弟先动手，姐姐反击",
                "姐姐立规谁赢了谁说了算",
                "姐姐草莓熊肘击取胜",
                "弟弟认输并嘀咕长大再算账",
            ],
            "structure_mapping_note": "保持双规则与回旋镖结构",
            "scene_contract": {"story_type": "C"},
            "closing_intent": "昭昭表面认输但内心不服，埋下回旋镖",
        },
    }
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["mechanism"] == "M8"
    assert fixed["structure_type"] == "J"
    assert fixed["payload"]["scene_contract"]["story_type"] == "J"
    assert any("M2→M8" in n for n in notes)


_STORY_39_RAW = (
    "妈妈问儿子：“如果爸爸掉水里了，你先吃苹果还是先吃香蕉？”"
    "儿子想都没想就说：“吃香蕉。”妈妈追问为什么，儿子一本正经地说："
    "“因为香蕉有籽，吃了能长成香蕉树，到时候就能把爸爸捞上来了。”"
    "妈妈愣住，哭笑不得。"
)


def test_suggests_m6_n_for_solemn_nonsense():
    from app.services.gold_story.structure_resolve import (
        should_reclassify_to_m6_n,
        suggests_m6_n_solemn_nonsense,
    )

    blob = (
        _STORY_39_RAW
        + "\n双方各执判据但未形成回旋镖"
        + "\n荒诞逻辑一本正经"
    )
    assert suggests_m6_n_solemn_nonsense(blob)
    assert should_reclassify_to_m6_n(
        mechanism="M2",
        structure_type="C",
        blob=blob,
    )
    assert not should_reclassify_m2_c_to_m8_j(
        mechanism="M2",
        structure_type="C",
        blob=blob,
    )


def test_resolve_h3_structure_story_39_to_m6_n():
    h3 = {
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "妈妈用假设性问题考验，儿子用荒诞逻辑回应",
        "beat": [
            "妈妈抛出二选一难题",
            "儿子秒答吃香蕉",
            "妈妈追问，儿子一本正经解释",
            "妈妈哭笑不得",
        ],
        "structure_mapping_note": "双方各执判据但未形成回旋镖",
        "structure_confidence": 0.7,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_39_RAW)
    assert fixed["mechanism"] == "M6"
    assert fixed["structure_type"] == "N"
    assert notes
    assert "solemn-nonsense" in notes[0]


_STORY_100_RAW = (
    "热评里有人讲自己五岁的事：老家拆迁，二楼没栏杆，他从上面掉下来，"
    "正好砸进楼下菜篓子，一点没伤还睡着了。家人找到后把他扒出来，"
    "他睁眼第一句问吃饭了吗。后来家庭聚会妈妈总说他天生命大，"
    "他自己嘴硬说那是自己会挑地方落。"
)
_STORY_100_FUNNY = (
    "坠楼这种惊险事故被菜篓子接住、还睡着、醒来问吃饭形成荒诞平安；"
    "本人嘴硬说会挑地方落，把意外说成主动技能"
)


def test_story_100_verbal_m8_j_reclassifies_to_m6_n():
    h3 = {
        "mechanism": "M8",
        "structure_type": "J",
        "conflict_core": "妈妈又讲昭昭天生命大，昭昭嘴硬说那是自己会挑地方落",
        "funny_why": _STORY_100_FUNNY,
        "beat": [
            "五岁孩子从二楼坠落掉进菜篓子",
            "扒出来后睁眼先问吃饭了吗",
            "妈妈反复定性为天生命大",
            "孩子嘴硬说那是自己会挑地方落",
        ],
        "structure_mapping_note": "一锤嘴硬镇住话题",
        "structure_confidence": 0.8,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_100_RAW)
    assert fixed["mechanism"] == "M6"
    assert fixed["structure_type"] == "N"
    assert any("solemn-nonsense" in n for n in notes)


def test_story_100_row_reclassifies_before_gold_chat_expand():
    row = {
        "id": 100,
        "mechanism": "M8",
        "structure_type": "J",
        "conflict_core": "妈妈又讲昭昭天生命大，昭昭嘴硬说那是自己会挑地方落",
        "payload": {
            "story_raw": _STORY_100_RAW,
            "funny_why": _STORY_100_FUNNY,
            "beat": [
                "五岁孩子从二楼坠落掉进菜篓子",
                "扒出来后睁眼先问吃饭了吗",
                "妈妈反复定性为天生命大",
                "孩子嘴硬说那是自己会挑地方落",
            ],
            "closing_intent": "昭昭说会挑地方落镇住全场",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "重提坠楼旧事"},
                {"speaker": "灿灿", "intent": "补刀醒来先问吃饭"},
                {"speaker": "妈妈", "intent": "说这是天生命大"},
                {"speaker": "昭昭", "intent": "那是我会挑地方落"},
            ],
            "scene_contract": {"story_type": "J"},
        },
    }
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["mechanism"] == "M6"
    assert fixed["structure_type"] == "N"
    assert fixed["payload"]["scene_contract"]["story_type"] == "N"
    assert any("M8→M6" in n for n in notes)


_STORY_53_RAW = (
    "灿灿和昭昭玩抢吃蜡烛的游戏，规则是剪刀石头布，赢的人才能吃一口菜。"
    "昭昭一心只想赢，每次出拳都特别认真，结果真的赢了好几次。"
    "可等她慢悠悠地夹菜时，发现桌上的菜已经被灿灿吃得差不多了。"
    "她愣愣地看着空盘子，又看看自己碗里仅剩的一小块菜，委屈地嘟囔："
    "「我光顾着赢了，菜都没了……」灿灿在一旁偷笑，妈妈也忍不住笑出声来。"
)


def test_suggests_m13_o_for_goal_tunnel():
    from app.services.gold_story.structure_resolve import (
        should_reclassify_m2_c_to_m13_o,
        suggests_m13_o_goal_tunnel,
    )

    assert suggests_m13_o_goal_tunnel(_STORY_53_RAW)
    assert should_reclassify_m2_c_to_m13_o(
        mechanism="M2",
        structure_type="C",
        blob=_STORY_53_RAW,
    )
    assert not should_reclassify_m2_c_to_m8_j(
        mechanism="M2",
        structure_type="C",
        blob=_STORY_53_RAW,
    )
    assert suggests_c_fairness_boomerang(_M2_C_FAIR_RAW)
    assert not should_reclassify_m2_c_to_m13_o(
        mechanism="M2",
        structure_type="C",
        blob=_M2_C_FAIR_RAW,
    )


def test_resolve_h3_structure_story_53_to_m13_o():
    h3 = {
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "昭昭光顾着赢剪刀石头布，结果菜被灿灿吃光了",
        "beat": [
            "昭昭提出剪刀石头布，赢的人才能吃菜",
            "昭昭专注出拳多次获胜",
            "夹菜时发现菜量减少",
            "昭昭点题：光顾着赢，菜都没了",
        ],
        "structure_mapping_note": "双规则体现在赢者吃菜与快速夹菜",
        "structure_confidence": 0.8,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_53_RAW)
    assert fixed["mechanism"] == "M13"
    assert fixed["structure_type"] == "O"
    assert notes
    assert "goal-tunnel-not-fairness" in notes[0]


def test_resolve_gold_chat_structure_row_story_53_to_m13_o():
    row = {
        "id": 53,
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "昭昭光顾着赢剪刀石头布，结果菜被灿灿吃光了",
        "payload": {
            "story_raw": _STORY_53_RAW,
            "beat": [
                "昭昭提出剪刀石头布，赢的人才能吃菜",
                "昭昭专注出拳多次获胜",
                "夹菜时发现菜量减少",
                "昭昭点题：光顾着赢，菜都没了",
            ],
            "structure_mapping_note": "双规则体现在赢者吃菜与快速夹菜",
            "scene_contract": {"story_type": "C"},
            "closing_intent": "灿灿偷笑，妈妈笑场",
        },
    }
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["mechanism"] == "M13"
    assert fixed["structure_type"] == "O"
    assert fixed["payload"]["scene_contract"]["story_type"] == "O"
    assert any("M2→M13" in n or "M13" in n for n in notes)


def test_structurize_story_applies_resolve(monkeypatch):
    def fake_chat(_system: str, _user: str, **_kwargs) -> dict:
        return {
            "title": "世子之争",
            "conflict_core": "姐姐用武力压制弟弟",
            "funny_why": "反差萌",
            "mechanism": "M2",
            "structure_type": "C",
            "theme_family": "占有",
            "beat": [
                "弟弟先动手",
                "姐姐立规谁赢了谁说了算",
                "草莓熊肘击取胜",
                "弟弟认输嘀咕长大再算账",
            ],
            "structure_confidence": 0.8,
            "structure_mapping_note": "",
        }

    monkeypatch.setattr(llm_steps, "_chat_json", fake_chat)
    out = llm_steps.structurize_story(title="世子之争", story_raw=_STORY_28_RAW)
    assert out["mechanism"] == "M8"
    assert out["structure_type"] == "J"


_STORY_47_RAW = (
    "卷饼挑战桌上，昭昭把一卷抹满芥末的饼推到灿灿面前，笑嘻嘻地说："
    "「妹妹，这卷可香了，你尝尝。」灿灿咬了一口，瞬间眼泪都呛出来了，"
    "却硬撑着说：「还行，不辣。」昭昭憋着笑，自己也咬了一口，结果脸都绿了，"
    "赶紧灌水。灿灿见状，反而乐了，又拿起一卷递过去：「哥，再试试这个，"
    "我特意给你选的。」昭昭看着那卷明显加了料的饼，苦着脸摆手："
    "「不了不了，我认输。」最后两人都笑了，把剩下的饼分着吃。"
)


def test_resolve_h3_structure_story_47_to_m14_p():
    from app.services.gold_story.structure_resolve import (
        should_reclassify_to_m14_p,
        suggests_m14_p_prank_reciprocal,
    )

    assert suggests_m14_p_prank_reciprocal(_STORY_47_RAW)
    assert should_reclassify_to_m14_p(
        mechanism="M2",
        structure_type="C",
        blob=_STORY_47_RAW,
    )
    h3 = {
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "昭昭用芥末饼整蛊灿灿，反被回敬，最终认输",
        "beat": [
            "昭昭递芥末饼声称好吃",
            "灿灿硬撑说还行不辣",
            "灿灿回敬加料饼",
            "昭昭认输不敢再试",
        ],
        "structure_mapping_note": "整蛊互整回敬认怂",
        "structure_confidence": 0.8,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_47_RAW)
    assert fixed["mechanism"] == "M14"
    assert fixed["structure_type"] == "P"
    assert notes
    assert "prank-reciprocal" in notes[0]


_STORY_75_RAW = (
    "妈妈和妹妹灿灿在餐桌前玩抽签游戏，抽到几口就吃几口。"
    "灿灿对抽到的签不满意，非要重抽，妈妈笑着纵容。"
    "她抓起一个泡芙，一口塞进嘴里，奶油都挤了出来，妈妈夸她厉害。"
    "接着灿灿又盯上辣味面条，明明吃不了辣，却硬要逞强，"
    "结果被辣得大汗淋漓。灿灿嘴硬不承认，最后把剩下的推给妈妈，"
    "说自己胃小吃不了太多。妈妈笑着让她去刷碗洗盘子，看穿小心思。"
)


def test_story_75_lottery_dishes_to_m15_q():
    """抽签+洗碗纠偏到 M15+Q，不得钉死 M14+P。"""
    from app.services.gold_story.structure_resolve import (
        p_structure_evidence_blob,
        should_demote_forced_m14_p,
        should_reclassify_to_m14_p,
        should_reclassify_to_m15_q,
        suggests_m14_p_prank_reciprocal,
        suggests_m15_q_cheat_expose,
    )

    contaminated = (
        f"{_STORY_75_RAW}\n"
        "灿灿抽签耍赖猛吃，最后推食被妈妈回敬洗碗\n"
        "回敬洗碗\n"
        "道具整蛊互整回敬认怂，mechanism:M2→M14"
    )
    clean = p_structure_evidence_blob(
        story_raw=_STORY_75_RAW,
        conflict_core="灿灿抽签耍赖猛吃，最后推食被妈妈回敬洗碗",
        closing_intent="妈妈笑着让灿灿洗碗，看穿她的小心思",
        beat=["抽签", "逞强", "推食", "洗碗"],
        dialogue_seed=[
            {"speaker": "灿灿", "intent": "耍赖重抽"},
            {"speaker": "灿灿", "intent": "推食借口胃小"},
            {"speaker": "妈妈", "intent": "回敬洗碗"},
        ],
    )
    assert not suggests_m14_p_prank_reciprocal(clean)
    assert not suggests_m14_p_prank_reciprocal(contaminated)
    assert suggests_m15_q_cheat_expose(clean)
    assert not should_reclassify_to_m14_p(
        mechanism="M2", structure_type="C", blob=clean
    )
    assert should_reclassify_to_m15_q(
        mechanism="M14", structure_type="P", blob=clean
    )
    assert not should_demote_forced_m14_p(
        mechanism="M14", structure_type="P", blob=clean
    )
    h3 = {
        "mechanism": "M14",
        "structure_type": "P",
        "conflict_core": "灿灿抽签耍赖猛吃，最后推食被妈妈看穿心思让洗碗",
        "beat": ["抽签", "逞强", "推食", "洗碗"],
        "structure_mapping_note": "道具整蛊互整回敬认怂；M2→M14+P",
        "structure_confidence": 0.9,
        "closing_intent": "妈妈笑着让灿灿洗碗，看穿她的小心思",
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=_STORY_75_RAW)
    assert fixed["mechanism"] == "M15"
    assert fixed["structure_type"] == "Q"
    assert any("cheat-expose-backfire" in n for n in notes)


def test_bare_huijing_alone_not_m14_p():
    from app.services.gold_story.structure_resolve import (
        suggests_m14_p_prank_reciprocal,
    )

    assert not suggests_m14_p_prank_reciprocal("妈妈回敬洗碗，孩子认了")
    assert not suggests_m14_p_prank_reciprocal("整蛊互整回敬认怂")


def test_demote_forced_m2_c_warm_mom_talk():
    from app.services.gold_story.structure_resolve import should_demote_forced_m2_c

    raw = (
        "妈妈翻出女儿小时候的旧衣服说要买新的，女儿惊喜。"
        "妈妈见哭忙哄，女儿破涕为笑。生日全听女儿，最后感动扑进妈妈怀里。"
    )
    note = "无回旋镖，结构偏C但弱化，可视为C的变体"
    blob = f"{raw}\n{note}"
    assert should_demote_forced_m2_c(
        mechanism="M2", structure_type="C", blob=blob
    )
    h3 = {
        "mechanism": "M2",
        "structure_type": "C",
        "conflict_core": "妈妈用甜言蜜语哄女儿",
        "beat": ["翻旧衣", "哄哭", "夸女儿", "生日感动", "拥抱"],
        "structure_mapping_note": note,
        "structure_confidence": 0.7,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=raw)
    assert fixed["mechanism"] == "M2"
    assert fixed["structure_type"] == "C"
    assert float(fixed["structure_confidence"]) < 0.5
    assert any("demote:forced-m2c" in n for n in notes)


def test_demote_forced_m2_c_couple_second_child():
    from app.services.gold_story.structure_resolve import should_demote_forced_m2_c

    raw = (
        "妈妈看到闺蜜又怀了二胎，问爸爸还要不要再生一个。"
        "爸爸说为了作伴不公平，两人达成理性共识：先养好老大。"
    )
    note = "无回旋镖互戳，实为理性共识，故用M2+C但降置信度"
    assert should_demote_forced_m2_c(
        mechanism="M2", structure_type="C", blob=f"{raw}\n{note}"
    )


def test_keep_m2_c_real_fairness_not_demoted():
    from app.services.gold_story.structure_resolve import should_demote_forced_m2_c

    assert not should_demote_forced_m2_c(
        mechanism="M2",
        structure_type="C",
        blob=_M2_C_FAIR_RAW,
    )

def test_align_mechanism_prefers_structure_over_mech_default():
    """M7+G 不得被压成 M7+D（#68 根因）。"""
    from app.services.gold_story.types import align_mechanism_structure

    mech, st, note = align_mechanism_structure("M7", "G")
    assert mech == "M4"
    assert st == "G"
    assert note and "align-structure-G" in note


def test_resolve_m7_d_warm_close_to_m4_g():
    """立规后抢刷碗暖收：M7+D → M4+G。"""
    raw = (
        "爸爸说老规矩谁后吃完谁刷碗。灿灿立刻放下筷子说我刷就行。"
        "昭昭也附和。爸爸愣了一下，随即笑出声来，心里暖暖的。"
    )
    note = (
        "将规矩执行歪读为抢着刷碗，属于字面执行跑偏，"
        "但最终以爸爸暖心收尾，符合G型结构。"
    )
    h3 = {
        "mechanism": "M7",
        "structure_type": "D",
        "conflict_core": "爸爸立规矩，女儿争相刷碗",
        "beat": [
            "爸爸立规矩谁后吃完谁刷碗",
            "灿灿主动请缨刷碗",
            "昭昭附和",
            "爸爸愣住转而暖心一笑",
        ],
        "structure_mapping_note": note,
        "structure_confidence": 0.8,
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=raw)
    assert fixed["mechanism"] == "M4"
    assert fixed["structure_type"] == "G"
    assert any("warm-close-not-literal" in n for n in notes)


def test_sync_h3_from_scene_contract_g_over_d():
    from app.services.gold_story.structure_resolve import sync_h3_from_scene_contract

    h3 = {
        "mechanism": "M7",
        "structure_type": "D",
        "conflict_core": "抢刷碗",
        "beat": ["立规", "请缨", "附和", "暖心"],
        "structure_mapping_note": "符合G型结构",
    }
    sc = {"story_type": "G", "closing_intent": "爸爸暖心一笑"}
    fixed, notes = sync_h3_from_scene_contract(
        h3, sc, story_raw="爸爸愣住笑出声来，心里暖暖的。"
    )
    assert fixed["mechanism"] == "M4"
    assert fixed["structure_type"] == "G"
    assert notes


def test_stamp_authority_punchline_for_m4_g_like_91():
    """#91 同类：无真情 pivot，立规→反将→让渡→权威点题 → closing_mode。"""
    from app.services.gold_story.structure_resolve import (
        CLOSING_MODE_AUTHORITY_PUNCHLINE,
        classification_blob,
        resolve_structure_row,
        suggests_authority_punchline_close,
    )

    raw = (
        "妈妈和昭昭、灿灿约好：谁先写完作业谁就能玩平板。"
        "昭昭偷偷把灿灿的作业本藏进冰箱，灿灿找不到急得直哭。"
        "妈妈发现后没发火，反而把平板递给昭昭说：你藏得挺快，那今晚你负责哄灿灿睡觉。"
        "昭昭立刻把平板塞给灿灿：你玩你玩，我哄你。"
        "妈妈说：记住，这个家我第一，平板第二，你俩并列第三。"
    )
    closing = "妈妈慢悠悠点破并宣布家庭排名，昭昭认怂让出平板"
    blob = classification_blob(story_raw=raw, closing_intent=closing)
    assert suggests_authority_punchline_close(blob)

    row = {
        "id": 91,
        "mechanism": "M4",
        "structure_type": "G",
        "conflict_core": "藏作业本抢平板",
        "payload": {
            "story_raw": raw,
            "closing_intent": closing,
            "structure_mapping_note": "反转示好暖收，故 M4+G",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "谁先写完作业谁玩平板"},
                {"speaker": "昭昭", "intent": "平板塞给灿灿，你玩你玩我哄你"},
                {"speaker": "妈妈", "intent": "我第一，平板第二，你俩并列第三"},
            ],
        },
    }
    fixed, notes = resolve_structure_row(row)
    assert fixed["mechanism"] == "M4"
    assert fixed["structure_type"] == "G"
    assert fixed["payload"].get("closing_mode") == CLOSING_MODE_AUTHORITY_PUNCHLINE
    assert any("authority_punchline" in n for n in notes)


def test_authority_punchline_skin_swap_no_theme_words():
    """换皮（无平板/巧克力/排名）仍应命中权威点题槽。"""
    from app.services.gold_story.structure_resolve import (
        suggests_authority_punchline_close,
    )

    skin = (
        "老师定规谁先交卷谁先选座位。同桌把别人卷子藏进讲台。"
        "老师没发火，把选座权给同桌：你藏得快，那你负责帮全班收作业。"
        "被藏卷子的人揭短：你帮我收我就告诉老师你上次抄我答案。"
        "同桌立刻把选座权让出去：你选你选，我收。"
        "老师慢悠悠：这个班我第一，座位第二，你俩并列第三。"
    )
    assert suggests_authority_punchline_close(skin)


def test_story_102_natural_compliance_is_m8_j_domination():
    raw = (
        "姐姐辅导弟弟写作业，弟弟嬉皮笑脸东拉西扯，姐姐沉脸警告别耍赖。"
        "弟弟说手疼先歇会儿行不行，姐姐一巴掌后他立刻老实。"
        "后来姐姐端药只说喝，弟弟乖乖灌下去。"
        "弟弟刚嘴硬二十年后又是一条好汉，被姐姐瞪一眼马上改口我这就写作业。"
    )
    assert suggests_m8_j_domination(raw)


def test_true_g_relational_not_authority_mode():
    """真情 pivot+暖收 不得打权威点题旁路。"""
    from app.services.gold_story.structure_resolve import (
        resolve_structure_row,
        suggests_authority_punchline_close,
        suggests_true_g_relational_close,
    )

    raw = (
        "灿灿数落昭昭丢人，昭昭顶嘴。昭昭突然说谁敢动你我跟他拼命。"
        "灿灿愣住说你说啥。昭昭说认真的。灿灿说行了过来我给你擦擦药。"
        "两人说好了，以后互相撑腰。"
    )
    assert suggests_true_g_relational_close(raw)
    assert not suggests_authority_punchline_close(raw)
    row = {
        "mechanism": "M4",
        "structure_type": "G",
        "payload": {"story_raw": raw, "closing_intent": "擦药说好了互相撑腰"},
    }
    fixed, notes = resolve_structure_row(row)
    assert fixed["payload"].get("closing_mode") in (None, "", False)
    assert not any("authority_punchline" in n for n in notes)


def test_m5_h_self_harm_warm_reclassifies_to_m4_g():
    from app.services.gold_story.structure_resolve import (
        resolve_h3_structure,
        should_reclassify_m5_h_to_m4_g,
    )

    raw = (
        "双胞胎抢布娃娃，灿灿没抢到，抓起硬壳绘本砸在自己头上大哭。"
        "昭昭愣住，赶紧把娃娃塞回妹妹手里，灿灿立刻不哭，抱着娃娃咯咯笑。"
        "妈妈哭笑不得问：你俩这是演哪出？"
    )
    assert should_reclassify_m5_h_to_m4_g(
        mechanism="M5",
        structure_type="H",
        blob=raw + "自砸头 自伤",
    )
    h3 = {
        "mechanism": "M5",
        "structure_type": "H",
        "conflict_core": "抢娃娃后自伤让物",
        "closing_intent": "妈妈哭笑不得问演哪出",
        "beat": ["抢布娃娃", "自砸头", "塞回娃娃"],
    }
    fixed, notes = resolve_h3_structure(h3, story_raw=raw)
    assert fixed["mechanism"] == "M4"
    assert fixed["structure_type"] == "G"
    assert any("self-harm-warm-not-fight" in n for n in notes)


def _cognition_caught_row(structure_type: str, *, wrong_claim_act: str = "misidentify"):
    return {
        "id": 126,
        "mechanism": "M5",
        "structure_type": structure_type,
        "conflict_core": "灿灿把变高变样的昭昭误认成别人",
        "payload": {
            "scene_contract": {
                "story_type": structure_type,
                "facts": [],
                "beat_chain": [
                    {
                        "beat": 1,
                        "speaker": "妈妈",
                        "intent": "误认占位",
                        "speech_act": wrong_claim_act,
                    },
                    {
                        "beat": 2,
                        "speaker": "昭昭",
                        "intent": "自证身份",
                        "speech_act": "self_prove",
                    },
                    {
                        "beat": 3,
                        "speaker": "妈妈",
                        "intent": "尴尬改口",
                        "speech_act": "other",
                    },
                ],
            }
        },
    }


def test_authority_cognition_caught_reclassifies_a_to_e():
    """家长认错人被孩子当场拆穿 → 与「家长把柄」同族，统一改判 E。"""
    fixed, notes = resolve_gold_chat_structure_row(_cognition_caught_row("A"))
    assert fixed["structure_type"] == "E"
    assert fixed["payload"]["scene_contract"]["story_type"] == "E"
    assert any("authority-cognition-caught" in n for n in notes)


def test_authority_cognition_accepts_j_family_acts():
    for act in ("false_assert", "wrong_judgment"):
        fixed, _ = resolve_gold_chat_structure_row(
            _cognition_caught_row("A", wrong_claim_act=act)
        )
        assert fixed["structure_type"] == "E"


def test_authority_cognition_keeps_a_when_only_rule_violation():
    """权威立规后自己违规、孩子引原话 → 仍是 A（无「认知错误」槽位）。"""
    row = {
        "id": 999,
        "mechanism": "M5",
        "structure_type": "A",
        "payload": {
            "scene_contract": {
                "story_type": "A",
                "beat_chain": [
                    {"beat": 1, "speaker": "妈妈", "intent": "立规", "speech_act": "rule"},
                    {
                        "beat": 2,
                        "speaker": "昭昭",
                        "intent": "指认妈妈自己违规",
                        "speech_act": "accuse",
                    },
                    {
                        "beat": 3,
                        "speaker": "昭昭",
                        "intent": "引妈妈原话",
                        "speech_act": "echo",
                    },
                ],
            }
        },
    }
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["structure_type"] == "A"
    assert not any("authority-cognition-caught" in n for n in notes)


def test_authority_cognition_keeps_a_when_prior_rule_slot_present():
    """权威立规拍在场 → 判标准 A，即便另有误认/否认槽位也不改判 E。"""
    row = _cognition_caught_row("A")
    row["payload"]["scene_contract"]["beat_chain"].append(
        {"beat": 4, "speaker": "妈妈", "intent": "立规矩", "speech_act": "rule"}
    )
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["structure_type"] == "A"
    assert not any("authority-cognition-caught" in n for n in notes)


def test_authority_cognition_keeps_a_when_child_quotes_prior_line():
    """孩子引话拍在场 → 判标准 A（引原话是一锤的必要证据）。"""
    row = _cognition_caught_row("A")
    row["payload"]["scene_contract"]["beat_chain"].append(
        {"beat": 4, "speaker": "昭昭", "intent": "引妈妈原话", "speech_act": "echo"}
    )
    fixed, notes = resolve_gold_chat_structure_row(row)
    assert fixed["structure_type"] == "A"
    assert not any("authority-cognition-caught" in n for n in notes)



# ── I 类：「语塞」是结果不是原因；拷问方向必须成立 ────────────────────────

_STORY_135_RAW = (
    "妹妹指着妈妈买的玩具，冲哥哥喊：「这是妈妈买的！」哥哥不服气：「是我妈妈买的。」"
    "妹妹立刻加码：「你才喊了两年做妈，我喊了十五年妈妈！」妈妈被逗笑，故意问："
    "「妈妈是谁的妈妈？」妹妹抢答：「我的妈妈。」妈妈转头问哥哥：「那哥哥的妈是谁？」"
    "哥哥一时语塞，妹妹得意地晃脑袋。妈妈见状打圆场：「你们不能这样弄哥哥，跟他玩吧。」"
)


def _blob_with_funny(story_raw: str, funny_why: str, beat: list[str]) -> str:
    from app.services.gold_story.structure_resolve import classification_blob

    base = classification_blob(story_raw=story_raw, beat=beat)
    return f"{base}\n{funny_why}"


def test_mother_asks_child_stumped_is_not_i():
    """家长设问把孩子问倒 → 不是 I（I 是孩子拷问别人，方向不能反）。

    #135 实测：标注器看到「哥哥语塞」就判 M11+I，可拷问者是妈妈、
    被问倒的是孩子，I 的「孩子拷问+孩子赢」不成立。
    """
    from app.services.gold_story.structure_resolve import (
        suggests_m11_i_soul_question,
    )

    blob = _blob_with_funny(
        _STORY_135_RAW,
        "妹妹用年限逻辑荒诞自洽，哥哥被问住，妈妈打圆场后两人又闹作一团",
        ["妹妹加码：你才喊两年妈，我喊了十五年", "哥哥语塞，妹妹得意晃脑"],
    )
    assert not suggests_m11_i_soul_question(blob)


def test_story_135_row_reclassifies_i_to_m6_n():
    """#135：标 I 但拷问方向反了、且有荒诞自洽 → 应改判 M6+N。"""
    from app.services.gold_story.structure_resolve import (
        should_reclassify_to_m6_n,
    )

    blob = _blob_with_funny(
        _STORY_135_RAW,
        "妹妹用年限逻辑荒诞自洽，哥哥被问住，妈妈打圆场后两人又闹作一团",
        ["妹妹加码：你才喊两年妈，我喊了十五年", "哥哥语塞，妹妹得意晃脑"],
    )
    assert should_reclassify_to_m6_n(
        mechanism="M11", structure_type="I", blob=blob
    )


def test_parent_stumped_keeps_i():
    """孩子把家长问到哑口无言 → 仍是 I（拷问方向正确）。"""
    from app.services.gold_story.structure_resolve import (
        suggests_m11_i_soul_question,
    )

    blob = (
        "孩子一本正经反问：你自己做到过吗，凭什么要求我。"
        "妈妈被怼得哑口无言，只好叹气。"
    )
    assert suggests_m11_i_soul_question(blob)


def test_real_i_not_reclassified_by_new_branch():
    """拷问方向正确的真 I 稿不能被新分支改判成 N。"""
    from app.services.gold_story.structure_resolve import (
        should_reclassify_to_m6_n,
    )

    blob = (
        "孩子用不可答的反问拷问妈妈：你爱学习吗，那你怎么不学。"
        "妈妈语塞无言以对，说不过孩子。"
    )
    assert not should_reclassify_to_m6_n(
        mechanism="M11", structure_type="I", blob=blob
    )


def test_domination_ignores_daily_da_phrases():
    """「打圆场/打招呼/打算」不是武力压制；真武力仍要识别。"""
    from app.services.gold_story.structure_resolve import _RE_DOMINATION

    for text in ("妈妈打圆场", "打个招呼就走", "我打算明天去", "打喷嚏"):
        assert not _RE_DOMINATION.search(text), text
    for text in ("他打了我", "两个人打起来了", "一巴掌", "压制住他"):
        assert _RE_DOMINATION.search(text), text


def test_fixed_source_fact_row_keeps_semantic_classification_and_confidence():
    from app.services.gold_story.structure_resolve import resolve_structure_row
    row={"mechanism":"M14","structure_type":"P","payload":{"source_flow_version":"source_facts_v1",
         "story_raw":"语义已由完整原片事实审定，不要求命中特定整蛊词。","structure_confidence":.82}}
    result,notes=resolve_structure_row(row)
    assert result==row and notes==[]
