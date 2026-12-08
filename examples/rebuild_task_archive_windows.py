"""Rebuild the local artifact index from verified task deliveries, without model calls."""
from pathlib import Path
import argparse,json
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_archive import TaskArchive

def rebuild(root):
    root=Path(root);store=JobStore(root/'BlueFish/data/plugins/local.bluefish-assistant');archive=TaskArchive(store,root/'workspaces/assistant');count=0;skipped=0
    with store.db() as db:rows=db.execute('SELECT id,scope FROM jobs ORDER BY created DESC LIMIT 500').fetchall()
    for row in rows:
        job=store.get(row['id'],row['scope'])
        try:archive.index(job);count+=1
        except (OSError,ValueError):skipped+=1
    with store.db() as db:documents=db.execute('SELECT COUNT(*) FROM task_documents').fetchone()[0]
    return {'jobs_examined':count+skipped,'unavailable_jobs':skipped,'indexed_documents':documents,'model_calls':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);a=p.parse_args();print(json.dumps(rebuild(a.root)))
