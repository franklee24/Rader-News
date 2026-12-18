import json,os,re,time,urllib.request as u,urllib.error as err
P=os.environ['PROVIDER']
key=os.environ['KEY'].strip()
if not key:raise SystemExit('CHECK missing_key')
class Stop(u.HTTPRedirectHandler):
    def redirect_request(self,*args):return None
def request(url,data=None):
    headers={'User-Agent':'Radar-News/AI-quality','Content-Type':'application/json'}
    if P=='Google':headers['x-goog-api-key']=key
    else:headers['Authorization']='Bearer '+key
    try:
        with u.build_opener(Stop).open(u.Request(url,json.dumps(data).encode() if data else None,headers),timeout=180) as r:
            print('CHECK',r.status,{k:v for k,v in r.headers.items() if 'ratelimit' in k.lower() and v.isdigit()})
            return json.load(r)
    except err.HTTPError as ex:
        msg=ex.read().decode(errors='ignore').lower()
        print('CHECK diagnostic', [v for v in ['api_key_invalid','api key not valid','expired','leaked','1010','not supported','region','not available','invalid argument','invalid_argument','api_key_service_blocked','api_key_ip_address_blocked','api_key_http_referrer_blocked','not_found','resource_exhausted','free_tier_requests','context_length','exceeded','insufficient_quota'] if v in msg])
        print('CHECK http',ex.code,[a for a in ['quota','free_tier','invalid','insufficient','permission','token','data policy','not found','unsupported','rate limit','model','deprecated','perday','perminute','authentication','billing'] if a in msg])
        if ex.code in (502,503,504):raise TimeoutError()
        raise SystemExit(1)
    except Exception as ex:raise SystemExit('CHECK '+type(ex).__name__)
url,model={
'Google':('https://generativelanguage.googleapis.com/v1beta/openai','gemini-3.1-flash-lite'),
'Groq':('https://api.groq.com/openai/v1','openai/gpt-oss-120b'),
'NVIDIA':('https://integrate.api.nvidia.com/v1','nvidia/nemotron-3.5-super-vl-120b-a12b'),
'OpenRouter':('https://openrouter.ai/api/v1','nvidia/nemotron-3-ultra-550b-a55b:free'),
'Cloudflare':('https://api.cloudflare.com/client/v4','@cf/openai/gpt-oss-20b')}[P]
if P=='Cloudflare':
    acct=os.environ.get('ACCOUNT','').strip()
    if not acct:
        print('CHECK no_account_id_secret')
        acc=request(url+'/accounts')['result']
        if len(acc)!=1:raise SystemExit('CHECK need_account_id')
        acct=acc[0]['id']
    if not re.fullmatch('[0-9a-fA-F]{32}',acct):raise SystemExit('CHECK invalid_account_id')
    url+='/accounts/'+acct+'/ai/v1'

