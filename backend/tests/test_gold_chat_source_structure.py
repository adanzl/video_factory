import copy
import pytest
from app.services.gold_story.gold_chat.source_structure import ensure_source_structure_review, source_structure_evidence
from app.services.gold_story.collect import source_record, llm

def fixture_data():
    record={"version":source_record.VERSION,"model":"qwen3.8-omni-flash","input_video_sha256":"a"*64,"event_window":None,
        "source":{"source_story":"孩子争执后母亲要求道歉拥抱，两人实际和好",
            "has_complete_event":True,"confidence":.9,"source_type":"field","critical_uncertainties":[],"reason":"完整来源测试夹具",
            "actors":[{"id":"S1","kind":"parent","label":"母亲"},{"id":"S2","kind":"child","label":"弟弟"},{"id":"S3","kind":"child","label":"姐姐"}],
            "facts":[{"actor_ids":["S1","S2","S3"],"text":"孩子争执后母亲要求道歉拥抱，两人实际和好","kind":"observed","required":True,"evidence_time_sec":0}],
            "closing_fact_indices":[1]}}
    record["record_hash"]=source_record._content_hash(record)
    chat={"gold_source_grounded":True,"story_type":"H","source_raw":record["source"]["source_story"],"source_role_mapping":"母亲饰妈妈，两孩保留",
        "dialogue":[{"speaker":"昭昭","line":"我不想跟姐姐握手。"},{"speaker":"妈妈","line":"你们互相道歉，再抱一下。"},
                    {"speaker":"灿灿","line":"那就抱一下，对不起。"}]}
    result={"progression_complete":True,"closing_complete":True,"progression_evidence":[{"line":1,"quote":"不想跟姐姐握手"},{"line":2,"quote":"互相道歉"}],
        "closing_evidence":[{"line":3,"quote":"抱一下，对不起"}],"reason":"正文已表现对立、调解与道歉和好"}
    return record,chat,result

def test_review_is_bound_to_actual_body_source_identity_and_cached(monkeypatch):
    record,chat,result=fixture_data();calls=[]
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    def respond(*a,**k):calls.append(1);return copy.deepcopy(result)
    monkeypatch.setattr(llm,"_chat_json",respond)
    reviewed=ensure_source_structure_review(chat,record)
    assert source_structure_evidence(reviewed) and len(calls)==1
    assert ensure_source_structure_review(reviewed,record)==reviewed and len(calls)==1
    for key,value in [("dialogue",chat["dialogue"][:-1]),("source_raw","另一来源"),("source_role_mapping","合并两个人")]:
        changed=copy.deepcopy(reviewed);changed[key]=value;assert source_structure_evidence(changed) is None

def test_publication_binding_includes_semantic_structure_evidence(monkeypatch):
    from app.services.daily_story.quality import story_review_content_hash
    record,chat,result=fixture_data();monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test");monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(result))
    reviewed=ensure_source_structure_review(chat,record);before=story_review_content_hash(reviewed)
    reviewed["gold_source_structure_review"]["closing_complete"]=False
    assert story_review_content_hash(reviewed)!=before


def visual_fixture_data():
    record,chat,_=fixture_data()
    record['source']={'has_complete_event':True,'confidence':.9,'reason':'原片事实完整','critical_uncertainties':[],
        'actors':[{'id':'S1','kind':'child','label':'孩子'},{'id':'S2','kind':'parent','label':'妈妈'}],
        'facts':[{'actor_ids':['S1'],'performer_ids':['S1'],'text':'S1给鞋底涂抹胶水。','kind':'observed','required':True,'evidence_time_sec':1},
                 {'actor_ids':['S2'],'text':'S2要求S1道歉。','kind':'spoken','required':True,'evidence_time_sec':2},
                 {'actor_ids':['S1','S2'],'text':'S1和S2实际拥抱。','kind':'observed','required':True,'evidence_time_sec':3}],
        'closing_fact_indices':[3]}
    record['record_hash']=source_record._content_hash(record)
    chat['source_raw']=source_record.story_text(record)
    chat['dialogue']=[{'speaker':'昭昭','line':'妈妈别再生气了，好不好？'},
                      {'speaker':'妈妈','line':'那就先跟我说对不起呀。'},
                      {'speaker':'昭昭','line':'妈妈别再生气了，好不好？'}]
    chat['gold_source_line_plan']=[{'line':i,'beat':i,'speaker':r['speaker'],'role':'content','source_seed_ids':[i]}
                                   for i,r in enumerate(chat['dialogue'],1)]
    row={'payload':{'audit':{'pass':True},'source_fact_record':record,'scene_contract':{
        'source_grounded':True,'source_role_ledger':source_record.compile_ledger(record),
        'source_role_cast':{'S1':'昭昭','S2':'妈妈'},
        'beat_chain':[{'speaker':r['speaker'],'source_refs':[i]} for i,r in enumerate(chat['dialogue'],1)]}}}
    return row,chat


