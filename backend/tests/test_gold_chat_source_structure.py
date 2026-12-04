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

@pytest.mark.parametrize("mutation",[lambda x:x["closing_evidence"][0].update(quote="没有说过的和好"),
    lambda x:x["progression_evidence"].pop(),lambda x:x.update(closing_complete="true"),
    lambda x:x["closing_evidence"][0].update(line=999)])
def test_wrong_or_unverifiable_positive_evidence_never_credits_structure(monkeypatch,mutation):
    record,chat,result=fixture_data();mutation(result);calls=[]
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    def respond(*a,**k):calls.append(1);return copy.deepcopy(result)
    monkeypatch.setattr(llm,"_chat_json",respond)
    with pytest.raises(llm.ModelOutputError):ensure_source_structure_review(chat,record)
    assert len(calls)==2

def test_negative_semantic_review_is_retained_and_does_not_approve_structure(monkeypatch):
    record,chat,result=fixture_data();result.update(progression_complete=False,closing_complete=False,progression_evidence=[],closing_evidence=[],reason="正文缺少实际发展和收束")
    monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test");monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(result))
    value=source_structure_evidence(ensure_source_structure_review(chat,record))
    assert value and value["progression_complete"] is False and value["closing_complete"] is False

def test_legacy_or_changed_source_never_calls_new_review(monkeypatch):
    record,chat,_=fixture_data();monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:pytest.fail("unverified source must not be reviewed"))
    record["source"]["source_story"]="changed without new hash";assert ensure_source_structure_review(chat,record)==chat

def test_publication_binding_includes_semantic_structure_evidence(monkeypatch):
    from app.services.daily_story.quality import story_review_content_hash
    record,chat,result=fixture_data();monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test");monkeypatch.setattr(llm,"_chat_json",lambda *a,**k:copy.deepcopy(result))
    reviewed=ensure_source_structure_review(chat,record);before=story_review_content_hash(reviewed)
    reviewed["gold_source_structure_review"]["closing_complete"]=False
    assert story_review_content_hash(reviewed)!=before


@pytest.mark.parametrize("line",["妈妈，你跟我说实话。","这件事情我也知道呀。","这个情况我没见过呢。","我绝对不会给你的。","爸爸，这个办法挺靠谱。"])
def test_ordinary_child_conversation_is_not_an_adult_qualification(line):
    from app.services.daily_story.quality import _score_childlike_diction
    assert _score_childlike_diction([line])==(0,[])

def test_professional_register_is_still_reported():
    from app.services.daily_story.quality import _score_childlike_diction
    assert _score_childlike_diction(["主要原因在于性价比不足。"]) [0]<0


def test_source_story_never_gets_invented_m5_rules_or_reconciliation():
    from app.services.gold_story.gold_chat.patch import apply_m5_h_local_patches
    from app.services.gold_story.gold_chat.validate import collect_align_issues
    story={"gold_source_grounded":True,"source_raw":"姐姐抹胶被发现，母亲要求握手道歉并拥抱。",
        "gold_source_line_plan":[{"line":1,"source_seed_ids":[1]}],"story_type":"H",
        "dialogue":[{"speaker":"昭昭" if i%2==0 else "灿灿","line":"我不想跟姐姐握手。" if i%2==0 else "我也不想跟你握手。"} for i in range(8)]}
    story["dialogue"] += [{"speaker":"妈妈","line":"要和解就握手，再道歉抱一下。"},
        {"speaker":"昭昭","line":"对不起，姐姐，抱一下吧。"}]
    before=copy.deepcopy(story);patched,changed=apply_m5_h_local_patches(story)
    assert not changed and patched==before and story==before
    issues=collect_align_issues(story,structure_type="H",mechanism="M5")
    assert not any(x["kind"] in {"保真-M5立规","保真-M5加码","保真-H调解","对齐-类型契约"} for x in issues)
    legacy=copy.deepcopy(story);legacy.pop("gold_source_grounded")
    assert any(x["kind"]=="保真-M5立规" for x in collect_align_issues(legacy,structure_type="H",mechanism="M5"))



def test_audited_source_review_runs_early_and_scoring_reuses_same_evidence(monkeypatch):
    from app.services.gold_story.gold_chat.source_structure import prepare_source_structure_review
    record,chat,result=fixture_data();chat['gold_source_line_plan']=[{'line':i} for i in range(1,4)]
    row={'payload':{'source_fact_record':record,'audit':{'pass':True}}};calls=[]
    monkeypatch.setattr(llm,'_fact_text_model',lambda:'deepseek-test')
    def respond(*a,**k):calls.append(1);return copy.deepcopy(result)
    monkeypatch.setattr(llm,'_chat_json',respond)
    reviewed=prepare_source_structure_review(chat,row)
    assert source_structure_evidence(reviewed) and len(calls)==1
    assert prepare_source_structure_review(reviewed,row)==reviewed and len(calls)==1
    for unreviewed in [{'payload':{'source_fact_record':record,'audit':{'pass':False}}}, {'payload':{}}]:
        assert prepare_source_structure_review(chat,unreviewed)==chat and len(calls)==1


def test_bound_semantic_progression_is_not_overruled_by_numeric_spelling(monkeypatch):
    from app.services.gold_story.gold_chat.validate import collect_opening_causality_issues
    record,chat,_=fixture_data()
    chat.update(story_type='C',source_raw='妈妈向店主还价50元，店主不同意后她决定离开。',
        dialogue=[{'speaker':'妈妈','line':'老板，一百八太贵了，五十元卖不卖？'},
                  {'speaker':'爸爸','line':'五十元我真进不到货呀。'},
                  {'speaker':'妈妈','line':'那我去别家看看好了。'}])
    beats=[{'speaker':'妈妈','intent':'向店主还价50元'},{'speaker':'爸爸','intent':'表示进不到货'},
           {'speaker':'妈妈','intent':'决定离开去别家看看'}]
    chat['gold_source_line_plan']=[{'line':i,'speaker':r['speaker'],'beat':i,'role':'content','intent':b['intent'],'source_seed_ids':[i]}
                                  for i,(r,b) in enumerate(zip(chat['dialogue'],beats),1)]
    assert collect_opening_causality_issues(chat,beats)
    record['source']['source_story']=chat['source_raw'];record['record_hash']=source_record._content_hash(record)
    result={'progression_complete':True,'closing_complete':True,
            'progression_evidence':[{'line':1,'quote':'五十元卖不卖'},{'line':2,'quote':'进不到货'}],
            'closing_evidence':[{'line':3,'quote':'去别家看看'}],'reason':'还价、回应、离场构成原片实际推进'}
    monkeypatch.setattr(llm,'_fact_text_model',lambda:'deepseek-test');monkeypatch.setattr(llm,'_chat_json',lambda *a,**k:copy.deepcopy(result))
    reviewed=ensure_source_structure_review(chat,record)
    assert not collect_opening_causality_issues(reviewed,beats)
    for mode in ['changed_body','negative_review','invalid_quotes']:
        changed=copy.deepcopy(reviewed)
        if mode=='changed_body':changed['dialogue'][0]['line']='妈妈今天不想说话呢。'
        elif mode=='negative_review':changed['gold_source_structure_review']['progression_complete']=False
        else:changed['gold_source_structure_review']['progression_evidence'][0]['quote']='未说过的内容'
        assert collect_opening_causality_issues(changed,beats)



def test_candidate_review_prepares_bound_semantic_evidence_before_first_validation(monkeypatch):
    from app.services.gold_story.gold_chat import convert,status,import_story
    record,chat,result=fixture_data()
    chat['gold_source_line_plan']=[{'line':i} for i in range(1,4)]
    original=copy.deepcopy(chat)
    row={'id':1,'source_id':'BV_existing_candidate','structure_type':'H','title':'来源稿',
         'payload':{'source_fact_record':record,'audit':{'pass':True}}}
    calls=[]
    monkeypatch.setattr(status,'gold_chat_recovery',lambda r:{'revision':'same','candidate':original})
    monkeypatch.setattr(status,'record_gold_chat_failure',lambda *a,**k:None)
    monkeypatch.setattr(convert.repo_gold_story,'get_story',lambda gid:row)
    monkeypatch.setattr(llm,'_fact_text_model',lambda:'deepseek-test')
    def review(*a,**k):calls.append('semantic_structure');return copy.deepcopy(result)
    monkeypatch.setattr(llm,'_chat_json',review)
    def validate(candidate,actual_row):
        calls.append('first_validation')
        assert source_structure_evidence(candidate)
        assert candidate['dialogue']==original['dialogue']
        raise ValueError('verified_first_validation')
    monkeypatch.setattr(import_story,'validate_gold_chat_story_for_row',validate)
    with pytest.raises(ValueError,match='verified_first_validation'):
        convert.review_gold_chat_candidate(row,'same')
    assert calls==['semantic_structure','first_validation']
    assert chat==original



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


