"""Scoped, immutable code history. Only completed, verified jobs may be parents."""

from ...task_context import context
from . import code_index, contract, testing
from .checkpoint import unpack
from .snapshots import snapshot


def completed(journal, key, project):
    with journal.store.db() as db:
        row = db.execute(
            """SELECT r.* FROM project_runs r JOIN jobs j ON j.id=r.job
            JOIN task_context t ON t.job=j.id
            WHERE r.job=? AND j.scope=? AND j.state='completed' AND r.busy=0
            AND coalesce(json_extract(t.data,'$.project_id'),'')=?""",
            (key, journal.scope, project),
        ).fetchone()
    if not row:
        raise ValueError("找不到本项目的已交付版本")
    state = unpack(row, journal.scope, journal.channel)
    if state["stage"] != "verified" or state["verified"] != testing.fingerprint(state):
        raise ValueError("历史版本校验失败")
    return state


def history(journal, key, project, limit=10):
    result = []
    while key and len(result) < limit:
        state = completed(journal, key, project)
        version = state.get("version", {})
        result.append((key, version.get("number", 1), state))
        key = version.get("parent", "")
    return result


def summary(journal, key, project):
    return "\n".join(
        f"v{number} {ref} {state['description'][:60]}"
        for ref, number, state in history(journal, key, project)
    )


def revise(worker, job, spec, journal, ref, goal, rollback=""):
    project = spec.get("project_id", "")
    previous = completed(journal, ref, project)
    inherited = context(journal.store, ref).get("input_ids", [])
    fresh = [x for x in spec.get("input_ids", []) if x not in inherited]
    if fresh:
        raise ValueError("续改暂不接受新增附件")
    source = previous
    if rollback and rollback != ref:
        source = next((s for k, _, s in history(journal, ref, project, 100) if k == rollback), None)
        if not source:
            raise ValueError("目标版本不在当前工程历史中")
    if source["image"] != worker.docker.image_id:
        raise ValueError("工程镜像已变更")
    contract.clean([source, goal], worker.secrets)
    common = dict(
        base=ref,
        stage="test" if rollback else "plan",
        image=source["image"],
        files=source["files"],
        modules=source["modules"],
        description=source["description"],
        skills=code_index.learned(source),
        feedback="",
        verified="",
        runs=0,
        repairs=0,
        errors=0,
        passed=0,
        acceptance=spec.get("acceptance", []),
    )
    if rollback:
        return dict(
            common,
            restore=rollback,
            goal=source["goal"],
            cases=source["cases"],
            holdout=source.get("holdout", []),
            review_required=source.get("review_required", False),
            case_source=source["case_source"],
            review_source=source.get("review_source", ""),
        )
    if not goal:
        raise ValueError("请描述需要新增或修改的功能")
    return dict(
        common,
        iteration=True,
        goal=goal,
        interface=source["description"],
        regression={"cases": source["cases"], "holdout": source.get("holdout", [])},
        cases=[],
        holdout=[],
        review_required=worker.independent_review,
        case_source="历史回归及本轮规划",
        review_source="历史验收及本轮复算",
    )


def merge(state):
    if not state.get("iteration") or state.get("merged"):
        return
    old = state["regression"]
    # No private input is copied into the public examples or model diagnostics.
    for row in state["cases"]:
        if any(testing.equal(c["input"], row["input"]) for c in old["holdout"]):
            raise ValueError("新样例与历史独立用例冲突")
    for row in state["holdout"]:
        if any(testing.equal(c["input"], row["input"]) for c in old["cases"] + state["cases"]):
            raise ValueError("独立用例不可复用公开输入")
    merged = {}
    for kind in ("cases", "holdout"):
        combined = list(old[kind])
        for row in state[kind]:
            match = next((c for c in combined if testing.equal(c["input"], row["input"])), None)
            if match and not testing.equal(match["expected"], row["expected"]):
                raise ValueError("新样例与历史输出冲突")
            if not match:
                combined.append(row)
        if len(combined) == len(old[kind]) and state[kind]:
            raise ValueError("本次迭代需要新的验收样例")
        merged[kind] = combined
    state.update(merged)
    state["merged"] = True


def publish(journal, project, state):
    parent = state.get("base", "")
    key = journal.job
    root = key
    number = 1
    base = ""
    if parent:
        prior = completed(journal, parent, project)
        version = prior.get("version", {})
        root = version.get("root", parent)
        number = version.get("number", 1) + 1
        base = version.get("commit", "")
        if not base:
            base, _ = snapshot(
                journal.store.directory,
                root,
                parent,
                prior["files"],
                created=journal.store.get(parent, journal.scope)["created"],
            )
    commit, changes = snapshot(
        journal.store.directory,
        root,
        key,
        state["files"],
        base,
        journal.store.get(key, journal.scope)["created"],
    )
    state["version"] = dict(
        id=key,
        root=root,
        parent=parent,
        number=number,
        commit=commit,
        changes=changes,
        restored_from=state.get("restore", ""),
    )
    state.pop("regression", None)
    state["index"] = code_index.build(state["files"])
    state["skills"] = code_index.learned(state)
