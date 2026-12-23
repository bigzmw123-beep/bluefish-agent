"""Fixed A/B handoff through authenticated WeCom bot callbacks; SDK is optional."""
import asyncio,hashlib,json,re,secrets,threading,time
from pathlib import Path
from .wecom_handoff import Config,Handoff,Denied,Conflict,ProviderError,digest

class BotHandoff:
    def __init__(self,path,bot_id,client,log=lambda message:None):
        self.scope='bot:'+digest(bot_id)[:24];self.client=client;self.log=log;self.lock=asyncio.Lock();self.codes={}
        self.store=Handoff(path,Config(self.scope,'0','unused','unbound-a','unbound-b','https://unused.invalid'),provider=object())
        with self.store.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS bot_peers(scope TEXT,role TEXT,userid TEXT,PRIMARY KEY(scope,role),UNIQUE(scope,userid));CREATE TABLE IF NOT EXISTS bot_inbox(scope TEXT,msgid TEXT,state TEXT,PRIMARY KEY(scope,msgid));''')
    def pairing_codes(self):
        self.codes={r:(digest(code:=secrets.token_hex(8)),time.time()+600,code) for r in ('A','B') if r not in self.peers()}
        return {r:'绑定 '+r+' '+v[2] for r,v in self.codes.items()}
    def peers(self):
        with self.store.db() as db:return {r['role']:r['userid'] for r in db.execute('SELECT role,userid FROM bot_peers WHERE scope=?',(self.scope,))}
    def bind(self,user,text):
        match=re.fullmatch(r'绑定\s+([AB])\s+([a-f0-9]{16})',text)
        if not match:return False
        role=match[1];code=self.codes.get(role)
        if not code or code[1]<time.time() or not secrets.compare_digest(code[0],digest(match[2])):return False
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM bot_peers WHERE scope=? AND (role=? OR userid=?)',(self.scope,role,user)).fetchone():return False
            db.execute('INSERT INTO bot_peers VALUES(?,?,?)',(self.scope,role,user))
        self.codes.pop(role,None);self.log(role+'已通过真实单聊绑定');return True
    def service(self):
        peers=self.peers()
        if set(peers)!={'A','B'}:raise Denied('请先让A、B分别完成绑定，再提交任务。')
        return Handoff(self.store.path,Config(self.scope,'0','unused',peers['A'],peers['B'],'https://unused.invalid'),provider=object())
    async def notify(self,service,identity,kind):
        column=kind+'_notice';error=kind+'_error';receipt=kind+'_receipt'
        with service.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute('SELECT * FROM handoff_tasks WHERE task_id=? AND corp=?',(identity,self.scope)).fetchone()
            if not row or row[column]!='pending':return
            db.execute('UPDATE handoff_tasks SET '+column+"='sending' WHERE task_id=?",(identity,))
        user=row['recipient'] if kind=='task' else row['issuer']
        text=('收到A转交的任务：\n'+row['content']+'\n\n回复方式：回复 '+identity+' 你的回复' if kind=='task' else 'B已回复任务：\n'+row['reply'])+'\n\n任务编号：'+identity+'\n查看方式：查看 '+identity
        try:
            result=await self.client.send_message(user,{'msgtype':'markdown','markdown':{'content':text}})
            if not isinstance(result,dict) or result.get('errcode')!=0:raise ProviderError('缺少成功回执')
            status='accepted';reason='';saved=json.dumps({'req_id':result.get('headers',{}).get('req_id','')})
            self.log(('B任务通知' if kind=='task' else 'A结果通知')+'接口已接受，实际收到仍需本人确认')
        except Exception:
            status='failed';reason='长连接通知失败或结果未知，未自动重发';saved='';self.log(reason)
        with service.db() as db:db.execute('UPDATE handoff_tasks SET '+column+'=?,'+error+'=?,'+receipt+'=? WHERE task_id=?',(status,reason,saved,identity))
    async def command(self,user,text):
        if self.bind(user,text):return '身份绑定成功。A发送：转交给B 任务内容；B发送：回复 任务编号 回复内容。'
        peers=self.peers()
        if user not in peers.values():return None
        service=self.service()
        match=re.fullmatch(r'转交给\s*B[：:\s]+([\s\S]+)',text)
        if match:
            identity=service.create(user,match[1],notify=False);await self.notify(service,identity,'task');row=service.get(user,identity)
            return '任务已保存：'+identity+'\n'+('已请求通知B，请由B确认收件。' if row['task_notice']=='accepted' else '通知发送失败或未知，任务已保留。')
        match=re.fullmatch(r'回复\s+([a-f0-9]{32})\s+([\s\S]+)',text)
        if match:
            service.reply(user,match[1],match[2],notify=False);await self.notify(service,match[1],'result');row=service.get(user,match[1])
            return '回复已写入任务：'+match[1]+'\n'+('已请求通知A，请由A确认收件。' if row['result_notice']=='accepted' else '通知发送失败或未知，回复已保留。')
        match=re.fullmatch(r'查看\s+([a-f0-9]{32})',text)
        if match:
            row=service.get(user,match[1]);return '任务编号：'+row['task_id']+'\n状态：'+('已回复' if row['state']=='replied' else '待回复')+'\n内容：'+row['content']+'\n回复：'+(row['reply'] or '暂无')+'\n任务通知：'+row['task_notice']+'；结果通知：'+row['result_notice']
        return '测试指令：转交给B 任务内容；回复 任务编号 回复内容；查看 任务编号。'
    async def handle(self,frame):
        async with self.lock:
            body=frame.get('body',{});user=body.get('from',{}).get('userid');msgid=body.get('msgid');text=body.get('text',{}).get('content')
            if body.get('chattype')!='single' or body.get('msgtype')!='text' or not isinstance(user,str) or not user or not isinstance(msgid,str) or not msgid or not isinstance(text,str) or len(text)>2200:return
            with self.store.db() as db:
                if db.execute("INSERT OR IGNORE INTO bot_inbox VALUES(?,?,'processing')",(self.scope,msgid)).rowcount!=1:return
            try:
                try:reply=await self.command(user,text.strip())
                except (Denied,Conflict,ValueError) as exc:reply=str(exc)
                if reply:
                    result=await self.client.reply_stream(frame,secrets.token_hex(16),reply,True)
                    if not isinstance(result,dict) or result.get('errcode')!=0:raise ProviderError('回复未确认')
                with self.store.db() as db:db.execute("UPDATE bot_inbox SET state='done' WHERE scope=? AND msgid=?",(self.scope,msgid))
            except Exception:
                self.log('消息处理结果待核对；保留记录，不自动重放')
                with self.store.db() as db:db.execute("UPDATE bot_inbox SET state='uncertain' WHERE scope=? AND msgid=?",(self.scope,msgid))

class QuietSDKLogger:
    def debug(self,*args):pass
    def info(self,*args):pass
    def warn(self,*args):pass
    def error(self,*args):pass

async def run_bot(bot_id,secret,path,stop,emit):
    from aibot import WSClient,WSClientOptions
    client=WSClient(WSClientOptions(bot_id=bot_id,secret=secret,logger=QuietSDKLogger(),max_reconnect_attempts=5))
    service=BotHandoff(path,bot_id,client,lambda text:emit('log',text));authenticated=asyncio.Event()
    client.on('authenticated',lambda:(authenticated.set(),emit('log','长连接认证成功，可以开始A/B绑定。')))
    client.on('disconnected',lambda *args:emit('log','连接已断开；SDK会按上限尝试重连，不重放任务通知。'))
    client.on('reconnecting',lambda attempt:emit('log','正在重连，第'+str(attempt)+'次'))
    def error(exc):
        code=re.search(r'code[:=\s]+(-?\d+)',str(exc),re.I);emit('log','连接或协议错误'+('，错误码 '+code[1] if code else '')+'；请核对机器人凭据、权限或网络。')
    client.on('error',error);client.on('message.text',service.handle)
    emit('codes',service.pairing_codes());emit('peers',list(service.peers()))
    try:
        await client.connect()
        deadline=time.monotonic()+30
        while not authenticated.is_set():
            if stop.is_set():return
            if time.monotonic()>deadline:emit('log','30秒内未认证成功，已停止连接。');return
            await asyncio.sleep(.25)
        while not stop.is_set():await asyncio.sleep(.25)
    finally:
        client.disconnect();await asyncio.sleep(.2)

def main():
    import tkinter as tk
    from tkinter import ttk,messagebox
    import os,queue
    folder=Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))/'BlueFish/wecom-bot';folder.mkdir(parents=True,exist_ok=True)
    events=queue.Queue();stop=threading.Event();thread=None;lock_file=None
    window=tk.Tk();window.title('肥鱼 · 企业微信机器人长连接');window.geometry('800x740');box=ttk.Frame(window,padding=22);box.pack(fill='both',expand=True)
    ttk.Label(box,text='智能机器人长连接 · A/B任务转交',font=('Microsoft YaHei UI',16)).pack(anchor='w')
    ttk.Label(box,text='填写新机器人的凭据，不是自建应用的企业ID和Secret。密钥仅在内存中。\nA、B先私聊绑定，再发送转交/回复指令；只处理单聊，不读取通讯录。').pack(anchor='w',pady=10)
    entries={}
    for key,label in [('bot_id','机器人ID（Bot ID）'),('secret','长连接密钥（Secret）')]:
        ttk.Label(box,text=label).pack(anchor='w');entry=ttk.Entry(box,show='●' if key=='secret' else '');entry.pack(fill='x',pady=5);entries[key]=entry
    row=ttk.Frame(box);row.pack(fill='x',pady=12);commands=tk.Text(box,height=4,wrap='word');commands.pack(fill='x');commands.insert('end','连接后，这里显示两条10分钟有效的绑定指令。只将A的指令交给A、B的指令交给B。');commands.configure(state='disabled')
    output=tk.Text(box,height=16,wrap='word',state='disabled');output.pack(fill='both',expand=True,pady=10)
    def emit(kind,value):
        if kind=='log':
            with (folder/'runtime-events.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps({'at':time.time(),'message':value},ensure_ascii=False)+'\n')
        events.put((kind,value))
    def log(text):output.configure(state='normal');output.insert('end',text+'\n');output.see('end');output.configure(state='disabled')
    def start():
        nonlocal thread,lock_file
        if thread and thread.is_alive():return
        bot=entries['bot_id'].get().strip();secret=entries['secret'].get().strip()
        if not bot or not secret:messagebox.showinfo('填写凭据','请在本机填写机器人ID和长连接密钥。');return
        try:
            import msvcrt
            lock_file=(folder/(digest(bot)+'.lock')).open('a+b');lock_file.seek(0);lock_file.write(b'0');lock_file.flush();lock_file.seek(0);msvcrt.locking(lock_file.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            if lock_file:lock_file.close();lock_file=None
            messagebox.showerror('已有连接','本机已有该机器人的运行窗口，请先停止旧窗口。');return
        stop.clear();connect.configure(state='disabled');disconnect.configure(state='normal')
        for e in entries.values():e.configure(state='disabled')
        def work():
            try:asyncio.run(run_bot(bot,secret,folder/'handoff.sqlite3',stop,emit))
            except Exception:emit('log','服务未能运行，请检查依赖、网络或本机数据目录。')
            finally:emit('done',None)
        thread=threading.Thread(target=work,daemon=True);thread.start();log('正在建立连接；尚未向任何人派发任务。')
    connect=ttk.Button(row,text='连接机器人',command=start);connect.pack(side='left',padx=5)
    disconnect=ttk.Button(row,text='停止连接',command=lambda:stop.set(),state='disabled');disconnect.pack(side='left',padx=5)
    log('请填写Bot ID和长连接Secret，点击连接。不要把Secret发到聊天或提交代码仓库。')
    def poll():
        nonlocal lock_file
        try:
            while True:
                kind,value=events.get_nowait()
                if kind=='log':log(value)
                elif kind=='codes':
                    commands.configure(state='normal');commands.delete('1.0','end');commands.insert('end','\n'.join(role+'的私聊绑定指令：'+command for role,command in value.items()) if value else 'A、B此前已绑定，直接使用任务指令即可。');commands.configure(state='disabled')
                elif kind=='peers':log('已绑定角色：'+('、'.join(value) or '暂无'))
                elif kind=='done':
                    if lock_file:lock_file.close();lock_file=None
                    connect.configure(state='normal');disconnect.configure(state='disabled')
                    for e in entries.values():e.configure(state='normal')
        except queue.Empty:pass
        window.after(150,poll)
    def close():
        if thread and thread.is_alive():stop.set();log('正在停止，请等待连接结束后关闭。');return
        window.destroy()
    window.protocol('WM_DELETE_WINDOW',close);window.after(150,poll);window.mainloop()

if __name__=='__main__':main()