def test_unreviewed_or_changed_canonical_record_cannot_supply_visual_facts():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    row['payload']['audit']['pass']=False
    assert 'gold_source_visual_actions' not in prepare_source_visual_actions(value,row)
    row['payload']['audit']['pass']=True
    row['payload']['source_fact_record']['source']['facts'][0]['text']='事后改过的无源动作。'
    assert 'gold_source_visual_actions' not in prepare_source_visual_actions(value,row)


def test_visual_actions_bind_repeated_source_utterances_to_correct_segments():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions,source_visual_actions_for_segments
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    segments=[{'segment_index':1,'text':chat['dialogue'][0]['line']+chat['dialogue'][1]['line']},
              {'segment_index':2,'text':chat['dialogue'][2]['line']}]
    mapped=source_visual_actions_for_segments(value,segments)
    assert [(x['line'],x['segment_index']) for x in mapped]==[(1,1),(3,2)]
    segments[1]['text']='更改了对白'
    with pytest.raises(ValueError,match='不一致'):source_visual_actions_for_segments(value,segments)
    value['dialogue'][0]['line']='改过的台词'
    with pytest.raises(ValueError,match='失效'):source_visual_actions_for_segments(value,segments)


def test_visual_instructions_are_part_of_review_content_hash():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions
    from app.services.daily_story.quality import story_review_content_hash
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    assert story_review_content_hash(value)!=story_review_content_hash(chat)
    before=story_review_content_hash(value)
    value['gold_source_visual_actions']['items'][0]['actors']=['灿灿']
    assert story_review_content_hash(value)!=before


def test_source_semantic_review_receives_visual_facts_and_keeps_same_body(monkeypatch):
    from app.services.gold_story.gold_chat.source_structure import prepare_source_structure_review
    row,chat=visual_fixture_data();before=copy.deepcopy(chat)
    def review(system,user,**kwargs):
        import json
        value=json.loads(user)
        assert [x['source_fact'] for x in value['candidate']['source_visual_actions']]==[1,3]
        assert value['candidate']['dialogue']==chat['dialogue']
        assert '不是配音' in system
        return {'progression_complete':True,'closing_complete':True,
                'progression_evidence':[{'line':1,'quote':'别再生气'},{'line':2,'quote':'说对不起'}],
                'closing_evidence':[{'line':3,'quote':'好不好'}],'reason':'结合指定行画面和对白核验原片推进收束'}
    monkeypatch.setattr(llm,'_chat_json',review);monkeypatch.setattr(llm,'_fact_text_model',lambda:'deepseek-test')
    result=prepare_source_structure_review(chat,row)
    assert source_structure_evidence(result) and chat==before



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



def test_visual_source_repair_gets_exact_actions_without_prior_review_verdicts(monkeypatch):
    import json
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    value.update(quality={'pass':True},gold_source_structure_review={'progression_complete':True},
                 gold_f_source_structure={'pass':True},gold_g_source_structure={'pass':True})
    def respond(system,user,**kwargs):
        data=json.loads(user)
        assert all(key not in data['story'] for key in ['quality','gold_source_structure_review','gold_f_source_structure','gold_g_source_structure','gold_source_visual_actions'])
        assert [x['source_fact'] for x in data['visual_actions']]==[1,3]
        assert '动作由画面落实' in system
        return {'fixes':[{'no':1,'line':'妈妈，鞋底现在有点黏呀。'}]}
    monkeypatch.setattr(expand,'_chat_json',respond)
    result=expand._fix_chat_with_llm(value,'第1句别念抹胶步骤',banned_literals=[])
    assert result['dialogue'][0]['line']=='妈妈，鞋底现在有点黏呀。'
    assert result['dialogue'][1:]==chat['dialogue'][1:]



def test_pure_visual_projection_keeps_speech_and_orders_silent_events_without_writes():
    from app.services.gold_story.gold_chat.source_structure import project_source_dialogue_material,prepare_source_visual_actions,source_visual_action_evidence
    row,chat=visual_fixture_data();sc=row['payload']['scene_contract']
    sc['beat_chain']=[{'speaker':'昭昭','source_refs':[1]},{'speaker':'妈妈','source_refs':[2]},
                      {'speaker':'昭昭','source_refs':[3]},{'speaker':'妈妈','source_refs':[3]}]
    seed=[{'speaker':'昭昭','intent':'抹胶','material_kind':'action','source_refs':[1]},
          {'speaker':'妈妈','intent':'要求道歉','material_kind':'speech','source_refs':[2]},
          {'speaker':'昭昭','intent':'道歉','material_kind':'speech','source_refs':[3]},
          {'speaker':'妈妈','intent':'拥抱','material_kind':'action','source_refs':[3]}]
    row['payload']['dialogue_seed']=copy.deepcopy(seed);before=copy.deepcopy(row)
    projected=project_source_dialogue_material(row)
    assert row==before and projected['payload']['source_fact_record']==row['payload']['source_fact_record']
    assert projected['payload']['dialogue_seed']==[seed[1],seed[2]]
    assert projected['payload']['scene_contract']['source_visual_material_units']==[seed[0],seed[3]]
    assert project_source_dialogue_material(projected)==projected
    chat['dialogue']=[{'speaker':'妈妈','line':'那就先跟我说对不起呀。'},{'speaker':'昭昭','line':'妈妈对不起，我知道错了。'}]
    chat['gold_source_line_plan']=[{'line':i,'beat':i,'speaker':r['speaker'],'role':'content','source_seed_ids':[i]}
                                  for i,r in enumerate(chat['dialogue'],1)]
    proof=source_visual_action_evidence(prepare_source_visual_actions(chat,projected))
    assert proof and [(x['source_fact'],x['line'],x['timing']) for x in proof['items']]==[(1,1,'before'),(3,2,'after')]



def test_reaction_repair_receives_only_past_dialogue_and_available_visual_actions(monkeypatch):
    import json
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions
    row,chat=visual_fixture_data();value=prepare_source_visual_actions(chat,row)
    value['gold_source_line_plan'][1]['role']='reaction'
    value=prepare_source_visual_actions(value,row)
    def respond(system,user,**kwargs):
        data=json.loads(user);task=data['edit_tasks'][0]
        assert task['no']==2 and [item['no'] for item in task['heard_dialogue']]==[1]
        assert [item['source_fact'] for item in task['available_visual_actions']]==[1]
        assert '彻底撤掉' in system and '尚未发生' in system
        return {'fixes':[{'no':2,'line':'那就先跟妈妈说对不起呀。'}]}
    monkeypatch.setattr(expand,'_chat_json',respond)
    fixed=expand._fix_chat_with_llm(value,'第[2]句抢说后续事件',banned_literals=[])
    assert fixed['dialogue'][2]==value['dialogue'][2]



def test_visual_actions_can_follow_exact_seed_refs_when_legacy_event_refs_missing():
    from app.services.gold_story.gold_chat.source_structure import prepare_source_visual_actions,source_visual_action_evidence
    row,chat=visual_fixture_data()
    row['payload']['dialogue_seed']=[{'speaker':line['speaker'],'source_refs':[i]} for i,line in enumerate(chat['dialogue'],1)]
    for beat in row['payload']['scene_contract']['beat_chain']:beat.pop('source_refs',None)
    before=copy.deepcopy(row)
    proof=source_visual_action_evidence(prepare_source_visual_actions(chat,row))
    assert proof and [(item['line'],item['source_fact']) for item in proof['items']]==[(1,1),(3,3)]
    assert row==before
    row['payload']['dialogue_seed'][0]['source_refs']=[True]
    proof=source_visual_action_evidence(prepare_source_visual_actions(chat,row))
    assert proof and [item['source_fact'] for item in proof['items']]==[3]



def test_final_review_prompt_actually_includes_cast_mapping_for_source_plan():
    from app.services.daily_story.review import build_review_prompts
    _,chat=visual_fixture_data()
    chat['source_role_mapping']='S1由昭昭饰演；S2是原片爷爷，由爸爸演员饰演，亲属权限不变。'
    _,user=build_review_prompts('亲情',chat)
    assert chat['source_role_mapping'] in user
    assert 'speaker是实际演员标签' in user
    assert '实际台词称谓、事件主人和物权归属' in user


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


