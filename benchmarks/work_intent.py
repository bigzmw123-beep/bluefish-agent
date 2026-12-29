"""Frozen synthetic routing cases. Optional configured model, never reads real conversations."""

import argparse
import json
import tomllib
from collections import Counter
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from bluefish_agent.business.feishu.message_classifier import MessageClassifier, ACTIONS, PROMPT
from bluefish_agent.agent_core.model import json_decision

TOPICS = "回归报告 接口说明 会议纪要 预算表 产品手册 数据字典 需求清单 部署文档 验收计划 报价单 周报 项目排期 风险清单 测试方案 培训材料 设计说明 日志汇总 版本说明 缺陷列表 采购清单".split()


def cases():
    for i, topic in enumerate(TOPICS):
        a = dict(
            task_id=f"{i + 1:08x}" + "a" * 24,
            goal="整理" + topic,
            relation="requester",
            state="searching",
        )
        b = dict(a, task_id="f" * 32, goal="写代码")
        pair = [b, a] if i % 2 else [a, b]
        key = a["task_id"]
        yield "/任务 生成" + topic, [b], None, "new_task", ""
        yield (
            ["帮我整理", "请汇总", "请帮我查找", "请你生成"][i % 4] + topic,
            [b],
            None,
            "new_task",
            "",
        )
        yield f"周五之前能给我一份{topic}吗", [b], None, "new_task", ""
        yield f"{topic}我自己整理好了，不需要你再处理", [], None, "chat", ""
        yield (
            ["会议取消了", "谢谢", "不用回复", "不用再处理", "不要取消"][i % 5],
            [a],
            None,
            "chat",
            "",
        )
        yield f"{topic}一般应该包含哪些内容？", [], None, "work_question", ""
        yield ["进度", "做完了吗", "怎么样了", "进度如何"][i % 4], [a], None, "status", key
        yield "取消这个任务", pair, key, "cancel", key
        yield "继续刚才那个", pair, None, "clarify", ""
        yield "改成最新版的" + topic, pair, key, "followup", key
        yield "已授权", [dict(a, state="waiting_permission"), b], None, "reply", key
        yield "继续处理" + topic, [a], None, "followup", key


def challenge():
    a = dict(task_id="a" * 32, goal="查找云小栈接口说明", relation="requester", state="searching")
    b = dict(task_id="b" * 32, goal="整理季度回归报告", relation="requester", state="searching")
    for expected, items in {
        "chat": [
            "收到，我下班前自己补",
            "接口人改成小林了，知悉即可",
            "评审推迟到周三了",
            "你先忙，报告不用再看了",
            "最近开发压力有点大",
            "今晚吃啥",
            "刚才说的先不用给我发了，我这边有了",
            "通知一下，明天机房停电",
        ],
        "new_task": [
            "我开会要用，能不能把昨天大家讨论的结论列一下",
            "云小栈那个有使用教程没，丢个链接过来",
            "麻烦把附件的重名人员筛出来",
            "请出一版上线回滚预案，列风险和负责人",
            "我的共享盘里有上季度的预算吗，帮忙找下",
            "抽空看一下最近哪几个接口最慢，给个表",
            "这个表每个地区算个平均数发我",
            "想要个能批量改文件名的脚本",
        ],
        "work_question": [
            "缓存穿透和雪崩怎么区分",
            "Python 的生成器有什么用",
            "幂等接口为什么要有请求号",
            "能讲讲冒烟测试的目的么",
            "测试环境为什么要和生产环境分开",
            "数据库索引是怎么工作的",
            "做需求评审一般关注啥",
            "HTTP 403 是什么意思",
        ],
    }.items():
        for text in items:
            yield text, [], None, expected, ""
    for expected, items in {
        "followup": [
            "接口说明要 V2 的，旧的不用",
            "回归报告再附上一张失败趋势图",
            "云小栈那份只要中文版",
            "季度回归那个再补一列复现概率",
        ],
        "status": [
            "云小栈文档有眉目没",
            "回归报告还差几步",
            "接口说明查得咋样了",
            "这季度的报告弄好没",
        ],
    }.items():
        for i, text in enumerate(items):
            yield text, [b, a], None, expected, [a, b][i % 2]["task_id"]
    for text in ["继续那个", "那个先停停", "之前说的拿到了没", "上次那个发我看看"]:
        yield text, [b, a], None, "clarify", ""
    for text in ["别取消", "会议取消了", "取消按钮我已经改过了", "我去查一下进度，你忙你的"]:
        yield text, [a], None, "chat", ""


def evaluate(model=None, dataset=cases):
    def run(case):
        text, tasks, explicit, expected, target = case
        called = False

        def classify(packet):
            nonlocal called
            called = True
            return model(packet) if model else {"action": "abstain"}

        try:
            result = MessageClassifier(classify).classify(text, tasks, {}, explicit)
            action = result["action"] if model or not called else "abstain"
            selected = result["task_id"]
        except Exception:
            action, selected = "error", ""
            if not called:
                raise
        return dict(
            text=text,
            expected=expected,
            target=target,
            action=action,
            selected=selected,
            model=called,
        )

    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(run, dataset()))
    errors = [r for r in rows if (r["expected"], r["target"]) != (r["action"], r["selected"])]
    return dict(
        total=len(rows),
        correct=len(rows) - len(errors),
        model_needed=sum(r["model"] for r in rows),
        false_new=sum(r["action"] == "new_task" and r["expected"] != "new_task" for r in errors),
        missed_new=sum(r["expected"] == "new_task" and r["action"] != "new_task" for r in errors),
        wrong_target=sum(bool(r["selected"]) and r["selected"] != r["target"] for r in errors),
        expected=dict(Counter(r["expected"] for r in rows)),
        errors=errors,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path)
    parser.add_argument("--challenge", action="store_true")
    args = parser.parse_args()
    model = None
    if args.config:
        config = tomllib.loads(args.config.read_text("utf8"))
        provider = next(p for p in config["api_providers"] if p["name"] == "DeepSeek")
        name = next(
            m["model_identifier"]
            for m in config["models"]
            if m.get("api_provider") == "DeepSeek" and "flash" in m.get("name", "")
        )

        def model(packet):
            return json_decision(provider, name, PROMPT, packet, ACTIONS)

    report = evaluate(model, challenge if args.challenge else cases)
    if model:
        report["model"] = name
    print(json.dumps(report, ensure_ascii=False, indent=2))
