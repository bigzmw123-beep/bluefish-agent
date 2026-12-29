"""Isolated numeric solver. Reads one task, writes only into a new output directory."""

import argparse
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import statistics
import time
import tomllib
import urllib.request

PROMPT = """为分组数值统计选择操作，只返回JSON。输入已由本机按组提取。不要写程序、填计算结果或路径。
支持 sum,count,mean,min,max。全体平均必须使用all组。严格保留用户指定的字段名，输出只含指定字段，检查说明会列出各组总分和人数。
返回 {"action":"compute","fields":{"用户字段名":["组名或all","操作"]}}。无法满足时仅返回 {"action":"unsupported"}。"""


def parse(task):
    number = r"[-+]?\d+(?:\.\d+)?"
    groups = {}
    for m in re.finditer(
        rf"([甲乙丙丁戊己庚辛壬癸A-Z])组(?:得分|分数|数据)?(?:为|是|[:：])\s*({number}(?:\s*、\s*{number})*)(?=[，。；;\s]|$)",
        task,
    ):
        if m[1] in groups:
            raise ValueError("重复组")
        groups[m[1]] = [Decimal(x.strip()) for x in m[2].split("、")]
    names = re.search(r"字段(?:为)?\s*([a-zA-Z_]\w*(?:\s*、\s*[a-zA-Z_]\w*)*)", task, re.ASCII)
    if not groups or not names:
        raise ValueError("需要明确分组及输出字段")
    fields = [x.strip() for x in names[1].split("、")]
    if len(set(fields)) != len(fields):
        raise ValueError("字段重复")
    return groups, fields


def calculate(groups, fields, plan):
    if (
        plan.get("action") != "compute"
        or not isinstance(plan.get("fields"), dict)
        or set(plan["fields"]) != set(fields)
    ):
        raise ValueError("不支持的任务或字段不一致")
    sources = {**groups, "all": [x for xs in groups.values() for x in xs]}
    ops = {"sum": sum, "count": len, "mean": statistics.mean, "max": max, "min": min}
    output = {}
    for field in fields:
        pair = plan["fields"][field]
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(x, str) for x in pair)
        ):
            raise ValueError("操作结构错误")
        group, op = pair
        group = group.removesuffix("组")
        if group not in sources or op not in ops:
            raise ValueError("未知操作或分组")
        value = ops[op](sources[group])
        output[field] = int(value) if int(value) == value else float(value)
        if not math.isfinite(output[field]):
            raise ValueError("数值越界")
    return output


def solve(task, provider, model, directory):
    start = time.perf_counter()
    groups, fields = parse(task)
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {"goal": task, "groups": list(groups), "fields": fields}, ensure_ascii=False
                ),
            },
        ],
        "temperature": 0,
        "thinking": {"type": "disabled"},
        "max_tokens": 500,
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        provider["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + provider["api_key"],
        },
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        request, timeout=30
    ) as response:
        reply = json.load(response)
    plan = json.loads(reply["choices"][0]["message"]["content"])
    output = calculate(groups, fields, plan)
    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "scores.json"
    path.write_text(json.dumps(output, indent=2, allow_nan=False), "utf8")
    saved = json.loads(path.read_text("utf8"))
    if saved != output:
        raise ValueError("文件回读不一致")
    lines = ["# 核验记录", ""]
    for name, xs in groups.items():
        lines.append(f"- {name}组共 {len(xs)} 人，合计 {sum(xs)} 分")
    lines += [
        "",
        f"全体 {sum(map(len, groups.values()))} 人，合计 {sum(map(sum, groups.values()))} 分。",
        "",
    ]
    for field, value in saved.items():
        group, op = plan["fields"][field]
        lines.append(f"- {field} 使用 {group} 的 {op}，回读值为 {value}")
    (directory / "checks.md").write_text("\n".join(lines), "utf8")
    return {
        "seconds": round(time.perf_counter() - start, 3),
        "usage": reply.get("usage", {}).get("total_tokens"),
        "output": saved,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("task", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = tomllib.loads(args.config.read_text("utf8"))
    provider = next(p for p in config["api_providers"] if p["name"] == "DeepSeek")
    model = next(
        m["model_identifier"]
        for m in config["models"]
        if m.get("api_provider") == "DeepSeek" and "flash" in m.get("name", "")
    )
    print(solve(args.task.read_text("utf-8-sig"), provider, model, args.output))
