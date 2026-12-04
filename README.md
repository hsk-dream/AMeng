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

三个聊天入口均可联网搜索、查询北京时间、保存用户明确提供的姓名、称呼、生日和回答偏好。例如先在 Web 告诉阿梦“小猫叫栗子”，再在微信问“小猫叫什么？”，两条来信会进入同一个私人会话。

服务启动时按 `.env` 的 `USER` 从 SQLite 加载一次个人资料。每位用户在 `("users", user_id)` 命名空间中使用一个 `profile` 键，字典中只保存已填写的字段。保存工具可以一次提交多项变更，写库成功后更新三个入口共用的资料实例。同一回合的独立工具可以并行执行。

## 基础配置

| 变量 | 用途 |
| --- | --- |
| `USER` | Web、微信、本人 QQ 私聊和离线归档共用的用户标识。 |
| `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR` | 项目根目录和聊天数据库目录。 |
| `AMENG_CHECKPOINT_DB_NAME`、`AMENG_MEMORY_DB_NAME` | 分别保存聊天历史和长期个人资料的 SQLite 文件名。 |
| `MODEL_PROVIDER`、`DEEPSEEK_MODEL` | 聊天模型的供应商和模型名。 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_API_BASE` | 聊天模型密钥和接口基础地址。 |
| `TAVILY_API_KEY` | Tavily 联网搜索工具密钥。 |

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
| [main.py](main.py)、[web_api.py](web_api.py) | 启动单进程服务，打开存储，创建共享运行时并处理 HTTP 请求。 |
| [channels/lifecycle.py](channels/lifecycle.py) | 启用微信和 QQ，管理监听任务、发送器及客户端的关停顺序。 |
| [chat/runtime.py](chat/runtime.py) | 通过 `turn()` 串行处理整轮聊天和气泡投递，通过 `send_to_owner()` 主动发信。 |
| [chat/session.py](chat/session.py) | 生成三个聊天入口与离线归档共用的私人会话键。 |
| [chat/agent.py](chat/agent.py)、[chat/prompts.py](chat/prompts.py) | 装配并调用聊天模型和工具，每次模型调用前组装人设、当前资料和回复指令。 |
| [chat/reply_policy.py](chat/reply_policy.py) | Web 直接作答，微信和本人 QQ 私聊按语境决定回复方式。 |
| [channels/wechat.py](channels/wechat.py) | 微信登录、本人身份校验、图片准备与回复。 |
| [channels/qq.py](channels/qq.py)、[channels/qq_identity.py](channels/qq_identity.py) | QQ 网关收发，以及独立的本机身份查询。 |
| [tools/chat_tools.py](tools/chat_tools.py)、[tools/user_memory.py](tools/user_memory.py) | 联网搜索、查询北京时间，通过 `update_user_profile` 合并并保存用户资料。 |

本地离线测试在 `tests/` 下，沿用项目忽略规则。可在项目根目录执行：

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```
