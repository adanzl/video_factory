"""daily_story 文生图拼装 + 关键帧 motion + TTS 时间注入 链路校验。"""

from __future__ import annotations

import re

import pytest

from app.services.media.media_mgr import (
    _inject_mouth_motion,
)
from app.services.script.image_prompt import (
    assemble_daily_image_prompts,
    assemble_daily_t2i_prompt,
)


@pytest.mark.parametrize("brief", ["", "画面从左到右是昭昭、妈妈、灿灿。", "画面左边是昭昭，右边是灿灿。"])
def test_four_roles_are_preserved_in_composition(brief):
    from app.services.script.image_prompt import _daily_layout_speakers

    seg = {"speakers": ["昭昭", "灿灿", "妈妈", "爸爸"], "shot_type": "中景", "visual_brief": brief}
    layout = _daily_layout_speakers(seg, brief)
    assert set(layout) == set(seg["speakers"])
    prompt = assemble_daily_t2i_prompt(seg)
    assert "四人同框" in prompt
    assert "全画面仅有昭昭、妈妈、灿灿、爸爸四人" in prompt
    assert "三人" not in prompt


def test_restore_held_prop_owners_keeps_original_holder():
    """质检重写把剪刀改到昭昭手里时，拨回灿灿。"""
    from app.services.script.visual_brief import restore_held_prop_owners

    old = "画面左边是昭昭，右边是灿灿。灿灿右手握着那把剪刀。"
    new = "画面左边是昭昭，右边是灿灿。昭昭右手握着剪刀，灿灿左手叉腰。"
    out = restore_held_prop_owners(new, old)
    assert "灿灿右手握着剪刀" in out
    assert "昭昭右手握着剪刀" not in out


def test_assemble_daily_image_prompts_blocks_prop_state_regression():
    """出图质检兜底重写路径同样受跨镜状态保护。"""
    from app.services.script.image_prompt import assemble_daily_image_prompts

    segs = [
        {
            "segment_index": 1,
            "shot_type": "中景",
            "visual_brief": "客厅，茶几上立着摔裂的相框，旁边是扫帚和簸箕；画面左边是昭昭，右边是灿灿。",
            "dialogue": [
                {"speaker": "昭昭", "text": "姐，我把相框碰裂了！"},
                {"speaker": "灿灿", "text": "妈回来会骂的！"},
            ],
        },
        {
            "segment_index": 5,
            "shot_type": "中景",
            "visual_brief": "客厅，摔裂的相框掉在地上；画面左边是昭昭，右边是灿灿。",
            "dialogue": [
                {"speaker": "昭昭", "text": "哎呀！相框滑了！"},
                {"speaker": "灿灿", "text": "快接住它！"},
            ],
        },
        {
            "segment_index": 12,
            "shot_type": "中景",
            "visual_brief": "客厅，茶几上立着摔裂的相框，昭昭正把相框往沙发垫下塞，灿灿在门口望风；画面左边是昭昭，右边是灿灿。",
            "dialogue": [
                {"speaker": "昭昭", "text": "被发现了！"},
                {"speaker": "灿灿", "text": "这下死定了……"},
            ],
        },
    ]
    assemble_daily_image_prompts(segs, setting="客厅。")
    ip12 = segs[2]["image_prompt"]
    assert "茶几上立着" not in ip12
    assert "掉在地上" in ip12


def test_unfounded_injury_cleanup_keeps_original_injury_description():
    from app.services.script.visual_brief import normalize_injected_hand_injury

    authored = "昭昭左手手背擦伤，右手捂着伤口。灿灿右手缠着绷带。"
    assert normalize_injected_hand_injury(authored, injury_active=False) == authored
    mixed = "右手手背红肿肿胀，手腕有淤青，左手有烫伤。"
    assert normalize_injected_hand_injury(mixed, injury_active=False) == "手腕有淤青，左手有烫伤。"
    old_fallback = "昭昭右手手背红肿肿胀，左手捂住右手手背，双手连着昭昭身体"
    assert normalize_injected_hand_injury(old_fallback, injury_active=False) == "昭昭双手连着昭昭身体"


def test_inject_mouth_motion_overwrites_llm_times_from_cues():
    seg = {
        "dialogue": [
            {"speaker": "灿灿", "text": "你怎么又乱扔！"},
            {"speaker": "昭昭", "text": "我没有啊。"},
        ],
    }
    mp = (
        "画面左边是灿灿，右边是昭昭。"
        "0.0-1.0秒灿灿说话，同时右手食指微微向下点动约2厘米后停止；"
        "1.0-2.0秒昭昭说话，同时肩膀轻轻耸起约3厘米后定格。"
        "两人说话后面部表情恢复与静图一致："
        "灿灿瞪圆眼睛嘴巴大张（惊讶质问状），不微笑；"
        "昭昭撇着嘴角耸肩（无辜状），表情不变。"
        "服装发型稳定，身高比例（昭昭比灿灿矮半个头）不变。"
        "镜头固定，不推近不拉远，画面只有人物和场景，无任何文字叠加。"
    )
    cues = [("你怎么又乱扔！", 1.4), ("我没有啊。", 1.1)]
    out = _inject_mouth_motion(mp, seg, cues)
    assert "0.0-1.4秒左侧女孩开口说话，口型自然开合，说完即闭嘴，同时" in out
    assert "1.4-2.5秒右侧男孩开口说话，口型自然开合，说完即闭嘴，同时" in out
    assert "此时右侧男孩嘴巴闭合不动" in out
    assert "此时左侧女孩嘴巴闭合不动" in out
    assert "0.0-1.0秒" not in out
    assert "1.0-2.0秒" not in out
    assert "画面左边灿灿" not in out
    assert "两人说话后面部表情" not in out
    assert "说话时只动嘴唇和下巴" in out


