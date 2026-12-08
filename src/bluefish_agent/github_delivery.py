"""GitHub REST adapter. Credentials stay in the host, never in executor prompts."""
import json,os,re,subprocess,urllib.request,urllib.error,urllib.parse

class ApiFailure(ValueError):
    def __init__(self,status):self.status=status;super().__init__('GitHub接口返回HTTP '+str(status))

class GitHub:
    def __init__(self,token_provider=None):self.token_provider=token_provider or self.git_credential
    @staticmethod
    def git_credential():
        env=os.environ.copy();env.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='never')
        result=subprocess.run(['git','-c','credential.interactive=false','credential','fill'],input='protocol=https\nhost=github.com\n\n',capture_output=True,text=True,env=env,timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        fields=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
        if result.returncode or not fields.get('password'):raise ValueError('尚未发现可用的GitHub登录，请在本机登录Git凭据管理器')
        return fields['password']
    def request(self,method,path,data=None):
        if not path.startswith('/repos/') or '..' in path:raise ValueError('不支持的GitHub接口路径')
        class Redirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                if urllib.parse.urlparse(newurl).netloc!='api.github.com':raise ValueError('拒绝跨站传递GitHub认证')
                return super().redirect_request(req,fp,code,msg,headers,newurl)
        opener=urllib.request.build_opener(Redirects())
        body=json.dumps(data).encode() if data is not None else None
        request=urllib.request.Request('https://api.github.com'+path,body,method=method,headers={'Authorization':'Bearer '+self.token_provider(),'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2026-03-10','User-Agent':'BlueFish-Agent','Content-Type':'application/json'})
        try:
            with opener.open(request,timeout=30) as response:raw=response.read(5*1024*1024+1)
        except urllib.error.HTTPError as error:raise ApiFailure(error.code) from None
        if len(raw)>5*1024*1024:raise ValueError('GitHub返回内容过大')
        return json.loads(raw)
    @staticmethod
    def path(repository):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository) or '..' in repository:raise ValueError('无效GitHub仓库')
        return '/repos/'+repository
    def pull(self,repository,number):return self.request('GET',self.path(repository)+'/pulls/'+str(int(number)))
    def find_pull(self,repository,branch,base):
        query=urllib.parse.urlencode({'state':'all','head':repository.split('/')[0]+':'+branch,'base':base,'per_page':100})
        return self.request('GET',self.path(repository)+'/pulls?'+query)
    def create_pull(self,repository,title,body,branch,base):return self.request('POST',self.path(repository)+'/pulls',{'title':title,'body':body,'head':branch,'base':base,'draft':False})
    def checks(self,repository,sha):
        base=self.path(repository)+'/commits/'+sha
        runs=self.request('GET',base+'/check-runs?per_page=100&filter=latest');statuses=self.request('GET',base+'/status?per_page=100')
        checks=runs.get('check_runs',[]);count=runs.get('total_count',0)+statuses.get('total_count',0)
        complete=runs.get('total_count',0)<=len(checks) and statuses.get('total_count',0)<=len(statuses.get('statuses',[]))
        ready=complete and count>0 and all(c.get('status')=='completed' and c.get('conclusion') in ('success','neutral','skipped') for c in checks) and (not statuses.get('total_count') or statuses.get('state')=='success')
        return {'ready':ready,'count':count,'complete':complete,'check_runs':[{k:c.get(k) for k in ('name','status','conclusion')} for c in checks],'status':statuses.get('state')}
    def merge(self,repository,number,sha):return self.request('PUT',self.path(repository)+'/pulls/'+str(int(number))+'/merge',{'sha':sha,'merge_method':'merge'})
