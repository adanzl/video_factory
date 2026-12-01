import copy
import pytest
from app.services.gold_story.gold_chat.source_structure import ensure_source_structure_review, source_structure_evidence
from app.services.gold_story.collect import source_record, llm

def fixture_data():
    record={"version":source_record.VERSION,"model":"qwen3.8-omni-flash","input_video_sha256":"a"*64,"event_window":None,
        "source":{"source_story":"孩子争执后母亲要求道歉拥抱，两人实际和好"}}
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
