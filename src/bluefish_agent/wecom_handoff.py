"""Standalone A -> B -> A handoff demo. No desktop, LLM, DSH or directory dependency."""
from dataclasses import dataclass
from pathlib import Path
from contextlib import contextmanager
from http.cookies import SimpleCookie
from urllib.parse import urlencode,urlsplit,parse_qs
import argparse,hashlib,html,ipaddress,json,os,re,secrets,sqlite3,threading,time,urllib.request
from wsgiref.simple_server import make_server,WSGIRequestHandler

class Denied(ValueError):pass
class Conflict(ValueError):pass
class ProviderError(Exception):pass
def digest(value):return hashlib.sha256(value.encode()).hexdigest()
def escaped(value):return html.escape(str(value),quote=True)

@dataclass
class Config:
    corp:str
    agent:str
    secret:str
    user_a:str
    user_b:str
    base_url:str
    simulate:bool=False
    def __post_init__(self):
        u=urlsplit(self.base_url)
        if u.username or u.password or u.query or u.fragment or u.path not in ('','/') or not u.hostname:raise ValueError('访问地址须为站点根地址')
        if self.simulate:
            if u.scheme!='http' or u.hostname not in ('127.0.0.1','localhost'):raise ValueError('模拟模式仅允许本机地址')
        elif u.scheme!='https' or not self.corp or not self.agent.isdigit() or not self.secret:raise ValueError('真实模式需要企业、应用配置和HTTPS访问地址')
        if not self.user_a or not self.user_b or self.user_a==self.user_b or any(not re.fullmatch(r'[\w.@-]{1,128}',v) for v in (self.user_a,self.user_b)):raise ValueError('须配置两个不同的成员账号')
        self.base_url=self.base_url.rstrip('/')

class WeCom:
    def __init__(self,config):self.config=config;self.token='';self.expiry=0;self.lock=threading.Lock()
    def request(self,path,query,body=None):
        url='https://qyapi.weixin.qq.com/cgi-bin/'+path+'?'+urlencode(query)
        req=urllib.request.Request(url,data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=15) as response:raw=response.read(1024*1024+1)
            if len(raw)>1024*1024:raise ProviderError('接口响应过大')
            value=json.loads(raw)
        except ProviderError:raise
        except Exception:raise ProviderError('接口连接失败，发送结果可能未知') from None
        if not isinstance(value,dict) or 'errcode' not in value:raise ProviderError('企业微信接口回执不完整')
        if value['errcode']!=0:
            message='企业微信错误码 '+str(value['errcode'])
            if value['errcode']==60020:
                message+='：调用来源不在应用的企业可信IP范围'
                match=re.search(r'from\s+ip\s*:\s*([0-9a-fA-F:.]+)',str(value.get('errmsg','')),re.I)
                if match:
                    try:message+='；接口识别的出口IP：'+str(ipaddress.ip_address(match[1]))
                    except ValueError:pass
            raise ProviderError(message)
        return value
    def access_token(self):
        with self.lock:
            if time.time()<self.expiry:return self.token
            v=self.request('gettoken',{'corpid':self.config.corp,'corpsecret':self.config.secret})
            if not v.get('access_token'):raise ProviderError('未取得访问凭据')
            self.token=v['access_token'];self.expiry=time.time()+max(0,int(v.get('expires_in',0))-120);return self.token
    def identity(self,code):
        v=self.request('auth/getuserinfo',{'access_token':self.access_token(),'code':code})
        if not v.get('UserId'):raise Denied('仅允许已配置的企业内部成员')
        return v['UserId']
    def check_application(self):
        value=self.request('agent/get',{'access_token':self.access_token(),'agentid':self.config.agent})
        if str(value.get('agentid',''))!=self.config.agent:raise ProviderError('应用身份回执不匹配')
        return {'application_access_verified':True}
    def send(self,user,task_id,kind):
        title='收到一项协作任务' if kind=='task' else '协作任务已有回复'
        v=self.request('message/send',{'access_token':self.access_token()},{'touser':user,'msgtype':'textcard','agentid':int(self.config.agent),'textcard':{'title':title,'description':'点击查看任务详情与回复。','url':self.config.base_url+'/tasks/'+task_id,'btntxt':'查看任务'}})
        if v.get('invaliduser') or v.get('invalidparty') or v.get('invalidtag'):raise ProviderError('接收人无效或不在应用可见范围')
        return {'msgid':str(v.get('msgid','')),'simulated':False}
    def send_test_text(self,user):
        if user not in (self.config.user_a,self.config.user_b):raise Denied('仅能给已配置测试成员发信')
        v=self.request('message/send',{'access_token':self.access_token()},{'touser':user,'msgtype':'text','agentid':int(self.config.agent),'text':{'content':'【肥鱼应用连接测试】这是一条测试通知，无需执行任何工作。收到后请告知测试发起人。'}})
        if v.get('invaliduser') or v.get('invalidparty') or v.get('invalidtag'):raise ProviderError('接收人无效或不在应用可见范围')
        return {'msgid':str(v.get('msgid','')),'simulated':False}

