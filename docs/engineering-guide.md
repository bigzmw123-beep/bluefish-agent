# 工程导览与模块边界

BlueFish 是个人助理主控。QQ 和飞书是独立业务入口；工作流规定交付条件；DSH 是电脑执行工具，不承担消息理解、联系人选择或等待同事的职责。

```mermaid
flowchart TD
    A[飞书收件与持久队列] --> B[消息分类与任务关联]
    B --> C[任务协调器：状态推进与动作选择]
    C --> D[资料检索与内容核对]
    C --> E[负责人发现与同事询问]
    C --> F[权限等待与交付]
    R[回复恢复服务] --> C
    A --> R
    C --> G[DSH 执行适配器]
    G --> H[通用任务核心与文件检查点]
    H --> C
```

## 阅读顺序

1. [多智能体架构](multi-agent-architecture.md)：职责、协议、状态与迁移边界。
2. `contracts/`、`supervisor/runtime.py`：统一委派、逻辑子任务、调用记录、事件与恢复。
3. `agents/`：各角色提示词与能力边界；`workflows/`：高频交付契约。
4. `business/feishu/orchestration.py`：飞书主控、任务生命周期与委派；原 `coordinator.py` 仅保留兼容入口。
5. `action_gateway.py` 与各 `*_actions.py`：能力绑定和实际业务；不要把它们堆回主控。
6. `message_classifier.py`、`task_router.py`、`task_commands.py`：消息理解、关联和任务命令分别维护。
7. `feishu_agent.py` 与 `runtime/feishu.py`：收件、执行与交付循环，以及进程装配。

能力边界及恢复策略统一维护于 `capabilities/`；父任务修改统一经 `business/feishu/task_store.py`，不在新业务模块里增加父任务更新SQL。业务前置判断位于 `business_policy.py`；请求用量通过 `agent_core/model_telemetry.py` 在实际模型调用处记录。具体保证与兼容入口说明见 [框架加固记录](framework-hardening.md)。

装配现已进一步迁到 `runtime/feishu.py`，`feishu_agent.run()` 只保留兼容转发。`runtime/paths.py` 集中处理安装、数据和 CLI 路径；支持 `BLUEFISH_ROOT`、`BLUEFISH_FEISHU_DATA`、`BLUEFISH_LARK_CLI` 覆盖，不在业务服务中读取这些部署参数。`runtime/locking.py` 管理进程单实例锁，构造失败也释放锁；导入装配模块不会读取凭据或启动客户端。

桌面生命周期位于 `runtime/desktop_service.py`。启动中心直接启动Python模块，显式传入源码路径与UTF-8环境，标准输出和错误写入私人数据目录 `logs/desktop-service.log`，不再依赖旧版PowerShell对中文脚本的编码判断。启动后等待本次启动的新心跳，旧状态文件不作为就绪证据；停止后重新核对进程。状态查询期间的按钮操作排队，不静默丢弃。原桌面快捷方式保持兼容。

Windows打包开发宿主可能将AppData重定向，Explorer双击启动则使用原目录，两者不能靠同一个路径字符串判断是否共享数据。`private_root()`优先读取 `BLUEFISH_FEISHU_HOME`，其次读取安装目录 `app/integrations/feishu-runtime.json` 中的绝对 `data_home`；没有配置时才沿用AppData默认值。配置错误时明确失败，不静默创建空任务库。本机已将历史数据复制到固定安装数据目录，保留原目录及桌面空库快照，并校验SQLite完整性、任务数和任务输入路径。通过系统Shell启动的真实桌面窗口已核对共享目录、历史任务统计与新心跳。

## 飞书业务服务

