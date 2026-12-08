"""Installed instance only: identify its existing owner activity scope; export locally."""
import argparse,json,sqlite3,tomllib
from contextlib import closing
from pathlib import Path
from bluefish_agent.datasets import draft

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);args=p.parse_args();root=Path(args.root)
    bot=tomllib.loads((root/'BlueFish/config/bot_config.toml').read_text('utf-8'))['bot']['qq_account']
    owner=tomllib.loads((root/'BlueFish/plugins/bluefish_skills/config.toml').read_text('utf-8'))['plugin']['owner_qq']
    archive=root/'BlueFish/data/plugins/local.bluefish-memory/memory.sqlite3'
    with closing(sqlite3.connect(archive.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute('SELECT scope FROM self_events ORDER BY stamp DESC LIMIT 1').fetchone()
        if not row:raise ValueError('No owner activity scope; specify a verified scope manually using datasets CLI')
        scope=row[0]
        if not db.execute('SELECT count(*) FROM archive WHERE scope=? AND author LIKE ?',(scope,str(owner)+':%')).fetchone()[0]:raise ValueError('Selected scope has no owner messages')
    result=draft(archive,scope,owner,bot,root/'BlueFish/data/engineering/evaluation',60)
    print(json.dumps(result))

if __name__=='__main__':main()