@pytest.mark.parametrize("mode",["legacy","no_plan","wrong_speaker","missing_row","changed_body","changed_source","changed_cast","negative_progression","negative_closing","bad_quote"])
def test_original_structure_scope_rejects_stale_negative_or_unbound_candidates(monkeypatch,mode):
    from app.services.gold_story.gold_chat.source_structure import has_complete_source_structure
    from app.services.daily_story.story_types.g.validate import append_g_body_errors
    chat=complete_g_source_fixture(monkeypatch)
    if mode=="legacy":chat.pop("gold_source_grounded")
    elif mode=="no_plan":chat.pop("gold_source_line_plan")
    elif mode=="wrong_speaker":chat["gold_source_line_plan"][0]["speaker"]="妈妈"
    elif mode=="missing_row":chat["gold_source_line_plan"].pop()
    elif mode=="changed_body":chat["dialogue"][0]["line"]="我今天不想去你家玩呀。"
    elif mode=="changed_source":chat["source_raw"]="其他原片"
    elif mode=="changed_cast":chat["source_role_mapping"]="其他关系"
    elif mode=="negative_progression":chat["gold_source_structure_review"]["progression_complete"]=False
    elif mode=="negative_closing":chat["gold_source_structure_review"]["closing_complete"]=False
    else:chat["gold_source_structure_review"]["closing_evidence"][0]["quote"]="未说过的结局"
    assert not has_complete_source_structure(chat)
    errors=[];append_g_body_errors(chat,errors);assert errors


@pytest.mark.parametrize("story_type", ["F", "G", "H"])
def test_bound_original_closing_is_not_penalized_for_missing_creative_collapse(monkeypatch, story_type):
    from app.services.daily_story.quality import attach_daily_story_quality
    chat=complete_g_source_fixture(monkeypatch, story_type=story_type)
    attach_daily_story_quality(chat,theme="原片",finalize=True,skip_relevancy=True)
    assert "无破功软收" not in chat["quality"]["structure_cons"]
    chat["gold_source_structure_review"]["closing_complete"]=False
    attach_daily_story_quality(chat,theme="原片",finalize=True,skip_relevancy=True)
    assert "无破功软收" in chat["quality"]["structure_cons"]


def test_source_cast_identity_rule_reaches_system_prompt_without_exempting_actual_errors():
    from app.services.daily_story.review import build_review_prompts
    story={"gold_source_grounded":True,"source_raw":"孩子与视频另一端的爷爷通话。",
           "source_role_mapping":"S2视频另一端的爷爷由爸爸演员饰演。",
           "gold_source_line_plan":[{"line":1,"speaker":"爸爸"}],
           "dialogue":[{"speaker":"爸爸","line":"爷爷给你做好吃的，来爷爷家住吧。"}]}
    system,user=build_review_prompts("原片",story)
    assert story["source_role_mapping"] in system
    assert "不能据speaker=爸爸推断" in system
    assert "物权、因果或私有经历" in system
    assert "已排除的疑点不得放入issues" in system
    story.pop("gold_source_grounded")
    system,_=build_review_prompts("创作",story)
    assert "【本篇来源演员与角色身份的适用规则】" not in system


def test_verified_source_visual_context_also_reaches_system_premise_rules(monkeypatch):
    from app.services.daily_story import review
    from app.services.gold_story.gold_chat import source_structure
    story={"dialogue":[{"speaker":"灿灿","line":"我这边怎么走都不动呢？"}]}
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:{"items":[
        {"line":1,"timing":"during","source_fact":"source-fact-1","text":"两孩分向行走，转轮停滞。","actors":["昭昭","灿灿"]}]})
    system,user=review.build_review_prompts("原片",story)
    assert "本篇实际成稿的画面与对白依据" in system
    assert "during动作可与该行对白同时成立" in system
    assert "after动作不能当作该行对白" in system
    assert "不能证明未列出的动作" in system
    assert "台词未标情绪或语气，不能据此认定角色平静、不哭或没有害怕" in system
    assert "只有对白明确否认画面状态、颠倒时序或破坏事实前提" in system
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:None)
    system,_=review.build_review_prompts("普通创作",story)
    assert "本篇实际成稿的画面与对白依据" not in system


def test_complete_original_f_keeps_source_audit_without_forcing_creative_stage_template(monkeypatch):
    from app.services.daily_story.review import _validate_source_audit, build_review_prompts
    chat=complete_g_source_fixture(monkeypatch, story_type="F")
    assert _validate_source_audit({},chat)=="source_audit 须按来源计划逐行给出判定，不能缺项"
    _,user=build_review_prompts("原片",chat)
    assert "【F来源结构独立终审】" not in user
    assert "【规范原片改编的结构标准】" in user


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


def test_source_dialogue_alias_note_is_derived_only_from_verified_current_record(monkeypatch):
    from app.services.gold_story.gold_chat import source_structure as structure
    record={"version":source_record.VERSION,"model":"qwen3.8-omni-flash","input_video_sha256":"a"*64,"event_window":None,
        "source":{"has_complete_event":True,"confidence":.9,"critical_uncertainties":[],"reason":"完整问答","source_story":"父亲问孩子为何吃饭不学习，孩子说刚下课。",
            "actors":[{"id":"S1","kind":"child","label":"孩子"},{"id":"S2","kind":"adult_other","label":"父亲"}],
            "facts":[{"actor_ids":["S2","S1"],"text":"父亲问孩子为何吃饭不学习。","kind":"spoken","required":True,"evidence_time_sec":0},
                     {"actor_ids":["S1"],"text":"孩子说刚下课。","kind":"spoken","required":True,"evidence_time_sec":1}],"closing_fact_indices":[2]}}
    record["record_hash"]=source_record._content_hash(record)
    ledger=source_record.compile_ledger(record)
    row={"payload":{"source_fact_record":record,"audit":{"pass":True},"scene_contract":{
        "source_role_ledger":ledger,"source_role_cast":{"S1":"昭昭","S2":"爸爸"}}}}
    chat={"gold_source_grounded":True,"source_raw":record["source"]["source_story"],"source_role_mapping":"旧主绑定标签",
          "gold_source_line_plan":[{"line":1,"speaker":"灿灿","role":"content","source_seed_ids":[1]}],
          "dialogue":[{"speaker":"灿灿","line":"我刚下课，现在先吃晚饭。"}]}
    monkeypatch.setattr(structure,"ensure_source_structure_review",lambda candidate,record:candidate)
    before=copy.deepcopy(row)
    mapping=structure.verified_source_role_mapping(row)
    assert mapping and "昭昭→S1" in mapping and "灿灿→S1" in mapping
    assert row==before
    result=structure.prepare_source_structure_review(chat,row)
    assert result["source_role_mapping"]==mapping
    assert "昭昭→S1" in result["source_role_mapping"] and "灿灿→S1" in result["source_role_mapping"]
    assert chat["source_role_mapping"]=="旧主绑定标签"
    row["payload"]["scene_contract"]["source_role_ledger"]["source_hash"]="stale"
    assert structure.verified_source_role_mapping(row) is None
    assert structure.prepare_source_structure_review(chat,row)["source_role_mapping"]=="旧主绑定标签"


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


@pytest.mark.parametrize("mutation",["stale_body","missing_plan","negative_progression","negative_closing"])
def test_f_without_current_complete_source_proof_retains_existing_formula_checks(monkeypatch,mutation):
    from app.services.daily_story.story_types.f.validate import append_f_body_errors
    from app.services.daily_story.review import _validate_source_audit,build_review_prompts
    chat=complete_g_source_fixture(monkeypatch,story_type="F")
    if mutation=="stale_body":chat["dialogue"][0]["line"]="另一句话。"
    elif mutation=="missing_plan":chat.pop("gold_source_line_plan")
    elif mutation=="negative_progression":chat["gold_source_structure_review"]["progression_complete"]=False
    else:chat["gold_source_structure_review"]["closing_complete"]=False
    errors=[];append_f_body_errors(chat,errors);assert errors
    assert _validate_source_audit({},chat)
    _,prompt=build_review_prompts("原片",chat)
    assert "【F来源结构独立终审】" in prompt


