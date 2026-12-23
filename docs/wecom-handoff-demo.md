# 企业微信跨人任务转交 Demo

首期仅验证：A提交任务 → B收到自建应用通知并在应用网页回复 → A收到结果通知并查看同一任务。两个TA用固定角色模拟，不调用模型、DSH、通讯录搜索或屏幕操作，不修改现有QQ通道。

## 运行与模块

模块入口：`python -m bluefish_agent.wecom_handoff`。使用Python标准库、SQLite与企业微信HTTPS接口，前端是服务端渲染的中文表单，无新增运行依赖。

业务服务`Handoff`负责身份范围、任务归属与一次回复；`WeCom`负责换取应用凭据、授权码换成员身份、发送应用消息；`Web`负责网页授权、会话、CSRF和页面。模拟服务`SimulatedWeCom`仅返回明确标注的模拟回执。

核心任务表包含任务编号、企业、发起人、接收人、内容、状态、回复、创建/回复时间，并分别记录任务通知与结果通知的状态、错误与回执。会话和短期OAuth state另有基础设施表，数据库不存应用Secret或access_token。

## 本机先看效果

```powershell
python -m pip install -e .
python -m bluefish_agent.wecom_handoff --simulate
```

打开 `http://127.0.0.1:8785/login`，分别用两个浏览器会话进入“发起人”和“接收人”，A创建任务，B回复，A刷新看结果。模拟模式仅绑定本机，只用`demo-a/demo-b`，页面持续提示没有真实发送消息；模拟接口在真实模式中不存在。

默认数据库`private-data/wecom-handoff.sqlite3`在Git忽略范围内。真实与模拟环境请使用不同数据库路径。

## 真实接入：管理员需要准备的最小清单

你没有企业管理员权限，需要管理员完成下面配置；仅有个人企业微信登录无法替代应用授权。

1. 创建同企业的自建应用，把真实A、B加入可见范围，提供CorpID、AgentID及应用Secret。Secret只在部署机填写，不能发到群或提交仓库。
2. 提供A、B的企业微信成员UserID。使用成员账号，不使用姓名、手机号或群昵称；两者必须不同。
3. 准备A、B在企业微信内都能打开的HTTPS站点，将它配置为应用主页和网页授权可信域名，按管理后台要求完成域名验证。
4. 回调固定为`https://你的域名/oauth/callback`。后台通过应用access_token调用`auth/getuserinfo`取得UserId，只允许配置的A、B进入。
5. 按该自建应用当前后台要求配置可信出口IP等访问条件。出站调用目标是`qyapi.weixin.qq.com`；本机电脑关闭后，本机服务不能继续工作，长期演示建议部署到常在线服务器。

在部署进程环境填写以下变量（均为占位说明）：

```text
WECOM_CORP_ID=企业ID
WECOM_AGENT_ID=数字应用ID
WECOM_APP_SECRET=仅在服务器填写
WECOM_USER_A=发起人成员账号
WECOM_USER_B=接收人成员账号
WECOM_BASE_URL=https://你的域名
```

```powershell
python -m bluefish_agent.wecom_handoff --host 127.0.0.1 --port 8785 --database private-data/wecom-real.sqlite3
```

由反向代理终止HTTPS并转发到本机8785。应用主页面配置为`WECOM_BASE_URL`。演示服务默认单进程运行，不把开发服务器直接暴露为公网生产服务；迁移到正式部署时可将`Web(Handoff(...))`挂到WSGI服务。不要开启`--simulate`对外部署。

## 身份、任务和通知规则

- 发起人由服务器会话决定，客户端不能提交或覆盖issuer/corp；首版A创建、B回复，均能查看该任务。
- 任务链接只有task_id，没有身份或登录凭据。换账号访问仍需网页授权和后端检查，其他成员被拒绝；A不能通过改请求回复B的任务。
- OAuth state绑定发起登录的浏览器、5分钟过期且单次消费；登录Cookie为HttpOnly/SameSite=Lax，真实模式使用Secure；表单有会话绑定CSRF校验。
- A连续提交两次相同内容生成两个独立task_id。B回复第二个时第一项不改变。数据库条件更新保证一项任务只回复一次，不允许覆盖回复。
- 先提交任务/回复，再调用通知接口。接口错误时保留数据，页面显示“通知发送失败”和错误码；进程在发送中断开时显示“发送结果待核对”。没有自动重试、定时重放或通知回路。
- 即使message/send返回成功，页面也只写“接口已接受，实际收件待验证”，不冒充客户端已收到或已读。消息仅含通用提醒和任务链接，任务内容通过登录后的网页查看。
- 请求日志只记录HTTP方法、路径和状态，OAuth code/state不进入访问日志。反向代理也应关闭包含授权查询参数的完整URL日志。数据库包含业务内容，需要放在受限的本机目录并备份。

## 四项真实验收（等待管理员配置与A/B实测）

| 项目 | 操作 | 通过依据 |
| --- | --- | --- |
| 双向触达 | A发“周五评审能用上测试报告吗？”；B回“可以，周五上午出初稿。” | B和A分别在真实企业微信客户端看到对应应用消息，打开后回到同一个task_id |
| 身份正确 | A、B、未配置成员C分别打开同一链接；A尝试提交回复 | A/B可查看，只有B可回复；C与A的越权回复被服务器拒绝 |
| 任务不串 | A同内容提交两次，B只回复第二项 | task_id不同，第一项仍待回复、回复内容为空 |
| 失败可见 | 在测试环境将应用可见范围或可信出口配置设置为不满足发送条件 | 页面显示通知失败，任务/回复仍在数据库，记录平台错误码 |

测试身份C用于越权验收，不作为业务角色。失败注入只改测试应用配置，不改变正式企业应用。真实验收分别记录任务编号、双方客户端确认时间、接口错误码/消息回执；不把真实UserID、聊天截图、数据库或Secret提交公开仓库。

## 自动化验证

```powershell
python -m unittest discover -s tests -p test_wecom_handoff.py -v
```

20项测试覆盖双向任务闭环、同文不同任务、越权、跨企业、重复回复、通知失败持久化、不重发未知结果、OAuth浏览器绑定/过期/重放、模拟入口隔离、CSRF、前端身份伪造、内容转义及无效接收人。

SQLite、网页处理与业务逻辑真实执行，企业微信身份和发消息使用Fake或Mock；这些测试不代表真实通知触达。全量CI自动发现该测试模块，不要求真实账号或Secret。

本轮本地验证：新增20项测试通过，全量179项测试通过；还通过本机8785端口完成独立A/B Cookie会话的实际HTTP提交、越权拒绝、只回复第二个任务和A读取回复的验证。通知提供者仍为模拟，真实企业微信四项验收均待配置后进行。

## 接口依据

- [构造网页授权链接](https://developer.work.weixin.qq.com/document/path/91022)
- [获取访问用户身份](https://developer.work.weixin.qq.com/document/path/91023)
- [获取应用access_token](https://developer.work.weixin.qq.com/document/path/91039)
- [发送应用消息](https://developer.work.weixin.qq.com/document/path/90236)

本次官方文档页面未能通过抓取工具直接打开；接口字段通过公开文档镜像交叉核对。真实租户的配置、权限和错误返回仍须在接入时验证，未宣称已完成A/B真实联调。
