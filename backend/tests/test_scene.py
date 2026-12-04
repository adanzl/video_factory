"""H3a scene_contract 与成品对白 hard 校验测试。"""

from __future__ import annotations

import pytest

from app.services.gold_story.gold_chat.validate import (
    validate_chat_hard,
)
from app.services.gold_story.scene import (
    apply_parent_role_budget,
    complete_request_premises,
    fact_attribution_review_required,
    normalize_fact_attributions,
    split_n_token_from_explanation,
    normalize_parent_beat_ownership,
    scene_contract_reuse_issues,
    trim_n_decorative_kid_seed,
    validate_scene,
)


def test_complete_request_premises_appends_same_beat_without_seed_insert():
    """P1：否定结果缺请求前因时，并进前一拍；seed 行数/顺序不变。"""
    contract = {
        "story_type": "I",
        "characters": ["妈妈", "昭昭"],
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "问是不是弄脏了衣服、谁的"},
            {
                "beat": 2,
                "speaker": "昭昭",
                "intent": "回答是自己的衣服，但说没有帮忙弄干净，因为疼妈妈",
            },
        ],
    }
    seed = [
        {"speaker": "妈妈", "intent": "是不是把衣服弄脏了？"},
        {"speaker": "昭昭", "intent": "是我自己的衣服。"},
        {"speaker": "昭昭", "intent": "我没帮忙弄干净，因为我疼你。"},
    ]
    out, seed_out, notes = complete_request_premises(
        contract,
        seed,
        story_raw="妈妈让他帮忙弄干净，昭昭说没有。",
    )
    assert notes
    assert "主动帮昭昭弄干净" in out["beat_chain"][0]["intent"]
    assert "想自己弄干净" in out["beat_chain"][1]["intent"]
    assert len(seed_out) == len(seed)
    assert [r["speaker"] for r in seed_out] == [r["speaker"] for r in seed]
    assert "主动帮昭昭弄干净" in seed_out[0]["intent"]
    assert seed_out[2]["intent"] == "我疼你，才想自己弄干净，不让你操心。"


def test_complete_request_premises_negative_and_idempotent():
    """P1：story_raw 没有请求事件不补；重复调用不叠加 clause。"""
    contract = {
        "story_type": "I",
        "characters": ["妈妈", "昭昭"],
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "问衣服是谁的"},
            {"beat": 2, "speaker": "昭昭", "intent": "说没帮忙弄干净"},
        ],
    }
    seed = [{"speaker": "昭昭", "intent": "我没帮忙弄干净。"}]
    same, same_seed, notes = complete_request_premises(
        contract,
        seed,
        story_raw="妈妈问衣服是谁的，昭昭说没帮忙弄干净。",
    )
    assert not notes and same is contract and same_seed == seed

    story_raw = "妈妈让他帮忙弄干净，昭昭说没有。"
    out1, seed1, notes1 = complete_request_premises(contract, seed, story_raw=story_raw)
    out2, seed2, notes2 = complete_request_premises(out1, seed1, story_raw=story_raw)
    assert notes1 and not notes2
    assert out2 == out1 and seed2 == seed1


def _sample_contract() -> dict:
    return {
        "source_type": "field",
        "location": "客厅",
        "object": "遥控器",
        "characters": ["昭昭", "灿灿"],
        "conflict": "抢遥控器",
        "mechanism": "M2",
        "mom_lines_max": 0,
        "remap_note": "姐弟→昭昭灿灿",
        "beat_chain": [
            {"speaker": "灿灿", "intent": "占物"},
            {"speaker": "昭昭", "intent": "质疑"},
            {"speaker": "灿灿", "intent": "歪理"},
            {"speaker": "昭昭", "intent": "威胁"},
        ],
        "closing_intent": "嘴硬收束",
        "contract_confidence": 0.8,
    }


def test_validate_scene_ok():
    assert validate_scene(_sample_contract()) == []


def test_scene_contract_reuse_rejects_stale_witness_layout():
    """去见证位后主孩子连拍 = 旧搭法，应重建契约。"""
    contract = {
        "story_type": "I",
        "characters": ["妈妈", "昭昭", "灿灿"],
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "责备"},
            {"beat": 2, "speaker": "昭昭", "intent": "反问"},
            {"beat": 3, "speaker": "灿灿", "intent": "我就在旁边听着，你慢慢说。"},
            {"beat": 4, "speaker": "昭昭", "intent": "解释"},
            {"beat": 5, "speaker": "妈妈", "intent": "追问"},
        ],
    }
    issues = scene_contract_reuse_issues(contract)
    assert any("孩子连续拍" in item for item in issues)

    contract["beat_chain"][3]["speaker"] = "妈妈"
    assert scene_contract_reuse_issues(contract) == []