@pytest.mark.parametrize("verified", [True, False])
def test_perbeat_fill_receives_verified_mapping_before_any_generation(monkeypatch, verified):
    from app.services.gold_story.gold_chat import expand, source_structure as structure
    contract={"source_grounded":True,"remap_note":"legacy mapping","characters":["昭昭","灿灿","爸爸"]}
    beats=[{"speaker":"昭昭","intent":"回应原片内容"}]
    plan=[{"line":i,"beat":1,"speaker":"昭昭" if i%2 else "灿灿",
           "intent":"回应原片内容","role":"content","source_seed_ids":[i],"source_plan":True}
          for i in range(1,13)]
    slots=[{"speaker":row["speaker"],"beat_id":1,"intent":row["intent"],"source_plan":True} for row in plan]
    mapping="双孩对白来源映射：昭昭→S1，灿灿→S1。" if verified else None
    row={"payload":{"story_raw":"同一儿童的真实问答"}}
    before=copy.deepcopy(contract)
    monkeypatch.setattr(expand,"_perbeat_legacy",lambda:False)
    monkeypatch.setattr(expand,"_build_line_plan",lambda **kwargs:copy.deepcopy(plan))
    monkeypatch.setattr(expand,"_line_plan_slots",lambda *args,**kwargs:copy.deepcopy(slots))
    monkeypatch.setattr(structure,"verified_source_role_mapping",lambda source: mapping)
    monkeypatch.setattr(structure,"source_visual_actions_for_plan",lambda *args:None)
    class FillReached(Exception): pass
    def capture(*args,**kwargs):
        assert kwargs["scene_contract"]["remap_note"]==(mapping or "legacy mapping")
        assert contract==before
        raise FillReached
    monkeypatch.setattr(expand,"_perbeat_fill_slots",capture)
    with pytest.raises(FillReached):
        expand._generate_perbeat_candidate(scene_contract=contract,beat_chain=beats,row=row)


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


@pytest.mark.parametrize("corruption",["duplicate","wrong_actor","missing_action","missing_speech","model_self_declared"])
def test_voice_visual_coverage_cannot_drop_duplicate_or_reassign_original_material(corruption):
    from app.services.gold_story.gold_chat import expand
    sc,beats,seed,plan,visual,declared=voice_visual_skeleton_fixture()
    if corruption=="duplicate":visual.append(copy.deepcopy(visual[0]))
    elif corruption=="wrong_actor":visual[0]["speaker"]="灿灿"
    elif corruption=="missing_action":visual.pop()
    elif corruption=="missing_speech":plan.pop(3);declared["5"]=[]
    data={"lines":plan,"beat_sources":declared,"visual_units":visual}
    _,errors=expand._validate_source_line_plan(data,scene_contract=sc,beat_chain=beats,seed=seed,visual_units=None if corruption=="model_self_declared" else visual,validate_intents=False)
    assert errors


def test_source_material_does_not_mutate_seed_contract_or_beats_and_never_adds_all_visual_speech():
    from app.services.gold_story.gold_chat import expand
    from app.services.gold_story.gold_chat.repair import GoldChatContractError
    sc,beats,seed,_,_,_=voice_visual_skeleton_fixture();before=copy.deepcopy((sc,beats,seed))
    expand._source_material_skeleton(sc,beats,seed,visual_seed_ids={1,14})
    assert (sc,beats,seed)==before
    with pytest.raises(GoldChatContractError,match="只有画面动作"):
        expand._source_material_skeleton(sc,beats,seed,visual_seed_ids=set(range(1,15)))


def test_source_compaction_never_merges_across_a_removed_visual_event():
    from app.services.gold_story.gold_chat import expand
    sc={"characters":["妈妈","昭昭","灿灿"],"story_type":"N","mom_lines_max":1,"parent_lines_max":1}
    plan=[{"beat":1,"speaker":"妈妈","intent":"回答第一个问题","addressee":"昭昭","role":"content","source_seed_ids":[1]},
          {"beat":1,"speaker":"昭昭","intent":"问第二个问题","role":"reaction","source_seed_ids":[]},
          {"beat":1,"speaker":"妈妈","intent":"回答第二个问题","addressee":"昭昭","role":"content","source_seed_ids":[3]}]
    plan += [{"beat":i,"speaker":sp,"intent":"原有后续回答","role":"content","source_seed_ids":[i+2]}
             for i,sp in enumerate(["昭昭","灿灿","昭昭"],2)]
    compact=expand._compact_source_skeleton(plan,sc)
    assert len(compact)==len(plan)-2 and compact[0]["source_seed_ids"]==[1,3]
    assert expand._compact_source_skeleton(plan,sc,visual_seed_ids={2})==plan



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


@pytest.mark.parametrize("line",["你们俩别蹦了，告诉妈妈，到底为什么吵起来？","你告诉我，刚才是谁先拿的？","先告诉爸爸发生了什么。","告诉我们你现在想怎么办。"])
def test_parent_request_for_information_is_not_lecturing(line):
    from app.services.gold_story.scene import parent_line_looks_preachy
    assert parent_line_looks_preachy(line) is False


@pytest.mark.parametrize("line",["我告诉你，以后不能这样。","告诉我，你应该怎么做才对？","你记住，不要再犯了。","让我来教你应该怎么做。"])
def test_parent_request_exception_does_not_hide_other_instruction_markers(line):
    from app.services.gold_story.scene import parent_line_looks_preachy
    assert parent_line_looks_preachy(line) is True



def shared_source_speech_fixture():
    speakers=["昭昭","昭昭"]+["灿灿" if i%2==0 else "昭昭" for i in range(11)]
    beats=[{"speaker":sp,"intent":f"第{i}个原有发言含义","material_kind":"speech","source_refs":[max(1,i-1)],"addressee":""}
           for i,sp in enumerate(speakers,1)]
    seed=[{"speaker":beats[0]["speaker"],"intent":"先念九十一分，随即改成十六分","material_kind":"speech","source_refs":[1],"source_origin":"source"}]
    seed += [{**beat,"source_origin":"source"} for beat in beats[2:]]
    sc={"characters":["昭昭","灿灿"],"story_type":"N","mom_lines_max":0,"parent_lines_max":0,"source_grounded":True}
    return sc,beats,seed


def test_one_source_unit_can_fulfil_adjacent_same_owner_same_fact_speech_without_reindexing(monkeypatch):
    from app.services.gold_story.gold_chat import expand
    sc,beats,seed=shared_source_speech_fixture();before=copy.deepcopy((sc,beats,seed));calls=[]
    def respond(system,user,**kwargs):
        calls.append(user)
        return {"lines":[]}
    monkeypatch.setattr(expand,"_chat_json",respond)
    plan=expand._build_source_line_plan(scene_contract=sc,beat_chain=beats,seed=seed,story_raw="原文先误读，随即纠正，后续原有问答均保留。",temperature=0,allow_shared_source_beats=True)
    assert len(plan)==12 and len(calls)==1
    assert plan[0]["beat"]==1 and plan[0]["covered_beats"]==[1,2]
    assert plan[0]["source_seed_ids"]==[1] and "十六" in plan[0]["intent"]
    assert plan[1]["beat"]==3 and plan[-1]["beat"]==13
    assert [row["source_seed_ids"] for row in plan]==[[i] for i in range(1,13)]
    assert (sc,beats,seed)==before


@pytest.mark.parametrize("mutation",["speaker","addressee","fact","action","witness","semantic_point"])
def test_shared_source_speech_cannot_cross_actor_target_fact_action_or_explicit_contract(mutation):
    from app.services.gold_story.gold_chat import expand
    _,beats,_=shared_source_speech_fixture();pair=copy.deepcopy(beats[:2])
    if mutation=="speaker":pair[1]["speaker"]="灿灿"
    elif mutation=="addressee":pair[1]["addressee"]="妈妈"
    elif mutation=="fact":pair[1]["source_refs"]=[2]
    elif mutation=="action":pair[1]["material_kind"]="action"
    elif mutation=="witness":pair[1]["witness_only"]=True
    elif mutation=="semantic_point":pair[1]["required_semantic_points"]=["原有独立条件"]
    grouped,ids=expand._shared_source_speech_groups(pair,enabled=True)
    assert len(grouped)==2 and ids=={1:[1],2:[2]}
    assert expand._validate_shared_beat_groups(pair,{1:[1,2]})


def test_model_cannot_claim_shared_beat_coverage_without_program_verified_group():
    from app.services.gold_story.gold_chat import expand
    sc,beats,seed=shared_source_speech_fixture()
    plan=[{"beat":1 if i==1 else i+1,"speaker":unit["speaker"],"intent":unit["intent"],"role":"content","source_seed_ids":[i],"source_plan":True}
          for i,unit in enumerate(seed,1)]
    plan[0]["covered_beats"]=[1,2]
    declared={str(i):[ref for row in plan if row["beat"]==i for ref in row["source_seed_ids"]] for i in range(1,14)}
    _,errors=expand._validate_source_line_plan({"lines":plan,"beat_sources":declared},scene_contract=sc,beat_chain=beats,seed=seed,validate_intents=False)
    assert any("第2拍" in error for error in errors)


def test_shared_speech_groups_are_disabled_by_default():
    from app.services.gold_story.gold_chat import expand
    _,beats,_=shared_source_speech_fixture();grouped,ids=expand._shared_source_speech_groups(beats)
    assert grouped==beats and all(len(value)==1 for value in ids.values())



