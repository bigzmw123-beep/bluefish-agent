# v0.22 运行时与任务续办

## 电脑任务的共用边界

QQ 与飞书的电脑任务复用 [状态规则和执行资源](../src/bluefish_agent/agent_core/jobs.py)、[检查点](../src/bluefish_agent/agent_core/checkpoints.py) 和[路由器](../src/bluefish_agent/solver/routing.py)。飞书的等待同事、申请权限和回传仍由飞书业务层管理。QQ 继续按当前项目筛选历史。平台账号、会话和存储路径保持隔离。任务执行完成和对方收到消息分别记录。

| 状态或执行方式 | 重启时的处理 |
| --- | --- |
| 仍持有活动租约 | 由持有者继续执行 |
| 已完整保存的工程或仓库步骤 | 校验后按原执行器重新入队 |
| 仓库候选代码已保存 | 继续容器复测，保留已用轮次和失败摘要 |
| 仓库版本已验收 | 重建并校验补丁，已有同内容交付包可以复用 |
| DSH、普通文件任务、在途调用、取消中或快照损坏 | 标记中断，等待核对，不自动重放 |
| 消息发送中且未取得回执 | 标记结果未知，不自动补发 |

新增 repository_runs 表，原 project_runs 保持字段和摘要算法兼容。初始化任务库时按需建表。仓库检查点保留改动源码、候选及故障摘要，需按仓库源码的敏感级别管理本地任务库。恢复时校验作用域、渠道、项目、任务、授权副本、Git 提交、测试路径和容器镜像。发送结果不明时仍需查实际回执。

## QQ 任务关联

[续办模块](../src/bluefish_agent/task_intake.py) 先在 SQLite 中限定当前作用域和项目，筛选最近 200 条候选记录。按文件名、任务关键词、中文二字组合选出相关结果，并保留最近两项，最多交给模型 8 条。已完成的纯文字任务可以参与，普通无附件闲聊不参与。只从结果摘要中抽取固定格式名，模型不接收摘要正文。

明确新任务可用「新任务：整理会议纪要」。多项任务都可能匹配时，补充文件名、主题或版本。识别到仍在执行的目标时会提示等待，本版没有把新指令热插入已在跑的任务。显式工程指令沿用原有流程。

## 可复现实验

[逐轮数据及失败编号](../benchmarks/runtime-v022-results.json) 来自真实 deepseek-flash 请求和独立临时任务库。评测检查父任务和是否追问同时正确，不覆盖工作流分类、最终交付、QQ 网络收发或真实用户成功率。

| 样本 | 旧版 | 新版 | 解释 |
| --- | --- | --- | --- |
| 旧集适用的 35 条 | 27/35 | 28/35，调整后 35/35 | 用于调试，保留中间结果 |
| [新增 30 条](../benchmarks/intake-holdout-v022.json)首轮 | 21/30 | 29/30 | 旧版含两次请求异常，新版漏掉空项目中的历史版本指代 H23 |
| 同一批 30 条复测 | 23/30 | 28/30 | 补充空项目指代规则后 H23 通过，H14 和 H18 请求报错，均计失败 |

新样本由开发过程中手工编写，共用模拟历史，首次运行前冻结。复测使用过的题目不再视为新样本。旧版第二次运行在写出报告后出现线程池退出等待警告。所有轮次未观察到跨项目误选，样本数有限。未用重跑成功替换失败记录。

```powershell
python benchmarks/run_intake_production.py --local-config model_config.toml --dataset benchmarks/intake-holdout-v022.json --output artifacts/intake-new-01
python examples/repository_acceptance.py --config model_config.toml --root artifacts/resume-new-01 --phase seed
python examples/repository_acceptance.py --config model_config.toml --root artifacts/resume-new-01 --phase resume
```

实测命令会调用付费模型。每轮使用全新目录，恢复时沿用对应的 seed 目录。仓库验收要求本地具有 [v0.21 验收样本所用提交](repository-repair.md) 和已配置的 local Docker。seed 仅用于隔离测试进程，候选代码落库后以 73 退出。resume 在新进程中恢复原作业，整个任务只跑一次基线、调用一次模型、登记一次文件事件。11 项测试通过，补丁另行重放后同组 11 项也通过。记录中的 2.195 秒只覆盖恢复阶段主控处理，不含首次运行和额外复验。

下一步优先补充真实对话中的任务关联评估、模型暂时不可用时的处理，以及跨日等待任务的恢复测试。
