"""标题优化提示词测试。"""

from __future__ import annotations

import pytest

from app.services.daily_story.prompts import (
    DAILY_STORY_BODY_CHARS_MAX,
    DAILY_STORY_BODY_CHARS_MIN,
    DAILY_STORY_LINE_CHARS_MAX,
    validate_daily_story_json,
)

def test_pick_best_chat_title_anchor_is_bonus_not_gate():
    """锚词降为软加分（2026-10-14 用户裁定）：不含主题词的钩子候选能胜出（#117 实景）。"""
    from app.services.script.optimize_title import pick_best_chat_title

    story = _job117_story()
    # 干净初稿（remap 后）也压不住更有钩子的候选
    assert (
        pick_best_chat_title(
            "姐弟抢娃娃，弟弟自砸头",
            ["砸姐姐不行，砸自己总行"],
            max_len=15,
            anchor_words=["抢娃娃"],
            soft_anchor_words=["砸头"],
            story_type="G",
            story_content=story,
        )
        == "砸姐姐不行，砸自己总行"
    )
    # 类型信息锚词硬卡仍在（与锚词门槛无关）：C 类缺「先挑/大块/白忙」的候选仍被拒
    assert (
        pick_best_chat_title(
            "分蛋糕",
            ["蛋糕分好了吗"],
            max_len=15,
            anchor_words=["分蛋糕"],
            story_type="C",
        )
        == "分蛋糕"
    )

def test_polish_chat_title_grammar_gate():
    """语病审核不过时回喂意见修复；修复通过才采用，否则回退。"""
    from app.services.script.optimize_title import polish_chat_title

    story = {
        "scene_title": "分蛋糕",
        "conflict_core": "姐弟争切蛋糕，谁切谁先选",
        "setting": "客厅茶几上放着一块圆形蛋糕。",
        "theme": "分蛋糕大小不均",
        "story_type": "C",
    }
    source = "分蛋糕说好先挑，咋亏了"
    fixed = "分蛋糕说好我先挑，咋亏了"

    def fetch_json(p):
        if p["step"] == "chat_title_grammar_fix":
            return {"title": fixed}
        return {"title": source}

    def check_json(p):
        title = p["user"].split("标题：")[1].split("\n")[0]
        return {"ok": title == fixed, "reason": "" if title == fixed else "缺主语"}

    assert (
        polish_chat_title(
            source,
            "分蛋糕",
            story,
            max_len=15,
            fetch_json=fetch_json,
            check_json=check_json,
        )
        == fixed
    )

    # 修复结果仍不合格（缺主题短语）→ 回退原标题
    def fetch_json_bad(p):
        if p["step"] == "chat_title_grammar_fix":
            return {"title": "说好我先挑，咋亏了"}
        return {"title": source}

    assert (
        polish_chat_title(
            source,
            "分蛋糕",
            story,
            max_len=15,
            fetch_json=fetch_json_bad,
            check_json=lambda p: {"ok": False, "reason": "还是缺主语"},
        )
        == source
    )

def _pad_line(text: str) -> str:
    pad = max(0, DAILY_STORY_LINE_CHARS_MAX - len(text))
    return text + ("呀" * pad)

def _apply_c_type_closing(dialogue: list[dict]) -> None:
    """C 类测试稿：末 4 句满足回旋镖 + 嘴硬收束，且与前一说话人交替。"""
    if len(dialogue) < 8:
        return
    prev_sp = str(dialogue[-5].get("speaker") or "").strip()
    if prev_sp == "昭昭":
        speakers = ("灿灿", "昭昭", "灿灿", "昭昭")
    elif prev_sp == "灿灿":
        speakers = ("昭昭", "灿灿", "昭昭", "灿灿")
    else:
        speakers = ("昭昭", "灿灿", "昭昭", "灿灿")
    lines_text = (
        "你自己说先拿的人先选呀",
        "我没说大的都得给你呀",
        "等等那你说先选啥意思",
        "……哼给你吧",
    )
    for i, (sp, ln) in enumerate(zip(speakers, lines_text, strict=True)):
        dialogue[-(4 - i)] = {"speaker": sp, "line": _pad_line(ln)}

def _valid_story(*, line: str | None = None, n: int = 17) -> dict:
    # 默认 18*17=306，过正文硬卡 280–370
    if line is None:
        line = "一二三四五六七八九十一二三四五六七八"
    assert len(line) <= DAILY_STORY_LINE_CHARS_MAX
    speakers = ("昭昭", "灿灿")
    dialogue = [
        {"speaker": speakers[i % 2], "line": line} for i in range(n)
    ]
    # 前 2 句露出冲突锚点（凑满 ≤18 字，避免总字数掉线）
    openers = ("这个橡皮是我的你别抢", "新橡皮明明先是我拿到的")
    for i, opener in enumerate(openers):
        pad = max(0, DAILY_STORY_LINE_CHARS_MAX - len(opener))
        dialogue[i]["line"] = opener + ("呀" * pad)
    if len(dialogue) > 10:
        dialogue[8]["line"] = _pad_line("我们说定先拿的人先选呀")
    _apply_c_type_closing(dialogue)
    return {
        "scene_title": "新橡皮",
        "setting": "客厅，姐弟抢新橡皮",
        "key": "抢新橡皮",
        "conflict_core": "姐弟抢新橡皮",
        "dialogue": dialogue,
        "punchline_explain": "C类公平执念，姐姐规则被字面戳穿",
    }

