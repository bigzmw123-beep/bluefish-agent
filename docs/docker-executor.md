# 容器执行、工具选择与经验

BlueFish 0.14 在原有文件执行器中增加了可选的 Docker Python 工具。QQ 管理员任务和飞书工作任务共用实现，各用自己的任务库。任务仍从原入口进入，容器没有聊天账号或发消息权限。

## 使用

在 QQ 管理员私聊发送以下任一任务。飞书按原电脑任务入口使用同样的标记。

- `/任务 【容器执行】用 Python 标准库 statistics 计算 13、80、5、19、23 的中位数，写断言验证，生成 summary.json，字段 median。`
- `/附件任务 【容器执行】读取 samples.json 中的数列，计算中位数并写断言验证，生成 summary.json，回读检查。`
- `/任务 【自研执行】计算 1 到 100 的平方和并生成 calc.json。`

第一、二条必须在容器里运行并通过至少一条断言。镜像未配置、工具不可用、运行超限或清理结果不明时停止，不改派 DSH。第三条通常使用原有受限语法解释器。明确要求 Python 标准库的自研任务可以选择容器。普通文件任务仍优先走已有工具。涉及仓库、续办或外部操作的任务保留原有执行边界，与强制容器指令冲突时会提示失败。

## 执行边界

- 配置由本地文件提供，Windows 使用 `D:\Docker\BlueFish\solver.json`，Linux 使用 `~/.config/bluefish/solver.json`。仅在 enabled 为 true、渠道列入 channels、image_id 为本地完整镜像 ID 时启用。修改后重新启动对应助理。关闭时将 enabled 改为 false。
- [许可检查](../src/bluefish_agent/solver/container_policy.py) 根据原任务与本机配置生成工具清单。附件和历史经验不能授予新权限。Windows 使用专用 WSL 发行版 BlueFishDocker 里的 [启动脚本](../integrations/docker/bluefish-docker)，Linux 使用本地 Docker 套接字。运行时不拉取镜像。
- [容器工具](../src/bluefish_agent/solver/docker_tool.py) 通过标准输入传递代码、JSON 数据与断言。Python 可以使用 `data` 对象和 `data_json` 文本，输出赋给 `result`。工具只接收 JSON 数据，不直接挂载附件、Windows 目录或 Docker 套接字。文件写入和交付仍由主控检查。
- 运行环境包含 Python 标准库。非 root、只读根目录、无外部网络、丢弃 Linux capabilities，限制为 1 个 CPU、192 MiB 内存和 32 个进程。单次运行上限 20 秒，每个输出流 16 KiB。超时、取消和输出过大时按唯一容器名清理。输入数据和模型输出都受大小限制，大表格优先用专用表格工具。
- 断言用于发现程序错误，由模型生成的断言无法独立证明业务结论正确。主控仍会复核文件、哈希和已有验收条件。代码只在容器内执行，模型决策仍调用配置的 DeepSeek 服务，任务及工具返回的资料片段可能发给模型。容器隔离不能替代对敏感材料和模型服务的授权管理。

## 每轮如何选择工具

[规划器](../src/bluefish_agent/solver/planner.py) 按附件格式、分页位置、要求的产物、已完成动作和最近错误重新计算候选工具及下一步。规划器使用确定性规则，模型根据实际观察选择动作，不额外发起规划请求。计算代码报错后，下一轮可见失败程序的限长片段和错误类型，便于修正。失败片段只留在本轮任务的内存中。

[经验模块](../src/bluefish_agent/solver/experience.py) 按渠道、任务作用域和工作类型统计已验收任务的开头步骤、修复转移和失败次数。重复作业只记一次。经验表不存附件名、程序内容、用户对话或工具参数。提示只提供当前已开放的工具，无法触发自动重放。SQLite 原任务记录仍按原有规则保留。

## 验收和维护

本机采用 Windows 11、WSL 2、Alpine Linux 专用发行版和 Docker Engine。发行版虚拟磁盘、Docker 镜像与容器数据位于 D 盘。Windows 的 WSL 系统组件由微软安装程序管理。手动查看引擎版本可用 `D:\Docker\docker.cmd version`。启动脚本按需启动本地守护进程，未开放 TCP 端口。WSL 提示 Windows 的 localhost 代理没有镜像时，离线容器仍能使用。此专用引擎关闭了默认网络桥，不适合用来运行需要对外联网的应用。

下列命令使用本机固定镜像验证。前两条只做本地测试。最后一条调用真实模型，使用独立临时数据库和三个合成任务，检查同一作用域的经验复用与不同作用域的隔离，不发送消息。

```powershell
$env:BLUEFISH_DOCKER_TEST_IMAGE_ID = (Get-Content -Raw D:\Docker\BlueFish\solver.json | ConvertFrom-Json).image_id
python -m unittest discover -s tests -p "test_solver_*.py"
python examples/solver_docker_acceptance.py --config model_config.toml
```

尚未部署的机器需安装 `.[solver]` 依赖，并自行准备受信任的 Linux Python 镜像。镜像须有 `/usr/local/bin/python3` 且不包含凭据，不声明挂载卷。更新镜像时先验证新镜像，再替换本机固定 ID。Windows 发行版的导入方式见 [微软 WSL 文档](https://learn.microsoft.com/en-us/windows/wsl/use-custom-distro)，运行限制见 [Docker run 参数](https://docs.docker.com/reference/cli/docker/container/run/)。
