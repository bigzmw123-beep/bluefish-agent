"""Long-running local synthetic worker and optional read-only host sampling."""
import argparse,asyncio,ctypes,json,os,sqlite3,time,urllib.request
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
from .tasks import Engine,Step,UncertainWrite
from .metrics import timings

def atomic(path,value):
    path=Path(path);tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(value,indent=2),'utf-8');tmp.replace(path)

def rss_bytes():
    if os.name=='nt':
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_=[('cb',wintypes.DWORD),('PageFaultCount',wintypes.DWORD)]+[(n,ctypes.c_size_t) for n in ('PeakWorkingSetSize','WorkingSetSize','QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage','QuotaPeakNonPagedPoolUsage','QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage')]
        item=Counters();item.cb=ctypes.sizeof(item)
        kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.GetCurrentProcess.restype=wintypes.HANDLE
        psapi=ctypes.WinDLL('psapi',use_last_error=True);psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(item),item.cb):return item.WorkingSetSize
        return None
    try:return int(Path('/proc/self/statm').read_text().split()[1])*os.sysconf('SC_PAGE_SIZE')
    except (OSError,IndexError,ValueError):return None

def host_sample(root):
    if not root:return None
    try:
        token=(Path(root)/'BlueFish/data/plugins/local.bluefish-panel/session-token').read_text().strip()
        req=urllib.request.Request('http://127.0.0.1:8768/api/status',headers={'Cookie':'fish_panel='+token})
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req,timeout=3) as response:data=json.load(response)
        return {'panel_available':True,'backend_processes':data.get('processes'),'backend_present':bool(data.get('processes'))}
    except Exception:return {'panel_available':False,'backend_processes':None,'backend_present':None}

async def run(directory,seconds,interval=30,root=None):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    lock=directory/'running.lock'
    descriptor=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY);os.write(descriptor,str(os.getpid()).encode());os.close(descriptor)
    if (directory/'status.json').exists():
        lock.unlink();raise ValueError('Use a fresh directory per observation window')
    start=time.monotonic();wall=time.time();last=start;max_gap=0;durations=[];failures=0;unknown=0;completed=0;n=0;rss=[];host_checks=0;host_present=0
    with closing(sqlite3.connect(directory/'effects.sqlite3')) as db,db:db.execute('CREATE TABLE effects(task TEXT PRIMARY KEY,calls INTEGER NOT NULL)')
    async def read(ctx):return {'n':ctx['input']['n']}
    async def write(ctx):
        # This sink counts attempts rather than masking duplicate delivery.
        with closing(sqlite3.connect(directory/'effects.sqlite3')) as db,db:
            db.execute('INSERT INTO effects VALUES(?,1) ON CONFLICT(task) DO UPDATE SET calls=calls+1',(ctx['task_id'],))
        if ctx['input']['n']%17==0:raise ConnectionError('injected unknown receipt')
        return {'receipt':ctx['task_id']}
    engine=Engine(directory/'tasks.sqlite3',[Step('read'),Step('write',True)],{'read':read,'write':write})
    state='running';duplicates=0
    result={'kind':'synthetic local worker; optional passive host sampling','pid':os.getpid(),'target_seconds':seconds,'tasks_completed':0,'task_failures':0,'duplicate_side_effects':0,'qualifies_72h_continuous_synthetic':False}
    try:
        while time.monotonic()-start<seconds:
            if (directory/'stop.request').exists():state='stopped';break
            now=time.monotonic();max_gap=max(max_gap,now-last);last=now;identity=engine.create({'n':n});one=time.perf_counter()
            try:
                try:await engine.run(identity)
                except UncertainWrite:
                    with closing(sqlite3.connect(directory/'effects.sqlite3')) as db:count=db.execute('SELECT calls FROM effects WHERE task=?',(identity,)).fetchone()
                    if count!=(1,):raise ValueError('Unverified side effect')
                    engine.resolve(identity,1,{'receipt':identity,'harness_verified':True});await engine.run(identity);unknown+=1
                await engine.run(identity)
                if engine.snapshot(identity)['task']['state']!='done':raise ValueError('Incomplete task')
                completed+=1
            except Exception:failures+=1
            n+=1;durations.append((time.perf_counter()-one)*1000)
            memory=rss_bytes()
            if memory is not None:rss.append(memory)
            host=await asyncio.to_thread(host_sample,root)
            if host and host['backend_present'] is not None:host_checks+=1;host_present+=int(host['backend_present'])
            with closing(sqlite3.connect(directory/'effects.sqlite3')) as db:duplicates=db.execute('SELECT coalesce(sum(calls-1),0) FROM effects').fetchone()[0]
            elapsed=time.monotonic()-start
            result={'kind':'synthetic local worker; optional passive host sampling','pid':os.getpid(),'state':'running','started_utc':datetime.fromtimestamp(wall,timezone.utc).isoformat(),'updated_utc':datetime.now(timezone.utc).isoformat(),'target_seconds':seconds,'observed_seconds':elapsed,'wall_elapsed_seconds':time.time()-wall,'max_observation_gap_seconds':max_gap,'requested_interval_seconds':interval,'tasks_completed':completed,'task_failures':failures,'verified_unknown_writes':unknown,'duplicate_side_effects':duplicates,'latency':timings(durations),'rss_current_bytes':memory,'rss_min_bytes':min(rss) if rss else None,'rss_max_bytes':max(rss) if rss else None,'cpu_seconds':time.process_time(),'latest_host_sample':host,'host_backend_present_samples':host_present,'host_backend_known_samples':host_checks,'qq_messages_sent':0,'llm_calls':0,'qualifies_72h_continuous_synthetic':False}
            atomic(directory/'status.json',result)
            with (directory/'samples.jsonl').open('a',encoding='utf-8') as file:file.write(json.dumps(result)+'\n')
            if duplicates or failures:state='failed';break
            await asyncio.sleep(min(interval,max(0,seconds-(time.monotonic()-start))))
        else:state='completed'
        max_gap=max(max_gap,time.monotonic()-last)
        result['state']=state;result['max_observation_gap_seconds']=max_gap;result['observed_seconds']=time.monotonic()-start;result['wall_elapsed_seconds']=time.time()-wall
        result['qualifies_72h_continuous_synthetic']=state=='completed' and result['observed_seconds']>=72*3600 and max_gap<=max(90,interval*3) and not failures and not duplicates
        atomic(directory/'status.json',result);return result
    finally:lock.unlink(missing_ok=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--directory',required=True);p.add_argument('--hours',type=float,default=72);p.add_argument('--interval',type=float,default=30);p.add_argument('--production-root');p.add_argument('--stop',action='store_true');args=p.parse_args()
    if args.stop:
        (Path(args.directory)/'stop.request').write_text('stop');print('Stop requested');return
    if args.hours<=0 or args.interval<=0:p.error('Positive duration and interval required')
    result=asyncio.run(run(args.directory,args.hours*3600,args.interval,args.production_root));print(json.dumps(result))
    if result['state']=='failed':raise SystemExit(1)

if __name__=='__main__':main()