def test_length_followup_keeps_previous_semantic_edit_and_uses_current_context(monkeypatch):
    import json
    from app.services.gold_story.gold_chat import expand
    story={"source_raw":"固定来源事实","dialogue":[{"speaker":"昭昭" if i%2 else "灿灿","line":"原"*17+"。"} for i in range(1,13)],
        "gold_source_line_plan":[{"line":i,"speaker":"昭昭" if i%2 else "灿灿","role":"content","source_seed_ids":[i]} for i in range(1,13)]}
    before=copy.deepcopy(story);short="改"*7+"。";calls=[]
    def respond(system,user,**kwargs):
        request=json.loads(user);calls.append(request)
        if len(calls)==1:return {"fixes":[{"no":1,"line":short}]}
        assert request["story"]["dialogue"][0]["line"]==short
        assert request["character_budget"]["current_chars"]==206
        assert any(item["line"]==short for task in request["edit_tasks"] for item in task["heard_dialogue"] if item["no"]==1)
        return {"fixes":[{"no":2,"line":"补"*23+"。"},{"no":3,"line":"充"*21+"。"}]}
    monkeypatch.setattr(expand,"_chat_json",respond)
    result=expand._fix_chat_with_llm(story,"第1句指代错了，须明确原对象",banned_literals=[])
    assert result["dialogue"][0]["line"]==short
    assert sum(len(row["line"]) for row in result["dialogue"])==216
    assert story==before and len(calls)==2
    assert [row["speaker"] for row in result["dialogue"]]==[row["speaker"] for row in before["dialogue"]]


def test_failed_incremental_repair_retains_diagnostic_draft_without_binding_it_to_fresh_source(monkeypatch):
    from app.services.gold_story.gold_chat import expand
    story={"source_raw":"固定来源事实","dialogue":[{"speaker":"昭昭" if i%2 else "灿灿","line":"原"*15+"。"} for i in range(1,13)],
        "gold_source_line_plan":[{"line":i,"speaker":"昭昭" if i%2 else "灿灿","role":"content","source_seed_ids":[i]} for i in range(1,13)]}
    before=copy.deepcopy(story);responses=iter([{"fixes":[{"no":1,"line":"甲"*18+"。"}]},{"fixes":[{"no":2,"line":"乙"*18+"。"}]}])
    monkeypatch.setattr(expand,"_chat_json",lambda *a,**k:next(responses))
    with pytest.raises(ValueError) as caught:expand._fix_chat_with_llm(story,"正文总字数须≥216，当前192",banned_literals=[])
    partial=caught.value.partial_candidate
    assert partial["dialogue"][0]["line"]=="甲"*18+"。" and partial["dialogue"][1]["line"]=="乙"*18+"。"
    assert not hasattr(caught.value,"candidate") and story==before



def test_empty_followup_response_keeps_prior_working_draft_as_unbound_diagnostic(monkeypatch):
    from app.services.gold_story.gold_chat import expand
    story={"source_raw":"固定来源事实","dialogue":[{"speaker":"昭昭" if i%2 else "灿灿","line":"原"*17+"。"} for i in range(1,13)],
        "gold_source_line_plan":[{"line":i,"speaker":"昭昭" if i%2 else "灿灿","role":"content","source_seed_ids":[i]} for i in range(1,13)]}
    short="改"*7+"。";responses=iter([{"fixes":[{"no":1,"line":short}]},{"fixes":[]}])
    monkeypatch.setattr(expand,"_chat_json",lambda *a,**k:next(responses))
    with pytest.raises(ValueError,match="非空 fixes") as caught:expand._fix_chat_with_llm(story,"第1句指代须改正",banned_literals=[])
    assert caught.value.partial_candidate["dialogue"][0]["line"]==short
    assert story["dialogue"][0]["line"]=="原"*17+"。" and not hasattr(caught.value,"candidate")



@pytest.mark.parametrize("line",[
    "昭昭，你到底对妈妈说了什么，让她无脸见人？",
    "你跟爸爸说了什么，他怎么这么高兴？",
    "你向妈妈说过这件事吗？",
    "你给爸爸说了什么呀？",
    "你对着妈妈说了什么？",
])
def test_parent_recipient_does_not_become_reported_speech(line):
    from app.services.gold_story.scene import collect_voice_errors
    assert collect_voice_errors([{"speaker":"爸爸","line":line}])==[]


@pytest.mark.parametrize("line",[
    "妈妈说了，这件事明天再办。",
    "爸爸说过，饭前要洗手。",
    "妈妈告诉我，东西就在柜子里。",
    "这是一位妈妈的经验分享。",
])
def test_actual_parent_report_and_exposition_are_still_detected(line):
    from app.services.gold_story.scene import collect_voice_errors
    assert any("像转述/论述" in error for error in collect_voice_errors([{"speaker":"昭昭","line":line}]))



@pytest.mark.parametrize("line",[
    "昭昭，你看妈妈的脸，是不是绷得紧紧的？",
    "姐姐，你别学妈妈皱眉，我有点怕。",
    "你别皱眉，你先听我说。",
])
@pytest.mark.parametrize("source_plan",[True,False])
def test_spoken_source_reaction_uses_dialogue_check_not_stage_word_membership(line,source_plan):
    from app.services.gold_story.gold_chat import expand
    speakers=["昭昭","灿灿","昭昭"]
    beats=[{"speaker":sp,"intent":f"第{i}个原有发言"} for i,sp in enumerate(speakers,1)]
    plan=[{"beat":i,"speaker":sp,"intent":line if i==2 else beat["intent"],
           "from_beat":i!=2,"source_plan":source_plan}
          for i,(sp,beat) in enumerate(zip(speakers,beats),1)]
    sc={"story_type":"N","characters":speakers,"mom_lines_max":0,"parent_lines_max":0}
    errors=expand._validate_line_plan(plan,scene_contract=sc,beat_chain=beats,target_lines=3)
    assert any("intent 写了动作/神态" in error for error in errors) is (not source_plan)


def test_actual_narration_in_source_reaction_still_fails_before_filling():
    from app.services.gold_story.gold_chat import expand
    speakers=["昭昭","灿灿","昭昭"]
    beats=[{"speaker":sp,"intent":f"第{i}个原有发言"} for i,sp in enumerate(speakers,1)]
    plan=[{"beat":i,"speaker":sp,"intent":"叹气，转头看着妈妈" if i==2 else beat["intent"],
           "from_beat":i!=2,"source_plan":True}
          for i,(sp,beat) in enumerate(zip(speakers,beats),1)]
    sc={"story_type":"N","characters":speakers,"mom_lines_max":0,"parent_lines_max":0}
    errors=expand._validate_line_plan(plan,scene_contract=sc,beat_chain=beats,target_lines=3)
    assert any("intent 写了动作/神态" in error for error in errors)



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


def test_long_same_fact_material_can_reach_spoken_filling_without_raising_parent_budget():
    from app.services.gold_story.gold_chat import expand
    plan,sc,seed=same_fact_parent_compression_fixture();before=copy.deepcopy((plan,sc,seed))
    assert expand._compact_source_skeleton(plan,sc)==plan
    compacted=expand._compact_source_skeleton(plan,sc,source_units=seed)
    assert len(compacted)==5
    parents=[row for row in compacted if row["speaker"]=="爸爸"]
    assert len(parents)==1 and parents[0]["source_seed_ids"]==[3,4]
    assert seed[2]["intent"] in parents[0]["intent"] and seed[3]["intent"] in parents[0]["intent"]
    assert len(parents[0]["intent"])>24  # Only final spoken words have the 24-character limit.
    assert [ref for row in compacted for ref in row["source_seed_ids"]]==list(range(1,7))
    assert (plan,sc,seed)==before and sc["dad_lines_max"]==1


@pytest.mark.parametrize("mutation",["different_fact","multiple_facts","action","synthetic","owner","recipient","invalid_fact"])
def test_long_source_compaction_cannot_merge_unbound_actions_or_other_fact_ownership(mutation):
    from app.services.gold_story.gold_chat import expand
    plan,sc,seed=same_fact_parent_compression_fixture()
    if mutation=="different_fact":seed[3]["source_refs"]=[8]
    elif mutation=="multiple_facts":seed[2]["source_refs"]=seed[3]["source_refs"]=[7,8]
    elif mutation=="action":seed[3]["material_kind"]="action"
    elif mutation=="synthetic":seed[3]["source_origin"]="synthetic"
    elif mutation=="owner":seed[3]["speaker"]="昭昭"
    elif mutation=="recipient":seed[3]["addressee"]="昭昭"
    else:seed[2]["source_refs"]=seed[3]["source_refs"]=[True]
    assert expand._compact_source_skeleton(plan,sc,source_units=seed)==plan


