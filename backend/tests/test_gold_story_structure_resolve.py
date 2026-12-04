"""金故事结构纠偏测试。"""

from __future__ import annotations

from app.services.gold_story.collect import llm as llm_steps
from app.services.gold_story.gold_chat.type_bridge import (
    resolve_gold_chat_structure_row,
)
from app.services.gold_story.structure_resolve import (
    should_reclassify_m2_c_to_m8_j,
    suggests_c_fairness_boomerang,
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


def test_keeps_m2_c_for_dual_rule_fairness():
    assert suggests_c_fairness_boomerang(_M2_C_FAIR_RAW)
    assert not should_reclassify_m2_c_to_m8_j(
        mechanism="M2",
        structure_type="C",
        blob=_M2_C_FAIR_RAW,
    )


_STORY_39_RAW = (
    "妈妈问儿子：“如果爸爸掉水里了，你先吃苹果还是先吃香蕉？”"
    "儿子想都没想就说：“吃香蕉。”妈妈追问为什么，儿子一本正经地说："
    "“因为香蕉有籽，吃了能长成香蕉树，到时候就能把爸爸捞上来了。”"
    "妈妈愣住，哭笑不得。"
)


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


_STORY_53_RAW = (
    "灿灿和昭昭玩抢吃蜡烛的游戏，规则是剪刀石头布，赢的人才能吃一口菜。"
    "昭昭一心只想赢，每次出拳都特别认真，结果真的赢了好几次。"
    "可等她慢悠悠地夹菜时，发现桌上的菜已经被灿灿吃得差不多了。"
    "她愣愣地看着空盘子，又看看自己碗里仅剩的一小块菜，委屈地嘟囔："
    "「我光顾着赢了，菜都没了……」灿灿在一旁偷笑，妈妈也忍不住笑出声来。"
)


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


_STORY_75_RAW = (
    "妈妈和妹妹灿灿在餐桌前玩抽签游戏，抽到几口就吃几口。"
    "灿灿对抽到的签不满意，非要重抽，妈妈笑着纵容。"
    "她抓起一个泡芙，一口塞进嘴里，奶油都挤了出来，妈妈夸她厉害。"
    "接着灿灿又盯上辣味面条，明明吃不了辣，却硬要逞强，"
    "结果被辣得大汗淋漓。灿灿嘴硬不承认，最后把剩下的推给妈妈，"
    "说自己胃小吃不了太多。妈妈笑着让她去刷碗洗盘子，看穿小心思。"
)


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


# ── I 类：「语塞」是结果不是原因；拷问方向必须成立 ────────────────────────

_STORY_135_RAW = (
    "妹妹指着妈妈买的玩具，冲哥哥喊：「这是妈妈买的！」哥哥不服气：「是我妈妈买的。」"
    "妹妹立刻加码：「你才喊了两年做妈，我喊了十五年妈妈！」妈妈被逗笑，故意问："
    "「妈妈是谁的妈妈？」妹妹抢答：「我的妈妈。」妈妈转头问哥哥：「那哥哥的妈是谁？」"
    "哥哥一时语塞，妹妹得意地晃脑袋。妈妈见状打圆场：「你们不能这样弄哥哥，跟他玩吧。」"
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
