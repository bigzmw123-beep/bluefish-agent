"""Read DSH v4 sessions locally. Print only aggregated timing and usage."""

import argparse
import collections
import json
from pathlib import Path
import sqlite3
from contextlib import closing
from bluefish_agent.path_utils import native_path


def profile(rows):
    starts = {}
    calls = {}
    tokens = collections.Counter()
    tools = collections.Counter()
    model_ms = tool_ms = steps = missing = 0
    for row in rows:
        data = row.get("data", {})
        key = (data.get("turn"), data.get("step"))
        event = row["type"]
        now = row.get("time")
        if event == "step/start":
            starts[key] = now
        elif event == "assistant/message":
            steps += 1
            usage = data.get("usage") or {}
            if "totalTokens" not in usage:
                missing += 1
            for field in ("totalTokens", "inputTokens", "outputTokens", "cacheReadTokens"):
                if isinstance(usage.get(field), int):
                    tokens[field] += usage[field]
            if key in starts:
                model_ms += now - starts.pop(key)
        elif event == "tool/call":
            tools[data["name"]] += 1
            calls.setdefault(key, now)
        elif event == "step/end" and key in calls:
            tool_ms += now - calls.pop(key)
    return dict(
        steps=steps,
        tools=dict(tools),
        model_phase_seconds=round(model_ms / 1000, 2),
        tool_phase_seconds=round(tool_ms / 1000, 2),
        usage=dict(tokens),
        unknown_usage=missing,
    )


def inspect(directory):
    import zstandard

    with closing(
        sqlite3.connect((directory / "jobs.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        jobs = {
            j: (sid, round(end - start, 2))
            for j, sid, start, end in db.execute("SELECT id,session_id,created,updated FROM jobs")
        }
    root = native_path((directory / "dsh-home/sessions").resolve())
    for path in root.rglob("session.v4.jsonl.zstd"):
        import io

        with (
            path.open("rb") as source,
            zstandard.ZstdDecompressor().stream_reader(source) as stream,
        ):
            lines = io.TextIOWrapper(stream, encoding="utf8")
            header = json.loads(next(lines))
            job = Path(header["cwd"]).name
            if job not in jobs or jobs[job][0] != header["id"]:
                continue
            yield dict(
                job=job,
                job_seconds=jobs[job][1],
                **profile(json.loads(line) for line in lines if line.strip()),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("jobs", type=Path)
    args = parser.parse_args()
    print(json.dumps(list(inspect(args.jobs)), indent=2))