def test_long_source_compaction_cannot_cross_a_verified_visual_event():
    from app.services.gold_story.gold_chat import expand
    plan,sc,seed=same_fact_parent_compression_fixture()
    seed.insert(3,{"speaker":"爸爸","intent":"先打开袋子","material_kind":"action","source_refs":[7]})
    for row in plan:
        row["source_seed_ids"]=[no+1 if no>=4 else no for no in row["source_seed_ids"]]
    assert expand._compact_source_skeleton(plan,sc,source_units=seed,visual_seed_ids={4})==plan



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


@pytest.mark.parametrize("across_speech",[False,True])
def test_distinct_fragments_of_one_fact_keep_both_events_and_their_time(monkeypatch,across_speech):
    from app.services.gold_story.gold_chat import source_structure as structure
    row,chat=split_visual_closing_fixture(monkeypatch,across_speech=across_speech)
    proof=structure.source_visual_action_evidence(chat);assert proof
    assert [item["text"] for item in proof["items"]]==["S1收起皱眉，自己笑出声来，","低头搅动碗里的食物。"]
    assert [item["action_id"] for item in proof["items"]]==[1,2]
    assert [item["timing"] for item in proof["items"]]==(["before","after"] if across_speech else ["after","after"])
    assert all(item["line"]==3 and item["source_fact"]==3 for item in proof["items"])
    segments=[{"segment_index":1,"text":"".join(item["line"] for item in chat["dialogue"])}]
    mapped=structure.source_visual_actions_for_segments(chat,segments)
    assert [item["action_id"] for item in mapped]==[1,2] and all(item["segment_index"]==1 for item in mapped)


def test_structure_catalog_selects_the_exact_second_fragment_and_preserves_verdict(monkeypatch):
    import json
    from app.services.gold_story.gold_chat import source_structure as structure
    row,chat=split_visual_closing_fixture(monkeypatch)
    def review(system,user,**options):
        data=json.loads(user);visual=[x for x in data["evidence_catalog"] if x["channel"]=="visual"]
        assert [x["action_id"] for x in visual]==[1,2]
        return {"progression_complete":True,"closing_complete":False,
            "progression_evidence":[{"line":1},{"line":2}],
            "closing_evidence":[{"line":3,"channel":"visual","source_fact":3,"action_id":2}],
            "reason":"明确选择第二个动作片段，但完整收束仍由独立结论决定"}
    monkeypatch.setattr(llm,"_chat_json",review);monkeypatch.setattr(llm,"_fact_text_model",lambda:"deepseek-test")
    value=structure.ensure_source_structure_review(chat,row["payload"]["source_fact_record"])
    evidence=structure.source_structure_evidence(value);assert evidence and evidence["closing_complete"] is False
    assert evidence["closing_evidence"][0]["quote"]=="低头搅动碗里的食物。"


@pytest.mark.parametrize("mutation",["missing_id","boolean_id","unknown_id","wrong_quote"])
def test_fragment_reference_cannot_guess_first_action_or_quote_another_fragment(monkeypatch,mutation):
    from app.services.gold_story.gold_chat import source_structure as structure
    row,chat=split_visual_closing_fixture(monkeypatch)
    item={"line":3,"channel":"visual","source_fact":3,"action_id":2}
    if mutation=="missing_id":item.pop("action_id")
    elif mutation=="boolean_id":item["action_id"]=True
    elif mutation=="unknown_id":item["action_id"]=999
    else:item["quote"]="S1收起皱眉"
    result=structure._resolve_structure_evidence({"progression_complete":True,"closing_complete":True,
        "progression_evidence":[{"line":1},{"line":2}],"closing_evidence":[item],"reason":"检验真实片段身份"},chat)
    chat["gold_source_structure_review"]={**result,"version":structure.VERSION,
        "source_record_hash":row["payload"]["source_fact_record"]["record_hash"],
        "content_hash":structure._fingerprint(chat,row["payload"]["source_fact_record"]["record_hash"])}
    assert structure.source_structure_evidence(chat) is None


@pytest.mark.parametrize("invalid_id",[True,0,1])
def test_fragment_action_ids_must_be_positive_distinct_integers(monkeypatch,invalid_id):
    from app.services.gold_story.gold_chat import source_structure as structure
    row,chat=split_visual_closing_fixture(monkeypatch)
    evidence=chat["gold_source_visual_actions"];evidence["items"][1]["action_id"]=invalid_id
    evidence["binding"]=structure._visual_action_binding(chat,evidence)
    assert structure.source_visual_action_evidence(chat) is None


@pytest.mark.parametrize("reactions",[0,1,3])
def test_pure_action_precedes_inserted_reactions_in_its_original_source_gap(monkeypatch,reactions):
    from app.services.gold_story.gold_chat import source_actions,source_structure as structure
    row,chat=visual_fixture_data();before=copy.deepcopy(row)
    projected=[{"seed_id":2,"source_fact":1,"text":"S1给鞋底涂抹胶水。",
                "source_actor_ids":["S1"],"actors":["昭昭"],"pure_action":True}]
    monkeypatch.setattr(source_actions,"cached_source_action_projection",lambda unused:projected)
    plan=[{"line":1,"role":"content","source_seed_ids":[1]}]
    plan += [{"line":i+2,"role":"reaction","source_seed_ids":[]} for i in range(reactions)]
    plan += [{"line":reactions+2,"role":"content","source_seed_ids":[3]}]
    proof=structure.source_visual_actions_for_plan(plan,row);assert proof
    action=next(x for x in proof["items"] if x["source_fact"]==1)
    assert action["line"]==2 and action["timing"]=="before"
    assert row==before


@pytest.mark.parametrize("position",["opening","closing","crossed_speech","reversed_speech"])
def test_pure_action_gap_anchoring_preserves_original_speech_boundaries(monkeypatch,position):
    from app.services.gold_story.gold_chat import source_actions,source_structure as structure
    row,chat=visual_fixture_data()
    action={"seed_id":2,"source_fact":1,"text":"S1给鞋底涂抹胶水。",
            "source_actor_ids":["S1"],"actors":["昭昭"],"pure_action":True}
    if position=="opening":
        action["seed_id"]=1
        plan=[{"line":1,"role":"reaction","source_seed_ids":[]},{"line":2,"role":"content","source_seed_ids":[2]}]
    elif position=="closing":
        action["seed_id"]=3
        plan=[{"line":1,"role":"content","source_seed_ids":[1]},{"line":2,"role":"reaction","source_seed_ids":[]}]
    elif position=="crossed_speech":
        plan=[{"line":1,"role":"content","source_seed_ids":[1,3]}]
    else:
        plan=[{"line":1,"role":"content","source_seed_ids":[3]},{"line":2,"role":"reaction","source_seed_ids":[]},{"line":3,"role":"content","source_seed_ids":[1]}]
    monkeypatch.setattr(source_actions,"cached_source_action_projection",lambda unused:[action])
    proof=structure.source_visual_actions_for_plan(plan,row)
    if position in ["crossed_speech","reversed_speech"]:
        assert proof is None
    else:
        assert proof and len(proof["items"])==1
        item=proof["items"][0]
        assert (item["line"],item["timing"])==((1,"before") if position=="opening" else (2,"after"))



def test_visual_story_premise_rules_consistently_include_verified_current_picture():
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.review import build_review_prompts
    row,chat=visual_fixture_data();chat=structure.prepare_source_visual_actions(chat,row)
    assert structure.source_visual_action_evidence(chat)
    system,user=build_review_prompts("动作前提",chat,beat_chain=row["payload"]["scene_contract"]["beat_chain"])
    assert "13 缺前提：回应/解围依赖的触发事件在前面对白或对应时点已经成立的绑定画面中未成立" in system
    assert "须先在对白或对应时点已经成立的绑定画面中有依据" in system
    assert "须先有文本依据" not in system
    assert "触发事件在前面对白中未成立" not in system
    assert "S1给鞋底涂抹胶水" in user and "after动作不能当作该行对白已经听到或看到的前提" in system


@pytest.mark.parametrize("invalid",["missing","stale","unbound"])
def test_text_only_or_invalid_visual_evidence_keeps_existing_dialogue_premise_rules(invalid):
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.review import build_review_prompts
    row,chat=visual_fixture_data()
    if invalid=="stale":
        chat=structure.prepare_source_visual_actions(chat,row);chat["dialogue"][0]["line"]="正文已改，不能再用旧画面绑定。"
    elif invalid=="unbound":chat["gold_source_visual_actions"]={"items":[{"line":1,"text":"任意动作"}]}
    assert structure.source_visual_action_evidence(chat) is None
    system,user=build_review_prompts("动作前提",chat,beat_chain=row["payload"]["scene_contract"]["beat_chain"])
    assert "触发事件在前面对白中未成立" in system and "须先有文本依据" in system
    assert "你的唯一任务是像观众一样逐句读这段对白" in system
    assert "本篇实际成稿的画面与对白依据" not in system



