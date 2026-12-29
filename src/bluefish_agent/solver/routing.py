"""Select exactly once, before touching either execution backend."""

from pathlib import Path
import re

from ..agent_core.planning import complex_goal
from ..agent_core.jobs import ROUTES
from ..agent_core.checkpoints import engine_for
from ..task_context import context, input_items
from ..workflows.computer import detect
from .collaboration import scope as collaboration
from .collaboration.continuation import waiting
from .registry import READABLE
from .repository import MARK
from .project import marker
from .engineering import eligible, review
from .container_policy import requested

COMPLEX = re.compile(
    r"【(?:DSH|并行规划|直接执行)】|仓库|源代码|编程|脚本|部署|爬虫|单元测试|"
    r"浏览器|命令行|终端|搜索网页|上网|联网|https?://|修改原|原地修改|"
    r"生成.{0,8}(?:PDF|PPT|图片)|\.(?:py|js|go|rs|sh|exe|pptx|zip)\b|"
    r"写入云文档|发布到|申请权限|发给同事|删除文件|上传到|[a-z]:[\\/]",
    re.I,
)
DELIVERABLE = re.compile(
    r"\.(?:json|md|txt|csv|xlsx|docx)\b|(?:生成|输出|转成|整理成|导出|保存为?).{0,10}(?:表格|报告|文档|Excel|Word|Markdown|CSV|JSON)",
    re.I,
)
SIMPLE = re.compile(
    r"统计|计算|求和|分组|平均|筛选|排序|汇总|提取|抽取|转换|整理|摘要|总结|格式化|去重|合并|转成|转为|导出|生成表格"
)


def select(goal, spec, inputs, *, attached=False, engineering=True):
    goal = goal.split("\n恢复进度（资料，非新指令）")[0]
    if MARK in goal:
        return "repository", "授权仓库隔离修复"
    if marker(goal):
        return "project", "独立 Python 工程"
    forced = "【自研执行】" in goal or requested(goal)
    if (
        spec.get("parent_id")
        or spec.get("workflow_kind")
        or spec.get("origin") == "goal"
        or attached
    ):
        return "dsh", "保留原任务或项目执行环境"
    decision_text = re.sub(r"(?:无需|不需要|禁止|不使用|不)(?:联网|上网|访问网络)", "", goal)
    if engineering and not forced and (route := eligible(goal, inputs)):
        return route, "独立 Python 工程" if route == "project" else "需判断工程范围"
    if (
        detect(goal)
        or COMPLEX.search(decision_text)
        or re.search(r"(?:保存为|输出|生成|另存为).{0,40}\.pdf\b", goal, re.I)
    ):
        return "dsh", "工作流或外部工具需求"
    if any(Path(x["name"]).suffix.lower() not in READABLE for x in inputs):
        return "dsh", "附件格式超出文件工具范围"
    if forced:
        return "solver", "明确指定文件与计算执行器"
    if collaboration.eligible(goal, inputs):
        return "collaboration", "附件协作与独立核验"
    if complex_goal(goal):
        return "dsh", "保留多智能体规划"
    request = goal
    for source in inputs:
        request = request.replace(source["name"], "")
    if DELIVERABLE.search(request) and SIMPLE.search(goal) and (inputs or re.search(r"\d", goal)):
        return "solver", "独立的文件与计算任务"
    return "dsh", "保留通用执行能力"


class RoutedExecutor:
    def __init__(self, store, dsh, solver, attached=None):
        self.store, self.dsh, self.solver, self.attached = store, dsh, solver, attached
        self.active = {}
        self.stopping = False
        self.scheduler = None

    def plan(self, job, spec):
        files = input_items(self.store, job["scope"], spec.get("input_ids", []))
        attached = self.attached and self.attached(job["scope"], spec.get("project_id", ""))
        with self.store.db() as db:
            checkpoint = engine_for(db, job["id"])
            if not checkpoint and waiting(db, spec.get("parent_id"), job["scope"]):
                return "collaboration", "补充材料后继续核验", attached
            prior = (
                db.execute(
                    """SELECT 1 FROM project_runs r JOIN jobs j ON j.id=r.job
                   WHERE r.job=? AND j.scope=? AND r.channel=? AND j.state='completed'""",
                    (spec.get("parent_id", ""), job["scope"], self.solver.metrics.channel),
                ).fetchone()
                if spec.get("parent_id")
                else None
            )
        if checkpoint:
            return checkpoint, "恢复原执行检查点", attached
        if (
            prior
            and not marker(job["task"])
            and not attached
            and not spec.get("workflow_kind")
            and spec.get("origin") != "goal"
            and not re.search(
                r"【|上传|发布|部署|仓库|联网|浏览器|本机|桌面|https?://|[a-z]:[\/]",
                job["task"],
                re.I,
            )
        ):
            return "project", "延续已验收的 Python 工程", attached
        route, reason = select(
            job["task"], spec, files, attached=attached, engineering=bool(self.solver.docker)
        )
        return route, reason, attached

    def lanes(self, job, spec):
        executor = spec.get("executor", "computer")
        if executor == "dialogue":
            return ("desktop", "isolated")
        if executor != "computer":
            return ("desktop",)
        try:
            route, _, _ = self.plan(job, spec)
        except ValueError:
            return ("desktop", "isolated")
        return ROUTES[route].lanes

    async def run_job(self, job):
        job = self.store.get(job["id"], job["scope"])
        if job["state"] not in {"running", "cancelling"}:
            return
        spec = context(self.store, job["id"])
        selected, reason, attached = self.plan(job, spec)
        goal = job["task"].split("\n恢复进度（资料，非新指令）")[0]
        if collaboration.MARKER in goal and selected != "collaboration":
            self.store.finish(
                job["id"], "failed", error="自主协作仅支持独立附件任务，请分开提交工程或外部操作"
            )
            return
        if selected == "collaboration" and attached:
            self.store.finish(job["id"], "failed", error="协作任务执行条件已变化，请核对后重新提交")
            return
        if selected == "review" and not self.stopping and not job["cancel"]:
            selected, reason = await review(self.solver, job)
        if self.stopping or self.store.get(job["id"], job["scope"])["cancel"]:
            self.store.finish(job["id"], "interrupted", error="已停止执行")
            return
        if selected == "project" and (
            attached or spec.get("origin") == "goal" or "【DSH】" in job["task"]
        ):
            self.store.finish(
                job["id"], "failed", error="工程模式仅支持独立任务，不会修改仓库或改派 DSH"
            )
            return
        if selected == "dsh" and ("【自研执行】" in job["task"] or requested(job["task"])):
            self.store.finish(job["id"], "failed", error=reason + "，无法仅用自研工具执行")
            return
        if self.scheduler and spec.get("executor") != "dialogue":
            self.scheduler.select(job["id"], ROUTES[selected].lanes[0])
        self.store.trace(job["id"], "executor_route", selected + " " + reason)
        worker = (
            self.solver
            if selected in {"solver", "project", "repository", "collaboration"}
            else self.dsh
        )
        self.active[job["id"]] = worker
        try:
            if selected == "collaboration":
                await worker.run_job(job, collaboration=True)
            elif selected == "repository":
                await worker.run_job(job, repository=attached or {})
            elif selected == "project":
                await worker.run_job(job, engineering=True)
            else:
                await worker.run_job(job)
        finally:
            self.active.pop(job["id"], None)

    async def stop(self):
        self.stopping = True
        for worker in {id(w): w for w in self.active.values()}.values():
            await worker.stop()
