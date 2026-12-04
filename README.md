# 阿梦 AMeng

阿梦在 Windows 上支持 Web、微信和本人 QQ 私聊。三个入口共用同一个阿梦实例，你可以切换入口接着上一轮聊天。

## 在 Windows 上启动

在项目根目录使用 Conda 环境 `py312ameng`（Python 3.12）：

```powershell
conda activate py312ameng
python -m pip install -r requirement.txt
python main.py
```

服务地址为 `http://127.0.0.1:8000`。微信等待扫码时即可使用 Web。扫码后用登录账号给自己发文字或图片，阿梦会在微信原消息下回复。按 Ctrl+C 关闭服务，程序会等待当前回合收尾。

## 用 Postman 聊天

| 方法 | 路径 | 用法 |
| --- | --- | --- |
| GET | `/api/health` | 检查服务，正常返回 `{"status":"ok"}`。 |
| POST | `/api/chat` | 在 **Body → raw → JSON** 中填写 `{"message":"你好"}`，从响应的 `parts` 列表读取回复。空消息或纯空白消息会返回 HTTP 422。 |
| POST | `/api/notify` | 主动发一条消息给本人，可选微信、QQ 或自动选择。 |
| GET | `/api/profile` | 查看当前用户已填写的资料。用户标识由服务端提供。 |

服务启动时按 `.env` 的 `USER` 从 SQLite 加载一次个人资料。每位用户在 `("users", user_id)` 命名空间中使用一个 `profile` 键，字典中只保存已填写的字段。保存工具可一次提交多项变更，合并写库成功后更新聊天和 Web 共用的资料实例。同一回合的独立工具可以并行执行。

Web 直接返回正文。微信和本人 QQ 私聊都根据语境决定如何回应。正常聊天时可分段回复，道别时用一个气泡收尾，明确说“不用回”时只记录来信。如果同时交代了任务，阿梦会安静地办理。三个通道均可联网搜索、查询当前北京时间、保存用户明确提供的姓名、称呼、生日和回答偏好。

例如先在 Web 告诉阿梦“小猫叫栗子”，再在微信问“小猫叫什么？”，两条来信会进入同一个 `private_chat` 会话。

## 用 Postman 测试主动消息

向 `http://127.0.0.1:8000/api/notify` 发送 **POST** 请求，在 **Body → raw → JSON** 中选择一组正文。

| 测试目的 | JSON 正文 | 预期 |
| --- | --- | --- |
| 只发微信 | `{"text":"微信主动发送测试","channel":"wechat"}` | 发给当前核验的本人微信。服务刚重启时，先用本人微信给阿梦发一句，让 SDK 取得会话上下文。 |
| 只发 QQ | `{"text":"QQ 主动发送测试","channel":"qq"}` | 发给 `QQ_OWNER_OPENID`，HTTP 客户端就绪即可尝试，无需先发来私聊。 |
| 自动选择 | `{"text":"自动选择通道测试"}` | 省略通道等同于 `"channel":"auto"`。按 `.env` 配置的顺序尝试，只有首选通道明确未发出时才切换。 |

正文去掉首尾空白后支持 1～4000 个字符，保留内部换行，整条作为一个气泡发送。无效正文、通道或未知字段（例如把 `channel` 写成 `chanel`）会在投递前返回 HTTP 422。响应里的 `requested_channel` 是请求选项，`channel` 只在平台确认接受后填写。以下示例中，微信缺少上下文，QQ 接受了消息。

```json
{
  "status": "sent",
  "requested_channel": "auto",
  "channel": "qq",
  "history_recorded": true,
  "detail": "微信缺少本人会话上下文，请先从本人微信给阿梦发一条消息。QQ已接受消息。"
}
```

`not_sent` 表示所选通道都明确没有发出，`detail` 给出原因。`unknown` 表示平台可能已经收件，例如提交后读取响应超时，程序会停止投递，请先查看对应会话。确认发送后，正文会写入终端和通道日志，并直接追加到共享聊天历史。写入成功时 `history_recorded` 为 `true`。写库失败时，`status` 仍为 `sent`，`history_recorded` 为 `false`，程序不会重发。

如果上一轮有尚未完成的工具调用，追加提醒后该轮按已结束处理。历史中仍保留这次缺少结果的工具调用，要求工具调用与结果成对的模型接口可能拒绝下一轮聊天请求。

服务内通过 `await runtime.send_to_owner(text, channel="auto")` 主动发信，和 Postman 使用同一套通道顺序、回执判断及共享历史。

## 在 QQ 中聊天

