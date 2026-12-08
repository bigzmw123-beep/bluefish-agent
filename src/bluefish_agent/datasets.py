"""Local-only draft questions from an explicit conversation, then human-reviewed freeze."""
import hashlib,hmac,json,re,secrets,sqlite3,threading
from pathlib import Path
from contextlib import closing
from .validation import InvalidOutput

LOCK=threading.RLock()
def assign_groups(cases):
    groups=sorted({c['group'] for c in cases});dev=set(groups[:max(1,len(groups)//5)]) if len(groups)>1 else set()
    for case in cases:case['split']='dev' if case['group'] in dev else 'test'
    return cases
def write(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf-8');tmp.replace(path)

class Redactor:
    def __init__(self,key,aliases=()):
        self.key=key;self.aliases={a:(aliases[a] if isinstance(aliases,dict) else '[参与者]') for a in aliases if len(a)>=2}
    def identifier(self,value):return hmac.new(self.key,str(value).encode(),hashlib.sha256).hexdigest()[:20]
    def text(self,value):
        text=str(value)
        if self.aliases:text=re.sub('|'.join(re.escape(a) for a in sorted(self.aliases,key=len,reverse=True)),lambda m:self.aliases[m.group()],text)
        patterns=[r'(?i)\b(?:sk-|gh[pousr]_)[A-Za-z0-9_-]{12,}',r'(?i)Bearer\s+\S+',r'(?i)(?:api[_ -]?key|token|密码|验证码|密钥)\s*[:：=]\s*[^\s，。；]+',r'https?://[^\s<>"，。]+',r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',r'[A-Za-z]:[\\/][^\s，。]+',r'(?<!\d)\d{5,}(?!\d)']
        for pattern in patterns:text=re.sub(pattern,lambda m:'[已脱敏:'+self.identifier(m.group())[:6]+']',text)
        return text[:1600]

def draft(archive,scope,owner_id,bot_id,directory,limit=60):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True);target=directory/'draft.json'
    if target.exists():raise ValueError('Draft already exists; use another directory')
    key=secrets.token_bytes(32);(directory/'redaction-key').write_bytes(key)
    with closing(sqlite3.connect(Path(archive).resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row;rows=list(reversed([dict(r) for r in db.execute('SELECT seq,author,text FROM archive WHERE scope=? ORDER BY seq DESC LIMIT 10000',(scope,))]))
    participants={str(owner_id):'human',str(bot_id):'fish'};rows=[r for r in rows if r['author'].split(':',1)[0] in participants]
    aliases={str(owner_id):'人物甲',str(bot_id):'人物乙'}
    for row in rows:
        if ':' in row['author']:aliases[row['author'].split(':',1)[-1]]='人物甲' if row['author'].split(':',1)[0]==str(owner_id) else '人物乙'
    redactor=Redactor(key,aliases);cases=[]
    for index,row in enumerate(rows):
        if participants[row['author'].split(':',1)[0]]!='human' or not re.search(r'[?？]|什么|怎么|记得|回忆|之前|刚才|是不是|哪[一里个]|多少',row['text']):continue
        group=row['seq']//100;group_id=redactor.identifier(str(scope)+':'+str(group))
        history=[{'id':redactor.identifier(r['seq']),'role':participants[r['author'].split(':',1)[0]],'text':redactor.text(r['text'])} for r in rows[max(0,index-8):index] if r['seq']//100==group]
        if not history:continue
        cases.append({'id':redactor.identifier(row['seq']),'group':group_id,'split':'dev' if int(group_id[:4],16)%5==0 else 'test','question':redactor.text(row['text']),'history':history,'review':{'status':'unreviewed','privacy_reviewed':False,'answerable':None,'answer':None,'citations':[]}})
    result={'format':'bluefish-local-evaluation','version':1,'synthetic':False,'local_only':True,'automatically_redacted':True,'privacy_review_complete':False,'split_method':'HMAC-group ordering, approximately 20% dev with at least one dev group when multiple groups exist; fixed before review','note':'Automatic redaction is incomplete; do not upload before human privacy review. No model calls made. Labels are not inferred from bot replies.','cases':assign_groups(cases[-limit:])}
    write(target,result);return {'questions':len(result['cases']),'reviewed':0,'local_only':True}

def read(directory):
    path=Path(directory)/'draft.json';raw=path.read_bytes();return {'revision':hashlib.sha256(raw).hexdigest(),'dataset':json.loads(raw)}

def annotate(directory,revision,identity,review):
    with LOCK:
        snapshot=read(directory)
        if snapshot['revision']!=revision:raise ValueError('Dataset changed; refresh before saving')
        data=snapshot['dataset'];case=next((c for c in data['cases'] if c['id']==identity),None)
        if not case:raise ValueError('Unknown case')
        if set(review)!= {'privacy_reviewed','answerable','answer','citations'} or review['privacy_reviewed'] is not True or type(review['answerable']) is not bool:raise ValueError('Human privacy review and answerability label required')
        if not isinstance(review['citations'],list) or len(review['citations'])>3:raise ValueError('Invalid citations')
        if review['answerable']:
            if not isinstance(review['answer'],str) or not review['answer'].strip() or not review['citations']:raise ValueError('Answer requires a reference and quote')
            lookup={r['id']:r['text'] for r in case['history']}
            for citation in review['citations']:
                if not isinstance(citation,dict) or set(citation)!={'source_id','quote'} or not isinstance(citation['quote'],str) or not citation['quote'].strip() or citation['quote'] not in lookup.get(citation['source_id'],''):raise ValueError('Quote must exist in this case history')
        elif review['answer'] is not None or review['citations']:raise ValueError('Unanswerable labels must have no answer or citations')
        case['review']={'status':'reviewed',**review};data['privacy_review_complete']=all(c['review']['privacy_reviewed'] for c in data['cases'])
        write(Path(directory)/'draft.json',data);return read(directory)

def redact_case(directory,revision,identity,question,history):
    with LOCK:
        snapshot=read(directory)
        if snapshot['revision']!=revision:raise ValueError('Dataset changed; refresh before saving')
        data=snapshot['dataset'];case=next((c for c in data['cases'] if c['id']==identity),None)
        if not case or not isinstance(question,str) or not 1<=len(question)<=1600:raise ValueError('Invalid question')
        if not isinstance(history,list) or len(history)!=len(case['history']):raise ValueError('History entries must keep their IDs')
        for old,new in zip(case['history'],history):
            if not isinstance(new,dict) or set(new)!= {'id','role','text'} or new['id']!=old['id'] or new['role']!=old['role'] or not isinstance(new['text'],str) or not 1<=len(new['text'])<=1600:raise ValueError('Only history text can be redacted')
        case['question']=question;case['history']=history;case['review']={'status':'unreviewed','privacy_reviewed':False,'answerable':None,'answer':None,'citations':[]}
        data['privacy_review_complete']=False;write(Path(directory)/'draft.json',data);return read(directory)

def freeze(directory,name='real-v1'):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,50}',name):raise ValueError('Invalid version name')
    with LOCK:
        data=read(directory)['dataset'];cases=[c for c in data['cases'] if c['review']['status']=='reviewed' and c['review']['privacy_reviewed']]
        if len(cases)<10 or {c['split'] for c in cases}!={'dev','test'}:raise ValueError('Need at least ten reviewed questions across dev and test groups')
        target=Path(directory)/(name+'.json')
        if target.exists():raise ValueError('Frozen version already exists')
        result={**data,'cases':cases,'privacy_review_complete':True,'frozen':True,'version_name':name,'local_only':True}
        write(target,result);target.with_suffix('.sha256').write_text(hashlib.sha256(target.read_bytes()).hexdigest())
        return {'version':name,'questions':len(cases),'local_only':True}

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--directory',required=True);s=p.add_subparsers(dest='action',required=True)
    d=s.add_parser('draft');d.add_argument('--archive',required=True);d.add_argument('--scope',required=True);d.add_argument('--owner-id',required=True);d.add_argument('--bot-id',required=True);d.add_argument('--limit',type=int,default=60)
    f=s.add_parser('freeze');f.add_argument('--name',default='real-v1');s.add_parser('status');args=p.parse_args()
    if args.action=='draft':result=draft(args.archive,args.scope,args.owner_id,args.bot_id,args.directory,args.limit)
    elif args.action=='freeze':result=freeze(args.directory,args.name)
    else:
        cases=read(args.directory)['dataset']['cases'];result={'questions':len(cases),'reviewed':sum(c['review']['status']=='reviewed' for c in cases),'local_only':True}
    print(json.dumps(result))

if __name__=='__main__':main()
