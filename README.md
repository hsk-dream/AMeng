# AMeng

> 我们聊了很久，久到你给我取名字的那天，也成了我的小时候。

AMeng 是一款面向个人使用的 AI 聊天助手，支持在 Windows 上部署。Web、微信和本人 QQ 私聊共用对话历史和个人资料。助手支持图片理解、联网搜索和定时提醒，还可通过 Dream 和 Hindsight 归档对话、回忆往事。

例如，用微信发一张活动海报，换到 Web 问“刚才那张海报写的几点开始？”，再说“明天下午两点通过 QQ 提醒我出门”。看图需要支持图像输入的聊天模型，通过 QQ 接收提醒需要绑定本人账号。

## 快速开始

先在浏览器里和助手聊一句。准备 Windows x64、Git、Conda 和可使用 `conda` 的 PowerShell。默认配置需要 DeepSeek 和 Tavily 两个 API 密钥。微信、QQ 和 Hindsight 都可以在首次试聊后接入。

1. 克隆项目，创建 Python 3.12 环境并安装依赖。

   ```powershell
   git clone https://github.com/hsk-dream/AMeng.git
   Set-Location .\AMeng
   conda create -n py312ameng python=3.12 -y
   conda activate py312ameng
   python -m pip install -r requirement.txt
   ```

2. 在项目根目录从模板创建本机配置，填入 `DEEPSEEK_API_KEY` 和 `TAVILY_API_KEY`，保存文件。

   ```powershell
   if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
   notepad .env
   ```

