from pathlib import Path
import argparse,json,os
from .security import Policies
def main():
    parser=argparse.ArgumentParser(description='Issue/revoke local MCP capability grants. Keys never print.')
    parser.add_argument('--data-dir',default=os.environ.get('BLUEFISH_DATA_DIR',str(Path.home()/'.bluefish')))
    sub=parser.add_subparsers(dest='action',required=True)
    issue=sub.add_parser('issue');issue.add_argument('--client',required=True);issue.add_argument('--scope',action='append',required=True);issue.add_argument('--capability',action='append',required=True);issue.add_argument('--out-file',required=True);issue.add_argument('--quota',type=int,default=30)
    revoke=sub.add_parser('revoke');revoke.add_argument('--client',required=True)
    args=parser.parse_args();policies=Policies(Path(args.data_dir)/'clients.sqlite3')
    if args.action=='revoke':policies.revoke(args.client);print('Client revoked');return
    path=Path(args.out_file)
    if path.exists():raise ValueError('Refusing to overwrite an existing credential file')
    key=policies.issue(args.client,args.capability,args.scope,args.quota)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('x',encoding='utf-8') as file:file.write(key)
    try:path.chmod(0o600)
    except OSError:pass
    print(json.dumps({'client':args.client,'credential_file':str(path),'capabilities':args.capability,'quota_per_minute':args.quota}))
if __name__=='__main__':main()