def test_source_visual_actions_are_exact_observations_with_original_actor_and_anchor():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions,source_visual_action_evidence
    row,chat=visual_fixture_data();before=copy.deepcopy(chat)
    value=prepare_source_visual_actions(chat,row);proof=source_visual_action_evidence(value)
    assert chat==before and proof
    assert [(x['line'],x['source_fact'],x['text'],x['actors']) for x in proof['items']]==[
        (1,1,'S1给鞋底涂抹胶水。',['昭昭']),(3,3,'S1和S2实际拥抱。',['昭昭','妈妈'])]
    assert prepare_source_visual_actions(value,row)==value


@pytest.mark.parametrize('field', ['dialogue','source_raw','source_role_mapping','gold_source_line_plan','action'])
def test_changed_body_plan_or_visual_fact_invalidates_visual_binding(field):
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions,source_visual_action_evidence
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    if field=='dialogue':value[field][0]['line']='改过的台词。'
    elif field=='gold_source_line_plan':value[field][0]['beat']=2
    elif field=='action':value['gold_source_visual_actions']['items'][0]['text']='新增无源动作。'
    else:value[field]='另一份来源或角色映射'
    assert source_visual_action_evidence(value) is None


def test_stale_source_event_contract_cannot_relocate_new_visual_facts():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions
    row,chat=visual_fixture_data()
    row['payload']['scene_contract']['source_role_ledger']['source_hash']='old-record'
    assert 'gold_source_visual_actions' not in prepare_source_visual_actions(chat,row)



def test_structure_evidence_can_select_actual_visual_closing_without_faking_spoken_quote(monkeypatch):
    from app.services.gold_story.gold_chat.source_structure import prepare_source_structure_review
    row,chat=visual_fixture_data()
    response={'progression_complete':True,'closing_complete':True,
              'progression_evidence':[{'line':1,'channel':'visual','source_fact':1},{'line':2,'channel':'dialogue'}],
              'closing_evidence':[{'line':3,'channel':'visual','source_fact':3}],
              'reason':'实际动作与对白共同完成推进和拥抱收束'}
    monkeypatch.setattr(llm,'_chat_json',lambda *a,**k:copy.deepcopy(response))
    monkeypatch.setattr(llm,'_fact_text_model',lambda:'deepseek-test')
    result=prepare_source_structure_review(chat,row);proof=source_structure_evidence(result)
    assert proof and proof['closing_evidence'][0]['quote']=='S1和S2实际拥抱。'
    assert proof['progression_evidence'][1]['quote']==chat['dialogue'][1]['line']
    assert proof['closing_evidence'][0]['channel']=='visual'
    assert chat['dialogue'][2]['line']!='S1和S2实际拥抱。'
    for change in [lambda x:x.update(line=1),lambda x:x.update(source_fact=2),lambda x:x.update(channel='dialogue'),
                   lambda x:x.update(source_fact=True),lambda x:x.update(quote='改写过的拥抱')]:
        altered=copy.deepcopy(result);change(altered['gold_source_structure_review']['closing_evidence'][0])
        assert source_structure_evidence(altered) is None