def test_build_dialogue_seed_filters_terminal_silence_and_history_prop(monkeypatch):
    from app.services.gold_story.collect import llm as llm_steps

    contract = {
        **_sample_contract(),
        "location": "客厅",
        "object": "五岁坠楼被菜篓子接住还睡着的事",
        "mom_lines_max": 2,
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "重提五岁掉进菜篓子的旧事"},
            {"beat": 2, "speaker": "灿灿", "intent": "补刀问醒来是不是先问吃饭"},
            {"beat": 3, "speaker": "妈妈", "intent": "定性这就是天生命大"},
            {"beat": 4, "speaker": "昭昭", "intent": "嘴硬说那是我会挑地方落"},
        ],
        "closing_intent": "昭昭一句会挑地方落镇住全场",
    }

    monkeypatch.setattr(
        llm_steps,
        "_chat_json",
        lambda *_a, **_k: {
            "setting": "客厅，妈妈端着旧菜篓子站在沙发前",
            "dialogue_seed": [
                {"speaker": "妈妈", "intent": "重提五岁掉进菜篓子的旧事"},
                {"speaker": "灿灿", "intent": "补刀问醒来是不是先问吃饭"},
                {"speaker": "妈妈", "intent": "定性这就是天生命大"},
                {"speaker": "昭昭", "intent": "嘴硬说那是我会挑地方落"},
                {"speaker": "灿灿", "intent": "被镇住，低头剥橘子不接话"},
            ],
            "closing_intent": "昭昭一句会挑地方落镇住全场",
            "speaker_map_note": "",
            "dialogue_confidence": 0.9,
        },
    )
    out = llm_steps.build_dialogue_seed(
        story_raw="一家人聊天时又提起昭昭小时候掉进菜篓子的旧事。" * 3,
        h3={"beat": ["a", "b", "c", "d"]},
        scene_contract=contract,
    )
    assert len(out["dialogue_seed"]) == 4
    assert out["dialogue_seed"][-1]["speaker"] == "昭昭"
    assert "会挑地方落" in out["dialogue_seed"][-1]["intent"]
    assert out["setting"] == "客厅，一家人聊起以前的事"
    assert "菜篓子" not in out["setting"]


def test_actual_parent_speaker_keeps_budget_despite_explanation():
    contract = {**_sample_contract(), "characters": ["灿灿", "昭昭"], "mom_lines_max": 0,
                "remap_note": "无需家长", "beat_chain": [{"speaker": "妈妈", "intent": "要求收拾玩具"}]}
    out = apply_parent_role_budget(contract)
    assert out["mom_lines_max"] >= 2
    assert "妈妈" in out["characters"]


def _long_dialogue(n: int = 14) -> list[dict[str, str]]:
    lines: list[dict[str, str]] = []
    for i in range(n):
        sp = "昭昭" if i % 2 else "灿灿"
        lines.append({"speaker": sp, "line": f"这是第{i + 1}句可拍对白，我们当场说清楚。"})
    return lines


def test_validate_chat_hard_ok():
    story = {"dialogue": _long_dialogue(14)}
    assert validate_chat_hard(story, mom_lines_max=0) == []


def test_validate_chat_hard_allows_mom_last():
    lines = _long_dialogue(14)
    lines[-1] = {"speaker": "妈妈", "line": "好了别吵了。"}
    errs = validate_chat_hard(lines_to_story(lines), mom_lines_max=1)
    assert not any("末句" in e for e in errs)


def lines_to_story(lines: list[dict[str, str]]) -> dict:
    return {"dialogue": lines}


def _sample_facts() -> list[dict]:
    return normalize_fact_attributions(
        [
            {
                "fact_id": "F1",
                "event": "晚上偷吃烤串",
                "secret_holder": "妈妈",
                "discoverer": "灿灿",
                "accuser": "灿灿",
                "denier": "妈妈",
                "claimant": "灿灿",
                "attribution_status": "resolved",
            }
        ]
    )


def test_format_fact_slots_block_injects_role_binding():
    from app.services.gold_story.scene import format_fact_slots_block

    facts = normalize_fact_attributions(
        [
            {
                "fact_id": "F1",
                "event": "晚上偷吃烤串",
                "secret_holder": "妈妈",
                "accuser": "灿灿",
                "claimant": "灿灿",
                "attribution_status": "resolved",
            }
        ]
    )
    block = format_fact_slots_block(facts)
    assert "secret_holder=妈妈" in block
    assert "claimant=灿灿" in block
    assert "索要补偿只能由 claimant 说" in block
    # 无 facts / 空槽位不注入
    assert format_fact_slots_block([]) == ""
    assert format_fact_slots_block(None) == ""
    assert (
        format_fact_slots_block(
            [{"fact_id": "F1", "discoverer": "妈妈", "attribution_status": "ambiguous"}]
        )
        == ""
    )


