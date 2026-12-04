"""口播提示词字数预算测试。"""

from __future__ import annotations


from app.services.script.visual_brief import build_visual_brief_prompts

def test_build_visual_brief_daily_wind_blows_speaker_hair():
    """风吹头发须落在台词对应的角色头上，正向表述且发丝连头皮。"""
    script = {
        "title": "关门关到门更开",
        "narration": "风把头发吹乱了！",
        "visual_style": "日常写实",
        "segments": [
            {
                "segment_index": 6,
                "text": "你搭着门，门缝却越开越大。风把头发吹乱了！",
                "dialogue": [
                    {"speaker": "灿灿", "text": "你搭着门，门缝却越开越大"},
                    {
                        "speaker": "昭昭",
                        "text": "风把头发吹乱了！我不敢使劲，你说轻点我就轻到底。",
                    },
                ],
                "shot_type": "中景",
            },
        ],
    }
    prompts = build_visual_brief_prompts(
        script,
        job={"pipeline": "chat", "content_style": "daily_story"},
    )
    assert "【风与头发】" in prompts["system"]
    assert "风只吹本镜在场角色的头发" in prompts["system"]
    assert "谁说头发被风吹乱，风就吹谁的头发" in prompts["system"]
    assert "台词未提头发时" in prompts["system"]
    assert "门外的风吹起昭昭的黑色短发" in prompts["system"]
    assert "背离门口" in prompts["system"]
    assert "发丝必须连着头皮" in prompts["system"]
    assert "马尾被吹起" in prompts["system"]
    assert "碎发乱飞" in prompts["system"]
    assert "单扇门" in prompts["system"]

def test_build_visual_brief_daily_includes_setting_anchor():
    from app.services.script.visual_brief import build_visual_brief_prompts

    script = {
        "title": "新橡皮归谁",
        "setting": "客厅，昭昭和灿灿同时抓住一块新橡皮。",
        "narration": "昭昭：我先拿到的！",
        "visual_style": "日常写实",
        "segments": [
            {
                "segment_index": 1,
                "text": "昭昭：我先拿到的！",
                "dialogue": [{"speaker": "昭昭", "text": "我先拿到的！"}],
            },
        ],
    }
    prompts = build_visual_brief_prompts(
        script,
        job={"pipeline": "chat", "content_style": "daily_story"},
    )
    assert "全片地点 setting：客厅" in prompts["user"]
    assert "地点锚点" in prompts["system"]
    assert "地点与 setting 一致" in prompts["system"]

def test_validate_daily_script_scenes_closeup_max_two_lines():
    from app.services.daily_story.prompts import validate_daily_script_scenes

    ok = [
        {"scene_id": 1, "shot_type": "特写", "dialogue": [{}, {}]},
        {"scene_id": 2, "shot_type": "中景", "dialogue": [{}, {}, {}]},
        {"scene_id": 3, "shot_type": "特写", "dialogue": [{}, {}]},
    ]
    assert validate_daily_script_scenes(ok) == []

    bad = [
        {"scene_id": 8, "shot_type": "特写", "dialogue": [{}, {}, {}]},
        {"scene_id": 9, "shot_type": "特写", "dialogue": [{}, {}]},
    ]
    errs = validate_daily_script_scenes(bad)
    assert any("scene_id=8" in e and "3 句" in e for e in errs)