def complete_g_source_fixture(monkeypatch, story_type="G"):
    record, chat, result = fixture_data()
    text = ["老板，这个东西要多少钱呀？", "这个五块钱，你要买吗？", "可我今天只带了两块钱呀。",
            "我看看你到底想说什么。", "老板，你的肌肉真好看呀。", "你这是在夸我的肌肉吗？",
            "还有你的头发，也特别好看。", "那好吧，两块钱卖给你了。", "我也带了两块，能买水吗？",
            "可以，这瓶水你拿着吧。", "老板，你今天看起来真帅。", "那这颗糖也送给你拿着。"]
    chat.update(story_type=story_type, punchline_explain=story_type + "类原片改编", source_link_review=True,
                dialogue=[{"speaker":"灿灿" if i % 2 == 0 else "爸爸", "line":line} for i,line in enumerate(text)])
    chat["gold_source_line_plan"] = [{"line":i,"speaker":row["speaker"],"role":"content","source_seed_ids":[i],"intent":row["line"]}
                                    for i,row in enumerate(chat["dialogue"],1)]
    chat["source_raw"] = record["source"]["source_story"] = "女孩两元砍价，夸奖店主后成交，另一女孩买水，店主最后送糖。"
    record["record_hash"] = source_record._content_hash(record)
    result.update(progression_evidence=[{"line":1,"quote":text[0]},{"line":8,"quote":text[7]}],
                  closing_evidence=[{"line":12,"quote":text[11]}],reason="还价、夸奖成交、赠糖符合原片推进和实际收束")
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(result))
    return ensure_source_structure_review(chat,record)


def test_complete_original_g_structure_does_not_require_invented_rejection(monkeypatch):
    from app.services.gold_story.gold_chat.source_structure import has_complete_source_structure
    from app.services.gold_story.gold_chat import expand
    from app.services.daily_story.story_types.g.validate import append_g_body_errors
    from app.services.daily_story.story_types.g.humor import collect_g_humor_issues
    from app.services.daily_story.story_types.g.quality import score_punchline
    from app.services.daily_story.review import build_review_prompts, _validate_source_audit, _source_audit_failures
    chat=complete_g_source_fixture(monkeypatch)
    assert has_complete_source_structure(chat)
    errors=[];append_g_body_errors(chat,errors);assert errors==[]
    lines=[r["line"] for r in chat["dialogue"]]
    assert collect_g_humor_issues(lines,story=chat)==[]
    assert score_punchline(lines,[],"",lines[-1],story=chat)==(6,["有原片绑定证据的实际推进与收束"])
    monkeypatch.setattr(expand,"_chat_json",lambda *a,**k:pytest.fail("must not request nonexistent G stages"))
    expand._audit_source_g_structure(chat)
    chat["gold_g_source_structure"]={"binding":"stale","items":[]}
    _,prompt=build_review_prompts("原片",chat)
    assert "规范原片改编的结构标准" in prompt and "【G来源结构独立终审】" not in prompt
    assert _validate_source_audit({},chat)=="source_audit 须按来源计划逐行给出判定，不能缺项"
    raw={"source_audit":[{"line":i,"role":"content","source_seed_ids":[i],"pass":True,"quote":row["line"],"reason":"依据来源"}
                         for i,row in enumerate(chat["dialogue"],1)]}
    assert _validate_source_audit(raw,chat)==""
    raw["source_audit"][0].update({"pass":False,"reason":"事实主体被换给其他人"})
    assert _source_audit_failures(raw)[0]["source_audit_failed"] is True


def test_shared_child_dialogue_review_rule_is_scoped_and_keeps_specific_event_ownership():
    from app.services.daily_story.review import build_review_prompts
    story={"gold_source_grounded":True,"source_raw":"父亲问孩子为何吃饭不学习，孩子说刚下课。",
        "source_role_mapping":"双孩对白来源映射：昭昭→S2，灿灿→S2。",
        "gold_source_line_plan":[{"line":1,"speaker":"灿灿","role":"content","source_seed_ids":[1]}],
        "dialogue":[{"speaker":"灿灿","line":"我刚下课，现在先吃晚饭。"}]}
    system,_=build_review_prompts("原片",story)
    assert "本篇已核准的单孩对白分配" in system
    assert "不能把所有第一人称都判成私有经历" in system
    assert "同一被责备、被打、受伤、认错、持物等具体事件" in system
    assert "不能把问昭昭的问题无交代换给灿灿认错" in system
    story["source_role_mapping"]="原片有两个不同的儿童。"
    system,_=build_review_prompts("原片",story)
    assert "本篇已核准的单孩对白分配" not in system


