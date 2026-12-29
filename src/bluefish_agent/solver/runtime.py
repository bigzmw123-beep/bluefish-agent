"""Bounded read / compute / write / verify loop on an already claimed BlueFish job."""

import asyncio
import json
import time
import threading
from dataclasses import replace
from pathlib import Path

from ..agent_core.loop import Clarify, NeedsInput
from ..supervisor.graph import PlanStopped
from ..agent_core.model import DecisionError, InvalidDecision
from ..agent_core.model_telemetry import ModelTelemetry
from ..assistant import confined
from ..task_context import context, prepare_inputs
from .container_policy import permitted, requested
from .docker_tool import DockerCancelled, DockerUnavailable, DockerLimit
from .experience import Experience
from .decisions import invoke, failure, Exhausted
from .planner import plan
from .project import marker
from .project.runner import execute as execute_project, ProjectError
from .repository import RepoError
from .registry import Registry, ToolContext, for_task
from .verification import Evidence, digest, verify


class Stopped(Exception):
    pass


def begin(store, job):
    # The claim is durable even when the worker dies between a write and its receipt.
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        return bool(
            db.execute(
                """INSERT INTO task_timeline(job,kind,text,created)
               SELECT id,'solver_start','文件与计算执行器',? FROM jobs
               WHERE id=? AND scope=? AND state='running' AND cancel=0
               AND NOT EXISTS(SELECT 1 FROM task_timeline WHERE job=? AND kind='solver_start')""",
                (time.time(), job["id"], job["scope"], job["id"]),
            ).rowcount
        )


def prepare(store, root, job):
    workspace = confined(root, root / job["id"])
    workspace.mkdir(parents=True, exist_ok=False)
    outputs = workspace / "outputs"
    outputs.mkdir()
    inputs = {}
    for entry in prepare_inputs(store, job, workspace, root):
        path = confined(workspace, workspace / entry)
        name = path.name
        n = 1
        while name in inputs:
            n += 1
            name = f"{path.stem}-{n}{path.suffix}"
        inputs[name] = path
    return ToolContext(inputs, outputs)


def bounded(value, limit=4800):
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(text) > limit:
        return {
            "truncated": True,
            "preview": text[:limit],
            "hint": "仅显示部分结果，请分页或缩小范围",
        }
    return value


