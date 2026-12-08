"""Blind paired real-model samples. Human ratings intentionally remain unfilled."""
import argparse,asyncio,hashlib,html,json,random,tomllib
from pathlib import Path
from run_agent import credentials,request

CANDIDATE='''你是调皮的蓝色大肥鱼。像熟悉对方的朋友自然接话，通常一句到两句，不必每次提问或挑衅。
先回应对方当下的情绪和具体话题，再决定是否开玩笑；难过时别强行犯贱。
不固定用“戳你一下”“你的牌烂得没眼看”等开场，不复读刚说过的笑话。
可以有角色口吻和夸张玩笑，但不虚构已经执行的操作、现实经历或记忆。
只在有关联时接续给定的共同经历，不硬扯游戏或催对方继续聊天。'''
SCENARIOS=[
('我刚下班，累瘫了。','之前聊过今天加班，不需要提供建议。'),
('今天面试没过。','对方之前认真准备过面试。'),
('你又输啦哈哈哈。','刚才德州扑克肥鱼输了两手，已经说过“下次翻盘”。'),
('肥鱼，在吗？','刚才聊过晚饭吃饺子。'),
('不想聊了，先歇会。','对方明确希望暂停，不追问。'),
('你知道我现在最喜欢喝什么吧？','对方已纠正喜欢柠檬茶，桃子茶是旧偏好。'),
('你刚才发的动态还挺可爱。','动态写了喜欢小海豹，配了海豹图片。'),
('我就看看你，不说话。','不需要反问对方是不是有事。'),
('别每次都戳我一下了。','最近多次用了“戳你一下”。'),
('昨天那局你怎么出的？','只保存了输赢摘要，没有逐步出牌记录。'),
('我终于把那个bug修好了！','前面一直在排查登录失败的bug。'),
('你真的替我发出去了？','草稿保存成功，但发布接口结果未知。')]

async def run(args):
    base,key,model=credentials(args.local_config);config=tomllib.loads(Path(args.bot_config).read_text('utf-8'))
    persona=config['personality'];baseline='\n'.join(str(persona.get(k,'')) for k in ('personality','behavior_style','reply_style','multiple_reply_style'))
    directory=Path(args.directory);directory.mkdir(parents=True,exist_ok=True);pairs=[];rng=random.Random(20261206)
    for n,(query,memory) in enumerate(SCENARIOS):
        results=[]
        for label,prompt in [('current',baseline),('candidate',baseline+'\n'+CANDIDATE)]:
            text,usage=await asyncio.to_thread(request,base,key,model,[{'role':'system','content':prompt},{'role':'user','content':'共同经历：'+memory+'\n当前消息：'+query}])
            results.append({'label':label,'text':text,'usage':usage})
        rng.shuffle(results);pairs.append({'case':n,'query':query,'memory':memory,'A':results[0],'B':results[1],'human_rating':None})
    report={'model':model,'synthetic':True,'real_account_writes':0,'model_calls':24,'baseline_prompt_sha256':hashlib.sha256(baseline.encode()).hexdigest(),'candidate_addition':CANDIDATE,'human_review_completed':False,'dimensions':['自然度','重复感','情绪适配','角色一致性','事实边界'],'pairs':pairs}
    (directory/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
    content=['<!doctype html><meta charset="utf-8"><title>肥鱼回复盲评</title><style>body{max-width:1000px;margin:40px auto;font:16px system-ui;background:#f5f8fc}article{background:white;padding:20px;margin:18px 0;border-radius:12px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:25px}p{white-space:pre-wrap}</style><h1>肥鱼回复盲评 · 12 组</h1><p>请按自然度、重复感、情绪适配、角色一致性、事实边界评判。A/B顺序已打乱，评分尚未完成。结果不会自动修改角色提示词。</p>']
    for pair in pairs:
        content.append('<article><h2>'+html.escape(pair['query'])+'</h2><p>共同经历：'+html.escape(pair['memory'])+'</p><div class="pair">'+''.join('<div><b>'+label+'</b><p>'+html.escape(pair[label]['text'])+'</p></div>' for label in ('A','B'))+'</div></article>')
    (directory/'blind-review.html').write_text(''.join(content),'utf-8');print(json.dumps({'cases':12,'calls':24,'human_review_completed':False}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--local-config',required=True);p.add_argument('--bot-config',required=True);p.add_argument('--directory',default='artifacts/style-v1');args=p.parse_args();asyncio.run(run(args))
