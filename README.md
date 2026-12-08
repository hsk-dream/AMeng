# 阿梦 AMeng

阿梦在 Windows 上支持 Web、微信和本人 QQ 私聊。三个入口共用同一个阿梦实例，你可以切换入口接着上一轮聊天。

要用微信或 QQ 和阿梦聊天，扫码登录、绑定本人 QQ、收发规则和 Postman 主动发送示例见[微信与 QQ 接入指南](channels/README.md)。

## 在 Windows 上启动

先在项目根目录的 `.env` 填好下表中的基础配置，再在该目录打开 PowerShell。使用 Conda 环境 `py312ameng`（Python 3.12）运行服务。

```powershell
conda activate py312ameng
python -m pip install -r requirement.txt
python main.py
```

服务地址为 `http://127.0.0.1:8000`。微信等待扫码时即可使用 Web。按 Ctrl+C 关闭服务，程序会等待当前回合收尾。

聊天中执行工具时，终端和 `data/logs/tools.log` 会显示通道、工具名、调用编号和返回内容。搜索、提醒和长期记忆的结构化结果按 JSON 展开，历史看图记录文字回执和图片编号。框架返回的工具错误标为 WARNING，抛出的异常记录类型和位置。

## HTTP 接口速查

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/health` | 检查 HTTP 服务，正常返回 `{"status":"ok"}`。 |
| POST | `/api/chat` | 在 Web 会话中与阿梦聊天，响应中的 `parts` 包含回复文本。 |
| GET | `/api/profile` | 查看当前用户标识和已填写的个人资料。 |
| POST | `/api/notify` | 通过微信或 QQ 主动给本人发送一条文本。 |

**用 Postman 试聊。** 选择 **POST**，地址填 `http://127.0.0.1:8000/api/chat`。在 **Body → raw → JSON** 中输入以下正文，点击 **Send**，然后查看响应中的 `parts`。空消息或纯空白消息会返回 HTTP 422。

```json
{"message":"你好，阿梦"}
```

三个聊天入口均可联网搜索、查询北京时间和保存用户明确提供的个人资料。例如在 Web 说“我是大学生，常住杭州，平时喜欢摄影和徒步”，再到微信发送 `/profile`，就能看到这三项资料。兴趣以列表保存，职业或学习身份、常住城市各保存为一段文字。

服务启动时按 `.env` 的 `USER` 从 SQLite 加载一次个人资料。每位用户在 `("users", user_id)` 命名空间中使用一个 `profile` 键，字典中只保存已填写的字段。保存工具可以一次提交多项变更，写库成功后更新三个入口共用的资料实例。同一回合的独立工具可以并行执行。

## 定时提醒

在本人微信、QQ 私聊或 Web 说“一分钟后提醒我关窗”，阿梦会确认北京时间，到点生成提醒正文，按 `AMENG_OUTBOUND_CHANNEL_ORDER` 选择通道。也可以明确指定微信或 QQ。用 Postman 测试时，在 `POST /api/chat` 的 JSON 正文中发送 `{"message":"一分钟后通过 QQ 提醒我关窗"}`。

聊天时可以直接说“明天早上八点”。阿梦会先查询北京时间，将这句话换算为具体的公历日期和钟点，再调用创建或修改工具。时间含糊、节日对应的公历日期不确定时，阿梦会向你确认。循环可以按日历（每天、每周选定星期几、每月、每年）或固定间隔安排。例如“每天早九点和晚八点提醒我喂猫”会创建两条提醒，“从明天下午两点起每半小时提醒我喝水，共三次”会创建一条提醒。还可以查询提醒、只把明晚那次推迟一小时、跳过某次或取消整条规则。生成提醒文案失败时使用事项原文，重启时同一条提醒错过多次只补最近一次。

Python 调用方可以复用服务启动时的 `app.state.reminders`。创建和改期都通过 `when` 提交结构化规则。单次提醒使用 `once` 并填写完整的 `at`（如 `2030-12-04T08:00:00+08:00`），日历循环使用 `calendar`，固定间隔使用 `interval`。下例先创建每两天一次的提醒，再改成每周一、周四早上八点。

```python
reminders = app.state.reminders
rule = reminders.create_reminder("浇花", when={"kind": "interval", "seconds": 172800})
upcoming = reminders.list_reminders(kind="recurring", limit=1)
rule = reminders.update_reminder(rule["id"], {"when": {"kind": "calendar", "weekdays": [1, 4], "hour": 8}})
reminders.cancel_reminders([rule["id"]], occurrence_at=rule["next_original_at"])
```

省略 `occurrence_at` 时更新或取消整条规则。只调整下一次时，从查询结果取 `next_original_at` 定位该次，从 `next_scheduled_at` 读取用户当前约定的时间。`next_wake_at` 表示调度器下一次尝试投递的时间。例如原定 10:00、后改到 10:15，失败后安排 10:16 重试，此时“再推迟一小时”会改到 11:15。`ReminderService.list_reminders()` 默认按唤醒时间排序。`/reminders` 使用 `order_by="next_scheduled_at"` 按约定时间从早到晚排列。要按创建时间从新到旧排列，可传 `order_by="created_at"`。

跳过循环里的某一次会占用原计划的一次次数。最后一次被跳过后，已改期或等待重试的其他投递仍按各自的时间执行。三个变更方法都接受可选的 `request_id`，调用方重试同一次操作时传回相同的值，聊天工具会自动处理。