| 模块 | 负责 | 不负责 |
| --- | --- | --- |
| reply_recovery | 校验等待对象与会话、回复去重、唤醒关联任务 | 决定工具、执行 DSH |
| colleague_inquiry | 核验联系人、稳定发送编号、保存等待记录 | 任意猜测或新增负责人 |
| responsibility_discovery | 有界名片发现和职责证据选择 | 直接发消息、扩大组织范围 |
| document_search / materials | 查询变体、目录分页、来源、任务材料落盘 | 自动授予权限 |
| document_quality | 判断正文不足与链接定位任务 | 冒充语义验收模型 |
| document_delivery | 正文证据、补料交回执行器、链接交付条件 | 消息分类、联系人搜索 |
| permission_workflow | 分享同意、权限等待、通知及任务续办 | 直接实现任意开放平台 API |
| permission_recipient | 核实文档所有者及通知本人兜底 | 猜测审批人、授予权限 |
| group_bridge | 群白名单、成员校验、群附件与公告、群成员任务作用域 | 注入私聊记忆、共享私人资料 |
| file_delivery | 本人明确交办的新文件收件人核实、执行目标与平台交付分离 | 任意转发已有私人资料、让DSH发消息 |
| permissions / resource_api | 文件级 ACL 校验、申请、指定只读授权、操作回执 | 修改组织安全规则或公开整个知识库 |
| execution_adapter | 主任务与 DSH 补料、输入和父执行关联 | 代替 DSH 编写代码 |
| tools | 业务工具门面，组合资料、名片及权限适配器 | 通用任务状态机 |
| settings | 不可变预算与目录刷新参数 | 密钥、登录态、用户分享许可 |

这些服务通过构造参数接收依赖。状态写入、澄清和委派等能力以回调注入，不在新服务里导入协调器类；服务之间不依赖 QQ 人设。协调器保留 `receive`、`delivery_permissions` 等薄入口，兼容已有调用和测试。

分享同意与平台权限检查统一由 `permission_workflow` 执行，交付服务只负责正文证据和交付条件。群聊接入沿用持久收件、任务路由及执行器，不复制另一套任务状态机。通知对象解析与平台发送分离，按收件人保留幂等回执。详见[群聊与权限验收](feishu-groups-and-acceptance.md)。

身份校验失败与外部副作用未知分开处理；协调器每轮清除上一轮领取引用，避免失败写入已完成任务。新文件由DSH生成、平台适配器发送，结果仍回原请求人。故障定位、职责限制及真实恢复见[身份与文件交付](feishu-identity-and-file-delivery.md)。

## 通用能力与基础设施

- `agent_core/`：业务无关的契约、决策调用、状态保存、会话上下文和运行装配；不能反向导入 QQ 或飞书业务模块。
- `assistant_core.py`、`assistant.py`、`task_context.py`、`execution_materials.py`：任务队列、执行器、不可变输入、文件验收及恢复快照。已有入口暂时保留，迁移须先处理外部脚本和调用兼容。
- `feishu_reader.py`、`feishu_sender.py`、`feishu_polling.py`：平台读取、发送回执、限流。只读解析异常可有界重试；发送结果未知不盲目重放。
- `business/qq/` 与 `business/feishu/`：独立策略与数据范围，共用底层实现不代表共享私人记忆。
- `personal_coordinator.py`、`personal_tools.py`：旧导入兼容门面，新代码直接依赖 `business/feishu/`，不继续往兼容文件添加业务实现。

## 数据与运行目录

源码、合成 fixtures、测试和文档进入 Git。账号凭据、平台消息、任务数据库、材料快照和生成物继续放在运行数据目录或忽略提交的 artifacts，不能为整理目录而混入源码树。测试使用临时目录，不连接真实收发。

每个主任务保留原始要求、修订、请求人和领取凭证；材料、权限操作、等待事项、执行记录分别存储。此次重构不改表、不迁移生产消息、不清空等待任务。桌面快捷方式和启动脚本保持原入口。

## 修改与验证

新增业务动作时，先定义输入、允许状态、权限与稳定请求编号，再实现独立服务，最后在协调器分派。平台 API 的新增能力进入类型明确的适配器；不要让模型直接选择任意 API 路径或收件人。

```powershell
$env:PYTHONPATH='src'
python -m unittest discover -s tests -p 'test_feishu*.py' -q
python -m unittest discover -s tests -p 'test_personal*.py' -q
python -m unittest discover -s tests -q
```

`test_feishu_architecture.py` 检查核心不反向依赖渠道、飞书不依赖 QQ 或旧门面、新拆分的服务不导入协调器。行为验证仍使用现有的回复隔离、权限去重、未知结果、取消、资料补齐和执行恢复测试，不能以依赖检查代替业务测试。

## 本轮整理范围

重点是当前活跃的飞书协作链路，拆出独立业务服务并保留兼容入口。没有宣称根目录所有历史模块已完成迁移；也没有重写 QQ、删除旧文档或重新实现 DSH。后续可按同样方式逐步把运行装配、仓储访问和历史根目录模块迁入专门包，每步都用回归和兼容入口保护实际运行。