def test_complete_original_f_uses_actual_structure_and_still_checks_every_source_line(monkeypatch):
    from app.services.gold_story.gold_chat import expand
    from app.services.daily_story.story_types.f.validate import append_f_body_errors
    from app.services.daily_story.story_types.f.humor import collect_f_humor_issues
    from app.services.daily_story.story_types.f.quality import score_punchline
    from app.services.daily_story.review import _validate_source_audit, _source_audit_failures
    chat=complete_g_source_fixture(monkeypatch,story_type="F")
    monkeypatch.setattr(expand,"_chat_json",lambda *a,**k:pytest.fail("cannot demand absent creative F stages"))
    expand._audit_source_f_structure(chat)
    errors=[];append_f_body_errors(chat,errors);assert not errors
    lines=[r["line"] for r in chat["dialogue"]]
    assert collect_f_humor_issues(lines,story=chat)==[]
    assert score_punchline(lines,[],"",lines[-1],story=chat)==(5,["有原片绑定证据的实际推进与收束"])
    raw={"source_audit":[{"line":i,"role":"content","source_seed_ids":[i],"pass":True,"quote":r["line"],"reason":"原片依据"} for i,r in enumerate(chat["dialogue"],1)]}
    assert _validate_source_audit(raw,chat)==""
    raw["source_audit"][0].update({"pass":False,"reason":"把别人的物品换给自己"})
    assert _source_audit_failures(raw)[0]["source_audit_failed"] is True


@pytest.mark.parametrize("mutate_on", [1, 2])
def test_expand_rebinds_actual_dialogue_after_local_patch_before_each_validation(monkeypatch, mutate_on):
    from app.services.gold_story.gold_chat import source_structure as structure, expand, convert
    from app.services.gold_story import scene
    row,chat=visual_fixture_data()
    review_calls=[]
    current=[copy.deepcopy(chat)]
    def respond(*args,**kwargs):
        body=current[0]["dialogue"]
        review_calls.append(copy.deepcopy(body))
        return {"progression_complete":True,"closing_complete":True,
                "progression_evidence":[{"line":1,"quote":body[0]["line"]},{"line":2,"quote":body[1]["line"]}],
                "closing_evidence":[{"line":3,"quote":body[2]["line"]}],"reason":"独立核对实际正文"}
    monkeypatch.setattr(llm,"_chat_json",respond)
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    prepared=structure.prepare_source_structure_review(chat,row)
    assert structure.source_structure_evidence(prepared)
    assert len(review_calls)==1
    original=copy.deepcopy(prepared)
    calls={"patch":0,"validate":0}
    monkeypatch.setattr(expand,"_normalize_chat_speakers",lambda story:copy.deepcopy(story))
    monkeypatch.setattr(expand,"_apply_expand_setting_normalize",lambda story,**kwargs:story)
    monkeypatch.setattr(expand,"_perbeat_enabled",lambda:True)
    monkeypatch.setattr(scene,"patch_dialogue_narration_to_speech",lambda story:None)
    def patch_body(story,**kwargs):
        calls["patch"]+=1
        if calls["patch"]==mutate_on:
            story["dialogue"][0]["line"]="妈妈，你先听我说声对不起。"
        current[0]=story
        return story
    monkeypatch.setattr(expand,"_apply_gold_chat_local_hard_repairs",patch_body)
    def validate(story,**kwargs):
        calls["validate"]+=1
        assert structure.source_structure_evidence(story)
        assert structure.source_visual_action_evidence(story)
        if mutate_on==2 and calls["validate"]==1:
            raise ValueError("待完成本地机械修补")
    monkeypatch.setattr(convert,"validate_gold_chat",validate)
    result=expand._validate_expand_chat(prepared,banned_literals=[],source_type="",mom_lines_max=3,row=row)
    assert result["dialogue"][0]["line"]=="妈妈，你先听我说声对不起。"
    assert prepared==original
    assert calls["validate"]==mutate_on
    assert len(review_calls)==2
    assert structure.source_structure_evidence(result)


