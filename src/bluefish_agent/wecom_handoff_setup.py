"""Local configuration and explicit text-notification probe. No public web server."""
from pathlib import Path
import json,os,queue,secrets,threading,time
from .wecom_handoff import Config,WeCom,ProviderError

def main():
    import tkinter as tk
    from tkinter import ttk,messagebox
    directory=Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))/'BlueFish/wecom-demo';directory.mkdir(parents=True,exist_ok=True)
    settings=directory/'settings.json';journal=directory/'notification-checks.jsonl'
    saved=json.loads(settings.read_text('utf-8')) if settings.exists() else {};events=queue.Queue();busy=False;last_batch=[]
    window=tk.Tk();window.title('肥鱼 · 企业微信连接测试（含出口IP诊断）');window.geometry('760x710')
    box=ttk.Frame(window,padding=24);box.pack(fill='both',expand=True)
    ttk.Label(box,text='先检查应用，再验证两个人能收到通知',font=('Microsoft YaHei UI',15)).pack(anchor='w')
    ttk.Label(box,text='无需服务器和域名；发送能力仍取决于应用可见范围、可信IP等配置。\n密钥只保存在当前窗口内存，不写文件、不显示到日志。').pack(anchor='w',pady=(8,15))
    entries={}
    for key,label in [('corp','企业ID'),('agent','应用ID（数字）'),('secret','应用密钥'),('user_a','A的成员账号（不是姓名或手机号）'),('user_b','B的成员账号（不是姓名或手机号）')]:
        row=ttk.Frame(box);row.pack(fill='x',pady=4);ttk.Label(row,text=label,width=33).pack(side='left');entry=ttk.Entry(row,show='●' if key=='secret' else '',width=36);entry.insert(0,'' if key=='secret' else saved.get(key,''));entry.pack(side='left',fill='x',expand=True);entries[key]=entry
    buttons=ttk.Frame(box);buttons.pack(fill='x',pady=12)
    output=tk.Text(box,height=13,wrap='word',state='disabled');output.pack(fill='both',expand=True)
    def log(text):output.configure(state='normal');output.insert('end',text+'\n');output.see('end');output.configure(state='disabled')
    def append(value):
        with journal.open('a',encoding='utf-8') as f:f.write(json.dumps(value,ensure_ascii=False)+'\n')
    def config():
        values={k:v.get().strip() for k,v in entries.items()}
        c=Config(values['corp'],values['agent'],values['secret'],values['user_a'],values['user_b'],'https://setup.invalid')
        settings.write_text(json.dumps({k:v for k,v in values.items() if k!='secret'},ensure_ascii=False,indent=2),'utf-8');return c
    def perform(action):
        nonlocal busy,last_batch
        if busy:return
        try:c=config()
        except ValueError as exc:messagebox.showerror('检查填写内容',str(exc));return
        if action=='send' and not messagebox.askyesno('发送两条测试通知','将向下列两个成员各发送一条测试通知：\nA：'+c.user_a+'\nB：'+c.user_b+'\n\n内容为“肥鱼应用连接测试”，无需执行工作。确定账号无误并发送吗？'):return
        busy=True
        for b in controls:b.configure(state='disabled')
        last_batch=[]
        def work():
            try:
                p=WeCom(c);p.access_token();events.put(('log','应用凭据校验通过，继续检查应用接口访问权限…'))
                p.check_application();events.put(('log','应用接口访问通过。尚不代表两位成员收到消息或网页登录成功。'))
                if action=='send':
                    for role,user in [('A',c.user_a),('B',c.user_b)]:
                        identity=secrets.token_hex(12);append({'id':identity,'at':time.time(),'recipient':user,'role':role,'state':'sending'})
                        try:
                            receipt=p.send_test_text(user);append({'id':identity,'at':time.time(),'state':'accepted','receipt':receipt});events.put(('accepted',{'id':identity,'role':role}));events.put(('log',role+'：接口已接受，请在该账号的企业微信确认实际收到。'))
                        except Exception as exc:
                            reason=str(exc) if isinstance(exc,ProviderError) else '接口结果未确认';append({'id':identity,'at':time.time(),'state':'failed_or_unknown','error':reason});events.put(('log',role+'：'+reason+'。未自动重试。'))
            except Exception as exc:events.put(('log',str(exc) if isinstance(exc,ProviderError) else '检查未完成，请核对网络与配置。'))
            finally:events.put(('done',None))
        threading.Thread(target=work,daemon=True).start()
    def confirm():
        if {r['role'] for r in last_batch}!={'A','B'}:messagebox.showinfo('先发送测试通知','请先向A和B发送，并让两人检查应用消息。');return
        if messagebox.askyesno('记录实际收件','是否已分别在A和B的真实企业微信客户端看到本轮测试通知？'):
            for row in last_batch:append({'id':row['id'],'at':time.time(),'state':'human_confirmed_received'})
            log('已记录你对A、B实际收到通知的确认。网页免登和完整任务闭环仍待域名配置。')
    controls=[]
    for title,action in [('检查应用连接',lambda:perform('check')),('给A、B发送测试通知',lambda:perform('send')),('记录双方已收到',confirm)]:
        button=ttk.Button(buttons,text=title,command=action);button.pack(side='left',padx=4);controls.append(button)
    log('请在本机填写五项配置，点击“检查应用连接”。不会自动发送消息。')
    log('常见错误码60020通常与调用接口的出口IP白名单有关；还需按管理后台要求完成可信域名或回调配置。')
    ttk.Label(box,text='记录与非密钥配置仅在本机：'+str(directory),wraplength=660).pack(anchor='w',pady=8)
    def poll():
        nonlocal busy
        try:
            while True:
                kind,value=events.get_nowait()
                if kind=='log':log(value)
                elif kind=='accepted':last_batch.append(value)
                elif kind=='done':
                    busy=False
                    for b in controls:b.configure(state='normal')
        except queue.Empty:pass
        window.after(100,poll)
    window.after(100,poll);window.mainloop()

if __name__=='__main__':main()