def test_bound_pictures_are_interleaved_without_creating_dialogue_numbers():
    import re
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.review import build_review_prompts
    row,chat=visual_fixture_data()
    row["payload"]["scene_contract"]["beat_chain"][0]["source_visual_before_refs"]=[1]
    row["payload"]["scene_contract"]["beat_chain"][-1]["source_visual_after_refs"]=[3]
    chat=structure.prepare_source_visual_actions(chat,row)
    _,user=build_review_prompts("动作顺序",chat)
    script=user.rsplit("实际成稿（画面行非配音，编号仅指对白）：",1)[1]
    assert script.index("S1给鞋底涂抹胶水")<script.index("1. 昭昭")
    assert script.index("S1和S2实际拥抱")>script.index("3. 昭昭")
    assert "第1句之前" in script and "第3句之后" in script
    assert re.findall(r"^(\d+)\. ",script,re.M)==["1","2","3"]
    assert script.count("S1给鞋底涂抹胶水")==script.count("S1和S2实际拥抱")==1


def test_stale_picture_cannot_enter_inline_actual_script():
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.review import build_review_prompts,numbered_dialogue
    row,chat=visual_fixture_data();chat=structure.prepare_source_visual_actions(chat,row)
    chat["dialogue"][0]["line"]="正文已变化，旧画面不能充当证据。"
    _,user=build_review_prompts("失效画面",chat)
    assert "实际成稿（画面行非配音" not in user
    assert "对白：\n"+numbered_dialogue(chat) in user and "【已绑定画面，非配音；" not in user


def test_silent_seed_voice_coverage_requires_independent_bound_picture(monkeypatch):
    from app.services.gold_story.gold_chat import finalize, source_actions, source_structure
    seed=[{"speaker":"爸爸","intent":"带妈妈去做家务。","material_kind":"action","source_refs":[6]}]
    row={"payload":{"dialogue_seed":seed}}
    chat={"dialogue":[{"speaker":"昭昭","line":"妈妈，你先教我这道题吧。"}]}
    action={"seed_id":1,"source_fact":6,"text":"S4带S3离开。","actors":["爸爸"],"pure_action":True}
    monkeypatch.setattr(source_actions,"cached_source_action_projection",lambda row:[action])
    picture={"source_fact":6,"text":"S4带S3离开。","actors":["爸爸","妈妈"]}
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:{"items":[picture]})
    assert finalize._missing_seed_voice_rows(chat,row,seed)==[]
    picture["actors"]=["妈妈"]
    assert finalize._missing_seed_voice_rows(chat,row,seed)==[("爸爸","带妈妈去做家务。")]
    picture["actors"]=["爸爸"];picture["text"]="S4留在屋内。"
    assert finalize._missing_seed_voice_rows(chat,row,seed)
    picture["text"]="S4带S3离开。";action.pop("pure_action")
    assert finalize._missing_seed_voice_rows(chat,row,seed)
    action["pure_action"]=True;seed[0]["material_kind"]="speech"
    assert finalize._missing_seed_voice_rows(chat,row,seed)
    seed[0]["material_kind"]="action"
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:None)
    assert finalize._missing_seed_voice_rows(chat,row,seed)


def test_silent_seed_does_not_cover_same_actor_spoken_seed(monkeypatch):
    from app.services.gold_story.gold_chat import finalize, source_actions, source_structure
    seed=[{"speaker":"爸爸","intent":"带妈妈去做家务。","material_kind":"action"},
          {"speaker":"爸爸","intent":"我答应帮你。","material_kind":"speech"}]
    row={"payload":{"dialogue_seed":seed}}
    chat={"dialogue":[{"speaker":"昭昭","line":"妈妈，你先教我这道题吧。"}]}
    action={"seed_id":1,"source_fact":6,"text":"S4带S3离开。","actors":["爸爸"],"pure_action":True}
    monkeypatch.setattr(source_actions,"cached_source_action_projection",lambda row:[action])
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:{"items":[dict(action)]})
    assert finalize._missing_seed_voice_rows(chat,row,seed)==[("爸爸","我答应帮你。")]
    assert finalize._missing_seed_voice_rows(chat,row,seed[:1])==[("爸爸","带妈妈去做家务。")]


def _reaction_pruning_fixture():
    rows=[{"speaker":"昭昭" if i%2==0 else "灿灿","line":"这是原本已有的完整对白内容，请先把话听清楚。"} for i in range(13)]
    rows[11]["speaker"]="妈妈"
    plan=[{"line":i,"speaker":row["speaker"],"role":"reaction" if i==11 else "content",
           "source_seed_ids":[] if i==11 else [i]} for i,row in enumerate(rows,1)]
    chat={"dialogue":rows,"gold_source_line_plan":plan,"gold_source_grounded":True,"source_raw":"原始固定来源。"}
    issue={"lines":[11],"kind":"接不上","desc":"无来源的新断言。","source_audit_failed":True,
           "evidence":[{"line":11,"quote":rows[10]["line"]}]}
    return chat,issue


def test_optional_rejected_reaction_can_be_removed_without_source_loss():
    from app.services.gold_story.gold_chat.finalize import _drop_rejected_source_reaction
    chat,issue=_reaction_pruning_fixture()
    pruned=_drop_rejected_source_reaction(chat,[issue])
    assert pruned is not None and len(pruned["dialogue"])==12
    assert len(chat["dialogue"])==13
    assert [x["line"] for x in pruned["gold_source_line_plan"]]==list(range(1,13))
    assert [x["source_seed_ids"] for x in pruned["gold_source_line_plan"]]==[
        x["source_seed_ids"] for x in chat["gold_source_line_plan"] if x["role"]=="content"]
    assert pruned["gold_source_pruned_reactions"][0]["original_line"]==11


def test_optional_reaction_pruning_preserves_all_hard_boundaries(monkeypatch):
    from copy import deepcopy
    from app.services.gold_story.gold_chat import finalize,source_structure
    chat,issue=_reaction_pruning_fixture()
    for mutation in ["content","source_ref","stale_quote","unreviewed","only_second_child","not_source","break_alternation"]:
        candidate=deepcopy(chat);problem=deepcopy(issue)
        if mutation=="content":candidate["gold_source_line_plan"][10]["role"]="content"
        if mutation=="source_ref":candidate["gold_source_line_plan"][10]["source_seed_ids"]=[3]
        if mutation=="stale_quote":problem["evidence"][0]["quote"]="另一份稿子里的话。"
        if mutation=="unreviewed":problem.pop("source_audit_failed")
        if mutation=="too_few":candidate["dialogue"].pop();candidate["gold_source_line_plan"].pop()
        if mutation=="too_short":
            for row in candidate["dialogue"]:row["line"]="原有对白。"
            problem["evidence"][0]["quote"]=candidate["dialogue"][10]["line"]
        if mutation=="only_second_child":
            for i,row in enumerate(candidate["dialogue"]):row["speaker"]="灿灿" if i==10 else "昭昭"
            for slot,row in zip(candidate["gold_source_line_plan"],candidate["dialogue"]):slot["speaker"]=row["speaker"]
        if mutation=="not_source":candidate["gold_source_grounded"]=False
        if mutation=="break_alternation":
            candidate["dialogue"][11]["speaker"]="灿灿"
            candidate["gold_source_line_plan"][11]["speaker"]="灿灿"
        assert finalize._drop_rejected_source_reaction(candidate,[problem]) is None,mutation
    monkeypatch.setattr(source_structure,"source_visual_action_evidence",lambda chat:{"items":[{"line":11}]})
    assert finalize._drop_rejected_source_reaction(chat,[issue]) is None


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


def test_failed_acceptance_retains_body_after_optional_reaction_pruning(monkeypatch):
    import pytest
    from app.services.gold_story.gold_chat import finalize,source_structure
    chat,issue=_reaction_pruning_fixture();calls=[]
    def accept(candidate,row,*,sid):
        calls.append(len(candidate["dialogue"]))
        if len(calls)==1:raise finalize.GoldChatSemanticBlocked("无来源的新断言。",issues=[issue])
        raise finalize.GoldChatAcceptanceBlocked("仍有另一处真实问题。")
    monkeypatch.setattr(finalize,"run_gold_chat_final_acceptance",accept)
    monkeypatch.setattr(source_structure,"prepare_source_structure_review",lambda candidate,row:candidate)
    with pytest.raises(finalize.GoldChatAcceptanceBlocked) as caught:
        finalize.run_gold_chat_final_acceptance_with_semantic_repair(
            chat,{},sid="test",st_final="G",banned=[],mom_max=0,source_type="field",
            attach_score=lambda candidate,row:candidate,gate_score=lambda candidate:80,
            normalize_chat=lambda candidate:candidate,fix_llm=lambda *a,**kw:None,
            validate_chat=lambda candidate:None,dialogue_seed=[],max_repairs=0)
    assert calls==[13,12]
    assert len(caught.value.candidate["dialogue"])==12
    assert len(chat["dialogue"])==13


