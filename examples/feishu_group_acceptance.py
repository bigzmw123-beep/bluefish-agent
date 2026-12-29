"""Live test app acts as a colleague. Credentials are environment-only.

Creates a private test group with the signed-in personal user, sends tasks and a
CSV as the test application, then verifies task completion and outbound receipts.
Requires the real Feishu service to be running. No ordinary groups are enabled.
"""

import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import time
import urllib.error
import urllib.request

from bluefish_agent.feishu_reader import APIError, LarkCLI, private_root


def main():
    app = os.environ["FEISHU_TEST_APP_ID"]
    secret = os.environ["FEISHU_TEST_APP_SECRET"]
    root = private_root()
    suite = os.environ.get("FEISHU_ACCEPTANCE_SUITE", "group-acceptance")
    if not re.fullmatch(r"[a-z0-9-]{1,40}", suite):
        raise ValueError("Invalid acceptance suite name")
    report_path = root / suite / "live-report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report = (
        json.loads(report_path.read_text(encoding="utf-8"))
        if report_path.exists()
        else {"cases": {}}
    )

    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def api(path, body=None, token=None, method="POST", raw=None, content_type="application/json"):
        payload = (
            raw if raw is not None else json.dumps(body).encode() if body is not None else None
        )
        request = urllib.request.Request(
            "https://open.feishu.cn/open-apis/" + path,
            data=payload,
            headers={
                "Content-Type": content_type,
                **({"Authorization": "Bearer " + token} if token else {}),
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                value = json.load(response)
        except urllib.error.HTTPError as exc:
            value = json.load(exc)
        if value.get("code") != 0:
            report["blocked"] = {
                "path": path.split("?")[0],
                "code": value.get("code"),
                "message": value.get("msg"),
            }
            save()
            raise RuntimeError(
                "Live API blocked: " + str(value.get("code")) + " " + str(value.get("msg"))
            )
        return value

    token = api("auth/v3/tenant_access_token/internal", {"app_id": app, "app_secret": secret})[
        "tenant_access_token"
    ]
    info = api("bot/v3/info/", token=token, method="GET")
    bot = info.get("bot", info.get("data", {}).get("bot", {}))
    cli = LarkCLI(
        Path(
            os.environ.get(
                "BLUEFISH_LARK_CLI",
                "D:/QQ-AI/tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe",
            )
        ),
        root,
    )
    account, _ = cli.account()
    status = cli.call("auth", "status", "--json")
    status = status.get("data", status)
    if not status.get("identities", {}).get("user", {}).get("openId"):
        raise RuntimeError("Personal Feishu user is not signed in")
    if report.get("account") and report["account"] != account:
        raise RuntimeError("Personal account changed; use separate acceptance state")
    report["account"] = account
    report["app_id"] = app
    if suite != "group-acceptance" and not report.get("chat_id"):
        base = json.loads((root / "group-acceptance/live-report.json").read_text("utf-8"))
        if base.get("account") != account:
            raise RuntimeError("Existing test group belongs to another account")
        report["chat_id"] = base["chat_id"]
        save()
    if not report.get("chat_id"):
        if report.get("create_attempted") and not report.get("blocked"):
            raise RuntimeError("Previous group creation outcome unknown; inspect before retry")
        report["create_attempted"] = True
        report.pop("blocked", None)
        save()
        # open_id is application-scoped. Create as the signed-in user and invite
        # the test app by app_id; never pass one app's open_id to another app.
        try:
            group = cli._execute(
                (
                    "im",
                    "+chat-create",
                    "--as",
                    "user",
                    "--name",
                    "BlueFish 群聊链路验收",
                    "--type",
                    "private",
                    "--bots",
                    app,
                    "--format",
                    "json",
                )
            )
        except APIError as exc:
            report["blocked"] = {"path": "im/+chat-create", "code": exc.code}
            save()
            raise
        report["chat_id"] = group["data"]["chat_id"]
        save()
    chat = report["chat_id"]
    channel = root / "bluefish-channel"
    policy_path = channel / "group-policy.json"
    policy = (
        json.loads(policy_path.read_text(encoding="utf-8"))
        if policy_path.exists()
        else {"account": account, "groups": []}
    )
    if policy.get("account") != account:
        raise RuntimeError("Group policy belongs to another account")
    if not any(g["chat_id"] == chat for g in policy["groups"]):
        policy["groups"].append(
            {
                "chat_id": chat,
                "enabled": True,
                "since": time.time() - 5,
                "test_bot_ids": [v for v in (app, bot.get("open_id")) if v],
            }
        )
    policy_path.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")

    def send_case(case, text=None, file_key=None):
        if case in report["cases"]:
            saved = report["cases"][case]
            if saved.get("message_id"):
                return saved["message_id"]
            if saved.get("state") != "rejected":
                raise RuntimeError(case + " send outcome unknown; inspect before retry")
        namespace = "" if suite == "group-acceptance" else suite
        key = hashlib.sha256((chat + namespace + case).encode()).hexdigest()[:32]
        body = {
            "receive_id": chat,
            "msg_type": "file" if file_key else "text",
            "content": json.dumps(
                {"file_key": file_key} if file_key else {"text": text}, ensure_ascii=False
            ),
            "uuid": key,
        }
        report["cases"][case] = {"state": "sending", "body": body}
        save()
        try:
            result = api("im/v1/messages?receive_id_type=chat_id", body, token)
        except RuntimeError:
            report["cases"][case]["state"] = "rejected"
            save()
            raise
        mid = result["data"]["message_id"]
        report["cases"][case].update(message_id=mid, state="sent")
        save()
        return mid

    def wait_task(case):
        mid = report["cases"][case]["message_id"]
        end = time.monotonic() + (900 if os.environ.get("FEISHU_LONG_TASK") == "1" else 240)
        while time.monotonic() < end:
            with sqlite3.connect(channel / "teleagent-inbox.sqlite3") as db:
                row = db.execute(
                    "SELECT task_id,state,result FROM tasks WHERE account=? AND message_id=?",
                    (account, mid),
                ).fetchone()
            if row and row[1] == "completed":
                with sqlite3.connect(channel / "teleagent-inbox.sqlite3") as db:
                    if os.environ.get("FEISHU_REQUIRE_SPECIALISTS") == "1":
                        runs = db.execute(
                            "SELECT agent,state,model_calls FROM specialist_runs WHERE account=? AND task=? ORDER BY created",
                            (account, row[0]),
                        ).fetchall()
                        assert runs, "Task completed outside the new multi-agent runtime"
                        children = db.execute(
                            "SELECT agent,state,model_calls FROM specialist_tasks WHERE channel='feishu' AND account=? AND parent=? ORDER BY created",
                            (account, row[0]),
                        ).fetchall()
                        assert children, "No persistent specialist task was created"
                        report["cases"][case]["child_tasks"] = [
                            {"agent": role, "state": state, "model_calls": calls}
                            for role, state, calls in children
                        ]
                        report["cases"][case]["specialists"] = [
                            {"agent": role, "state": state, "model_calls": calls}
                            for role, state, calls in runs
                        ]
                    execution = db.execute(
                        "SELECT job,scope FROM executions WHERE account=? AND task=?",
                        (account, row[0]),
                    ).fetchone()
                    if case == "T03":
                        plan = json.loads(
                            db.execute(
                                "SELECT data FROM agent_plans WHERE account=? AND task=?",
                                (account, row[0]),
                            ).fetchone()[0]
                        )
                        evidence = [
                            step["result"]
                            for step in plan["steps"]
                            if step.get("tool") == "group_announcement"
                        ]
                        assert evidence, "Completion without an actual announcement read"
                        report["cases"][case]["announcement_read_verified"] = True
                files = 0
                if execution:
                    from bluefish_agent.assistant import JobStore

                    job = JobStore(channel / "jobs").get(*execution)
                    verified = []
                    for artifact in job.get("artifacts", []):
                        path = channel / "workspaces" / job["id"] / artifact["relative_path"]
                        raw = path.read_bytes()
                        assert hashlib.sha256(raw).hexdigest() == artifact["sha256"]
                        if case == "T01" and path.name == "group_acceptance.md":
                            assert b"GROUP_ACCEPTANCE_OK" in raw
                            verified.append(path.name)
                        if case == "T02" and path.name == "group_stats.json":
                            stats = json.loads(raw.decode("utf-8-sig"))
                            assert stats["data_rows"] == 2 and stats["score_sum"] == 30
                            verified.append(path.name)
                        key = (
                            "file-"
                            + hashlib.sha256(
                                (account + row[0] + job["id"] + artifact["relative_path"]).encode()
                            ).hexdigest()[:32]
                        )
                        with sqlite3.connect(root / "outbound.sqlite3") as db:
                            files += db.execute(
                                "SELECT count(*) FROM requests WHERE account=? AND request_id=? AND state='sent'",
                                (account, key),
                            ).fetchone()[0]
                    if case in ("T01", "T02"):
                        assert verified and files, (
                            "Missing verified artifact or real file-send receipt"
                        )
                    report["cases"][case]["verified_artifacts"] = verified
                    if case == "T02" and os.environ.get("FEISHU_LONG_TASK") == "1":
                        from verify_csv_acceptance import verify

                        report["cases"][case]["independent_verification"] = verify(
                            channel / "workspaces" / job["id"]
                        )
                report["cases"][case].update(
                    state="completed", task_id=row[0], result=row[2], group_file_receipts=files
                )
                save()
                return
            if row and row[1] in ("reply_failed", "cancelled"):
                break
            time.sleep(2)
        report["cases"][case]["state"] = "not_completed"
        save()
        raise RuntimeError(case + " did not complete; inspect live task status")

    send_case(
        "T01",
        "/任务 生成 group_acceptance.md，内容必须包含 GROUP_ACCEPTANCE_OK，实际读取检查后交付。",
    )
    wait_task("T01")
    duplicate = api("im/v1/messages?receive_id_type=chat_id", report["cases"]["T01"]["body"], token)
    assert duplicate["data"]["message_id"] == report["cases"]["T01"]["message_id"]
    with sqlite3.connect(channel / "teleagent-inbox.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM tasks WHERE account=? AND message_id=?",
                (account, duplicate["data"]["message_id"]),
            ).fetchone()[0]
            == 1
        )
    report["cases"]["T04"] = {
        "state": "completed",
        "assertion": "same uuid -> same message -> one task",
    }
    save()
    if not report.get("file_key"):
        boundary = "BlueFishBoundary"
        csv = b"name,score\na,10\nb,20\n"
        raw = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file_type"\r\n\r\nstream\r\n--{boundary}\r\nContent-Disposition: form-data; name="file_name"\r\n\r\ngroup_fixture.csv\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="group_fixture.csv"\r\nContent-Type: text/csv\r\n\r\n'.encode()
            + csv
            + f"\r\n--{boundary}--\r\n".encode()
        )
        report["file_key"] = api(
            "im/v1/files",
            token=token,
            raw=raw,
            content_type="multipart/form-data; boundary=" + boundary,
        )["data"]["file_key"]
        save()
    send_case("F01", file_key=report["file_key"])
    long_task = os.environ.get("FEISHU_LONG_TASK") == "1"
    prompt = "/任务 读取本群刚发的 group_fixture.csv，统计数据行数和score合计，生成 group_stats.json，字段为 data_rows 和 score_sum，读取核对后交付。"
    if long_task:
        prompt += (
            "这是一个完整的长任务：基于该群文件开发纯Python标准库CSV分析工具csv_analyzer.py，"
            "提供analyze(path)和命令行入口。analyze返回data_rows、score_sum、score_mean、invalid_rows；"
            "缺少score列必须ValueError；空文件必须ValueError；仅表头返回0行0合计且均值为None；"
            "空分数、非数字、NaN、Infinity作为无效行跳过；负数和小数有效。data_rows仅统计有效行。"
            "写test_csv_analyzer.py，至少15个有实际断言的unittest覆盖正常、异常、边界与命令行；"
            "运行测试并修复所有失败。写README.md包含用法和设计，写acceptance_report.md包含实际命令、"
            "真实通过数量、已知限制。最终根目录保留上述文件及group_stats.json，实际读取检查并回传。"
            "不要调用网络、不要安装依赖，不可用固定结果代替CSV计算。"
        )
    send_case("T02", prompt)
    wait_task("T02")
    send_case("T03", "/任务 读取本群公告；如果公告为空请明确说明，不要编造。")
    wait_task("T03")
    report.pop("blocked", None)
    save()
    print(
        json.dumps(
            {"chat_id": chat, "cases": {k: v["state"] for k, v in report["cases"].items()}},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
