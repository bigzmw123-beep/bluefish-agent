import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.business.feishu.document_editor import DocumentEditor
from bluefish_agent.feishu_reader import ReadError

URL='https://example.feishu.cn/docx/Target'
SOURCE='https://example.feishu.cn/docx/Source'


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.text='待填写内容';self.version=1;self.writes=0;self.fail=False;self.allowed=True
        def execute(args):
            path=args[2]
            block={'block_id':'b1','block_type':2,'text':{'elements':[{'text_run':{'content':self.text}}]}}
            if args[1]=='PATCH':
                self.writes+=1;self.text=json.loads(args[args.index('--data')+1])['update_text_elements']['elements'][0]['text_run']['content'];self.version+=1
                if self.fail:raise TimeoutError('uncertain')
                return {'data':{'block':block}}
            if path.endswith('/blocks/b1'):return {'data':{'block':block}}
            if path.endswith('/blocks'):return {'data':{'items':[block],'has_more':False}}
            return {'data':{'document':{'revision_id':self.version}}}
        cli=SimpleNamespace(account=lambda:('a','本人'),_execute=execute)
        self.inbox=PersonalInbox(SimpleNamespace(root=Path(self.tmp.name),cli=cli),None)
        api=SimpleNamespace(cli=cli,target=lambda url:('docx','doc'),can=lambda *args:self.allowed)
        self.editor=DocumentEditor(self.inbox,api)
        self.data={'goal':'在'+URL+'内容块，根据'+SOURCE+'填充说明','steps':[{'tool':'read_doc','argument':SOURCE,'result':{'content':'参考材料包含鉴权方式及请求参数示例'}}]}
        snapshot=self.editor.read_blocks(URL,self.data)
        self.data['steps'].append({'tool':'read_blocks','argument':URL,'result':snapshot})
        self.action={'url':URL,'block_id':'b1','text':'依据参考资料补齐鉴权和请求参数说明。','sources':[{'url':SOURCE,'quote':'参考材料包含鉴权方式及请求参数示例'}]}

    def test_verified_edit_replays_receipt_without_duplicate_write(self):
        first=self.editor.edit('a','task',self.data,self.action)
        again=self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(first,again);self.assertEqual(self.writes,1)
        self.assertEqual(self.text,self.action['text'])

    def test_concurrent_document_change_prevents_write(self):
        self.version=2
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)

    def test_readonly_permission_prevents_write(self):
        self.allowed=False
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)

    def test_unknown_write_is_not_automatically_repeated(self):
        self.fail=True
        with self.assertRaises(TimeoutError):self.editor.edit('a','task',self.data,self.action)
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,1)

    def test_reference_quote_cannot_be_fabricated(self):
        self.action['sources'][0]['quote']='这是没有在参考文档里出现过的内容'
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)

    def test_unread_block_cannot_be_written(self):
        self.action['block_id']='other'
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)

    def test_cancelled_task_cannot_write(self):
        with self.inbox.db() as db:
            db.execute('CREATE TABLE agent_plans(account TEXT,task TEXT,state TEXT,data TEXT)')
            db.execute('INSERT INTO agent_plans VALUES(?,?,?,?)',('a','task','cancelled','{}'))
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)

    def test_multiple_blocks_cannot_be_selected_without_user_anchor(self):
        self.data['steps'][-1]['result']['blocks'].append({'block_id':'b2','block_type':2,'text':'其他内容'})
        with self.assertRaises(ReadError):self.editor.edit('a','task',self.data,self.action)
        self.assertEqual(self.writes,0)