class SimulatedWeCom:
    def identity(self,code):raise Denied('模拟模式不接受真实授权码')
    def send(self,user,task_id,kind):return {'msgid':'simulated-'+secrets.token_hex(8),'simulated':True}

class Handoff:
    def __init__(self,path,config,provider=None):
        self.config=config;self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True);self.provider=provider or (SimulatedWeCom() if config.simulate else WeCom(config))
        with self.db() as db:db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS handoff_tasks(task_id TEXT PRIMARY KEY,corp TEXT,issuer TEXT,recipient TEXT,content TEXT,state TEXT,reply TEXT,created REAL,replied REAL,task_notice TEXT,result_notice TEXT,task_error TEXT,result_error TEXT,task_receipt TEXT,result_receipt TEXT);
        CREATE TABLE IF NOT EXISTS web_sessions(token_hash TEXT PRIMARY KEY,corp TEXT,member TEXT,csrf TEXT,expires REAL);
        CREATE TABLE IF NOT EXISTS oauth_states(state_hash TEXT PRIMARY KEY,browser_hash TEXT,target TEXT,expires REAL);
        ''')
    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=10);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()
    def member(self,user):
        if user not in (self.config.user_a,self.config.user_b):raise Denied('当前成员不在本次演示范围')
    def session(self,user):
        self.member(user);token=secrets.token_urlsafe(32)
        with self.db() as db:db.execute('INSERT INTO web_sessions VALUES(?,?,?,?,?)',(digest(token),self.config.corp,user,secrets.token_urlsafe(24),time.time()+8*3600))
        return token
    def authenticate(self,token):
        with self.db() as db:row=db.execute('SELECT * FROM web_sessions WHERE token_hash=? AND expires>? AND corp=?',(digest(token),time.time(),self.config.corp)).fetchone()
        if not row:raise Denied('请重新从企业微信打开应用')
        self.member(row['member']);return dict(row)
    def begin(self,target):
        if target!='/' and not re.fullmatch(r'/tasks/[a-f0-9]{32}',target):target='/'
        state=secrets.token_hex(24);browser=secrets.token_urlsafe(24)
        with self.db() as db:
            db.execute('DELETE FROM oauth_states WHERE expires<?',(time.time(),));db.execute('INSERT INTO oauth_states VALUES(?,?,?,?)',(digest(state),digest(browser),target,time.time()+300))
        return state,browser
    def finish(self,state,browser,code):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM oauth_states WHERE state_hash=?',(digest(state),)).fetchone()
            if not row or row['expires']<time.time() or not secrets.compare_digest(row['browser_hash'],digest(browser)):raise Denied('登录校验失败，请重新打开应用')
            db.execute('DELETE FROM oauth_states WHERE state_hash=?',(digest(state),))
        user=self.provider.identity(code);return self.session(user),row['target']
    def create(self,user,content,*,notify=True):
        self.member(user)
        if user!=self.config.user_a:raise Denied('首版只允许发起人创建任务')
        content=content.strip()
        if not 1<=len(content)<=2000:raise ValueError('任务内容须为1至2000字')
        identity=secrets.token_hex(16)
        with self.db() as db:db.execute('INSERT INTO handoff_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(identity,self.config.corp,user,self.config.user_b,content,'pending','',time.time(),None,'pending','not_needed','','','',''))
        if notify:self.notify(identity,'task')
        return identity
    def get(self,user,identity):
        self.member(user)
        with self.db() as db:row=db.execute('SELECT * FROM handoff_tasks WHERE task_id=? AND corp=?',(identity,self.config.corp)).fetchone()
        if not row or user not in (row['issuer'],row['recipient']):raise Denied('无权访问此任务')
        return dict(row)
    def reply(self,user,identity,text,*,notify=True):
        row=self.get(user,identity)
        if user!=row['recipient']:raise Denied('只有指定接收人可以回复')
        text=text.strip()
        if not 1<=len(text)<=2000:raise ValueError('回复须为1至2000字')
        with self.db() as db:
            changed=db.execute("UPDATE handoff_tasks SET state='replied',reply=?,replied=?,result_notice='pending' WHERE task_id=? AND corp=? AND recipient=? AND state='pending'",(text,time.time(),identity,self.config.corp,user)).rowcount
            if changed!=1:raise Conflict('任务已经回复，首版不支持追加或覆盖')
        if notify:self.notify(identity,'result')
    def notify(self,identity,kind):
        if kind not in ('task','result'):raise ValueError('未知通知')
        column=kind+'_notice';error=kind+'_error';receipt=kind+'_receipt'
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM handoff_tasks WHERE task_id=? AND corp=?',(identity,self.config.corp)).fetchone()
            if not row or row[column]!='pending':return
            db.execute('UPDATE handoff_tasks SET '+column+"='sending' WHERE task_id=?",(identity,))
        try:
            result=self.provider.send(row['recipient'] if kind=='task' else row['issuer'],identity,kind)
            state='simulated' if result.get('simulated') else 'accepted';message='';saved=json.dumps(result)
        except Exception as exc:
            state='failed';message=str(exc)[:120] if isinstance(exc,ProviderError) else '通知接口异常，结果未确认';saved=''
        with self.db() as db:db.execute('UPDATE handoff_tasks SET '+column+'=?,'+error+'=?,'+receipt+'=? WHERE task_id=?',(state,message,saved,identity))

class Web:
    def __init__(self,service):self.service=service;self.config=service.config
    def __call__(self,environ,start_response):
        def response(code,body='',headers=()):
            start_response(str(code)+' '+{200:'OK',303:'See Other',400:'Bad Request',403:'Forbidden',404:'Not Found',409:'Conflict',502:'Bad Gateway'}[code],[('Content-Type','text/html; charset=utf-8'),('Cache-Control','no-store'),('Referrer-Policy','no-referrer'),('X-Content-Type-Options','nosniff'),('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),*headers]);return [body.encode('utf-8')]
        def cookie(name,value,max_age):return ('Set-Cookie',name+'='+value+'; Path=/; HttpOnly; SameSite=Lax; Max-Age='+str(max_age)+('' if self.config.simulate else '; Secure'))
        def redirect(target,headers=()):return response(303,headers=[('Location',target),*headers])
        def fields(raw):
            parsed=parse_qs(raw,keep_blank_values=True,max_num_fields=12)
            if any(len(v)!=1 for v in parsed.values()):raise ValueError('参数重复')
            return {k:v[0] for k,v in parsed.items()}
        def page(title,body):return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>'+title+'</title><style>body{max-width:720px;margin:30px auto;padding:20px;font:16px system-ui;color:#234}textarea{width:95%;min-height:100px}article,form{padding:18px;background:#f0f7f4;margin:15px 0;border-radius:12px}button{padding:10px 20px}pre{white-space:pre-wrap;overflow-wrap:anywhere}a{color:#17694c}</style><h1>'+title+'</h1>'+('<p>本机模拟：没有发送真实企业微信消息。</p>' if self.config.simulate else '')+body+'</html>'
        try:
            path=environ.get('PATH_INFO','/');method=environ.get('REQUEST_METHOD','GET');query=fields(environ.get('QUERY_STRING',''));cookies=SimpleCookie();cookies.load(environ.get('HTTP_COOKIE',''))
            def read_cookie(name):return cookies[name].value if name in cookies else ''
            if method=='GET' and path=='/login':
                if self.config.simulate:
                    return response(200,page('模拟账号入口','<a href="/simulate?as=a">作为发起人进入</a><p><a href="/simulate?as=b">作为接收人进入</a></p>'))
                state,browser=self.service.begin(query.get('next','/'));url='https://open.weixin.qq.com/connect/oauth2/authorize?'+urlencode({'appid':self.config.corp,'redirect_uri':self.config.base_url+'/oauth/callback','response_type':'code','scope':'snsapi_base','state':state})+'#wechat_redirect'
                return redirect(url,[cookie('handoff_login',browser,300)])
            if method=='GET' and path=='/simulate' and self.config.simulate:
                member={'a':self.config.user_a,'b':self.config.user_b}.get(query.get('as',''))
                if not member:raise Denied('未知模拟身份')
                return redirect('/',[cookie('handoff_session',self.service.session(member),8*3600)])
            if method=='GET' and path=='/oauth/callback':
                if self.config.simulate:raise Denied('模拟模式不能处理真实登录')
                token,target=self.service.finish(query.get('state',''),read_cookie('handoff_login'),query.get('code',''))
                return redirect(target,[cookie('handoff_session',token,8*3600),cookie('handoff_login','',0)])
            try:session=self.service.authenticate(read_cookie('handoff_session'))
            except Denied:
                if method=='GET':return redirect('/login?'+urlencode({'next':path}))
                raise
            user=session['member'];csrf='<input type="hidden" name="csrf" value="'+session['csrf']+'">'
            if method=='POST':
                if environ.get('HTTP_ORIGIN') and environ['HTTP_ORIGIN']!=self.config.base_url:raise Denied('请求来源不匹配')
                if environ.get('CONTENT_TYPE','').split(';')[0]!='application/x-www-form-urlencoded':raise ValueError('不支持的请求格式')
                size=int(environ.get('CONTENT_LENGTH','0'))
                if not 0<size<=16000:raise ValueError('请求长度不正确')
                body=fields(environ['wsgi.input'].read(size).decode('utf-8'))
                if not secrets.compare_digest(body.get('csrf',''),session['csrf']):raise Denied('请求校验失败，请刷新页面')
                if path=='/tasks':
                    if set(body)!={'csrf','content','recipient'} or body['recipient']!=self.config.user_b:raise Denied('只能转交给指定接收人')
                    identity=self.service.create(user,body['content']);return redirect('/tasks/'+identity)
                match=re.fullmatch(r'/tasks/([a-f0-9]{32})/reply',path)
                if match:
                    if set(body)!={'csrf','reply'}:raise ValueError('不支持的回复参数')
                    self.service.reply(user,match[1],body['reply']);return redirect('/tasks/'+match[1])
            if method=='GET' and path=='/':
                body='<p>当前成员：'+escaped(user)+'</p>'
                if user==self.config.user_a:body+='<form method="post" action="/tasks">'+csrf+'<label>接收人 <select name="recipient"><option>'+escaped(self.config.user_b)+'</option></select></label><p><textarea name="content" required maxlength="2000" placeholder="周五评审能用上测试报告吗？"></textarea></p><button>提交任务</button></form>'
                with self.service.db() as db:rows=db.execute('SELECT * FROM handoff_tasks WHERE corp=? AND (issuer=? OR recipient=?) ORDER BY created DESC LIMIT 50',(self.config.corp,user,user)).fetchall()
                for row in rows:body+='<article><a href="/tasks/'+row['task_id']+'">'+escaped(row['content'][:80])+'</a><p>'+('已回复' if row['state']=='replied' else '待回复')+'</p></article>'
                return response(200,page('跨人任务转交',body))
            match=re.fullmatch(r'/tasks/([a-f0-9]{32})',path)
            if method=='GET' and match:
                row=self.service.get(user,match[1]);body='<p><a href="/">返回任务列表</a></p><p>发起人：'+escaped(row['issuer'])+' · 接收人：'+escaped(row['recipient'])+'</p><p>任务编号：'+row['task_id']+'</p><p>状态：'+('已回复' if row['state']=='replied' else '待回复')+'</p><article><pre>'+escaped(row['content'])+'</pre></article>'
                for kind,label in [('task','任务通知'),('result','结果通知')]:
                    status=row[kind+'_notice'];names={'pending':'等待发送','not_needed':'暂不需要','sending':'发送结果待核对','accepted':'接口已接受，实际收件待验证','simulated':'模拟通知，未真实发送','failed':'通知发送失败'}
                    body+='<p>'+label+'：'+names[status]+('；'+escaped(row[kind+'_error']) if row[kind+'_error'] else '')+'</p>'
                if row['state']=='replied':body+='<article><h2>回复</h2><pre>'+escaped(row['reply'])+'</pre></article>'
                elif user==row['recipient']:body+='<form method="post" action="/tasks/'+row['task_id']+'/reply">'+csrf+'<textarea name="reply" required maxlength="2000" placeholder="可以，周五上午出初稿。"></textarea><p><button>提交回复</button></p></form>'
                return response(200,page('任务详情',body))
            return response(404,page('未找到页面','请从应用首页打开。'))
        except Conflict as exc:return response(409,page('无法重复回复',escaped(exc)))
        except Denied as exc:return response(403,page('无法访问',escaped(exc)))
        except (ValueError,UnicodeError):return response(400,page('请求不正确','请检查输入后重新提交。'))
        except ProviderError as exc:return response(502,page('企业微信连接失败',escaped(exc)))
        except Exception:return response(502,page('服务暂不可用','请联系部署人员检查服务日志。'))

class QuietHandler(WSGIRequestHandler):
    def log_request(self,code='-',size='-'):self.log_message('%s %s %s',self.command,urlsplit(self.path).path,code)

def main():
    p=argparse.ArgumentParser();p.add_argument('--simulate',action='store_true');p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=8785);p.add_argument('--database',default='private-data/wecom-handoff.sqlite3');a=p.parse_args()
    if a.simulate and a.host not in ('127.0.0.1','localhost'):p.error('模拟模式不能对外提供服务')
    c=Config('simulation' if a.simulate else os.environ.get('WECOM_CORP_ID',''),'0' if a.simulate else os.environ.get('WECOM_AGENT_ID',''),'' if a.simulate else os.environ.get('WECOM_APP_SECRET',''),'demo-a' if a.simulate else os.environ.get('WECOM_USER_A',''),'demo-b' if a.simulate else os.environ.get('WECOM_USER_B',''),'http://127.0.0.1:'+str(a.port) if a.simulate else os.environ.get('WECOM_BASE_URL',''),a.simulate)
    app=Web(Handoff(a.database,c));print('本机模拟模式，未接入企业微信' if a.simulate else '企业微信真实接入模式：请从已配置的应用主页打开',flush=True)
    with make_server(a.host,a.port,app,handler_class=QuietHandler) as server:server.serve_forever()

if __name__=='__main__':main()
