"""Validate and publish the existing independent reviews without re-dating them."""
import json,sys
from pathlib import Path
from collections import Counter
from gemini_sheet import freshness, check_quality
from ai_news_enhance import is_foreign_title,usable_translation
from apply_chatgpt_review import make_daily,make_comparison

def read(p): return json.loads(Path(p).read_text())
def write(p,d): Path(p).write_text(json.dumps(d,ensure_ascii=False,separators=(',',':'))+'\n')
pack=read(sys.argv[1])
batch=pack['batch_id']
stamp=pack['generated_beijing']
rows=pack['items']
b=read(sys.argv[2])
assert batch==b['batch_id']=='dad76ef6f39770fec401' and stamp==b['generated_beijing']=='2026-12-18 09:18'
assert len(rows)==len(b['items'])==len(set(r['id'] for r in rows))==3702
check_quality(b['items'],stamp,pack)
done={}
for f in sorted(Path(sys.argv[3]).rglob('*.json')):
    result=read(f)
    assert batch==result['batch']
    for o in result['items']:
        i,d,s,c,t,a,r,k=o['row']
        x=rows[i-1]
        assert 1<=i<=len(rows) and x['id']==o['id'] and d in (0,1) and 0<=s<=100 and .55<=c<=1 and k and a and r
        if is_foreign_title(x['title']): assert usable_translation(x['title'],t)
        if d and freshness(x,stamp)!='eligible': continue
        assert i not in done
        done[i]=dict(x,decision='keep' if d else 'reject',score=s,confidence=c,title_zh=t,reason_zh=r,screening_reason_zh=a,event_key=k,category_zh=x['category'],facts_to_verify=[],provider=o['provider'],model=o['model'])
assert len(done)==len(rows),len(done)
items=[done[i+1] for i in range(len(rows))]
byid={x['id']:x for x in items}
n=len(items)
meta=dict(status='active',provider='Google / Groq / NVIDIA / OpenRouter',batch_id=batch,generated_beijing=stamp,candidate_count=n,screened_count=n,scored_count=n,accepted_count=sum(x['decision']=='keep' for x in items),translated_count=sum(is_foreign_title(x['title']) for x in items),failed_count=0,failed_items=0,provenance='Independent API reviews, recovered from Actions artifacts',provider_counts=Counter(x['provider'] for x in items))
meta['rejected_count']=n-meta['accepted_count']
a=make_daily(pack,items)
a.update(version='A-API',source_mode='API',ai_editorial=meta,importance_model=dict(version='API',batch_id=batch),previous_generated_beijing='')
for group in [a['global_top'],a['supplement'],a['ai_news']]+[c['events'] for t in a['tiers'].values() for c in t.values()]:
    for e in group:
        x=byid[e['id']]
        e.pop('manual_review_provenance',None)
        e.update(importance_model=x['model'],translation_model='AI rule-pool translation' if is_foreign_title(x['title']) else 'not_required')
        e['ai_assessment'].update(proposed_score=x['score'])
        e['ai_screening']['rule_pool']='API review'
out=Path('data/ai_review/a_results.json')
write(out,dict(meta,items=items,variant='A',schema_version=1))
c=make_comparison(out,b)
assert c['matched_count']==n and c['same_batch']
print(meta, 'agreement',c['decision_agreement_rate'],'MAD',c['mean_absolute_score_delta'])
c['policy_note']='本期为历史独立审核，共用展示门槛。新统一提示词从下一批开始。'
write('data/ab_comparison.json',c)
bd=make_daily(pack,b['items'])
for file,edition in [('daily',a),('b_daily',bd)]:
    assert read('data/'+file+'.json')['generated_beijing']<=stamp
    print(file,edition['stats']['events'],edition['ai_news_count'],[i['title_zh'] for i in edition['global_top'][:3]])
    write('data/'+file+'.json',edition)
pointer=read('data/ai_review/handoff_latest.json')
assert pointer['batch_id']==batch
pointer.update(a_status='active',a_note=meta['provenance'])
write('data/ai_review/handoff_latest.json',pointer)