def test_inject_mouth_motion_noop_for_ambient():
    seg = {"dialogue": [{"speaker": "灿灿", "text": "哼！"}]}
    amb = "窗边纱帘被风轻轻掀起，人物姿势保持不变。"
    assert _inject_mouth_motion(amb, seg, [("哼！", 1.0)]) == amb


_KEYFRAME_LLM_MOTION = (
    "画面左边是灿灿，右边是昭昭。"
    "灿灿说话，同时微微点头后停止；"
    "昭昭说话，同时双肩轻轻耸起后停止。"
    "服装发型稳定，身高比例（昭昭比灿灿矮半个头）不变。"
    "镜头固定，不推近不拉远，两人全程在画面内。"
)
_FORBIDDEN_INJECTED = re.compile(
    r"粉色卫衣的黑马尾女孩|蓝色短袖T恤的短发男孩|嘴巴闭合不张嘴"
)
_SPEAK_WINDOW_RE = re.compile(
    r"[\d.]+-[\d.]+秒(?:左侧|右侧)(?:男孩|女孩|妈妈)"
    r"开口说话，口型自然开合，说完即闭嘴，同时"
)


def test_script_stage_blocks_stale_source_before_llm(app_ctx, monkeypatch):
    import json
    import pytest
    from types import SimpleNamespace
    from app.exceptions import JobStageFailureError
    from app.repositories import repo_daily_story
    from worker.stages.daily_story.script import DailyScriptStage, llm_mgr
    did = repo_daily_story.insert_story(theme="旧稿", story={"dialogue": [], "quality": {"source_stale": True}}, status="review_pending")
    monkeypatch.setattr(llm_mgr, "generate_daily_script", lambda *a, **k: pytest.fail("stale source must not reach generation"))
    ctx = SimpleNamespace(fill_missing=False, job={"id": 1, "info": json.dumps({"daily_story_id": did})}, script_speech_chars_per_sec=4)
    with pytest.raises(JobStageFailureError, match="重新转换对话"):
        DailyScriptStage().run(ctx)


@pytest.mark.parametrize("phase", ["storyboard", "visual", "image"])
@pytest.mark.parametrize("change", [None, "source_stale", "new_draft"])
def test_script_stage_cannot_persist_old_results_after_draft_changes(app_ctx, monkeypatch, phase, change):
    from copy import deepcopy
    from types import SimpleNamespace
    from app.exceptions import JobStageFailureError
    from app.repositories import repo_daily_story, repo_job, repo_segment
    from app.services.script import image_prompt
    from worker.stages.daily_story.script import DailyScriptStage, llm_mgr
    content = {"scene_title": "收拾书桌", "dialogue": [{"speaker": "昭昭", "line": "书本放回书架吧。"}], "quality": {}}
    did = repo_daily_story.insert_story(theme="整理", story=content, status="active")
    job = repo_job.create_job("整理", info={"daily_story_id": did}, script_json={"previous": True})
    jid = job["id"]
    before = []
    def edit_source():
        if change is None:
            return
        before.append((repo_job.get_job(jid)["script_json"], repo_segment.list_segments(jid)))
        new = deepcopy(content)
        if change == "source_stale":
            new["quality"]["source_stale"] = True
        else:
            new["dialogue"][0]["line"] = "这次我们来整理玩具。"
        repo_daily_story.update_story(did, story=new, status="review_pending")
    def generate(*a, **k):
        if phase == "storyboard": edit_source()
        return {"scenes": [{"dialogue": [{"speaker": "昭昭", "text": "书本放回书架吧。"}]}]}
    def visual(script, **k):
        if phase == "visual": edit_source()
        script["segments"][0]["visual_brief"] = "昭昭把书本放回书架。"
    def image(script, **k):
        if phase == "image": edit_source()
        script["segments"][0]["image_prompt"] = "旧稿生成的画面"
    monkeypatch.setattr(llm_mgr, "generate_daily_script", generate)
    monkeypatch.setattr(llm_mgr, "fill_visual_briefs", visual)
    monkeypatch.setattr(llm_mgr, "fill_image_prompts_with_retries", image)
    monkeypatch.setattr(image_prompt, "wrap_image_prompts", lambda *a, **k: None)
    ctx = SimpleNamespace(fill_missing=False, job=job, script_speech_chars_per_sec=4, script_skip_title_optimize=True)
    if change is None:
        DailyScriptStage().run(ctx)
        assert len(repo_segment.list_segments(jid)) == 1
        assert repo_job.get_job(jid)["script_json"]["segments"][0]["image_prompt"] == "旧稿生成的画面"
        return
    with pytest.raises(JobStageFailureError, match="稿件已变化"):
        DailyScriptStage().run(ctx)
    assert len(before) == 1
    assert (repo_job.get_job(jid)["script_json"], repo_segment.list_segments(jid)) == before[0]


