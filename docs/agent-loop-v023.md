# v0.23 多附件协作

## 如何使用

QQ 管理员私聊中先发两份 CSV，再发下面的指令。

```text
/附件任务 最近2份 按地区汇总销售额，输出 summary.json 和 report.md
```

默认取一份。明确写「最近2份」至「最近5份」时，从管理员私聊最近 20 条记录中，按交办消息时间向前找五分钟。若数量不足、同名或无法确定时间边界，会要求重新指定。单份材料也可以用「【自主协作】」指定此执行方式。

| 场景 | 示例 |
| --- | --- |
| 双指标跨表统计 | /附件任务 最近2份 【自主协作】将销售额和成本分别求和，输出 totals.json |
| 文档取证 | /附件任务 最近2份 摘录两份资料中的截止日期原文，标明出处和行号，生成 quotes.json |
| 补充字段含义 | /续任务 原任务编号 第二张表的销售额用实付列 |
| 补交附件 | /附件任务 续办 原任务编号 最近2份 已补齐材料，请继续 |

把「原任务编号」替换为 16 位编号。飞书中可以回复带任务标记的追问，保留标记并补充字段含义。收到「谢谢」或「收到」时继续等待。任务有歧义时使用明确标记。发送结果不明时先核对回执。

## 执行边界

- [通用主控](../src/bluefish_agent/agent_core/loop.py)负责计划、依赖检查、并行调度、局部重算与验收。业务策略把结构化建议编译为只读节点。模型没有桌面、发送或写文件权限。原有 DSH、仓库和工程路径继续独立运行。
- [附件策略](../src/bluefish_agent/solver/collaboration/policy.py)提供两个流程。表格支持 CSV 和单工作表 XLSX，每个指标覆盖全部文件，最多两个数值指标、一个分组维度，每份表最多 100 组。合并均值按原始行数计算。公式、非数值、空分组和缺列须处理后再交付。筛选、去重、跨列公式及自定义格式请用原有执行方式。
- 摘录支持 TXT、Markdown、DOCX、可提取文字的 PDF。每份文档给摘录角色最多 3,200 字，长文按关键词选取最多四段。每份最多四条连续引文，每条最多 220 字。行号对应提取出的正文，扫描件需要先做文字识别。长文检索可能漏掉相关内容。
- 交付格式为 JSON、Markdown 或纯文本。文件名 result.json 由系统保留。模型参数仍限制为 32,000 字符。本地报告由固定模板生成，最多 100 万字符，经过路径、类型、字节回读、哈希和显式验收规则检查。
- 规划和验收使用同一模型的不同请求。独立验收角色检查业务要求与选列，本地程序逐行复算数值或验证原文位置。语义判断仍可能出错。表格只把目标、文件名、表头、行数和绑定等元数据给模型，文档模式会把选中片段及待审引文发给配置的模型。任务库会保存计划、选中的引文和汇总值，应按资料敏感级别管理。
- 默认最多 3 轮、每轮 12 个节点、3 路并行，10 次模型请求、48,000 Token 预算、每次执行限时 120 秒。并行请求按输入字节和最大输出预留，返回后按模型用量结算，缺回执时计入预留量。实际计费以供应商为准。可重试的临时网络故障最多追加一次请求。
- 待补充的执行释放资源，按原任务续办时创建关联执行，继承同渠道、同账号、同项目、同会话的原要求和附件。执行中断只在已落库的安全边界恢复。在途调用、被取消或损坏的快照不会自动重放。飞书的分享、等待、通知与回执仍由飞书层管理。

## 实测与复现

[逐次实测数据](../benchmarks/agent-v023-results.json)使用 deepseek-flash 和本机临时任务库。数据均为合成材料，未测真实账号收发。普通用例计时覆盖主控领取至本地执行结束，不含用户上传与聊天平台送达。

| 场景 | 结果 |
| --- | --- |
| 两份表按地区汇总 | 列名不同、行数分别为 3 和 1，得到合计 400、均值 100 |
| 调整错误计划 | 分别注入不存在的列、将销售额误选成成本。两次都在第二轮修正，均复用一个正确分支 |
| 五表共五万行 | 首次因本地报告误用模型参数长度限制，未交付。修复后通过，10 个统计节点，3.559 秒、2,271 Token |
| 缺字段或附件、补充后续办 | 进入待补充，空附件未调用模型。补交后成功验收 |
| 验收前终止进程 | 新进程从核验阶段恢复，累计只规划一次、执行两条统计分支，两个文件各登记一次。0.794 秒仅为恢复耗时 |

五份文档摘录使用同一套输入和断言，按串行、并行、并行、串行、串行、并行的顺序运行。每次都通过原文和行号检查，每次 7 个模型请求、4,605 Token。串行中位数 3.996 秒，三路并行 2.697 秒，减少 32.5%。这组小样本不能代表其他任务的总体加速。

离线检查需要安装项目的 solver 依赖。QQ 宿主检查另需 MaiBot SDK，使用模拟收发。

```powershell
python -m unittest discover -s tests -p "test_agent_loop*.py"
python examples/verify_qq_collaboration.py
```

以下命令会调用付费模型。运行目录须为新目录，恢复阶段沿用对应的 seed 目录。seed 仅在隔离测试进程使用，预期退出码 73。

```powershell
python examples/collaboration_acceptance.py --config model_config.toml --case batch --width 1 --root artifacts/serial-1
python examples/collaboration_acceptance.py --config model_config.toml --case batch --width 3 --root artifacts/parallel-1
python examples/collaboration_acceptance.py --config model_config.toml --case wrong_metric --root artifacts/revise-1
python examples/collaboration_acceptance.py --config model_config.toml --case large --root artifacts/large-1
python examples/collaboration_acceptance.py --config model_config.toml --phase seed --root artifacts/restart-1
python examples/collaboration_acceptance.py --config model_config.toml --phase resume --root artifacts/restart-1
```