在本地 `.env` 填写机器人的 `QQ_BOT_APP_ID`、`QQ_BOT_APP_SECRET`，并将 `QQ_OWNER_OPENID` 设为你本人的私聊 `user_openid`。启动服务，终端显示“QQ 网关已就绪”后，用绑定的 QQ 账号私聊阿梦。机器人通过官方 WebSocket 收信，本地无需开放公网端口。

QQ 私聊正常回复时按空行分气泡，单次换行保留在同一个气泡内。气泡不引用来信，按顺序发送，间隔 0.8 秒。QQ 按主动消息处理这些气泡，投递需要相应权限。阿梦每轮最多发送 4 个气泡，多出的段落合并到最后一个气泡，每个气泡沿用 SDK 的正文长度上限。普通气泡和主动消息均只提交一次，收到平台消息 ID 后才记为已发送。收信网关退出后，只要 QQ 的 HTTP 接口仍可用，绑定账号仍可以收到主动消息。

终端和 `data/logs/qq.log` 都会显示本人私聊的正文，并逐条记录成功发出的气泡编号和文字。其他账号发来私聊时，两处都提示“检测到未绑定账号的 QQ 私聊消息，已跳过”。群内 @阿梦 时提示“检测到 QQ 群聊消息，已跳过”。这两类提醒只包含消息类型，均不会触发阿梦回复。

本人 QQ 私聊与 Web、微信共用 `private_chat` 历史、离线归档和同一份个人资料。例如，你在 QQ 说“以后叫我小河”，阿梦保存后，切回 Web 或微信也会使用这个称呼。QQ 私聊同样可以查询时间和联网搜索。

### 查看自己的 QQ 平台标识

首次绑定只需先填写机器人凭证。退出正在使用同一机器人的聊天服务，在项目根目录运行：

```powershell
python -m channels.qq_identity
```

用自己的 QQ 账号将终端生成的随机口令私聊发给机器人。脚本收到匹配消息后，在本机终端显示你的 `user_openid` 并退出。将该值填入 `QQ_OWNER_OPENID` 后重启聊天服务。

## 配置

在仓库根目录的本地 `.env` 中填写配置。

| 变量 | 用途 |
| --- | --- |
| `USER` | Web、微信、本人 QQ 私聊和离线归档共用的用户标识。 |
| `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR` | 聊天数据库目录。 |
| `AMENG_CHECKPOINT_DB_NAME`、`AMENG_MEMORY_DB_NAME` | 分别保存聊天历史和长期个人资料的 SQLite 文件名。 |
| `MODEL_PROVIDER`、`DEEPSEEK_MODEL` | 聊天模型的供应商和模型名。 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_API_BASE` | 聊天模型密钥和接口基础地址。 |
| `TAVILY_API_KEY` | Tavily 联网搜索工具密钥。 |
| `QQ_BOT_APP_ID`、`QQ_BOT_APP_SECRET` | QQ 开放平台机器人的应用 ID 和密钥。配置后启用 QQ 通道。 |
| `QQ_OWNER_OPENID` | 允许私聊阿梦的本人 QQ 标识。留空时，收到私聊或群内 @ 仅显示本地提醒。 |
| `AMENG_OUTBOUND_CHANNEL_ORDER` | 主动消息的自动发送顺序。默认为 `wechat,qq`（微信优先），改为 `qq,wechat` 可优先 QQ。重启服务后生效。 |

## 离线聊天记忆

聊天历史先写入 SQLite 检查点。可按需归档新消息、更新受影响批次的 TXT 分块、向 Hindsight 提交或查询增量入库任务，也可以使用 Dream 一次串起三个阶段。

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
| [main.py](main.py)、[web_api.py](web_api.py) | 启动单进程服务，打开存储，处理 HTTP，管理微信和 QQ 后台任务。 |
| [chat/runtime.py](chat/runtime.py) | 各入口串行处理完整回合，关闭时等已开始的回复投递完成。 |
| [chat/session.py](chat/session.py) | 生成三个聊天入口与离线归档共用的私人会话键。 |
| [chat/agent.py](chat/agent.py)、[chat/reply_policy.py](chat/reply_policy.py) | 提供聊天提示词和工具。Web 直接作答，微信和本人 QQ 私聊按语境决定回复方式。 |
| [channels/wechat.py](channels/wechat.py) | 微信登录、本人身份校验、图片准备与回复。 |
| [channels/qq.py](channels/qq.py)、[channels/qq_identity.py](channels/qq_identity.py) | QQ 网关收发，以及独立的本机身份查询。 |
| [tools/chat_tools.py](tools/chat_tools.py)、[tools/user_memory.py](tools/user_memory.py) | 联网搜索、查询北京时间，通过 `update_user_profile` 合并并保存用户资料。 |

本地离线测试在 `tests/` 下，沿用项目忽略规则。可在项目根目录执行：

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```