def test_parent_beat_ownership_strips_and_merges():
    """拍位所有权：孩子拍里的家长动作剥离并归并到最近家长拍；超额追问合并。"""
    contract = {
        "story_type": "N",
        "mom_lines_max": 3,
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "立规：记下昭昭每句话"},
            {"beat": 2, "speaker": "昭昭", "intent": "胡说一串名字"},
            {"beat": 3, "speaker": "昭昭", "intent": "蹦出英文词，妈妈追问意思，他给出荒诞解释"},
            {"beat": 4, "speaker": "妈妈", "intent": "震惊追问谁教的"},
            {"beat": 5, "speaker": "妈妈", "intent": "深吸一口气，决定以后说话先打草稿"},
        ],
    }
    out, notes = normalize_parent_beat_ownership(contract)
    assert any("剥离越权家长动作" in n for n in notes)
    child_beat = [r for r in out["beat_chain"] if r["beat"] == 3][0]
    assert "妈妈追问" not in child_beat["intent"], "孩子拍不得留家长动作"
    parent_beat = [r for r in out["beat_chain"] if r["beat"] == 4][0]
    assert "追问意思" in parent_beat["intent"], "剥离出的家长动作须归并到最近家长拍"
    assert [r["beat"] for r in out["beat_chain"]] == [1, 2, 3, 4, 5], "拍号须重排连续"

    # 家长拍数（4）超 mom_lines_max（3）→ 合并追问拍，不外派给孩子
    over = {
        "story_type": "N",
        "mom_lines_max": 3,
        "beat_chain": [
            {"beat": 1, "speaker": "妈妈", "intent": "立规：记下昭昭每句话"},
            {"beat": 2, "speaker": "昭昭", "intent": "胡说一串名字"},
            {"beat": 3, "speaker": "妈妈", "intent": "追问意思：那是什么词"},
            {"beat": 4, "speaker": "妈妈", "intent": "追问谁教的"},
            {"beat": 5, "speaker": "昭昭", "intent": "淡定补一句苹果"},
            {"beat": 6, "speaker": "妈妈", "intent": "吸口气决定以后说话先打草稿"},
        ],
    }
    merged, merged_notes = normalize_parent_beat_ownership(over)
    assert any("合并家长追问拍" in n for n in merged_notes)
    mom_beats = [
        r for r in merged["beat_chain"] if r["speaker"] == "妈妈"
    ]
    assert len(mom_beats) == 3, "家长拍数须收到 mom_lines_max 以内"
    ask = [r for r in mom_beats if "追问" in r["intent"]][0]
    assert "谁教" in ask["intent"] and "什么词" in ask["intent"], "追问须合并同拍"
    assert all(r["speaker"] != "灿灿" for r in merged["beat_chain"]), "不得外派给孩子"


def test_n_decorative_kid_seed_preserved_for_alternation():
    """第二孩的 seed 行要保留：她是交替位置的承担者，删了就必然连说。"""
    seed = [
        {"speaker": "妈妈", "intent": "立规"},
        {"speaker": "昭昭", "intent": "我要找好人"},
        {"speaker": "灿灿", "intent": "跟着起哄说他真会编"},
        {"speaker": "昭昭", "intent": "苹果"},
    ]
    out, notes = trim_n_decorative_kid_seed(seed, contract={"story_type": "N"})
    assert not notes
    assert out == seed
    assert any(r["speaker"] == "灿灿" for r in out)
    out2, _ = trim_n_decorative_kid_seed(seed, contract={"story_type": "C"})
    assert out2 == seed


