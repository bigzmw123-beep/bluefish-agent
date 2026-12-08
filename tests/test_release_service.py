import tempfile,unittest
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.repository_delivery import Repositories
from bluefish_agent.release_service import Releases

class FakeGitHub:
    def __init__(self):self.pr=None;self.creates=0;self.merges=0;self.ready=False;self.timeout_after_create=False
    def request(self,*args):return {'full_name':'owner/repo'}
    def find_pull(self,*args):return [self.pr] if self.pr else []
    def create_pull(self,repo,title,body,branch,base):
        self.creates+=1;self.pr={'number':1,'html_url':'https://github.com/owner/repo/pull/1','head':{'sha':self.sha,'ref':branch},'base':{'ref':base},'draft':False,'merged':False}
        if self.timeout_after_create:raise TimeoutError('response lost')
        return self.pr
    def pull(self,*args):return self.pr
    def checks(self,*args):return {'ready':self.ready,'count':1}
    def merge(self,*args):self.merges+=1;self.pr.update(merged=True,merge_commit_sha='b'*40);return {'merged':True,'sha':'b'*40}

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.source=self.root/'source';self.source.mkdir();self.store=JobStore(self.root/'data');self.repo=Repositories(self.store,self.root/'work');self.repo.git(self.source,'init','--initial-branch=main');(self.source/'app.py').write_text('print(1)\n','utf-8');self.repo.git(self.source,'add','--all');self.repo.git(self.source,'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','base')
        self.remote=self.root/'remote.git';self.remote.mkdir();self.repo.git(self.remote,'init','--bare');self.repo.git(self.source,'remote','add','origin',str(self.remote));self.record=self.repo.prepare('owner','p',self.source);self.tree=Path(self.record['repository']);(self.tree/'app.py').write_text('print(2)\n','utf-8');self.github=FakeGitHub();self.service=Releases(self.repo,self.github)
    def snapshot(self):return self.service.snapshot('owner','p','Improve app')
    def test_commit_push_and_local_writeback_are_idempotent(self):
        s=self.snapshot();c=self.service.commit('owner','p',s['id']);self.assertEqual(c,self.service.commit('owner','p',s['id']));self.assertEqual(self.repo.git(self.tree,'rev-list','--count','HEAD').strip(),b'2')
        self.service.push('owner','p',s['id']);self.assertIn(c['sha'].encode(),self.repo.git(self.remote,'ls-remote','--heads',str(self.remote)))
        self.assertEqual((self.source/'app.py').read_text(),'print(1)\n');self.service.apply_local('owner','p',s['id']);self.service.apply_local('owner','p',s['id']);self.assertEqual((self.source/'app.py').read_text(),'print(2)\n')
        (self.tree/'app.py').write_text('print(3)\n','utf-8');next_release=self.service.snapshot('owner','p','Next increment');self.service.commit('owner','p',next_release['id']);self.service.apply_local('owner','p',next_release['id']);self.assertEqual((self.source/'app.py').read_text(),'print(3)\n')
    def test_changed_snapshot_and_dirty_source_are_rejected(self):
        s=self.snapshot();(self.tree/'app.py').write_text('changed after review','utf-8')
        with self.assertRaises(ValueError):self.service.commit('owner','p',s['id'])
        s=self.service.snapshot('owner','p','New review');self.service.commit('owner','p',s['id']);(self.source/'app.py').write_text('owner work','utf-8')
        with self.assertRaises(ValueError):self.service.apply_local('owner','p',s['id'])
        self.assertEqual((self.source/'app.py').read_text(),'owner work')
    def test_unknown_push_not_replayed_reconciles_remote_sha(self):
        s=self.snapshot();sha=self.service.commit('owner','p',s['id'])['sha'];self.service.save_effect(s['id'],'push','sending',{})
        with self.assertRaises(ValueError):self.service.push('owner','p',s['id'])
        self.assertEqual(self.repo.git(self.remote,'ls-remote','--heads',str(self.remote)),b'')
        self.repo.git(self.tree,'push',str(self.remote),sha+':refs/heads/'+s['payload']['branch'])
        self.assertEqual(self.service.push('owner','p',s['id'])['sha'],sha)
    def github_snapshot(self):
        self.repo.git(self.source,'remote','set-url','origin','https://github.com/owner/repo.git');s=self.snapshot();self.github.sha=self.service.commit('owner','p',s['id'])['sha'];self.service.save_effect(s['id'],'push','done',{'sha':self.github.sha});return s
    def test_pr_timeout_reconciles_without_duplicate_creation(self):
        s=self.github_snapshot();self.github.timeout_after_create=True
        with self.assertRaises(ValueError):self.service.pull_request('owner','p',s['id'])
        self.assertEqual(self.service.pull_request('owner','p',s['id'])['number'],1);self.assertEqual(self.github.creates,1)
    def test_merge_pins_head_and_requires_ci_and_automerges_once(self):
        s=self.github_snapshot();self.service.pull_request('owner','p',s['id']);self.assertFalse(self.service.merge('owner','p',s['id'])['merged']);self.assertEqual(self.github.merges,0)
        self.service.publish('owner','p',s['id'],True);self.service.tick();self.assertEqual(self.github.merges,0)
        self.github.ready=True;self.service.tick();self.service.tick();self.assertEqual(self.github.merges,1);self.assertEqual(self.service.get('owner','p',s['id'])['auto_state'],'merged')
        notice=self.service.claim_notice('owner');self.assertIsNotNone(notice);self.assertIsNone(self.service.claim_notice('owner'));self.service.notice_receipt(notice['release'],False);self.assertIsNone(self.service.claim_notice('owner'))
    def test_stale_pr_and_foreign_scope_rejected(self):
        s=self.github_snapshot();self.service.pull_request('owner','p',s['id']);self.github.pr['head']['sha']='c'*40;self.github.ready=True
        with self.assertRaises(ValueError):self.service.merge('owner','p',s['id'])
        with self.assertRaises(ValueError):self.service.get('stranger','p',s['id'])
        self.assertEqual(self.github.merges,0)
    def test_stop_during_ci_read_prevents_new_merge(self):
        from bluefish_agent.release_capability import execute
        s=self.github_snapshot();self.service.publish('owner','p',s['id'],True)
        def checks(*args):
            execute(self.service,'owner','p',{'action':'stop_auto','release_id':s['id']})
            return {'ready':True,'count':1}
        self.github.checks=checks;self.service.tick();self.assertEqual(self.github.merges,0);self.assertEqual(self.service.get('owner','p',s['id'])['auto_state'],'stopped')
    def test_no_ci_requires_explicit_reviewed_policy(self):
        s=self.github_snapshot();self.service.pull_request('owner','p',s['id']);self.github.checks=lambda *args:{'ready':False,'count':0,'complete':True}
        self.assertFalse(self.service.merge('owner','p',s['id'])['merged'])
        reviewed=self.service.snapshot('owner','p','Allow manually verified merge',allow_no_checks=True);sha=self.service.commit('owner','p',reviewed['id'])['sha'];self.service.save_effect(reviewed['id'],'push','done',{'sha':sha});self.service.pull_request('owner','p',reviewed['id']);self.assertTrue(self.service.merge('owner','p',reviewed['id'])['merged'])
    def test_negative_intent_does_not_authorize_publishing(self):
        from bluefish_agent.release_capability import intent
        self.assertEqual(intent('不要合并PR'),'');self.assertEqual(intent('发布交付 abc'),'publish');self.assertEqual(intent('停止自动合并 abc'),'stop_auto')
    def test_explicit_retry_authorization_keeps_audit_and_does_not_run_itself(self):
        s=self.snapshot();self.service.commit('owner','p',s['id']);self.service.save_effect(s['id'],'push','uncertain',{})
        with self.assertRaises(ValueError):self.service.authorize_retry('owner','p',s['id'],'push')
        self.service.authorize_retry('owner','p',s['id'],'push',True);self.assertEqual(self.repo.git(self.remote,'ls-remote','--heads',str(self.remote)),b'')
        self.service.push('owner','p',s['id']);states=[e['state'] for e in self.service.get('owner','p',s['id'])['audit']];self.assertIn('retry_authorized',states);self.assertIn('uncertain',states);self.assertIn('done',states)