@pytest.mark.parametrize("overflow", [False, True])
def test_source_semantic_spot_repair_preserves_publication_length_without_length_error(monkeypatch, overflow):
    import json
    from app.services.gold_story.gold_chat import expand
    text="原"*17+"。"
    story={"story_type":"N","source_raw":"完整原片事实","dialogue":[{"speaker":"昭昭" if i%2 else "灿灿","line":text} for i in range(1,13)],
        "gold_source_line_plan":[{"line":i,"speaker":"昭昭" if i%2 else "灿灿","role":"content","source_seed_ids":[i]} for i in range(1,13)]}
    if overflow:
        story["dialogue"]=[{"speaker":"昭昭" if i%2 else "灿灿","line":text} for i in range(1,21)]
        story["gold_source_line_plan"]=[{"line":i,"speaker":"昭昭" if i%2 else "灿灿","role":"content","source_seed_ids":[i]} for i in range(1,21)]
    original=copy.deepcopy(story);calls=[]
    def respond(system,user,**kwargs):
        request=json.loads(user);calls.append(request)
        assert request["character_budget"]["min_chars"]==216
        assert request["character_budget"]["max_chars"]==370
        if len(calls)==1:
            return {"fixes":[{"no":1,"line":"改"*23+"。"},{"no":2,"line":"改"*23+"。"}]} if overflow else {"fixes":[{"no":1,"line":"我把话说清楚。好。"}]}
        return {"fixes":[{"no":1,"line":"改"*17+"。"}]}
    monkeypatch.setattr(expand,"_chat_json",respond)
    result=expand._fix_chat_with_llm(story,"第1句指代须明确",banned_literals=[])
    assert sum(len(row["line"]) for row in result["dialogue"])>=216
    assert story==original
    assert len(calls)==2
    assert calls[1]["previous_rejected_fixes"]
    assert ("正文总字数须≤370" if overflow else "正文总字数须≥216") in calls[1]["errors"]



def voice_visual_skeleton_fixture():
    from app.services.gold_story.gold_chat import expand
    speakers=["妈妈"]+["昭昭" if i%2 else "灿灿" for i in range(1,13)]+["妈妈"]
    beats=[{"speaker":sp,"intent":f"原始素材{i}的实际内容"} for i,sp in enumerate(speakers,1)]
    seed=[{**beat,"source_origin":"source","source_refs":[i]} for i,beat in enumerate(beats,1)]
    sc={"characters":["妈妈","昭昭","灿灿"],"story_type":"N","mom_lines_max":0,"dad_lines_max":0,"parent_lines_max":0}
    plan,visual=expand._source_material_skeleton(sc,beats,seed,visual_seed_ids={1,14})
    declared={str(i):[ref for row in plan if row["beat"]==i for ref in row["source_seed_ids"]] for i in range(1,15)}
    return sc,beats,seed,plan,visual,declared


def test_voice_and_visual_material_preserve_original_ids_and_cover_every_unit_once():
    from app.services.gold_story.gold_chat import expand
    sc,beats,seed,plan,visual,declared=voice_visual_skeleton_fixture()
    assert [row["source_seed_ids"] for row in plan]==[[i] for i in range(2,14)]
    assert [row["beat"] for row in plan]==list(range(2,14))
    assert visual==[{"beat":1,"speaker":"妈妈","source_seed_ids":[1]},{"beat":14,"speaker":"妈妈","source_seed_ids":[14]}]
    _,errors=expand._validate_source_line_plan({"lines":plan,"beat_sources":declared},scene_contract=sc,beat_chain=beats,seed=seed,visual_units=visual,validate_intents=False)
    assert errors==[]
    assert len(plan)==12 and all(row["speaker"]!="妈妈" for row in plan)


def test_structure_protocol_requests_catalog_ids_and_program_resolves_exact_quotes(monkeypatch):
    record,chat,_=fixture_data();seen=[]
    def respond(system,user,**kwargs):
        seen.append(system)
        assert "不输出quote字段" in system
        assert "quote原样引文" not in system
        return {"progression_complete":True,"closing_complete":True,
                "progression_evidence":[{"line":1,"channel":"dialogue"},{"line":2,"channel":"dialogue"}],
                "closing_evidence":[{"line":3,"channel":"dialogue"}],"reason":"实际目录证据完整"}
    monkeypatch.setattr(llm,"_chat_json",respond);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    result=ensure_source_structure_review(chat,record);evidence=source_structure_evidence(result)
    assert evidence and evidence["closing_evidence"][0]["quote"]==chat["dialogue"][2]["line"]
    assert len(seen)==1


