"""Inspect local delegation state without a model call or outbound message."""

import argparse
from contextlib import closing
import json
import sqlite3

from bluefish_agent.feishu_reader import private_root


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", default="", help="Optional parent-task prefix")
    args = parser.parse_args()
    path = private_root() / "bluefish-channel/teleagent-inbox.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT account,task,state FROM agent_plans WHERE task LIKE ? ORDER BY rowid DESC LIMIT 20",
            (args.task + "%",),
        ).fetchall()
        output = []
        for parent in rows:
            children = db.execute(
                "SELECT id,agent,state,revision,epoch,checkpoint,model_calls FROM specialist_tasks WHERE channel='feishu' AND account=? AND parent=? ORDER BY created",
                (parent["account"], parent["task"]),
            ).fetchall()
            output.append(
                {
                    "task": parent["task"],
                    "state": parent["state"],
                    "children": [dict(row) for row in children],
                }
            )
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
