# 阿梦 AMeng

阿梦是一个在 Windows 上运行的单用户聊天助手。FastAPI 提供 Web 接口，微信在同一进程中监听来信。两个入口使用同一个阿梦实例、同一段聊天历史和同一份个人资料。离线记忆处理可单独手动运行。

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
| GET | `/api/profile` | 查看当前用户已填写的资料。用户标识由服务端提供。 |

服务启动时按 `.env` 的 `USER` 从 SQLite 加载一次个人资料。每位用户在 `("users", user_id)` 命名空间中使用一个 `profile` 键，字典中只保存已填写的字段。保存工具可一次提交多项变更，合并写库成功后更新聊天和 Web 共用的资料实例。同一回合的独立工具可以并行执行。

Web 直接返回正文。微信会根据语境正常回复、分条、自然收尾或静默，也可以按用户意愿安静地完成工具调用。两端均可联网搜索、查询当前北京时间、保存用户明确提供的姓名、称呼、生日和回答偏好。

例如先在 Web 告诉阿梦“小猫叫栗子”，再在微信问“小猫叫什么？”，两条来信会进入同一个 `private_chat` 会话。

## 配置

在仓库根目录的本地 `.env` 中填写配置。

| 变量 | 用途 |
| --- | --- |
| `USER` | Web、微信和离线归档共用的用户标识。 |
| `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR` | 聊天数据库目录。 |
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
| [main.py](main.py)、[web_api.py](web_api.py) | 启动单进程服务，打开存储，处理 HTTP，管理微信后台任务。 |
| [chat/runtime.py](chat/runtime.py) | 两个入口串行处理完整回合，关闭时等微信最后一个气泡发完。 |
| [chat/session.py](chat/session.py) | 根据用户标识生成在线聊天与离线归档共用的检查点键。 |
| [chat/agent.py](chat/agent.py)、[chat/reply_policy.py](chat/reply_policy.py) | 组装模型和工具，Web 直接作答，微信按语境决定回复方式。 |
| [channels/wechat.py](channels/wechat.py) | 微信登录、本人身份校验、图片准备与回复。 |
| [tools/chat_tools.py](tools/chat_tools.py)、[tools/user_memory.py](tools/user_memory.py) | 联网搜索、查询北京时间，通过 `update_user_profile` 合并并保存用户资料。 |

本地离线测试在 `tests/` 下，沿用项目忽略规则。可在项目根目录执行：

```powershell
python -B -m unittest discover -s tests -p "test_*.py"
```