import hashlib,collections
from pathlib import Path
from ai_news_enhance import usable_translation,is_foreign_title
raw=Path("archive/ai_review/gemini_review_input.json").read_bytes()
pack=json.loads(raw)
items=pack["items"]
assert len(set(x['id'] for x in items))==len(items)==3812
from editorial_policy import policy,fingerprint
rules=policy(pack['meta']['reader_guidance'])
assert fingerprint(rules)=='7a4ddba5b4c104c67e525490344dd8884db7e3715d657f42a90c3848029508b1'
print("A_POLICY",fingerprint(rules))
intro=rules+"\n输入列：行号、标题、摘要、来源、发布时间、国家、分区、time_check。输出JSON二维数组，8列依次是行号、保留1淘汰0、评分、置信度、中文标题、筛选理由、评分理由、事件键。每项中文文字至少4个汉字。"
def infer(nums):
    from gemini_sheet import freshness
    q=intro+'特别注意：筛选和评分理由都须结合具体新闻事实分别给出12至45个汉字，不可只写重复。重复稿也必须打分和翻译。不得省略短标题。简洁原题也请完整自然翻译。返回每个输入编号。'+'。附加最后一列时效核验，非eligible必须拒绝。必须100%翻译标题，特别是拒绝和重复也必须完整翻译禁止英文复制，不能用拒绝原因代替标题。每项必须8列，置信度是0至1的小数，拒绝也评估拒绝判断置信度。完全照抄原始行号，禁止从1重编号。每行输出格式示例 [行号,1,78,0.88,"中文标题","筛选理由内容具体","评分理由内容具体","事件关键词"]。'+json.dumps([[i]+[items[i-1][k] for k in ('title','summary','source','published_at','country','section')]+[freshness(items[i-1],pack['generated_beijing'])] for i in nums],ensure_ascii=False,separators=(',',':'))
    if P=='Google':
        g=request('https://generativelanguage.googleapis.com/v1beta/models/'+model+':generateContent',{'contents':[{'parts':[{'text':q}]}],'generationConfig':{'maxOutputTokens':24000,'temperature':0.2,'responseMimeType':'application/json'}})
        u1=g.get('usageMetadata',{})
        s=g['candidates'][0]['content']['parts'][-1]['text']
        tokens=[u1.get('promptTokenCount'),u1.get('totalTokenCount')]
    else:
        payload=dict(model=model,messages=[dict(role='user',content=q)],max_tokens=4000 if P=='Groq' else 10000,temperature=0.2)
        if P=='Groq':
            payload.update(reasoning_effort='low',response_format={'type':'json_object'})
            payload['messages'][0]['content']='改为返回单个JSON对象，只有rows键，值是下面要求的二维数组。\n'+q
        if P=='NVIDIA':payload.update(chat_template_kwargs={'enable_thinking':False})
        g=request(url+'/chat/completions',payload)
        s=g['choices'][0]['message']['content'] or ''
        u1=g.get('usage',{})
        tokens=[u1.get('prompt_tokens'),u1.get('total_tokens'),u1.get('cost')]
    print('BUDGET',P,tokens)
    rows=json.JSONDecoder().raw_decode(s[re.search(r'\[\s*\[',s).start():])[0]
    counts=collections.Counter(int(x[0]) for x in rows if type(x)==list and x and str(x[0]).isdigit())
    print('CHECK format',len(rows),dict(collections.Counter(len(r) for r in rows if isinstance(r,list))))
    for row in rows:
        try:
            i,d,score,c,t,sr,reason,event=row
            if type(i)==str and i.isdigit():i=int(i);row[0]=i
            assert type(i)==int and i in nums and counts[i]==1 and d in [0,1]
            if d and freshness(items[i-1],pack['generated_beijing'])!='eligible':continue
            assert type(score)==int and 0<=score<=100 and type(c) in (int,float) and .55<=c<=1
            assert all(type(v)==str and len(re.findall('[一-鿿]',v))>=4 for v in (t,sr,reason))
            assert isinstance(event,str) and event.strip()
            x=items[i-1]
            if is_foreign_title(x['title']):assert usable_translation(x['title'],t)
            done[i]=dict(id=x['id'],row=row,model=model,provider=P)
        except Exception:print("invalid",str(row[0])[:6],len(row),[len(re.findall("[一-鿿]",str(v))) for v in row])
model=os.environ["MODEL"]
size=76
targets=[2983, 3355, 3356, 3357, 3358, 3364, 3383, 3407, 3413, 3420]
done={}
out=Path('results')
out.mkdir(exist_ok=True)
def save():
    (out/(P+'.json')).write_text(json.dumps(dict(batch=pack['batch_id'],items=list(done.values())),ensure_ascii=False))
save()
fail=0
for n in range(0,len(targets),size):
    nums=targets[n:n+size]
    start=time.time()
    before=len(done)
    try:
        for attempt in range(1):
            try:
                infer(nums)
                break
            except TimeoutError:
                if attempt==0:raise
                time.sleep(12*(attempt+1))
    except Exception as e:print('BAD',type(e).__name__)
    save()
    print('COVER',P,nums[0],len(done)-before,len(nums),len(done),round(time.time()-start,1))
    fail=fail+1 if before==len(done) else 0
    if fail>=2:break
    if n+size<len(targets):time.sleep(max(0,(62 if P=='Groq' else 7)-(time.time()-start)))
print('RESULT',P,len(done),len(targets))
if len(done)!=len(targets):raise SystemExit(1)
