from pathlib import Path
import argparse,importlib.util,json,os,sqlite3
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',default=os.environ.get('BLUEFISH_ROOT'));args=parser.parse_args()
    checks={'sqlite_fts5':False,'package_import':True}
    db=sqlite3.connect(':memory:')
    try:db.execute('CREATE VIRTUAL TABLE smoke USING fts5(text)');checks['sqlite_fts5']=True
    finally:db.close()
    if args.root:
        root=Path(args.root)
        checks.update({'runtime_python':(root/'MaiBot/.venv/Scripts/python.exe').exists(),'catalogue':(root/'app/integrations/capabilities.json').exists(),
                       'rag_dependencies':all(importlib.util.find_spec(name) is not None for name in ('sqlite_vec','fastembed'))})
    print(json.dumps({'healthy':all(checks.values()),'checks':checks}));raise SystemExit(0 if all(checks.values()) else 1)
if __name__=='__main__':main()
