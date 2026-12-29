"""Show the dependency graph, duration and model usage without exposing task text."""

import argparse
import json
import sqlite3
from pathlib import Path


def report(path, job):
    from contextlib import closing

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT node,role,deps,state,started,finished,error FROM plan_nodes WHERE job=? ORDER BY started",
                (job,),
            )
        ]
        if not rows:
            raise ValueError("没有匹配的计划记录")
        start = rows[0]["started"]
        events = []
        for r in rows:
            r["deps"] = json.loads(r["deps"])
            t = r.pop("started")
            end = r.pop("finished")
            r["offset_ms"] = round((t - start) * 1000)
            r["duration_ms"] = round((end - t) * 1000) if end else None
            events.append((t, 1))
            if end:
                events.append((end, -1))
        peak = count = 0
        for _, change in sorted(events):
            count += change
            peak = max(peak, count)
        usage = db.execute(
            "SELECT count(*) attempts,sum(total_tokens) tokens,count(*)-count(total_tokens) unknown_usage FROM model_requests WHERE parent=? AND source='planning'",
            (job,),
        ).fetchone()
        return {
            "job": job,
            "peak": peak,
            "nodes": rows,
            "usage": dict(usage),
            "wall_ms": round((max(e[0] for e in events) - start) * 1000),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("job")
    args = parser.parse_args()
    print(json.dumps(report(args.database, args.job), ensure_ascii=False, indent=2))
