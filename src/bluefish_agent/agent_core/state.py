"""Reusable durable state persistence; allowed states belong to the business."""

import json


class StateStore:
    def __init__(self, db, allowed_states):
        self.db, self.allowed_states = db, frozenset(allowed_states)
        with db() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS agent_plans(account TEXT,task TEXT,state TEXT,data TEXT,PRIMARY KEY(account,task));
                CREATE TABLE IF NOT EXISTS agent_replies(account TEXT,message TEXT,PRIMARY KEY(account,message));
            """)

    def save(self, account, task, state, data, guard=None, after_save=None):
        if not account or not task or state not in self.allowed_states:
            raise ValueError("invalid scoped state")
        with self.db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            old = connection.execute(
                "SELECT state,data FROM agent_plans WHERE account=? AND task=?", (account, task)
            ).fetchone()
            if old and guard and not guard(old[0], json.loads(old[1])):
                return False
            connection.execute(
                "INSERT INTO agent_plans VALUES(?,?,?,?) ON CONFLICT(account,task) DO UPDATE SET state=excluded.state,data=excluded.data",
                (account, task, state, json.dumps(data, ensure_ascii=False)),
            )
            if after_save:
                after_save(connection)
        return True
