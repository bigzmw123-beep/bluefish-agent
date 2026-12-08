"""Read sanitized benchmark summaries without opening task payload databases."""
import json
from datetime import datetime,timezone
from pathlib import Path

def read(directory):
    directory=Path(directory);result={}
    for name in ('memory-v2','agent-v1','tools-v1','tools-structured-v1','tools-guarded-v2','grounding-v1','grounding-v2-rolebound','resilience-v2','memory-journey','soak'):
        path=directory/(name+'.json') if name!='soak' else directory/'soak/status.json'
        if not path.is_file() or path.stat().st_size>16*1024*1024:continue
        try:
            data=json.loads(path.read_text('utf-8'))
            if name=='soak' and data.get('state')=='running':
                updated=datetime.fromisoformat(data['updated_utc'])
                age=(datetime.now(timezone.utc)-updated).total_seconds()
                data['heartbeat_age_seconds']=age
                if age>max(90,data.get('requested_interval_seconds',30)*3):data['state']='unresponsive'
            result[name]=data if name=='soak' else {'summary':data.get('summary'),'limitations':data.get('limitations',[]),'synthetic':data.get('synthetic',True)}
        except (OSError,ValueError):result[name]={'error':'report unreadable'}
    return result
