"""Read-only, owner-scoped source registry. New providers have one search contract."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
import sqlite3

DEFAULT_SOURCES={'version':1,'auto_recall':True,'sources':[
    {'id':'games','name':'游戏细节','provider':'games','enabled':True,'keywords':['游戏','德州','扑克','牌局','猜数字','那局','这局','上局','那手','这手','那把','这把','打牌','出牌','下注','加注','筹码','几A几B','复盘']},
    {'id':'diary','name':'私人日记','provider':'activity','kind':'diary','enabled':True,'keywords':['日记','随笔']},
    {'id':'qzone','name':'自己的空间动态','provider':'activity','kind':'qzone','enabled':True,'keywords':['空间','说说','动态']}]}


def validate_sources(data):
    if not isinstance(data,dict) or type(data.get('auto_recall')) is not bool:raise ValueError('回忆配置须包含 auto_recall 开关')
    sources=data.get('sources')
    if not isinstance(sources,list) or len(sources)>30:raise ValueError('资料源必须是列表，最多30个')
    ids=set()
    for item in sources:
        if not isinstance(item,dict) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,39}',str(item.get('id',''))):raise ValueError('资料标识只能是小写字母、数字、下划线和短横线')
        if item['id'] in ids:raise ValueError('资料标识重复')
        ids.add(item['id'])
        if type(item.get('enabled')) is not bool or not isinstance(item.get('name'),str):raise ValueError('资料名称或开关无效')
        if not isinstance(item.get('keywords'),list) or any(not isinstance(k,str) or not 1<=len(k)<=30 for k in item['keywords']):raise ValueError('关键词应为1至30字的字符串列表')
        provider=item.get('provider')
        if provider not in ('games','activity','text'):raise ValueError('不支持的资料读取器')
        if provider=='activity' and item.get('kind') not in ('diary','qzone'):raise ValueError('不支持的活动记录')
        if provider=='text':
            path=Path(str(item.get('path','')))
            if not path.is_absolute() or path.suffix.lower() not in ('.md','.txt','.json','.jsonl','.csv'):raise ValueError('自定义资料须是明确的本机文本文件绝对路径')
            if any(w in path.name.lower() for w in ('token','secret','password','model_config','credential','cookie','密钥','密码')):raise ValueError('凭据文件不能注册为回忆资料')
    return data


class Library:
    def __init__(self,base,store):
        self.base=Path(base);self.store=store
        from .legacy_memory import Rag
        self.rag=Rag(self.base)
        self.path=self.base/'local.bluefish-memory/sources.json'

    def settings(self):
        return validate_sources(json.loads(self.path.read_text('utf-8'))) if self.path.exists() else DEFAULT_SOURCES

    def intent(self,text,previous=''):
        config=self.settings()
        if not config['auto_recall']:return []
        text=str(text).lower()
        matches=[s['id'] for s in config['sources'] if s['enabled'] and any(k.lower() in text for k in s['keywords'])]
        # Pronoun follow-ups use the previous human topic; not the bot's invented claims.
        if not matches and any(k in text for k in ('刚才怎么','怎么赢','怎么输','当时怎么','还记得吗','展开说','详细说','后来呢','你当时','复述一下')):
            matches=[s['id'] for s in config['sources'] if s['enabled'] and any(k.lower() in previous.lower() for k in s['keywords'])]
        if not matches:
            # Semantic topic routing is not tied to one recall phrase.
            import numpy as np
            vectors=[np.frombuffer(v,dtype='float32') for v in self.rag.embed([text+' '+previous[-200:], '回忆我们玩游戏时的输赢、出牌、猜数字和互相调侃', '回忆我的私人日记写了什么', '回忆QQ空间发布的动态和评论', '你上次打牌被我诈唬以后弃牌了', '回忆一起猜数字的猜测过程和结果'])]
            scores=[float(vectors[0]@v/(np.linalg.norm(vectors[0])*np.linalg.norm(v))) for v in vectors[1:]]
            scores=[max(scores[0],scores[3],scores[4]),scores[1],scores[2]]
            best=max(range(3),key=lambda i:scores[i])
            if scores[best]>.60:
                ident=['games','diary','qzone'][best]
                if any(s['id']==ident and s['enabled'] for s in config['sources']):matches=[ident]
        return matches[:2]

    def search(self,scope,source='auto',query='',session='',day='',limit=6):
        if not day:
            match=re.search(r'\d{4}-\d{2}-\d{2}',query)
            if match:day=match.group()
            else:
                relative=next((d for d in ('前天','昨天','今天') if d in query),'')
                if relative:day=(datetime.now(timezone(timedelta(hours=8))).date()-timedelta(days={'今天':0,'昨天':1,'前天':2}[relative])).isoformat()
        sources=[s for s in self.settings()['sources'] if s['enabled']]
        if source=='auto':
            ids=self.intent(query)
            sources=[s for s in sources if s['id'] in ids] if ids else sources
        else:sources=[s for s in sources if s['id']==source]
        if not sources:return {'success':False,'error':'资料源不存在或已关闭'}
        result=[]
        for item in sources[:3]:
            provider=item['provider']
            if provider=='games':records=self.games(scope,query,session,day,limit)
            elif provider=='activity':
                records=[{'day':r['day'],'status':r['status'],'text':r['body'][:1200]} for r in self.store.self_entries(scope,item['kind'],day,query if len(query)<20 else '',min(limit,3))]
            else:records=self.text(item,query,limit)
            result.append({'source':item['id'],'name':item['name'],'records':records})
        from bluefish_agent.evidence import evidence_metadata
        return evidence_metadata({'success':True,'sources':result})

    def games(self,scope,query,session,day,limit):
        if any(w in query for w in ('总共','累计','总战绩','一共','谁赢得多')):
            source=self.base/'local.bluefish-games/games.sqlite3'
            if not source.exists():return []
            game='number_guess' if '猜数字' in query else 'holdem' if any(w in query for w in ('德州','扑克')) else ''
            with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                rows=db.execute('SELECT game,stats FROM sessions WHERE scope=? AND status=?',(scope,'ended')).fetchall()
            totals={}
            for kind,raw in rows:
                if game and kind!=game:continue
                stats=json.loads(raw);target=totals.setdefault(kind,{'hands':0,'human_wins':0,'fish_wins':0,'ties':0})
                for key in target:target[key]+=int(stats.get(key,0))
            return [{'type':'exact_statistics','completed_sessions_only':True,'totals':totals}]
        return self.rag.search(scope,query,session,day,min(limit,6),2600)

    def text(self,item,query,limit):
        path=Path(item['path'])
        if not path.is_file():return [{'status':'missing','text':'已注册资料文件不存在'}]
        with path.open('rb') as file:data=file.read(1024*1024+1)
        if len(data)>1024*1024:raise ValueError('资料超过1MB，请先拆分成较小文件')
        lines=data.decode('utf-8-sig').splitlines()
        words=re.findall(r'[a-z0-9_]{2,}|[\u4e00-\u9fff]{2,}',query.lower())
        scored=sorted(enumerate(lines,1),key=lambda r:sum(w in r[1].lower() for w in words),reverse=True)
        return [{'line':n,'text':line[:500]} for n,line in scored[:min(limit,8)] if line.strip()]


def bounded_result(result,budget=2200):
    # Keep valid structured records and explicit truncation; never cut JSON mid-record.
    clean={'success':result.get('success',False),'sources':[],'note':result.get('note',''),'evidence_status':result.get('evidence_status','retrieved_candidates_not_verified_answer'),'truncated':False}
    for source in result.get('sources',[]):
        target={**source,'records':[]};clean['sources'].append(target)
        for record in source['records']:
            target['records'].append(record)
            if len(json.dumps(clean,ensure_ascii=False))>budget:
                target['records'].pop();clean['truncated']=True
                return clean
    return clean