def shared_source_speech_fixture():
    speakers=["昭昭","昭昭"]+["灿灿" if i%2==0 else "昭昭" for i in range(11)]
    beats=[{"speaker":sp,"intent":f"第{i}个原有发言含义","material_kind":"speech","source_refs":[max(1,i-1)],"addressee":""}
           for i,sp in enumerate(speakers,1)]
    seed=[{"speaker":beats[0]["speaker"],"intent":"先念九十一分，随即改成十六分","material_kind":"speech","source_refs":[1],"source_origin":"source"}]
    seed += [{**beat,"source_origin":"source"} for beat in beats[2:]]
    sc={"characters":["昭昭","灿灿"],"story_type":"N","mom_lines_max":0,"parent_lines_max":0,"source_grounded":True}
    return sc,beats,seed


def same_fact_parent_compression_fixture():
    seed=[{"speaker":sp,"intent":"原有发言内容","material_kind":"speech","source_refs":[10+i],"addressee":"爸爸"}
          for i,sp in enumerate(["昭昭","灿灿","爸爸","爸爸","灿灿","昭昭"])]
    seed[2].update(intent="你看手机屏幕这里有多处很明显的摔裂痕迹，不是单纯开胶",source_refs=[7],addressee="灿灿")
    seed[3].update(intent="屏幕是玻璃制品，受到外力摔裂，这属于人为损坏的情况",source_refs=[7],addressee="灿灿")
    plan=[{"beat":bid,"speaker":unit["speaker"],"intent":unit["intent"],"addressee":unit["addressee"],
           "role":"content","source_seed_ids":[i+1]} for i,(bid,unit) in enumerate(zip([1,2,3,3,4,5],seed))]
    plan.insert(3,{"beat":3,"speaker":"昭昭","intent":"待填写接话","role":"reaction","source_seed_ids":[]})
    sc={"story_type":"J","characters":["昭昭","灿灿","爸爸"],"mom_lines_max":0,"dad_lines_max":1,"parent_lines_max":1}
    return plan,sc,seed


def split_visual_closing_fixture(monkeypatch, *, across_speech=False):
    from app.services.gold_story.gold_chat import source_actions,source_structure as structure
    row,chat=visual_fixture_data();record=row["payload"]["source_fact_record"]
    record["source"]["facts"][0].update(kind="spoken",text="S1问S2是不是生气了。")
    record["source"]["facts"][2].update(actor_ids=["S1"],kind="observed",text="S1收起皱眉，自己笑出声来，低头搅动碗里的食物。")
    record["record_hash"]=source_record._content_hash(record)
    row["payload"]["scene_contract"]["source_role_ledger"]=source_record.compile_ledger(record)
    row["payload"]["scene_contract"]["beat_chain"]=[{"speaker":x["speaker"],"source_refs":[1 if i!=2 else 2]} for i,x in enumerate(chat["dialogue"],1)]
    row["payload"]["dialogue_seed"]=[{"speaker":"昭昭"},{"speaker":"妈妈"},{"speaker":"昭昭"},
        {"speaker":"昭昭","material_kind":"action"},{"speaker":"昭昭","material_kind":"action"}]
    projected=[{"seed_id":4,"source_fact":3,"text":"S1收起皱眉，自己笑出声来，","source_actor_ids":["S1"],"actors":["昭昭"],"pure_action":True},
               {"seed_id":5,"source_fact":3,"text":"低头搅动碗里的食物。","source_actor_ids":["S1"],"actors":["昭昭"],"pure_action":True}]
    if across_speech:
        projected[0]["seed_id"]=3
        chat["gold_source_line_plan"][-1]["source_seed_ids"]=[4]
    # Deliberately reverse approved input order; actual seed chronology wins.
    monkeypatch.setattr(source_actions,"cached_source_action_projection",lambda unused:list(reversed(projected)))
    chat["source_raw"]=source_record.story_text(record)
    return row,structure.prepare_source_visual_actions(chat,row)


def test_stale_picture_cannot_enter_inline_actual_script():
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.review import build_review_prompts,numbered_dialogue
    row,chat=visual_fixture_data();chat=structure.prepare_source_visual_actions(chat,row)
    chat["dialogue"][0]["line"]="正文已变化，旧画面不能充当证据。"
    _,user=build_review_prompts("失效画面",chat)
    assert "实际成稿（画面行非配音" not in user
    assert "对白：\n"+numbered_dialogue(chat) in user and "【已绑定画面，非配音；" not in user