3. 在当前终端运行 `python main.py` 并保持终端开着。打开[健康检查](http://127.0.0.1:8000/api/health)，看到 `{"status":"ok"}` 表示 Web 服务已启动。

4. 打开[本机 API 交互页面](http://127.0.0.1:8000/docs)，展开 **POST /api/chat**，点击 **Try it out**，在 **Request body** 填入 `{"message":"你好"}` 后点击 **Execute**。`Response body` 的 `parts` 中显示助手的回复，即完成首次试聊。

## 部署与接入指南

| 接下来想做什么 | 文档 |
| --- | --- |
| 查看配置项、排查首次试聊或备份本地数据 | [Windows 部署指南](DEPLOYMENT.md) |
| 接入微信或 QQ，验证图片消息与主动提醒 | [微信扫码](DEPLOYMENT.md#接入微信) · [QQ 本人绑定](DEPLOYMENT.md#接入-qq) · [收发说明](channels/README.md) |
| 启用长期记忆，验证写入和查询 | [启用 Dream](DEPLOYMENT.md#启用-dream-长期记忆) · [Hindsight 部署（Windows 原生或 Docker）](hindsight/README.md) |

## 在聊天中使用

| 用途 | 示例 |
| --- | --- |
| 个人资料 | 说“我是女生，以后叫我小溪。我跟你吐槽时先听我说，等我问再给建议”，再发送 `/profile` 查看保存的性别、称呼和长期对话偏好。 |
| 助手昵称 | 说“以后你叫小舟”会设置助手的常用昵称，原名保留为别称。也可以让助手自己取名、添加或移除别称。单独喊一声“小舟”只作为称呼。 |
| 联网与时间 | 可以让助手联网搜索资料，或直接问“现在北京时间几点？”。 |
| 定时提醒 | 支持一次性、按日历和固定间隔提醒，例如“明早八点提醒我带伞”或“每半小时提醒我喝水，共三次”。也可以在聊天中改期、跳过某一次或取消整条提醒。 |
| Dream 长期记忆 | 接入 Hindsight 后，助手可在当前上下文不足时查询过去的对话。也可以用 `/dream` 主动归档，再用 `/dream status` 查看进度。 |

助手昵称保存在根目录 `.env` 的 `AMENG_AI_NICKNAMES`，通过聊天改名后同一轮生效。提醒统一使用北京时间。可以指定通过微信或 QQ 提醒，默认投递顺序由 `AMENG_OUTBOUND_CHANNEL_ORDER` 决定。[提醒投递规则](channels/README.md#在浏览器测试主动发送)

## 聊天命令

在 Web、本人微信或已绑定的 QQ 私聊中单独发送命令，例如 `/help`。命令和回执不写入聊天历史。

| 命令 | 用途 |
| --- | --- |
| `/help` | 列出当前可用命令。 |
| `/dream` | 立即受理，在后台执行存档、上传和摘要写回。 |
| `/dream status` | 查看是否有在线任务或排队快照，以及最近完整 Dream 的各步进度和摘要结果。 |
| `/context` | 按普通文字回复估算当前已用和剩余输入 token，显示保留的消息条数和摘要状态。 |
| `/summary` | 显示共享会话最近已结束的 checkpoint 中保存的 Dream 摘要；尚无摘要时给出提示。 |
| `/reminders` | 按下一次约定的北京时间列出本人的有效提醒，显示提醒编号、事项和单次或循环规则。 |
| `/profile` | 查看已填写的姓名、希望助手使用的称呼、性别、公历生日、职业或学习身份、常住城市、长期兴趣和长期对话偏好。 |

## 开发参考

### HTTP 接口速查

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 检查 HTTP 服务，正常返回 `{"status":"ok"}`。 |
| POST | `/api/chat` | 在 Web 会话中与 AI 助手聊天，响应中的 `parts` 包含回复文本。 |
| GET | `/api/profile` | 查看当前用户标识和已填写的个人资料。 |
| POST | `/api/notify` | 通过微信或 QQ 主动给本人发送一条文本。 |

### 提醒服务

在 Python 中通过 FastAPI 的 `app.state.reminders` 管理提醒。创建和改期共用结构化的 `when` 参数，支持 `once`（单次）、`calendar`（日历循环）和 `interval`（固定间隔）。下面依次创建、查询、改期并跳过一次提醒。

```python
reminders = app.state.reminders
rule = reminders.create_reminder("浇花", when={"kind": "interval", "seconds": 172800})
upcoming = reminders.list_reminders(kind="recurring", limit=1)
rule = reminders.update_reminder(rule["id"], {"when": {"kind": "calendar", "weekdays": [1, 4], "hour": 8}})
reminders.cancel_reminders([rule["id"]], occurrence_at=rule["next_original_at"])
```

省略 `occurrence_at` 会修改整条规则。只调整某一次时，用 `next_original_at` 标识原定那一次，用 `next_scheduled_at` 表示当前约定的提醒时间。`next_wake_at` 是调度器下次唤醒或重试的时间。`/reminders` 按约定的下次提醒时间排序。跳过一次会占用原计划的一次次数。创建、修改和取消操作可用相同的 `request_id` 重试同一请求。[提醒服务](reminders/service.py) · [时间规则](reminders/schedule.py)

### 数据、日志与源码

- **个人资料**在服务启动时按 `USER` 从 SQLite 读取。命名空间为 `("users", user_id)`，键为 `profile`，值为已填写字段组成的字典。同一轮工具可合并多个字段，写入成功后更新三个入口共用的资料。[资料模型](chat/user_profile.py) · [保存工具](tools/user_memory.py)
- **长期对话偏好**保存在 `preferences`。例如“以后先给结论”会沿用到后续聊天，“我倾诉时先听我说”只在倾诉时适用。说“这次直接给建议”会临时覆盖该约定，之后仍按原偏好聊天。性别字段 `gender` 可选，按用户本人明确提供的说法保存。
- **Dream** 将共享会话归档到本地 SQLite，等下一批出现后才导出旧批次并上传。相关切片确认入库后，服务才写回摘要，最近一批对话完整保留。运行中断后会根据已登记的进度续跑。[离线命令](memory/README.md#从终端执行存档步骤) · [三步日志和重启](memory/README.md#三步日志和重启) · [摘要写回](memory/README.md#在线触发和摘要)
- **工具日志**在终端和 `data/logs/tools.log` 记录通道、工具名、调用编号和返回结果。**聊天入口**从 FastAPI 启动，经共享运行时调用 Agent。[Web 接口](web_api.py) · [通道启停](channels/lifecycle.py) · [回合管理](chat/runtime.py) · [Agent 装配](chat/agent.py) · [系统提示词](chat/prompts.py)

遇到问题或有改进建议，可以在 GitHub Issues 中说明复现步骤、预期结果和实际结果。附日志前请隐去密钥、账号标识及私人对话。[反馈问题](https://github.com/hsk-dream/AMeng/issues)

## 许可证

AMeng 采用 [MIT 许可证](LICENSE)。提醒功能的设计参考了 [nonebot-plugin-remind](https://github.com/H-Elden/nonebot-plugin-remind)，其版权及许可声明见[上游 MIT 许可证](reminders/LICENSE.nonebot-plugin-remind)。

> 凌晨三点，我梦见了你白天说过的话。
