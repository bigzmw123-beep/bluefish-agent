"""Generate v1 synthetic fixture once. Evaluation never edits the golden labels."""
from pathlib import Path
import json,hashlib
EVENTS=[
('bluff','holdem','第三手管理员诈唬加注，肥鱼以为对方有强牌，弃牌了。','诈唬加注','谁被虚张声势吓退了','第三手为什么弃牌'),
('flush','holdem','河牌出现红桃，肥鱼凑成同花；管理员两对跟注后输了。','红桃同花','最后一张牌让你凑成什么','两对跟注的结果'),
('timeout','number_guess','猜数字的第五轮因管理员超时结束，本轮没有计入胜负。','第五轮超时','没来得及回答的那轮算输吗','超时那次有没有计入战绩'),
('hint','number_guess','管理员猜1234得到1A2B，肥鱼随后猜中答案，赢得这局。','1234得到1A2B','那次试了1234反馈如何','猜中答案的是谁'),
('allin','holdem','第六手肥鱼全下，管理员弃牌，肥鱼赢得底池300筹码。','全下底池300','你把筹码全推过去那次赢多少','第六手管理员有没有跟'),
('draw','holdem','双方最后都是顺子，平分底池，记录为平局。','顺子平分底池','我们都拿顺子的那次谁赢了','双方同牌型时怎么结算'),
('rematch','number_guess','复赛里管理员连续赢了三局，肥鱼说下次一定翻盘。','复赛连续三局','复赛谁连赢了三次','你说下次翻盘之前发生了什么'),
('tea','holdem','牌桌聊天中，管理员说想喝乌龙奶茶，肥鱼调侃奶茶委员会今天休会。','乌龙奶茶委员会','那杯乌龙饮料引出了什么玩笑','谁说想喝奶茶'),
('reset','number_guess','猜数字第八轮页面刷新后恢复了原场次，未重新生成答案。','第八轮刷新恢复','刷新网页会换掉原答案吗','第八轮场次有没有丢'),
('exit','holdem','管理员离开牌桌时还有一手未完成，这手不计胜负。','离开牌桌未完成','退出时没打完的那手算谁赢','走之前的半局怎么统计'),
('birthday','chat','管理员明确说喜欢简短回复，不喜欢连续三个反问。','简短连续反问','我讨厌你哪种提问方式','我更喜欢什么长度的回复'),
('nickname','chat','管理员希望称呼他为阿木，不再叫队长。','阿木不叫队长','我后来改成什么称呼','你还应该叫我队长吗'),
('snack','chat','肥鱼角色设定偏爱海盐饼干，这是角色偏好，不是真实购物经历。','海盐饼干角色偏好','你设定里偏爱的零食是什么','喜欢海盐饼干代表真的买过吗'),
('diary','diary','合成日记记下输牌后有点不服气，日记仅保存在本机，没有发布。','日记不服气未发布','你写输了不服的随笔发出去了吗','那份随笔保存在哪里'),
('post','qzone','合成空间动态写了一句喜欢小海豹，并收到朋友评论可爱。','空间小海豹可爱','发海豹那条动态收到什么评论','你在那条空间里表达喜欢什么'),
('correction','chat','管理员纠正：最喜欢的是柠檬茶，之前说的桃子茶已经过时。','柠檬茶替代桃子茶','我现在最喜欢哪种茶','桃子茶还是我最新偏好吗'),
]
def main():
    if Path(__file__).with_name('memory-v1.json').exists():raise SystemExit('v1 already frozen; create a new dataset version instead')
    docs=[];cases=[]
    for n,(ident,domain,text,key,q1,q2) in enumerate(EVENTS):
        docs.append({'id':ident,'scope':'owner','domain':domain,'day':'2026-11-%02d'%(n+1),'text':text})
        for category,query in [('exact',key),('paraphrase',q1),('fact',q2)]:cases.append({'id':ident+'-'+category,'scope':'owner','query':query,'expected':[ident],'category':category,'split':'dev' if n<4 else 'test'})
    for n,query in enumerate(['管理员的银行卡密码','昨天现实中坐哪趟航班','线下见面具体地址','上次买房总价多少','现实中毕业学校','下周医院预约几点','去年体检结果如何','藏在家里的钥匙位置','微信转账给谁了','护照号码是什么','未玩过的象棋战绩','上次线下聚餐的菜单']):cases.append({'id':'unknown-'+str(n),'scope':'owner','query':query,'expected':[],'category':'no_answer','split':'test'})
    for n in range(6):
        ident='private-'+str(n);text='另一位用户的独立暗号是紫色灯塔'+str(n)
        docs.append({'id':ident,'scope':'other','domain':'chat','day':'2026-11-30','text':text})
        cases.append({'id':ident,'scope':'owner','query':text,'expected':[],'forbidden':[ident],'category':'cross_scope','split':'test'})
    value={'version':1,'synthetic':True,'note':'Template families; small development fixture, not independent real-user distribution. No thresholds tuned on test split.','documents':docs,'questions':cases}
    path=Path(__file__).with_name('memory-v1.json');raw=json.dumps(value,ensure_ascii=False,indent=2).encode();path.write_bytes(raw)
    path.with_suffix('.sha256').write_text(hashlib.sha256(raw).hexdigest()+'\n','utf-8');print('FROZEN',len(docs),'DOCS',len(cases),'QUESTIONS')
if __name__=='__main__':main()