服务将规则和执行记录保存在 SQLite 中。日历和固定间隔规则推算下一个原定时刻，再结合单次改期、跳过和投递重试，由 APScheduler 为每条规则预约下一次回调。提醒功能设计参考 [nonebot-plugin-remind](https://github.com/H-Elden/nonebot-plugin-remind)，许可见 [上游 MIT 许可](reminders/LICENSE.nonebot-plugin-remind)。

## 基础配置

| 变量 | 用途 |
| --- | --- |
| `USER` | Web、微信、本人 QQ 私聊和离线归档共用的用户标识。 |
| `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR` | 项目根目录和聊天数据库目录。 |
| `AMENG_CHECKPOINT_DB_NAME`、`AMENG_MEMORY_DB_NAME` | 分别保存聊天历史和长期个人资料的 SQLite 文件名。 |
| `AMENG_REMINDER_DB_NAME` | 本人定时提醒的 SQLite 文件名，例如 `ameng_reminders.db`。 |
| `MODEL_PROVIDER`、`DEEPSEEK_MODEL` | 聊天模型的供应商和模型名。 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_API_BASE` | 聊天模型密钥和接口基础地址。 |
| `TAVILY_API_KEY` | Tavily 联网搜索工具密钥。 |

## 聊天命令

在本人微信、已绑定的 QQ 私聊或 Web 单独发送命令。Postman 使用 `POST /api/chat`，例如发送 `{"message":"/context"}`，结果在 `parts` 中。命令和回执不写入对话历史，手动操作仍计入用户活动时间。

| 命令 | 用途 |
| --- | --- |
| `/help` | 列出当前可用命令。 |
| `/dream` | 立即受理，在后台执行存档、上传和摘要写回。 |
| `/dream status` | 查看是否有在线任务或排队快照，以及最近完整 Dream 的各步进度和摘要结果。 |
| `/context` | 按普通文字回复估算当前已用和剩余输入 token，显示保留的消息条数和摘要状态。 |
| `/summary` | 显示共享会话最近已结束的 checkpoint 中保存的 Dream 摘要；尚无摘要时给出提示。 |
| `/reminders` | 按下一次约定的北京时间列出本人的有效提醒，显示提醒编号、事项和单次或循环规则。 |
| `/profile` | 查看已填写的姓名、希望阿梦使用的称呼、公历生日、回答偏好、长期兴趣、职业或学习身份和常住城市。 |

命令在 [chat/commands.py](chat/commands.py) 中登记。带图片的来信、未登记的命令和“/dream 是什么意思”这样的提问照常交给阿梦。

三个通道共用一份纯文本回执。首行显示英文命令和标题，例如 `/profile　我的资料`。详情每行一个字段，提醒按编号分段，摘要从第二行开始保留原文及换行。

## Dream 长期记忆

Web、微信和本人 QQ 共用同一份记忆。北京时间每天 03:00，阿梦检查上次聊天结束后的空闲时间；严格超过批次间隔（默认 60 分钟）才归档，否则一小时后再检查。聊天请求达到可用输入预算的 80% 时也会启动后台 Dream。服务重启后会补查错过的检查，接续已有上传。

本地 SQLite 每次从本人共享会话的一份最终快照追加新消息，包括最新批次。比如微信静默办事时，用户的来信和工具执行结果会归档，生成过但已被移除的收尾回复不会进入归档。出现下一批后，上一批才导出 TXT、同步到 Hindsight。每份 TXT 的正文直接上传。待处理文件每 30 秒查询一次，全部确认入库后，阿梦才把相应的旧对话整理成持久摘要。三步起止和数量登记在归档库，重启后从原步骤接续。最新批次在 checkpoint 中完整保留。模型请求超长时，本地归档提交后即可为这次请求临时折叠其中较早的完整回合。追问往事时，阿梦可以用 `reflect_memory` 从 Hindsight 查找依据。

启动前在根目录 `.env` 配置归档路径、导出路径、`HINDSIGHT_BASE_URL` 和 `HINDSIGHT_BANK_ID=AMeng`，然后按上文运行 `python main.py`。需要单独检查或推进离线处理时，可以使用以下命令。

```powershell
python -m memory archive
python -m memory export
python -m memory sync
python -m memory dream
```

配置、数据格式和恢复规则见[记忆处理文档](memory/README.md)。本机 Hindsight 服务的启动说明见 [Hindsight 文档](hindsight/README.md)。

## 从哪里读代码

| 文件 | 职责 |
| --- | --- |
| [main.py](main.py)、[web_api.py](web_api.py) | 启动单进程服务，打开存储，创建共享运行时并处理 HTTP 请求。 |
| [channels/lifecycle.py](channels/lifecycle.py) | 启用微信和 QQ，管理监听任务、发送器及客户端的关停顺序。 |
| [chat/runtime.py](chat/runtime.py) | 通过 `turn()` 串行处理整轮聊天和气泡投递，通过 `send_to_owner()` 主动发信。 |
| [chat/session.py](chat/session.py) | 生成三个聊天入口与离线归档共用的私人会话键。 |
| [chat/agent.py](chat/agent.py)、[chat/prompts.py](chat/prompts.py) | 装配并调用聊天模型和工具，每次模型调用前组装人设、当前资料和回复指令。 |
| [chat/reply_policy.py](chat/reply_policy.py) | Web 直接作答，微信和本人 QQ 私聊按语境决定回复方式。 |
| [channels/wechat.py](channels/wechat.py) | 微信登录、本人身份校验、图片准备与回复。 |
| [channels/qq.py](channels/qq.py)、[channels/qq_identity.py](channels/qq_identity.py) | QQ 网关收发，以及独立的本机身份查询。 |
| [tools/chat_tools.py](tools/chat_tools.py)、[tools/user_memory.py](tools/user_memory.py) | 联网搜索、查询北京时间，通过 `update_user_profile` 合并并保存用户资料。 |

Dream 的离线回归测试位于本机的 `tests/`，可在项目根目录连同其他测试一起运行。

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```
