# 阿梦 AMeng

阿梦是一个在 Windows 上运行的单用户聊天助手。命令行和微信共用同一个会话和长期记忆。普通消息从收到来信的通道回复，主动联系则由一个全局调度器选择发送通道。

## 在 Windows 上启动

在支持 Conda 的 Windows 交互式终端进入本仓库根目录，使用已有的 `py312ameng` 环境。先检查 Python 版本，再启动程序。

```powershell
conda activate py312ameng
python --version
python main.py
```

`python --version` 应显示 Python 3.12.x。看到「阿梦已上线」后，可以直接在终端输入一条消息。微信在后台启动，出现二维码时扫码登录，再用登录账号给自己发一条消息检查回复。输入 `exit` 或「退出」结束程序。

## 配置

在仓库根目录的本地 `.env` 中填写实际配置。密钥保存在本机，`.env` 已被 Git 忽略。

| 变量 | 用途 |
| --- | --- |
| `USER` | 各通道共用的用户标识。要接着原来的对话聊，请沿用原来的值和数据库。 |
| `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR` | 共同指定聊天数据库目录。 |
| `AMENG_CHECKPOINT_DB_NAME`、`AMENG_MEMORY_DB_NAME` | 分别是会话检查点和长期记忆的 SQLite 文件名。 |
| `MODEL_PROVIDER`、`DEEPSEEK_MODEL` | 聊天模型的供应商标识和模型名。 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_API_BASE` | 聊天模型的 API 密钥和接口基础地址，使用供应商提供的值。 |
| `TAVILY_API_KEY` | 联网搜索密钥。主程序导入工具时会初始化 Tavily，因此只用命令行聊天也需要配置。 |
| `YUANFENJU_API_KEY` | 可选。调用缘份居生日论命工具时读取。 |

使用本地知识库时，还需要可访问的 Qdrant 服务和与索引一致的嵌入模型。

| 变量 | 用途 |
| --- | --- |
| `QDRANT_URL`、`QDRANT_COLLECTION` | Qdrant 服务地址和集合名称。 |
| `EMBEDDING_MODEL`、`SENTENCE_TRANSFORMERS_HOME` | 嵌入模型名和模型缓存目录。入库和检索共用模型。 |
| `PROJECT_ROOT`、`DB_DIR` | 仅建库入口使用，从两者组成的目录下读取 `raw_data/*.txt`。这是独立于聊天数据库的配置。 |

## 聊天归档与记忆处理

`memory` 包提供聊天归档、chunk 导出和 Hindsight 增量入库；Dream 将这些阶段串起来，每次运行一轮。当前由用户手动执行，聊天时的 Hindsight 检索和自动调度尚未接入。

在项目根目录、`py312ameng` 环境中运行所需命令：

```powershell
python -m memory archive
python -m memory export
python -m memory sync
python -m memory dream
```

前三个命令分别执行归档、导出和同步；`dream` 一次执行完整流程。配置、数据格式、恢复规则和代码调用示例集中在 [记忆处理文档](memory/README.md)。

## 普通回复和主动联系

- **普通回复**。终端直接回复，微信可以根据对话选择直接回复、简短收尾或静默。两个入口都使用 `private_chat` 会话。来信带有时间和通道标记，例如 `[2026-11-25 09:30][cli]: 早上好`，从微信收到的消息使用 `[wechat]`。
- **主动联系**。收到有效来信后开始计时，正式模式的间隔为 57–63 分钟。新来信会重新计时。到期时，如果有可用通道，就在 1 到 10 中抽取一个整数，按北京时间判断是否发送。

| 北京时间 | 发送概率（通道可用时） |
| --- | --- |
| 00:00–08:00 | 20% |
| 08:00–20:00 | 50% |
| 20:00–次日 00:00 | 70% |

发送优先级是微信 → QQ → 命令行。目前已经接入微信和命令行，QQ 为后续接入保留位置。微信需要收到登录本人带有效发送上下文的来信，当前代码只在该上下文对应来信的 24 小时内尝试主动发送。微信不可用时，可以发到仍在线的交互终端。一轮最多确认发送一条消息，成功后按实际通道写入共享历史。如果发送结果未知，本轮结束，以免重复投递。

## 从哪里读代码

| 文件 | 职责 |
| --- | --- |
| [main.py](main.py) | 启动入口，打开 SQLite，创建共享会话，并运行命令行、微信和主动调度。 |
| [chat/agent.py](chat/agent.py) | 组装模型、工具和提示词，处理正常来信、生成主动草稿、更新聊天历史。 |
| [chat/runtime.py](chat/runtime.py)、[chat/reply_policy.py](chat/reply_policy.py) | 管理共享会话、收发锁及计时计划，判断来信要回复、收尾还是静默。 |
| [channels/cli.py](channels/cli.py)、[channels/wechat.py](channels/wechat.py) | 处理各通道的输入、回复和主动发送。 |
| [proactive/scheduler.py](proactive/scheduler.py)、[proactive/registry.py](proactive/registry.py) | 调度器决定何时发送，注册表提供各通道的发送能力。 |
| [tools/my_tools.py](tools/my_tools.py)、[tools/RAG/](tools/RAG/) | Agent 工具，以及知识库的建库、检索和独立问答示例。 |
| [app_log.py](app_log.py) | 配置控制台日志和 `data/logs/` 下的滚动日志文件。 |
| [memory/README.md](memory/README.md) | 聊天归档、分块导出、Hindsight 同步和 Dream 的说明与代码入口。 |

学习 RAG 时，可以顺着 [build_index.py](tools/RAG/build_index.py) → [search.py](tools/RAG/search.py) → [ask_example.py](tools/RAG/ask_example.py) 阅读。建库脚本会修改 Qdrant 集合。已有索引时，可以从根目录运行 `python tools/RAG/ask_example.py`，查看带来源编号的原文和模型回答。

## 以后如何接入 QQ

1. 参考 [微信适配器](channels/wechat.py)，在 `channels/` 中实现 QQ 的登录、收信和回复。收到 QQ 消息时使用共享的 `ChatRuntime`，调用聊天方法时传入 `channel="qq"`，来信就会带上 `[qq]` 标记。
2. 通道就绪后，向共享的 `ChannelRegistry` 注册名为 `qq` 的 `ChannelSender`。`can_send()` 判断当前能否发送，`send(text)` 负责投递，通道退出时注销。
3. 在 [main.py](main.py) 的 `run_channels()` 中启动 QQ 任务，将已有的 `runtime` 和 `channels` 传给它，并在退出时等待它收尾。现有调度器已经为 QQ 排好优先级。