def test_a_natural_mid_pairs_maps_roles_at_runtime():
    """A 类补位：家长当权威时改用另一位孩子施压，插入点落在末四拍之前。"""
    from app.services.gold_story.gold_chat.length import (
        _a_natural_mid_pairs,
        _boost_short_with_mid_lines,
    )

    chain = [
        {"beat": 4, "speaker": "灿灿", "intent": "反问", "speech_act": "echo"},
        {"beat": 6, "speaker": "妈妈", "intent": "追问", "speech_act": "deny"},
    ]
    dialogue = [
        {"speaker": "妈妈", "line": "灿灿，去把灯关了。"},
        {"speaker": "灿灿", "line": "等会儿，我还没弄完呢。"},
        {"speaker": "妈妈", "line": "你去，我是你妈！"},
        {"speaker": "灿灿", "line": "你还知道你是我妈呀？"},
        {"speaker": "昭昭", "line": "姐，我也闻见味儿了。"},
        {"speaker": "灿灿", "line": "你光顾自己吃！"},
        {"speaker": "妈妈", "line": "谁说的？"},
        {"speaker": "灿灿", "line": "垃圾桶呗。"},
        {"speaker": "昭昭", "line": "竹签还在呢。"},
        {"speaker": "灿灿", "line": "那明天你得补给我。"},
        {"speaker": "妈妈", "line": "行行行，明天再说。"},
        {"speaker": "灿灿", "line": "你刚才说补给我，别赖。"},
        {"speaker": "妈妈", "line": "我这是记着账，不算赖。"},
        {"speaker": "灿灿", "line": "记账凭什么不算赖？"},
        {"speaker": "妈妈", "line": "行吧，灯我关。"},
    ]
    pairs, insert_at = _a_natural_mid_pairs(dialogue, beat_chain=chain)
    assert pairs, "A 类应有实义中段对"
    assert insert_at == len(dialogue) - 4
    # 家长当权威：施压方改用另一位孩子，不吃妈妈台词额度
    assert {sp for sp, _ in pairs[0]} == {"昭昭", "灿灿"}

    tight = {"dialogue": dialogue, "story_type": "A"}
    out, changed = _boost_short_with_mid_lines(
        tight,
        structure_type="A",
        beat_chain=chain,
    )
    assert changed
    tail_before = [r["line"] for r in dialogue[-4:]]
    tail_after = [r["line"] for r in out["dialogue"][-4:]]
    assert tail_after == tail_before, "末四拍不得被补位改动"


def test_mark_facts_ambiguous_blocks_auto_publish():
    from app.services.gold_story.scene import mark_facts_ambiguous

    facts = _sample_facts()
    marked, changed = mark_facts_ambiguous(facts, reason="title_conflict")
    assert changed
    assert marked[0]["attribution_status"] == "ambiguous"
    assert "title_conflict" in marked[0]["attribution_basis"]
    assert fact_attribution_review_required(marked)
    again, changed2 = mark_facts_ambiguous(marked, reason="title_conflict")
    assert changed2 is False and again[0]["attribution_status"] == "ambiguous"


def test_resolve_parent_lines_budget_lone_parent_gets_parent_quota():
    """cast 里只有一位家长时，家长总预算归它，不被缺席家长的默认额度压死。

    ``dad`` 默认 1 的前提是「妈妈主家长、爸爸至多 1 句」。若 cast 根本没有妈妈，
    仍按 1 句卡唯一在场的家长，会让契约要求家长多说一句时任何合规稿都挂硬卡。
    """
    from app.services.gold_story.scene import resolve_parent_lines_budget

    contract = {
        "story_type": "K",
        "characters": ["灿灿", "昭昭", "爸爸"],
        "mom_lines_max": 2,
        "beat_chain": [{"speaker": "爸爸", "intent": "解说拱火"}],
    }
    mom, dad, parent = resolve_parent_lines_budget(contract)
    assert dad == parent == 3, "唯一在场的家长只拿到缺席家长的默认额度"
    assert mom == 0

    # 两位家长都在 cast 时口径不变：各按各的字段/默认
    both = dict(contract, characters=["灿灿", "昭昭", "妈妈", "爸爸"])
    mom2, dad2, parent2 = resolve_parent_lines_budget(both)
    assert (mom2, dad2, parent2) == (2, 1, 3)

    # 只有妈妈时同理让给妈妈
    mom3, dad3, parent3 = resolve_parent_lines_budget(
        dict(contract, characters=["灿灿", "昭昭", "妈妈"])
    )
    assert mom3 == parent3 == 3 and dad3 == 0


def test_source_grounded_n_preserves_whole_foreign_questions_and_answers():
    seed = [{"speaker": "灿灿", "intent": "What's your name?"},
            {"speaker": "昭昭", "intent": "An, Dante。"},
            {"speaker": "灿灿", "intent": "How old are you?"},
            {"speaker": "昭昭", "intent": "Three。"}]
    from copy import deepcopy
    before = deepcopy(seed)
    out, notes = split_n_token_from_explanation(seed, contract={"story_type": "N", "source_grounded": True})
    assert out == before and seed == before
    assert len(out) == 4 and notes == []


@pytest.mark.parametrize("line", [
    "妈妈你别不说话，理理我好不好？",
    "哼！妈妈你怎么一直不说话，我喊你也不理我。",
    "妈妈，你为什么还不说话呀？",
    "妈妈你不说话，我也不想理你。",
    "姐姐，我也没被妈妈亲，我们俩一样。",
    "我没有被昭昭推倒，你看错啦。",
])
def test_spoken_request_or_negative_experience_preserves_original_seed(line):
    from app.services.gold_story.scene import sanitize_dialogue_seed_speech, looks_like_narration_line
    rows=[{"speaker":"昭昭","intent":line}]
    assert not looks_like_narration_line(line)
    assert sanitize_dialogue_seed_speech(rows)==rows