def _reaction_pruning_fixture():
    rows=[{"speaker":"昭昭" if i%2==0 else "灿灿","line":"这是原本已有的完整对白内容，请先把话听清楚。"} for i in range(13)]
    rows[11]["speaker"]="妈妈"
    plan=[{"line":i,"speaker":row["speaker"],"role":"reaction" if i==11 else "content",
           "source_seed_ids":[] if i==11 else [i]} for i,row in enumerate(rows,1)]
    chat={"dialogue":rows,"gold_source_line_plan":plan,"gold_source_grounded":True,"source_raw":"原始固定来源。"}
    issue={"lines":[11],"kind":"接不上","desc":"无来源的新断言。","source_audit_failed":True,
           "evidence":[{"line":11,"quote":rows[10]["line"]}]}
    return chat,issue


def test_pruned_reaction_must_pass_full_acceptance_again(monkeypatch):
    from app.services.gold_story.gold_chat import finalize,source_structure
    chat,issue=_reaction_pruning_fixture();audits=[];prepared=[]
    def accept(candidate,row,*,sid):
        audits.append(len(candidate["dialogue"]))
        if len(audits)==1:raise finalize.GoldChatSemanticBlocked("无来源的新断言。",issues=[issue])
        assert len(candidate["dialogue"])==12
        return candidate
    monkeypatch.setattr(finalize,"run_gold_chat_final_acceptance",accept)
    monkeypatch.setattr(source_structure,"prepare_source_structure_review",lambda candidate,row:prepared.append(len(candidate["dialogue"])) or candidate)
    def no_text_rewrite(*args,**kwargs):raise AssertionError("unnecessary text repair")
    result,score=finalize.run_gold_chat_final_acceptance_with_semantic_repair(
        chat,{},sid="test",st_final="G",banned=[],mom_max=0,source_type="field",
        attach_score=lambda candidate,row:candidate,gate_score=lambda candidate:80,
        normalize_chat=lambda candidate:candidate,fix_llm=no_text_rewrite,
        validate_chat=lambda candidate:None,dialogue_seed=[],max_repairs=0)
    assert len(result["dialogue"])==12 and score==80
    assert audits==[13,12] and prepared==[12]


def test_final_review_keeps_public_split_separate_from_private_ownership():
    from app.services.daily_story.review import build_review_prompts
    _, chat = visual_fixture_data()
    chat['source_role_mapping'] = '双孩对白来源映射：昭昭→S1，灿灿→S1。实际身体、责任与物权保持。'
    system, _ = build_review_prompts('亲情', chat)
    assert '原有公开评价、对家长的关切或要求、普通知识答案可分给另一孩子' in system
    assert '原当事人认错、另一孩承接已有的保工作要求' in system
    assert '私有经历' in system and '不能借拆台词换身体' in system
    assert '不能拿计划里正确的演员覆盖成稿中的错绑' in system


@pytest.mark.parametrize('shorten', ['lines', 'chars'])
def test_source_reaction_pruning_cannot_drop_below_original_character_floor(shorten):
    from app.services.gold_story.gold_chat.finalize import _drop_rejected_source_reaction
    chat, issue = _reaction_pruning_fixture()
    if shorten == 'lines':
        chat['dialogue'].pop();chat['gold_source_line_plan'].pop()
    else:
        for row in chat['dialogue']:row['line'] = '原有对白。'
        issue['evidence'][0]['quote'] = chat['dialogue'][10]['line']
    expected = [slot['source_seed_ids'] for slot in chat['gold_source_line_plan'] if slot['role'] == 'content']
    result = _drop_rejected_source_reaction(chat, [issue])
    if shorten == 'chars':
        assert result is None
        return
    assert result is not None
    assert [slot['source_seed_ids'] for slot in result['gold_source_line_plan']] == expected
    assert {row['speaker'] for row in result['dialogue']} == {row['speaker'] for row in chat['dialogue']}


