"""Minimal project-to-executor boundary: no persona, chat history or social tools."""
import json
from .task_context import context


class TaskBoundary:
    def __init__(self,projects):
        self.projects=projects;self.store=projects.store;self.conversations=projects.conversations
        with self.store.db() as db:db.execute('CREATE TABLE IF NOT EXISTS project_executors(project TEXT PRIMARY KEY,conversation TEXT UNIQUE NOT NULL)')
        from .repository_delivery import Repositories
        self.repositories=Repositories(self.store,self.conversations.workspaces)

    def is_execution(self,conversation):
        with self.store.db() as db:return db.execute('SELECT 1 FROM project_executors WHERE conversation=? UNION ALL SELECT 1 FROM isolated_executors WHERE conversation=?',(conversation,conversation)).fetchone() is not None

    def for_conversation(self,conversation):
        project=self.projects.for_conversation(conversation['scope'],conversation['id'])
        with self.store.db() as db:row=db.execute('SELECT conversation FROM project_executors WHERE project=?',(project['id'],)).fetchone()
        if not row:
            created=self.conversations.new(conversation['scope'],'执行 · '+project['name'],activate=False)
            self.projects.bind(conversation['scope'],project['id'],created['id'])
            with self.store.db() as db:
                db.execute('INSERT OR IGNORE INTO project_executors VALUES(?,?)',(project['id'],created['id']))
                row=db.execute('SELECT conversation FROM project_executors WHERE project=?',(project['id'],)).fetchone()
        return self.conversations.get(row['conversation'],conversation['scope'])

    def conversation(self,job):
        spec=context(self.store,job['id'])
        attached=self.repositories.active(job['scope'],spec.get('project_id',''))
        if attached:
            record,target=self.repositories.checked(job['scope'],spec['project_id'])
            key=('repo:'+attached['id']+':'+job['id']) if spec.get('context_mode')=='fresh' else 'repo:'+attached['id']
            if spec.get('parent_id'):return self.conversation(self.store.get(spec['parent_id'],job['scope']))
            with self.store.db() as db:row=db.execute('SELECT conversation FROM isolated_executors WHERE job=?',(key,)).fetchone()
            if not row:
                created=self.conversations.new(job['scope'],'仓库执行 · '+job['title'][:40],activate=False)
                self.projects.bind(job['scope'],spec['project_id'],created['id'])
                with self.store.db() as db:
                    db.execute('UPDATE shared_conversations SET workspace=? WHERE id=?',(record['container'],created['id']))
                    db.execute('INSERT OR IGNORE INTO isolated_executors VALUES(?,?)',(key,created['id']))
                with self.store.db() as db:row=db.execute('SELECT conversation FROM isolated_executors WHERE job=?',(key,)).fetchone()
            return self.conversations.get(row['conversation'],job['scope'])
        if spec.get('context_mode')=='fresh':
            with self.store.db() as db:
                db.execute('CREATE TABLE IF NOT EXISTS isolated_executors(job TEXT PRIMARY KEY,conversation TEXT UNIQUE NOT NULL)')
                row=db.execute('SELECT conversation FROM isolated_executors WHERE job=?',(job['id'],)).fetchone()
            if not row:
                created=self.conversations.new(job['scope'],'独立执行 · '+job['title'][:40],activate=False)
                self.projects.bind(job['scope'],spec['project_id'],created['id'])
                with self.store.db() as db:db.execute('INSERT OR IGNORE INTO isolated_executors VALUES(?,?)',(job['id'],created['id']))
                with self.store.db() as db:row=db.execute('SELECT conversation FROM isolated_executors WHERE job=?',(job['id'],)).fetchone()
            return self.conversations.get(row['conversation'],job['scope'])
        if spec.get('parent_id'):
            return self.conversation(self.store.get(spec['parent_id'],job['scope']))
        return self.for_conversation(self.conversations.for_job(job))

    async def brief(self,job):
        chat=self.conversations.for_job(job)
        project=self.projects.for_conversation(job['scope'],chat['id'])
        value={'project':project['name'],'project_brief':project['brief']}
        repository=self.repositories.active(job['scope'],project['id'])
        if repository:value['repository']={'path':'repo/','branch':repository['branch'],'base_commit':repository['base_commit'],'instruction':'这是已授权工作副本。只在repo/修改项目代码，不操作源仓库，不自行git add/commit/push或部署。交付相关代码副本及检查记录到本轮outputs，Git补丁由独立交付服务生成。'}
        return json.dumps(value,ensure_ascii=False)


# Compatibility import; application orchestration lives outside the DSH adapter.
from .task_delivery import ComputerExecutor