@pytest.mark.parametrize("dialogue", [[], ["？！"], [{"speaker": "昭昭", "text": "？！"}]])
def test_script_stage_rejects_zero_usable_segments_before_writing(app_ctx, monkeypatch, dialogue):
    from types import SimpleNamespace
    from app.exceptions import JobStageFailureError
    from app.repositories import repo_daily_story, repo_job, repo_segment
    from worker.stages.daily_story.script import DailyScriptStage, llm_mgr
    did = repo_daily_story.insert_story(theme="整理", story={"dialogue": [{"speaker": "昭昭", "line": "把书放好。"}]}, status="active")
    job = repo_job.create_job("整理", info={"daily_story_id": did}, script_json={"previous": True})
    monkeypatch.setattr(llm_mgr, "generate_daily_script", lambda *a, **k: {"scenes": [{"dialogue": dialogue}]})
    monkeypatch.setattr(llm_mgr, "fill_visual_briefs", lambda *a, **k: pytest.fail("empty storyboard reached visual generation"))
    ctx = SimpleNamespace(fill_missing=False, job=job, script_speech_chars_per_sec=4, script_skip_title_optimize=True)
    with pytest.raises(JobStageFailureError, match="没有有效对白"):
        DailyScriptStage().run(ctx)
    assert repo_job.get_job(job["id"])["script_json"] == {"previous": True}
    assert repo_segment.list_segments(job["id"]) == []


@pytest.mark.parametrize("grounded", [True,False])
@pytest.mark.parametrize("bound_visual", [True,False])
def test_source_actions_reach_visual_generation_without_becoming_tts(app_ctx,monkeypatch,grounded,bound_visual):
    from types import SimpleNamespace
    from app.repositories import repo_daily_story,repo_job
    from app.services.script import image_prompt
    from worker.stages.daily_story.script import DailyScriptStage,llm_mgr
    line="姐姐你别追着我跑啦。";source="昭昭给姐姐鞋底抹胶，姐姐发现后追着昭昭跑。"
    content={"scene_title":"鞋底胶水","setting":"客厅","gold_source_grounded":grounded,"source_raw":source,
             "source_role_mapping":"昭昭抹胶，灿灿追赶","dialogue":[{"speaker":"昭昭","line":line}],"quality":{}}
    if grounded and bound_visual:
        from app.services.gold_story.gold_chat.source_structure import VISUAL_VERSION,_visual_action_binding
        content["gold_source_line_plan"]=[{"line":1,"beat":1,"speaker":"昭昭","role":"content","source_seed_ids":[1]}]
        proof={"version":VISUAL_VERSION,"source_record_hash":"a"*64,
               "items":[{"line":1,"source_fact":1,"text":source,"actors":["昭昭","灿灿"],"source_actor_ids":["S1","S2"]}]}
        proof["binding"]=_visual_action_binding(content,proof);content["gold_source_visual_actions"]=proof
    did=repo_daily_story.insert_story(theme="鞋底胶水",story=content,status="active")
    job=repo_job.create_job("鞋底胶水",info={"daily_story_id":did});seen=[]
    monkeypatch.setattr(llm_mgr,"generate_daily_script",lambda *a,**k:{"scenes":[{"dialogue":[{"speaker":"昭昭","text":line}]}]})
    def visual(script,**kwargs):
        seen.append(dict(script));script["segments"][0]["visual_brief"]="昭昭在客厅躲开姐姐。"
    monkeypatch.setattr(llm_mgr,"fill_visual_briefs",visual)
    monkeypatch.setattr(llm_mgr,"fill_image_prompts_with_retries",lambda script,**k:script["segments"][0].update(image_prompt="客厅里的姐弟"))
    monkeypatch.setattr(image_prompt,"wrap_image_prompts",lambda *a,**k:None)
    DailyScriptStage().run(SimpleNamespace(fill_missing=False,job=job,script_speech_chars_per_sec=4,script_skip_title_optimize=True))
    final=repo_job.get_job(job["id"])["script_json"]
    assert final["narration"]==line and seen[0]["narration"]==line
    assert (seen[0].get("source_raw")==source) is grounded
    assert (final.get("source_raw")==source) is grounded
    if grounded and bound_visual:
        assert final['source_visual_actions'][0]['segment_index']==1
        assert seen[0]['source_visual_actions'][0]['text']==source
        assert source not in final['narration'] and source not in final['segments'][0]['text']
    else:
        assert 'source_visual_actions' not in final
