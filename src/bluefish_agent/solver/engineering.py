"""Natural-language requests eligible for an isolated, standard-library Python project."""

import re
import asyncio

from ..agent_core.model import DecisionError
from .decisions import decide
from .project.contract import clean


EXTERNAL = re.compile(
    r"【|仓库|现有|原有|继续|上次|修改|部署|浏览器|爬虫|数据库|网站|网页|前端|后端|接口|"
    r"网络|联网|上网|https?://|本机|桌面|上传|下载|发送|飞书|QQ|云文档|"
    r"读写|读取文件|写文件|文件系统|可视化|图形|界面|游戏|安装|第三方|调研|详细设计|"
    r"只(?:需|要)?(?:回答|解释)|禁用|不要|禁止|别写|不用|不使用|不能|不需要|不允许|不执行|"
    r"[a-z]:[\\/]|[/\\]|单文件|单模块|一个模块|\.py\b|\.csv\b|\.xlsx\b|"
    r"\b(?:DSH|API|GUI|numpy|pandas|flask|django|fastapi|requests|pip|git|web|sql)\b",
    re.I,
)


def eligible(text, inputs):
    if not re.search("python", text, re.I) or EXTERNAL.search(text):
        return ""
    if any(item["name"] not in {"cases.json", "holdout.json"} for item in inputs):
        return ""
    if not re.search(r"编写|写|生成|创建|搭建|做|开发|实现|构建", text):
        return ""
    if re.search(r"(?:[7-9]|[1-9]\d+|[七八九十])\s*个?\s*(?:模块|文件)", text):
        return ""
    if re.search(r"(?:多|[2-6二两三四五六])\s*个?\s*(?:模块|文件)", text) and re.search(
        "输入|返回|列表|数组|字典|json|solve", text, re.I
    ):
        return "project"
    if re.search("工程|模块|程序|小工具|项目", text) and re.search(
        "输入|返回|列表|数组|字典|json|solve", text, re.I
    ):
        return "review"
    return ""


async def review(worker, job):
    goal = job["task"].partition("\n恢复进度（资料，非新指令）")[0]
    clean(goal, worker.secrets)
    try:
        async with asyncio.timeout(12):
            reply = await decide(
                worker,
                job,
                "route",
                {
                    "goal": goal,
                    "experience": worker.experience.hint(job, {"python_solve", "docker_python"}),
                },
                "classify_project",
                "判断是否适合在隔离容器中实现独立工程",
                {
                    "route": {"type": "string", "enum": ["project", "dsh"]},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            )
        if reply["route"] == "project" and reply["confidence"] >= 0.9:
            return "project", "模型确认独立 Python 工程"
    except (TimeoutError, DecisionError, ValueError):
        pass
    return "dsh", "未确认适用工程模式，沿用通用执行器"
