"""Install compatibility shims/UI after installing the matching package wheel.
Backs up source files; never changes credentials or starts/stops the QQ backend.
"""
import argparse,py_compile,shutil,time
from pathlib import Path

def install(root):
    root=Path(root);backup=root/'backups/engineering'/('evaluation-v2-'+time.strftime('%Y%m%d-%H%M%S'));backup.mkdir(parents=True)
    files={}
    library=root/'BlueFish/plugins/bluefish_memory/library.py'
    files[library]='"""Compatibility entry point for the packaged source registry."""\nfrom bluefish_agent.adapters.legacy_library import Library,DEFAULT_SOURCES,validate_sources,bounded_result\n'
    plugin=root/'BlueFish/plugins/bluefish_memory/plugin.py';text=plugin.read_text('utf-8')
    if 'from bluefish_agent.evidence import EVIDENCE_NOTE' not in text:
        assert 'from .rag import Rag' in text and "memory + shared_note +" in text
        text=text.replace('from .rag import Rag','from .rag import Rag\nfrom bluefish_agent.evidence import EVIDENCE_NOTE').replace('memory + shared_note +','memory + shared_note + EVIDENCE_NOTE +')
    files[plugin]=text
    panel=root/'app/panel/server.py';text=panel.read_text('utf-8')
    if 'sys.path.insert(0,str(root))' not in text:
        marker='root=Path(root);settings=Settings(root);dy=Douyin(root)'
        assert marker in text
        text=text.replace(marker,'root=Path(root)\n    if str(root) not in sys.path:sys.path.insert(0,str(root))\n    settings=Settings(root);dy=Douyin(root)')
    if "'benchmarks':" not in text:
        marker="return {'metrics':metrics,'tasks':tasks"
        assert marker in text
        text=text.replace(marker,"from bluefish_agent.benchmark_status import read as read_benchmarks\n            return {'benchmarks':read_benchmarks(directory/'benchmarks'),'metrics':metrics,'tasks':tasks")
    files[panel]=text
    files[root/'app/panel/static/engineering.js']=Path(__file__).with_name('engineering.js').read_text('utf-8')
    for path,text in files.items():
        copy=backup/path.relative_to(root);copy.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,copy)
        if path.suffix=='.py':
            staging=backup/(path.name+'.validate.py');staging.write_text(text,'utf-8');py_compile.compile(str(staging),doraise=True)
    for path,text in files.items():path.write_text(text,'utf-8')
    print('Installed source registry, evidence contract and benchmark panel; backup:',backup)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);args=p.parse_args();install(args.root)