@pytest.mark.parametrize("story_type", ["F", "G"])
def test_scoring_keeps_canonical_mapping_and_bound_review_instead_of_stale_contract_note(monkeypatch, story_type):
    from app.services.gold_story.gold_chat.source_structure import prepare_source_structure_review, verified_source_role_mapping
    from app.services.gold_story.gold_chat.convert import _attach_gold_chat_structure_score
    from app.services.gold_story.gold_chat import source_actions, expand
    record, chat, result = fixture_data()
    record["source"]["facts"][0]["kind"] = "spoken"
    record["record_hash"] = source_record._content_hash(record)
    chat.update(story_type=story_type, source_link_review=True,
                gold_source_line_plan=[{"line": no, "speaker": row["speaker"], "role": "content", "source_seed_ids": [no], "beat": no}
                                       for no, row in enumerate(chat["dialogue"], 1)])
    contract = {"story_type": story_type, "source_grounded": True, "remap_note": "旧的非规范演员说明",
                "source_role_ledger": source_record.compile_ledger(record),
                "source_role_cast": {"S1": "妈妈", "S2": "昭昭", "S3": "灿灿"}, "mom_lines_max": 1,
                "beat_chain": [{"speaker": row["speaker"], "intent": row["line"], "min_turns": 1} for row in chat["dialogue"]]}
    row = {"title": "原片", "structure_type": story_type,
           "payload": {"audit": {"pass": True}, "source_fact_record": record, "scene_contract": contract}}
    calls = []
    monkeypatch.setattr(source_actions, "ensure_source_action_projection", lambda *_: None)
    monkeypatch.setattr(source_actions, "cached_source_action_projection", lambda *_: [])
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    def respond(*args, **kwargs):
        calls.append(1)
        return copy.deepcopy(result)
    monkeypatch.setattr(llm, "_chat_json", respond)
    monkeypatch.setattr(expand, "_chat_json", lambda *a, **k: pytest.fail("valid canonical proof must avoid another F/G template review"))
    reviewed = prepare_source_structure_review(chat, row)
    assert source_structure_evidence(reviewed) and len(calls) == 1
    scored = _attach_gold_chat_structure_score(reviewed, row)
    assert scored["source_role_mapping"] == verified_source_role_mapping(row)
    assert source_structure_evidence(scored) is not None
    assert len(calls) == 1


def one_line_moment_fixture():
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat, _ = fixture_data()
    record["source"]["facts"] = [
        {"actor_ids": ["S2"], "text": "S2放下杯子。", "kind": "observed", "required": True, "evidence_time_sec": 1},
        {"actor_ids": ["S2"], "text": "S2叫S3过来。", "kind": "spoken", "required": True, "evidence_time_sec": 2},
        {"actor_ids": ["S3"], "text": "S3放书走来。", "kind": "observed", "required": True, "evidence_time_sec": 3},
        {"actor_ids": ["S2", "S3"], "text": "两人共同拿起点心。", "kind": "observed", "required": True, "evidence_time_sec": 4},
    ]
    record["source"]["closing_fact_indices"] = [4]
    record["record_hash"] = source_record._content_hash(record)
    chat.update(scene_title="一次呼唤", setting="两人在桌边", dialogue=[{"speaker": "昭昭", "line": "姐姐过来。"}],
                gold_source_line_plan=[{"line": 1, "speaker": "昭昭", "role": "content", "source_seed_ids": [1]}])
    items = [{"line": 1, "source_fact": no, "text": fact["text"], "actors": ["昭昭"] if no < 3 else ["灿灿"],
              "timing": timing} for no, (fact, timing) in enumerate(zip(record["source"]["facts"], ["before", "during", "after", "after"]), 1)]
    evidence = {"version": structure.VISUAL_VERSION, "source_record_hash": record["record_hash"], "items": items}
    evidence["binding"] = structure._visual_action_binding(chat, evidence)
    chat["gold_source_visual_actions"] = evidence
    return record, chat


def moment_result(facts):
    return {"progression_complete": True, "closing_complete": True,
            "progression_evidence": [{"line": 1, "channel": "visual", "source_fact": fact} for fact in facts],
            "closing_evidence": [{"line": 1, "channel": "visual", "source_fact": 4}],
            "reason": "按实际画面时序核对，仍需独立语义判断"}


def test_existing_negative_one_line_review_is_not_silently_approved_or_replaced(monkeypatch):
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat = one_line_moment_fixture()
    negative = {"progression_complete": False, "closing_complete": False, "progression_evidence": [], "closing_evidence": [],
                "reason": "保留既有独立否决", "version": structure.VERSION, "source_record_hash": record["record_hash"],
                "content_hash": structure._fingerprint(chat, record["record_hash"])}
    chat["gold_source_structure_review"] = negative
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: pytest.fail("existing false must remain until explicit re-review"))
    assert structure.ensure_source_structure_review(chat, record) == chat
    assert not structure.has_complete_source_structure(chat)
