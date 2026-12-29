import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from bluefish_agent.feishu_agent import OrganizationInbox


class OrganizationTests(unittest.TestCase):
    def test_internal_members_auto_subscribed_external_and_self_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            def call(*args):
                if args[0]=='auth':return {'identities':{'user':{'openId':'ou_self'}}}
                return {'data':{'users':[{'open_id':p,'is_cross_tenant':p=='ou_external','localized_name':p} for p in ['ou_peer','ou_external','ou_self']]}}
            cli=SimpleNamespace(account=lambda:('account','本人'),call=call)
            chats=[{'peer_id':p,'chat_id':'oc_'+p} for p in ['ou_peer','ou_external','ou_self']]
            reader=SimpleNamespace(root=Path(tmp),cli=cli,joined_chats=lambda:chats,add=lambda *a:None)
            inbox=OrganizationInbox(reader,None)
            inbox.discover()
            with inbox.db() as db:
                rows=db.execute('SELECT peer,since FROM subscriptions').fetchall()
            self.assertEqual([r['peer'] for r in rows],['ou_peer'])
            baseline=rows[0]['since']
            inbox.discover()
            with inbox.db() as db:self.assertEqual(db.execute('SELECT since FROM subscriptions').fetchone()[0],baseline)