def test_validate_daily_story_json_ok():
    story = _valid_story()
    total = sum(len(d["line"]) for d in story["dialogue"])
    assert DAILY_STORY_BODY_CHARS_MIN <= total <= DAILY_STORY_BODY_CHARS_MAX
    validate_daily_story_json(story, phase="body")
    validate_daily_story_json(story, phase="full")


def test_validate_daily_story_json_rejects_bad_speaker():
    story = _valid_story()
    story["dialogue"][0]["speaker"] = "爷爷"
    with pytest.raises(ValueError, match="爷爷"):
        validate_daily_story_json(story)

def test_validate_daily_story_json_rejects_consecutive_same_speaker():
    story = _valid_story()
    story["dialogue"][4]["speaker"] = "昭昭"
    story["dialogue"][5]["speaker"] = "昭昭"
    with pytest.raises(ValueError, match="连说"):
        validate_daily_story_json(story)

def test_build_daily_story_retry_user_asks_to_expand_short_draft():
    from app.services.daily_story.prompts import (
        build_daily_story_retry_user,
        dialogue_total_chars,
        resolve_daily_story_retry_length_mode,
    )

    prev = _valid_story(n=10)
    # C·整件物偏短：走 expand（禁止照抄上一稿，须扩写重写）
    assert dialogue_total_chars(prev) < DAILY_STORY_BODY_CHARS_MIN
    assert resolve_daily_story_retry_length_mode(prev) == "revise_expand"
    assert (
        resolve_daily_story_retry_length_mode(
            prev, errors="正文总字数须≥280，当前180（还差100字）"
        )
        == "revise_expand"
    )
    user = build_daily_story_retry_user(
        "把姐姐的鞋带系一起",
        prev_story=prev,
        errors="正文总字数须≥280，当前180（还差100字）",
    )
    assert "鞋带" in user
    assert "扩写" in user or "补满" in user or "revise_expand" in user.lower() or "上一稿" in user
    assert "还差100字" in user or "总字数须≥" in user

def test_validate_rejects_role_swap_claims():
    """身份自称只准按角色：昭昭=弟弟、灿灿=姐姐；互换即角色错乱。
    （削铅笔 batch8：昭昭自称「我是哥哥/我说了算」成权威，旧校验没兜住）"""
    import copy

    base = _valid_story(n=18)
    # 昭昭自称哥哥 → 拒绝
    bad1 = copy.deepcopy(base)
    for d in bad1["dialogue"]:
        if d["speaker"] == "昭昭":
            d["line"] = _pad_line("我是哥哥我说了算")
            break
    with pytest.raises(ValueError, match="角色反了"):
        validate_daily_story_json(bad1, phase="body")
    # 灿灿自称弟弟 → 拒绝
    bad2 = copy.deepcopy(base)
    for d in bad2["dialogue"]:
        if d["speaker"] == "灿灿":
            d["line"] = _pad_line("我是弟弟你别管")
            break
    with pytest.raises(ValueError, match="角色反了"):
        validate_daily_story_json(bad2, phase="body")
    # 灿灿自称姐姐 → 合法，不误伤
    ok = copy.deepcopy(base)
    for d in ok["dialogue"]:
        if d["speaker"] == "灿灿":
            d["line"] = _pad_line("我是姐姐我说了算")
            break
    validate_daily_story_json(ok, phase="body")

def test_validate_c_body_rejects_truncated_close_line():
    story = _valid_story()
    sp2 = story["dialogue"][-2]["speaker"]
    story["dialogue"][-2] = {
        "speaker": sp2,
        "line": "反正你说的'谁弄乱",
    }
    with pytest.raises(ValueError, match="完整|未说完|引号"):
        validate_daily_story_json(story, phase="body")

def _job117_story() -> dict:
    """#117 稿子：源稿称谓「双胞胎/妹妹」，站内角色是灿灿/昭昭。"""
    return {
        "scene_title": "双胞胎抢娃娃，妹妹自砸头",
        "theme": "双胞胎抢娃娃，妹妹自砸头",
        "setting": "客厅沙发前，灿灿怀里抱着布娃娃，昭昭脚边摊着一本硬壳绘本",
        "conflict_core": "灿灿和昭昭抢同一个布娃娃，谁也不让谁。",
        "key": "抢娃娃自砸头",
        "dialogue": [
            {"speaker": "灿灿", "line": "这个布娃娃我先抱的，你松手别拽了！"},
            {"speaker": "昭昭", "line": "我没砸姐姐，我砸我自己总行！"},
        ],
    }
