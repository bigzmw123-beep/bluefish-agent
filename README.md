# BlueFish Agent

具备长期记忆、项目续办与可靠任务执行能力的个人助理 Agent。

基于 MaiBot 消息主机与 DSH（DeepSeek Harness，电脑任务执行器），以 QQ 和桌面面板为入口。BlueFish 实现助理协调、记忆检索、工作流验收、任务状态与工具交付；消息主机、模型与底层执行环境为复用组件。

## 架构

```mermaid
flowchart LR
  UI[QQ / 桌面] --> Core[肥鱼：理解与项目任务管理]
  Core <--> Memory[分层记忆 / 混合RAG]
  Core --> Workflow[工作流：阶段与交付验收]
  Workflow --> DSH[DSH：结构化请求执行]
  DSH --> Workflow
  Core --> Tools[MCP能力网关]
  Core --> Git[独立Git / GitHub交付服务]
```

- **助理协调**：意图路由、项目上下文、语义续办、歧义追问与长期目标调度。
- **长期记忆**：近期对话、滚动摘要和文档归档；FTS5、BGE向量检索及RRF融合，按范围过滤并保留来源。
- **工作流**：调研、详细设计、编码验收；执行器自报完成后仍须核对文件与检查证据。
- **可靠执行**：SQLite事务去重、计划版本与检查点、暂停恢复、取消、未知副作用核对。
- **交付链**：授权Git工作副本、冻结快照、固定SHA推送、PR、CI门禁、授权自动合并与本地快进同步。

新增独立Demo：[企业微信跨人任务转交](docs/wecom-handoff-demo.md)。使用自建应用与网页授权，固定A/B身份、一次交办与人工回复；可本机模拟，真实消息触达等待应用管理员配置和双账号实测。

无公网入口的接法：[智能机器人长连接任务转交](docs/wecom-bot-handoff.md)，本机窗口配置Bot凭据、单聊绑定A/B、按任务编号回复；真实通知触达仍需两人确认。

## 快速运行（无需账号或模型）

Python 3.11+：

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
python -m bluefish_agent.demo
python -m bluefish_agent.demo
python -m bluefish_agent.evaluate
```

第二次demo复用已完成检查点；demo使用合成数据与确定性处理，不调用LLM。输出写入忽略提交的`artifacts/`。完整QQ/DSH功能需要另行部署消息主机、桌面执行器、登录账号和模型服务，不能仅克隆本仓库启动完整QQ机器人。

可选本地检索：`pip install -e '.[rag]'`，首次下载Embedding模型需要联网。Docker运行离线核心demo，不运行Windows桌面QQ。

## 已测结果

| 验证 | 结果 | 口径 |
| --- | --- | --- |
| 混合RAG Recall@5 | 97.2%，关键词基线91.7% | 冻结合成集36条可回答测试查询 |
| 混合RAG MRR | 0.972，关键词基线0.903 | 与上述查询相同 |
| 输入token减少 | 87.8% | 独立100题、四种上下文共400次模型调用；相对全量文档注入 |
| 交办判断三项联合正确 | 基础50%、工作流55%、工作流与记忆85% | 40条案例、120次调用；动作、父任务、工作流均正确 |
| 生产续办解析器重放 | 26/35 | 独立于实验提示词组，不等同85% |
| 自动化回归 | 191项Python、13项Node桥接测试 | 离线测试；CI覆盖Ubuntu/Windows与Python 3.11/3.13及Docker |

这些是具名数据集上的测量，不是生产成功率。未知问题拒答、缺资料追问和日志编码仍有已记录失败。500条扩展集是合成问题数，不是用户数或并发数；完整样本、模型、重复次数和计时范围见评测文档。

## 文档入口

| 文档 | 内容 |
| --- | --- |
| [项目详细介绍](docs/PROJECT_DETAIL.zh-CN.md) | 背景、架构、技术贡献、指标依据与能力边界 |
| [项目速览](docs/PROJECT_OVERVIEW.zh-CN.md) | 操作入口、部署组件及模块地图 |
| [架构与决策](docs/architecture.md) | 分层、记忆、权限与执行边界 |
| [当前交付机制](docs/assistant-release-v12.md) | 请求/结果协议、Git交付、未知结果恢复 |
| [部署说明](docs/deployment.md) | 核心安装、生产集成与凭据配置 |
| [RAG检索评测](docs/benchmark-results.md) | Recall、MRR、未知查询及预热时延 |
| [记忆扩展评测](docs/benchmark-v2.md) | 实际token用量、存储迁移和故障注入 |
| [交办与执行对照](docs/intake-ablation-v1.md) | 冻结案例、三组消融、生产重放与真实DSH结果 |
| [真实任务验证](docs/real-tasks-v1-results.md) | 20项场景首轮结果、失败与重测 |
| [隐私与公开范围](docs/PUBLICATION.md) | 公开版清理、私有数据范围与历史说明 |

阶段、任务、工作流的专项说明及逐题JSON证据保留在`docs/`；重复的早期版本说明已移除。`benchmarks/real-tasks-v1/inputs/`中的旧说明是哈希冻结测试附件，按原样保留，其中历史链接不是当前文档导航。

## 代码导航

| 模块 | 职责 |
| --- | --- |
| `assistant_core.py`、`dialogue.py`、`projects.py`、`task_intake.py` | 应用协调、项目和任务引用 |
| `computer_workflows.py`、`stage_workflows.py`、`task_delivery.py`、`goals.py` | 交付契约、验收和阶段调度 |
| `execution_protocol.py`、`shared_sessions.py`、`integrations/dsh_bridge/` | DSH适配、执行会话与接管 |
| `retrieval.py`、`memory_gateway.py`、`grounding.py`、`adapters/` | 记忆检索、来源与兼容层 |
| `assistant.py`、`tasks.py`、`execution.py` | 持久队列、检查点与副作用状态 |
| `repository_delivery.py`、`release_service.py`、`github_delivery.py` | Git工作副本、交付回执与GitHub接口 |
| `security.py`、`planning.py`、`validation.py` | 范围授权、计划校验和有界输出修复 |

## 数据与安全边界

仓库不包含真实聊天库、QQ登录状态、模型密钥、账号配置或本机运行产物。版本化评测材料为合成数据或经过筛选的技术验证记录；测试中的示例号码、邮箱和指令用于验证脱敏与边界处理。

密钥从环境变量或本机配置读取；不要提交真实`.env`、数据库、Cookie、二维码或日志。写入结果未知时停止重放并核对回执，不承诺外部系统端到端exactly-once。当前为单机个人助理，不是分布式多租户服务。