def test_reaction_pruning_uses_existing_native_source_length_floor():
    from app.services.gold_story.gold_chat.finalize import _drop_rejected_source_reaction
    from app.services.gold_story.gold_chat.validate import gold_chat_effective_min_chars
    from app.services.daily_story.prompts import dialogue_total_chars
    chat,issue=_reaction_pruning_fixture()
    for row in chat["dialogue"]:row["line"]="这是原有来源事实里的完整对白内容必须保留。"[:18]+"。"
    issue["evidence"][0]["quote"]=chat["dialogue"][10]["line"]
    pruned=_drop_rejected_source_reaction(chat,[issue])
    assert pruned is not None
    assert gold_chat_effective_min_chars(pruned["dialogue"])<=dialogue_total_chars(pruned)<240


def test_shared_source_child_dialogue_keeps_public_preferences_distinct_from_private_history():
    from app.services.gold_story.collect.llm import _SINGLE_CHILD_DIALOGUE_RULES
    assert "普通公开观察、看法和偏好" in _SINGLE_CHILD_DIALOGUE_RULES
    assert "初选与最后选择" in _SINGLE_CHILD_DIALOGUE_RULES
    assert "谁被告知、谁否认自己被告知" in _SINGLE_CHILD_DIALOGUE_RULES
    assert "第一人称认错" in _SINGLE_CHILD_DIALOGUE_RULES
    assert "同一目标演员" in _SINGLE_CHILD_DIALOGUE_RULES


def test_final_review_keeps_public_split_separate_from_private_ownership():
    from app.services.daily_story.review import build_review_prompts
    _, chat = visual_fixture_data()
    chat['source_role_mapping'] = '双孩对白来源映射：昭昭→S1，灿灿→S1。实际身体、责任与物权保持。'
    system, _ = build_review_prompts('亲情', chat)
    assert '原有公开评价、对家长的关切或要求、普通知识答案可分给另一孩子' in system
    assert '原当事人认错、另一孩承接已有的保工作要求' in system
    assert '私有经历' in system and '不能借拆台词换身体' in system
    assert '不能拿计划里正确的演员覆盖成稿中的错绑' in system


def test_source_error_answers_do_not_require_fabricated_objective_premises():
    from app.services.daily_story.review import build_review_prompts
    _, chat = visual_fixture_data()
    _, user = build_review_prompts('原片知识误答', chat)
    assert '原片确实说过，不等于发言内容客观为真' in user
    assert '不能要求额外画面证明错误答案正确' in user
    assert '取出一件不代表整个容器已空' in user
    assert '仍拿在谁手里不等于仍在容器内' in user
    assert '允许提问者自己知道答案或正展示物体' in user
    assert '原片没有的新问题仍不得添加' in user
    assert '不要求在更早行重复预告同一名词' in user
    assert '不能因此新增原片没有的物品' in user
    assert '未执行计划不能变成已执行' in user
    assert '纯舞台步骤口播仍须修改' in user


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


@pytest.mark.parametrize("facts", [[1, 2], [2, 3], [1, 3]])
def test_one_line_independent_before_during_after_events_are_valid_evidence(monkeypatch, facts):
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat = one_line_moment_fixture()
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: copy.deepcopy(moment_result(facts)))
    reviewed = structure.ensure_source_structure_review(chat, record)
    assert structure.source_structure_evidence(reviewed)
    assert structure.has_complete_source_structure(reviewed)


@pytest.mark.parametrize("selection", ["same_action", "same_phase", "call_twice", "ambiguous_action", "wrong_action_id"])
def test_one_line_duplicate_or_simultaneous_evidence_cannot_manufacture_progression(monkeypatch, selection):
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat = one_line_moment_fixture()
    result = moment_result([1, 1] if selection == "same_action" else [3, 4])
    if selection == "call_twice":
        result["progression_evidence"] = [{"line": 1, "channel": "dialogue"}, {"line": 1, "channel": "visual", "source_fact": 2}]
    elif selection in {"ambiguous_action", "wrong_action_id"}:
        items = chat["gold_source_visual_actions"]["items"]
        items.append({**items[0], "text": "另一个片段", "action_id": 2})
        items[0]["action_id"] = 1
        chat["gold_source_visual_actions"]["binding"] = structure._visual_action_binding(chat, chat["gold_source_visual_actions"])
        result = moment_result([1, 3])
        if selection == "wrong_action_id": result["progression_evidence"][0]["action_id"] = 99
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: copy.deepcopy(result))
    with pytest.raises(llm.ModelOutputError):
        structure.ensure_source_structure_review(chat, record)


def test_same_joint_event_at_two_anchors_does_not_become_two_events(monkeypatch):
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat = one_line_moment_fixture()
    item = chat["gold_source_visual_actions"]["items"][0]
    chat["gold_source_visual_actions"]["items"].append({**item, "timing": "after", "action_id": 2, "actors": ["昭昭", "灿灿"]})
    item["action_id"] = 1
    chat["gold_source_visual_actions"]["binding"] = structure._visual_action_binding(chat, chat["gold_source_visual_actions"])
    result = moment_result([])
    result["progression_evidence"] = [{"line": 1, "channel": "visual", "source_fact": 1, "action_id": no} for no in [1, 2]]
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: copy.deepcopy(result))
    with pytest.raises(llm.ModelOutputError): structure.ensure_source_structure_review(chat, record)


def test_new_background_context_is_bound_and_final_content_hash_covers_proof(monkeypatch):
    import json
    from app.services.gold_story.gold_chat import source_structure as structure
    from app.services.daily_story.quality import story_review_content_hash
    record, chat = one_line_moment_fixture()
    calls = []
    def respond(system, user, **kwargs):
        calls.append(1)
        request = json.loads(user)
        assert request["candidate"]["context"] == {"scene_title": chat["scene_title"], "setting": chat["setting"]}
        assert "不能因没有口播或只有一句对白便忽略" in system
        assert "不是动作证据" in system and "不表示实际生成了说明字幕" in system
        return moment_result([1, 3])
    monkeypatch.setattr(llm, "_fact_text_model", lambda: "deepseek-test")
    monkeypatch.setattr(llm, "_chat_json", respond)
    reviewed = structure.ensure_source_structure_review(chat, record)
    assert len(calls) == 1 and "context_hash" in reviewed["gold_source_structure_review"]
    old_hash = story_review_content_hash(reviewed)
    for field in ["scene_title", "setting"]:
        changed = copy.deepcopy(reviewed); changed[field] += "已修改"
        assert structure.source_structure_evidence(changed) is None
    changed = copy.deepcopy(reviewed); changed["gold_source_structure_review"]["context_hash"] = "0" * 64
    assert story_review_content_hash(changed) != old_hash
    assert structure.source_structure_evidence(changed) is None


def test_legacy_multi_line_proof_stays_cached_without_global_version_change(monkeypatch):
    from app.services.gold_story.gold_chat import source_structure as structure
    record, chat, result = fixture_data()
    proof = {**result, "version": "source_structure_evidence_v1", "source_record_hash": record["record_hash"],
             "content_hash": structure._fingerprint(chat, record["record_hash"])}
    chat["gold_source_structure_review"] = proof
    assert structure.VERSION == "source_structure_evidence_v1" and structure.source_structure_evidence(chat)
    monkeypatch.setattr(llm, "_chat_json", lambda *a, **k: pytest.fail("valid legacy proof must not be re-reviewed"))
    assert structure.ensure_source_structure_review(chat, record) == chat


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


@pytest.mark.parametrize("line", [
    '跟我学：“你瞅啥？”', '换一句：“老娘数到三！”',
    '跟我学：「你瞅啥？」', '跟我学："你瞅啥？"', '哈哈哈！',
])
def test_source_line_accepts_terminal_punctuation_inside_quote(line):
    from app.services.gold_story.gold_chat.expand import _perbeat_check
    assert not _perbeat_check({"source_plan": True, "speaker": "灿灿"}, line, [])


@pytest.mark.parametrize("line", ['跟我学：“你瞅啥”', '跟我学：“你瞅啥？”然后', '字' * 25 + '。'])
def test_source_line_still_rejects_missing_terminal_or_overlong(line):
    from app.services.gold_story.gold_chat.expand import _perbeat_check
    assert any('句末标点' in reason for reason in _perbeat_check(
        {"source_plan": True, "speaker": "灿灿"}, line, []))
