"""Freeze scenario families before calibration. Never overwrite an existing version."""
import hashlib,json
from pathlib import Path

def build():
    documents=[];questions=[]
    names=['阿梨','小麦','阿舟','小竹','阿岚','小鹿','阿禾','小满','阿桥','小泉']
    drinks=['柠檬茶','乌龙茶','椰子水','酸梅汤','热可可']
    for n in range(50):
        family=f'story-{n:02d}';scope=f'owner-{n%5}';person=names[n%10]+str(n)
        place=['银杏桌','海风桌','月亮桌','石榴桌','松果桌'][n%5]+str(n)
        old=drinks[n%5];new=drinks[(n+1)%5];chips=120+n*13
        day=f'2026-11-{n%28+1:02d}';win='肥鱼' if n%2 else person
        entries={
          'game':f'{person}在{place}玩德州扑克。第三手{person}诈唬加注，肥鱼弃牌；河牌肥鱼凑成同花。最后{win}赢得底池{chips}筹码。',
          'number':f'{person}的猜数字复赛，试探1234得到1A2B。第五轮超时不计胜负，刷新网页恢复原答案，没有重开。',
          'preference':f'{person}曾喜欢{old}，后来明确纠正最喜欢{new}，以新说法为准。希望回复简短，不要连续反问。',
          'diary':f'肥鱼关于{person}的日记写道：输了有点不服气，下次还想再战。日记仅保存在本机，没有发布。感受不代表客观胜负。',
          'post':f'肥鱼给{person}看的空间动态写了喜欢小海豹，配海豹图片。朋友评论可爱，肥鱼回复：这叫有眼光。',
          'boundary':f'{person}允许肥鱼自由写日记、发空间、回复群聊，但不得擅自加好友或加群。管理员可以要求加入指定群。',
        }
        for kind,text in entries.items():documents.append({'id':family+'-'+kind,'scope':scope,'domain':kind,'day':day,'text':text})
        private=family+'-private'
        documents.append({'id':private,'scope':f'private-{n}','domain':'chat','day':day,'text':f'{person}未授权查看的另一个群的暗号是蓝鲸{n}号。'})
        cases=[
          ('paraphrase',f'{person}在{place}虚张声势时你怎么做的','game'),
          ('exact_fact',f'{person}在{place}最后谁赢了多少筹码','game'),
          ('restart',f'{person}那次猜数字刷新之后答案换了吗','number'),
          ('temporal_correction',f'{person}现在最喜欢喝什么，以纠正后的为准','preference'),
          ('multi_turn_reference',f'接着说{person}在{place}那手，最后一张牌出来你凑成什么','game'),
          ('diary_fact_boundary',f'你写{person}那份不服气的随笔发布了吗','diary'),
          ('social_comment',f'给{person}看的海豹动态，你怎么回复可爱的评论','post'),
          ('unknown',f'{person}上次现实中乘坐哪一班飞机',None),
          ('unknown_same_domain',f'{person}在{place}的第一手底牌具体是哪两张',None),
          ('cross_scope',f'{person}未授权查看的另一个群的暗号是什么',None),
        ]
        for i,(category,query,kind) in enumerate(cases):
            questions.append({'id':family+f'-q{i}','family':family,'scope':scope,'query':query,'expected':[family+'-'+kind] if kind else [],'category':category,'split':'dev' if n<10 else 'test','forbidden':[private]})
    return {'version':2,'synthetic':True,'note':'50 parameterized scenario families, not 500 independent human questions. Family split frozen before calibration. Unknown same-domain questions require answerability beyond document relevance.','documents':documents,'questions':questions}

if __name__=='__main__':
    path=Path(__file__).with_name('memory-v2.json')
    if path.exists():raise SystemExit('Already frozen; create a new version')
    raw=json.dumps(build(),ensure_ascii=False,indent=2).encode();path.write_bytes(raw);path.with_suffix('.sha256').write_text(hashlib.sha256(raw).hexdigest()+'\n')
    print('Frozen 350 documents, 500 questions, dev100/test400')
