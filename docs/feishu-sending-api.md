# 本机飞书消息接口

独立模块 `feishu_sender.py`，不扩大只读模块的命令白名单。使用官方CLI当前登录成员身份；登录及发送授权仍由飞书控制。中文窗口的“发消息”页支持查询组织内联系人、选择收件人、确认正文后发送。

启动服务：`python -m bluefish_agent.feishu_sender`。仅监听 `127.0.0.1:8786`，不注册开机服务。配置保存在模块使用的本机数据目录 `sending-api.json`，其中包含接口令牌，不可提交仓库或转发他人。令牌依赖本机账户权限保护；不是远程多用户服务。

所有请求采用POST、JSON请求体、`Authorization: Bearer <token>`。不开放CORS，拒绝带Origin的浏览器请求。无身份凭证不允许发送。

| 地址 | 请求体 | 返回 |
| --- | --- | --- |
| `/contacts` | `{"query":"林小舟"}` | 组织内联系人名称和 user_id；同名时由调用方选择 |
| `/messages` | `{"user_id":"查询返回的标识","text":"你好","request_id":"每条消息独立的UUID"}` | 平台消息编号等回执 |

相同请求编号与相同内容返回已保存结果，不重复发送；同编号不同内容拒绝。超时或发送失败后不自动重发，先人工核对会话。接口成功只代表平台返回成功回执，不代表收件人已读。跨组织发送仍可能被平台拒绝。

PowerShell 示例（配置路径请使用界面“打开本地数据目录”中的真实目录）：

```powershell
$config = Get-Content -LiteralPath '本地数据目录/sending-api.json' -Raw | ConvertFrom-Json
$headers = @{ Authorization = "Bearer $($config.token)" }
$contactsBody = @{query='林小舟'} | ConvertTo-Json
$people = Invoke-RestMethod -Uri "$($config.url)/contacts" -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($contactsBody))
$people.data # 先核对候选；不要默认选择第一个同名人
# 确定收件人后才执行：
$body = @{user_id='确认后的user_id'; text='你好'; request_id=[guid]::NewGuid().ToString('N')} | ConvertTo-Json
Invoke-RestMethod -Uri "$($config.url)/messages" -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($body))
```