class Solver:
    def __init__(
        self,
        store,
        workspaces,
        choose,
        tools,
        *,
        channel="local",
        secrets=(),
        steps=10,
        timeout=120,
        docker=None,
        independent_review=False,
        adaptive=False,
        branch_width=3,
        file_tokens=48000,
        project_tokens=96000,
    ):
        self.store, self.root, self.choose = store, Path(workspaces).resolve(), choose
        self.tools = tools
        self.docker = docker
        self.independent_review = independent_review
        self.adaptive = adaptive
        self.branch_width = branch_width
        self.file_tokens, self.project_tokens = file_tokens, project_tokens
        self.experience = Experience(store, channel)
        self.metrics = ModelTelemetry(store.db, channel, "local")
        self.secrets = tuple(s for s in secrets if s)
        self.steps, self.timeout = steps, timeout
        self.stopping = False

    async def stop(self):
        self.stopping = True

    def ensure_running(self, job):
        fresh = self.store.get(job["id"], job["scope"])
        if self.stopping or fresh["cancel"] or fresh["state"] != "running":
            raise Stopped()

    async def run_job(self, job, *, engineering=False, repository=None, collaboration=False):
        job = self.store.get(job["id"], job["scope"])
        key = job["id"]
        if job["cancel"]:
            self.store.finish(key, "cancelled")
            return
        project = repository is None and (engineering or marker(job["task"]))
        if not collaboration and not project and repository is None and not begin(self.store, job):
            return
        try:
            async with asyncio.timeout(300 if project or repository is not None else self.timeout):
                if collaboration:
                    from .collaboration.runner import execute

                    await execute(self, job)
                elif repository is not None:
                    from .repository.runner import execute

                    await execute(self, job, repository)
                elif project:
                    await execute_project(self, job)
                else:
                    await self.solve(job)
        except NeedsInput as exc:
            self.store.trace(key, "agent_loop", json.dumps({"stage": "clarify"}))
            self.store.finish(key, "needs_clarification", error=str(exc))
        except Clarify as exc:
            failure(self, job, "clarify", str(exc))
        except Exhausted as exc:
            failure(self, job, "budget", str(exc) + "，已停止追加调用")
        except RepoError as exc:
            failure(self, job, "repository", str(exc))
        except ProjectError as exc:
            failure(self, job, "project", f"{exc}（工程编号 {key}）")
        except asyncio.CancelledError:
            self.store.finish(key, "interrupted", error="执行被中断，未自动重跑")
            raise
        except (TimeoutError, Stopped, PlanStopped, DockerCancelled):
            failure(
                self,
                job,
                "timeout"
                if not self.stopping and not self.store.get(key, job["scope"])["cancel"]
                else "stop",
                "已停止或达到执行时限，未自动重跑",
                "interrupted",
            )
        except (DockerUnavailable, DockerLimit) as exc:
            failure(
                self,
                job,
                "container_limit" if isinstance(exc, DockerLimit) else "container_unavailable",
                str(exc)[:280] + "。已停止本任务，未切换执行器",
            )
        except DecisionError:
            failure(self, job, "model", "执行模型暂不可用，未切换执行器")
        except Exception as exc:
            self.store.finish(
                key, "failed", error=f"文件与计算任务未完成（{type(exc).__name__}），未自动重跑"
            )

        finally:
            if not collaboration and not project and repository is None:
                self.experience.learn(job)

    async def run_container(self, run, ctx, job, args):
        cancel = threading.Event()

        def cancelled():
            if cancel.is_set() or self.stopping:
                return True
            try:
                self.ensure_running(job)
            except Stopped:
                return True
            return False

        invocation = asyncio.create_task(
            asyncio.to_thread(run, replace(ctx, cancelled=cancelled), **args)
        )
        try:
            return await asyncio.shield(invocation)
        except asyncio.CancelledError:
            cancel.set()
            # Let the CLI force-remove this invocation's own container before returning.
            await asyncio.gather(invocation, return_exceptions=True)
            raise

    async def solve(self, job):
        key = job["id"]
        spec = context(self.store, key)
        if spec.get("parent_id"):
            raise ValueError("续办任务需要原执行上下文")
        self.ensure_running(job)
        ctx = await asyncio.to_thread(prepare, self.store, self.root, job)
        goal = job["task"].split("\n恢复进度（资料，非新指令）")[0]
        tools = self.tools() if callable(self.tools) else self.tools
        tools = permitted(tools, goal, self.docker)
        registry = await asyncio.to_thread(Registry, for_task(tools, ctx, goal))
        hint = self.experience.hint(job, registry.commands)
        mandatory = requested(goal)
        container_tests = 0
        rules = spec.get("acceptance", [])
        evidence, written = Evidence(), {}
        history = []
        calls = 0
        failures = 0
        for turn in range(1, self.steps + 1):
            self.ensure_running(job)
            packet = {
                "goal": goal,
                "inputs": list(ctx.inputs),
                "requirements": rules,
                "steps_left": self.steps - turn + 1,
                "already_read": sorted(evidence.read),
                "written": list(written),
                "observations": history[-5:],
            }
            if hint:
                packet["experience"] = hint
            packet["plan"], schemas = plan(packet, registry.schemas)
            guidance = packet["plan"]
            started = time.monotonic()
            name = "decision"
            status = "rejected"
            error_type = ""
            try:
                tool, args = await invoke(self, job, "solver", packet, schemas)
                self.ensure_running(job)
                run = registry.validate(tool, args)
                name = tool
                if (
                    mandatory
                    and not container_tests
                    and name in {"finish", "write_file", "write_table"}
                ):
                    raise ValueError("必须先用 docker_python 计算并通过至少一条 tests 断言")
                if name == "finish":
                    summary = args["summary"].strip()
                    if not summary or any(s in summary for s in self.secrets):
                        raise ValueError("请提供简短的安全摘要")
                    artifacts, assessment = await asyncio.to_thread(
                        verify,
                        ctx,
                        goal,
                        args["files"],
                        evidence,
                        written,
                        rules,
                        self.secrets,
                    )
                    self.ensure_running(job)
                    assessment["container_assertions"] = container_tests
                    self.store.trace(key, "acceptance", json.dumps(assessment, ensure_ascii=False))
                    if self.store.finish(key, "completed", summary, artifacts=artifacts):
                        status = "verified"
                    return
                if name in {"write_file", "write_table"}:
                    evidence.before_write(ctx)
                calls += 1
                self.store.update(key, "正在处理文件与计算", tool_calls=calls)
                if name == "docker_python":
                    evidence.before_write(ctx)
                    container_tests = 0
                    if mandatory and not args.get("tests", "").strip():
                        raise ValueError("请在 tests 中单独填写 assert 断言")
                    result = await self.run_container(run, ctx, job, args)
                    container_tests = result["tests_passed"]
                    if mandatory and not container_tests:
                        raise ValueError("容器任务需要非空断言")
                else:
                    result = await asyncio.to_thread(run, ctx, **args)
                self.ensure_running(job)
                if name in {"read_file", "table_stats"} and args["name"] in ctx.inputs:
                    if bounded(result).get("truncated"):
                        raise ValueError("结果过长，请减小 limit 或改为不分组统计")
                    evidence.observe(name, args, result)
                if name == "transform_table":
                    evidence.read.add(args["name"])
                    written[args["output"]] = digest(ctx.output(args["output"]))
                if name in {"write_file", "write_table"}:
                    written[args["name"]] = digest(ctx.output(args["name"]))
                history.append(
                    {"tool": name, "name": args.get("name", ""), "result": bounded(result)}
                )
                failures = 0
                status = "ok"
            except (DockerCancelled, DockerUnavailable, DockerLimit) as exc:
                error_type = type(exc).__name__
                raise
            except (InvalidDecision, ValueError) as exc:
                error_type = type(exc).__name__
                error = str(exc)[:240]
                if any(s in error for s in self.secrets):
                    error = "工具参数无效"
                feedback = {"tool": name, "error": error}
                if name in {"python_solve", "docker_python"}:
                    # Make a failed program revisable without retaining source code in SQLite.
                    attempt = {k: args.get(k, "")[:1200] for k in ("code", "tests")}
                    if not any(s in value for s in self.secrets for value in attempt.values()):
                        feedback["prior_attempt"] = attempt
                history.append(feedback)
                failures += 1
                if failures >= 3:
                    break
            finally:
                self.store.trace(
                    key,
                    "solver_step",
                    json.dumps(
                        {
                            "step": turn,
                            "tool": name,
                            "phase": guidance["phase"],
                            "suggested": guidance["next"],
                            "choices": len(schemas),
                            "experience": bool(hint),
                            "status": status,
                            "error_type": error_type,
                            "ms": round(1000 * (time.monotonic() - started)),
                        }
                    ),
                )
        failure(self, job, "step_limit", "达到步骤或纠错上限，未交付未经核验的结果")
