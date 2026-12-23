import io,json,tempfile,time,unittest
from pathlib import Path
from urllib.parse import urlencode,urlsplit,parse_qs
from unittest.mock import patch
from bluefish_agent.wecom_handoff import Config,Handoff,Web,Denied,Conflict,WeCom,ProviderError,SimulatedWeCom,digest

class Provider:
    def __init__(self):self.calls=[];self.fail=False;self.user='a'
    def identity(self,code):return self.user
    def send(self,user,task,kind):
        self.calls.append((user,task,kind))
        if self.fail:raise ProviderError('企业微信错误码 60020')
        return {'msgid':'mock-receipt','simulated':False}

class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'tasks.sqlite3';self.c=Config('corp','1','local-test-placeholder','a','b','https://handoff.example.invalid');self.p=Provider();self.s=Handoff(self.path,self.c,self.p);self.web=Web(self.s)
    def request(self,path='/',method='GET',token='',body=None,query='',origin=None):
        raw=urlencode(body or {}).encode();result={};env={'REQUEST_METHOD':method,'PATH_INFO':path,'QUERY_STRING':query,'HTTP_COOKIE':'handoff_session='+token,'CONTENT_TYPE':'application/x-www-form-urlencoded','CONTENT_LENGTH':str(len(raw)),'wsgi.input':io.BytesIO(raw)}
        if origin:env['HTTP_ORIGIN']=origin
        def start(status,headers):result.update(status=int(status.split()[0]),headers=dict(headers),all_headers=headers)
        result['body']=b''.join(self.web(env,start)).decode();return result
    def test_two_way_handoff_and_persistence(self):
        identity=self.s.create('a','周五评审能用上测试报告吗？');self.assertEqual(self.p.calls,[('b',identity,'task')]);self.s.reply('b',identity,'可以，周五上午出初稿。');row=Handoff(self.path,self.c,self.p).get('a',identity);self.assertEqual(row['state'],'replied');self.assertEqual(row['reply'],'可以，周五上午出初稿。');self.assertEqual(self.p.calls[-1],('a',identity,'result'))
    def test_identical_content_is_two_tasks_reply_second_only(self):
        first=self.s.create('a','same');second=self.s.create('a','same');self.assertNotEqual(first,second);self.s.reply('b',second,'second');self.assertEqual(self.s.get('a',first)['state'],'pending');self.assertEqual(self.s.get('a',first)['reply'],'');self.assertEqual(self.s.get('a',second)['reply'],'second')
    def test_issuer_cannot_reply_and_unknown_member_denied(self):
        identity=self.s.create('a','request')
        with self.assertRaises(Denied):self.s.reply('a',identity,'forged')
        with self.assertRaises(Denied):self.s.get('c',identity)
        with self.assertRaises(Denied):self.s.create('b','forged')
        self.assertEqual(self.s.get('a',identity)['state'],'pending')
    def test_reply_once_no_duplicate_result_notice(self):
        identity=self.s.create('a','request');self.s.reply('b',identity,'one')
        with self.assertRaises(Conflict):self.s.reply('b',identity,'two')
        self.assertEqual(self.s.get('a',identity)['reply'],'one');self.assertEqual(len(self.p.calls),2)
    def test_task_notification_failure_preserves_task_and_is_visible(self):
        self.p.fail=True;identity=self.s.create('a','request');row=self.s.get('a',identity);self.assertEqual(row['task_notice'],'failed');self.assertEqual(row['state'],'pending');r=self.request('/tasks/'+identity,token=self.s.session('a'));self.assertIn('通知发送失败',r['body']);self.assertIn('60020',r['body'])
    def test_result_notification_failure_preserves_reply(self):
        identity=self.s.create('a','request');self.p.fail=True;self.s.reply('b',identity,'saved');row=self.s.get('a',identity);self.assertEqual(row['reply'],'saved');self.assertEqual(row['state'],'replied');self.assertEqual(row['result_notice'],'failed')
    def test_no_replay_of_sent_or_unknown_notification(self):
        identity=self.s.create('a','request');self.s.notify(identity,'task');self.assertEqual(len(self.p.calls),1)
        with self.s.db() as db:db.execute("UPDATE handoff_tasks SET task_notice='sending' WHERE task_id=?",(identity,))
        self.s.notify(identity,'task');self.assertEqual(len(self.p.calls),1)
    def test_corp_isolation(self):
        identity=self.s.create('a','request');other=Handoff(self.path,Config('other','1','test','a','b','https://other.example.invalid'),self.p)
        with self.assertRaises(Denied):other.get('a',identity)
    def test_login_state_bound_to_browser_and_single_use(self):
        state,browser=self.s.begin('/tasks/'+'a'*32)
        with self.assertRaises(Denied):self.s.finish(state,'wrong','code')
        token,target=self.s.finish(state,browser,'code');self.assertEqual(self.s.authenticate(token)['member'],'a');self.assertEqual(target,'/tasks/'+'a'*32)
        with self.assertRaises(Denied):self.s.finish(state,browser,'code')
    def test_expired_login_state_and_session_denied(self):
        state,browser=self.s.begin('/');token=self.s.session('a')
        with self.s.db() as db:db.execute('UPDATE oauth_states SET expires=0');db.execute('UPDATE web_sessions SET expires=0')
        with self.assertRaises(Denied):self.s.finish(state,browser,'code')
        with self.assertRaises(Denied):self.s.authenticate(token)
    def test_foreign_oauth_member_denied(self):
        state,browser=self.s.begin('/');self.p.user='outsider'
        with self.assertRaises(Denied):self.s.finish(state,browser,'code')
    def test_oauth_url_and_secure_session_cookie(self):
        r=self.request('/login',query=urlencode({'next':'https://evil.invalid'}));self.assertEqual(r['status'],303);u=urlsplit(r['headers']['Location']);self.assertEqual(u.hostname,'open.weixin.qq.com');params=parse_qs(u.query);self.assertEqual(params['appid'],['corp']);self.assertEqual(params['scope'],['snsapi_base']);self.assertIn('HttpOnly',r['headers']['Set-Cookie']);self.assertIn('Secure',r['headers']['Set-Cookie']);self.assertNotIn(self.c.secret,r['headers']['Location'])
    def test_real_mode_has_no_identity_switch_endpoint(self):
        r=self.request('/simulate',token=self.s.session('a'),query='as=b');self.assertEqual(r['status'],404)
    def test_unauthenticated_and_csrf_or_origin_forgery_denied(self):
        self.assertEqual(self.request('/tasks',method='POST',body={'content':'x'})['status'],403)
        token=self.s.session('a');session=self.s.authenticate(token)
        self.assertEqual(self.request('/tasks',method='POST',token=token,body={'csrf':'forged','recipient':'b','content':'x'})['status'],403)
        self.assertEqual(self.request('/tasks',method='POST',token=token,body={'csrf':session['csrf'],'recipient':'b','content':'x'},origin='https://evil.invalid')['status'],403)
    def test_form_sender_injection_and_wrong_recipient_denied(self):
        token=self.s.session('a');csrf=self.s.authenticate(token)['csrf']
        for body in ({'csrf':csrf,'issuer':'b','recipient':'b','content':'x'},{'csrf':csrf,'recipient':'c','content':'x'}):self.assertEqual(self.request('/tasks',method='POST',token=token,body=body)['status'],403)
    def test_http_create_reply_and_read_original(self):
        a=self.s.session('a');b=self.s.session('b');csrf_a=self.s.authenticate(a)['csrf'];csrf_b=self.s.authenticate(b)['csrf']
        r=self.request('/tasks',method='POST',token=a,body={'csrf':csrf_a,'recipient':'b','content':'测试'});self.assertEqual(r['status'],303);path=r['headers']['Location'];self.assertEqual(self.request(path+'/reply',method='POST',token=a,body={'csrf':csrf_a,'reply':'forged'})['status'],403)
        r=self.request(path+'/reply',method='POST',token=b,body={'csrf':csrf_b,'reply':'收到'});self.assertEqual(r['status'],303);page=self.request(path,token=a);self.assertIn('收到',page['body']);self.assertIn('已回复',page['body']);self.assertIn('实际收件待验证',page['body'])
    def test_output_escaping_and_oversized_input(self):
        identity=self.s.create('a','<script>alert(1)</script>');r=self.request('/tasks/'+identity,token=self.s.session('b'));self.assertNotIn('<script>',r['body']);self.assertIn('&lt;script&gt;',r['body'])
        with self.assertRaises(ValueError):self.s.create('a','x'*2001)
    def test_provider_invalid_recipient_is_not_success(self):
        p=WeCom(self.c)
        with patch.object(p,'access_token',return_value='fake'),patch.object(p,'request',return_value={'errcode':0,'invaliduser':'b'}):
            with self.assertRaises(ProviderError):p.send('b','a'*32,'task')
        with patch('urllib.request.urlopen',return_value=io.BytesIO(b'{}')):
            with self.assertRaises(ProviderError):p.request('message/send',{})
        with patch.object(p,'access_token',return_value='fake'),patch.object(p,'request',return_value={'errcode':0,'msgid':'probe'}) as request:
            self.assertEqual(p.send_test_text('b')['msgid'],'probe')
            payload=request.call_args.args[2];self.assertEqual(payload['touser'],'b');self.assertEqual(payload['msgtype'],'text');self.assertNotIn('url',payload)
            with self.assertRaises(Denied):p.send_test_text('outsider')
            self.assertEqual(request.call_count,1)
        raw=json.dumps({'errcode':60020,'errmsg':'not allowed, from ip:203.0.113.7, more info: https://example.invalid/?secret=PRIVATE'}).encode()
        with patch('urllib.request.urlopen',return_value=io.BytesIO(raw)):
            with self.assertRaises(ProviderError) as caught:p.request('agent/get',{})
            self.assertIn('203.0.113.7',str(caught.exception));self.assertNotIn('PRIVATE',str(caught.exception))
        with patch.object(p,'access_token',return_value='fake'),patch.object(p,'request',return_value={'errcode':0,'agentid':1}) as request:
            self.assertTrue(p.check_application()['application_access_verified']);self.assertEqual(request.call_args.args[0],'agent/get')
    def test_simulation_explicit_and_loopback_only(self):
        with self.assertRaises(ValueError):Config('simulation','0','','a','b','https://public.example.invalid',True)
        self.assertTrue(SimulatedWeCom().send('b','a'*32,'task')['simulated'])
    def test_restart_does_not_resend_notifications(self):
        identity=self.s.create('a','request');rebuilt=Handoff(self.path,self.c,self.p);rebuilt.notify(identity,'task');self.assertEqual(len(self.p.calls),1)
