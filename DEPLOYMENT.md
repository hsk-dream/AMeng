# 在 Windows 上部署 AMeng

先用浏览器和 AI 助手聊一句，再选择[微信](#接入微信)、[QQ](#接入-qq) 或 [Dream 长期记忆](#启用-dream-长期记忆)。Web、本人微信和已绑定的 QQ 私聊共用个人资料和对话历史。以下命令在 Windows x64 的 PowerShell 中执行。

| 本机页面 | 什么时候打开 |
| --- | --- |
| [Web 交互页面](http://127.0.0.1:8000/docs) | 启动聊天服务后聊天、查询资料或测试主动发送 |
| [Hindsight 健康检查](http://127.0.0.1:8888/health) | 部署长期记忆后检查服务和数据库 |
| [Hindsight 管理页面](http://127.0.0.1:9999) | 启动管理页面后查看记忆库和入库内容 |

## 安装和配置

1. 准备 Git 和支持 `conda` 命令的 PowerShell。在仓库页面点击 **Code → HTTPS** 复制克隆地址，在准备存放项目的目录运行：

   ```powershell
   $amengRepo = Read-Host '请粘贴仓库的 HTTPS 克隆地址'
   git clone $amengRepo AMeng
   Set-Location .\AMeng
   conda create -n py312ameng python=3.12 -y
   conda activate py312ameng
   python --version
   python -m pip install -r requirement.txt
   ```

   看到 Python 3.12.x 且依赖安装完成后继续。后文的“项目根目录”指能看到 `main.py` 和 `requirement.txt` 的这个目录。

2. 从公开模板创建本机配置。已有 `.env` 时直接编辑，保留自己的配置。

   ```powershell
   if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
   notepad .env
   ```

3. 按下表填写配置并保存。数据库和归档目录在启动、导出时按需创建。模板使用 `AMENG_PROJECT_ROOT=.`，请从项目根目录启动聊天服务。两个真实的 `.env` 文件都应留在本机。

   | 配置 | 第一次部署时填写什么 |
   | --- | --- |
   | `USER` | 可以沿用 `owner`，也可以改为自己选的固定标识。以后改动会让服务按另一个用户读取会话和资料。 |
   | `AMENG_AI_NICKNAMES` | 助手昵称的 JSON 列表，第一项是常用昵称，其他项是别称，例如 `'["小舟", "舟舟"]'`。未配置或填 `[]` 时使用“AI 助手”。手动编辑后重启聊天服务。在聊天里说“以后你叫小满”会直接写回项目根目录的 `.env`，本轮生效，原常用昵称保留为别称。此操作需要服务账号能在项目根目录替换 `.env`。提醒、Dream 摘要和 Hindsight 记忆读写也使用当前昵称。 |
   | `DEEPSEEK_API_KEY` | 填自己的聊天模型密钥。模板已预填 DeepSeek 官方地址和模型；使用其他兼容接入点时一起核对供应商、模型名和基础地址。[DeepSeek API](https://api-docs.deepseek.com/) |
   | `TAVILY_API_KEY` | 填自己的 Tavily 搜索密钥。服务启动时会创建搜索工具，首次 Web 试聊前就需要配置。[Tavily 控制台](https://app.tavily.com/) |

## 在浏览器里第一次聊天

在项目根目录运行 `python main.py`，保持终端开着。服务默认监听本机 `127.0.0.1:8000`，适合本人使用。微信在后台等待扫码时，Web 已经可以接收消息。

1. 打开[Web 交互页面](http://127.0.0.1:8000/docs)，展开 **POST /api/chat**，点击 **Try it out**。
2. 在 **Request body** 中替换为下面的 JSON，点击 **Execute**。

   ```json
   {"message":"你好"}
   ```

3. 在 **Server response → Response body** 的 `parts` 中查看助手的回复。改成另一个问题再次执行，即可接着聊。也可以发送 `{"message":"/help"}` 查看本地命令。

如果页面打不开，检查启动终端是否还在运行，然后打开[聊天服务健康检查](http://127.0.0.1:8000/api/health)。返回 `{"status":"ok"}` 表示 HTTP 服务就绪。若 `/help` 有结果、普通聊天出错，检查模型名、密钥和终端里的供应商错误。HTTP 422 时检查是否传入含非空文本的 `message` 字段。

## 接入微信

1. 保持聊天服务运行。首次登录时，电脑会打开一张二维码。用准备和助手聊天的**本人微信**扫码确认；终端要求配对码时，输入手机上显示的码。看到 `微信登录成功` 后继续。后续启动 SDK 会尝试复用登录凭据。
2. 用**刚才扫码的账号**进入绑定的机器人会话，发「现在几点了？」。检查手机收到答复，电脑终端先出现 `微信收到`，接着出现 `微信发出`。也可以发送一张带配文的图片；看图需要主模型支持图像输入。
3. 在浏览器的 Web 交互页面展开 **POST /api/notify → Try it out**，填入 `{"text":"微信主动提醒测试","channel":"wechat"}` 并执行。看到 `status` 为 `sent`、`channel` 为 `wechat`，再到手机核对正文。每次点击都会尝试真实发送。

**重启后验证主动提醒**时，先从本人微信发一句话。即使 SDK 已自动登录，当次进程仍需要这条来信提供会话上下文。收发日志在 `data/logs/wechat.log`。

## 接入 QQ

1. 登录 QQ 开放平台，创建机器人或选择已有机器人。在该机器人的配置页取得 **AppID** 和 **AppSecret**。在手机 QQ 打开同一机器人的私聊会话；使用沙箱时，将准备绑定的本人 QQ 加入允许测试的账号。QQ 通道通过网关收信，私聊回复和主动提醒均通过平台的主动发送接口投递。[QQ 开放平台](https://q.qq.com/) · [官方快速创建入口](https://q.qq.com/qqbot/openclaw/login.html)
2. 在**项目根目录**的 `.env` 中填写 `QQ_BOT_APP_ID` 和 `QQ_BOT_APP_SECRET`；首次绑定时让 `QQ_OWNER_OPENID` 留空。只接入微信的读者可以把三项都留空。
3. 如果聊天服务正在运行，在主服务终端按 **Ctrl+C**，等它退出，让身份查询脚本单独监听这个机器人。在项目根目录运行：

   ```powershell
   conda activate py312ameng
   python -m channels.qq_identity
   ```

4. 终端会生成一次性口令。等出现 `QQ 网关已就绪`，用**本人 QQ 私聊机器人**，把本次口令完整、单独发成一条文字。脚本会打印 `user_openid=...` 并退出。把等号右侧的值填入 `.env` 的 `QQ_OWNER_OPENID`。这里需要机器人识别出的 OpenID，填数字 QQ 号无法匹配来信。
5. 在项目根目录重新运行 `python main.py`。看到 `QQ 网关已就绪` 后，在同一私聊发「现在几点了？」。手机应收到答复，终端应出现 `QQ 私聊收到` 和 `QQ 私聊发出`。其他人的私聊和群内 @ 只在终端提示。
6. 在浏览器的 **POST /api/notify** 中提交 `{"text":"QQ 主动提醒测试","channel":"qq"}`。检查响应的 `status`、`detail` 和手机实收消息。出现拒发时，结合 `data/logs/qq.log` 检查机器人权限、好友关系或平台频率限制。

**验证跨通道历史**可以在微信说「我的测试小猫叫栗子」，再到 QQ 或 Web 问「我刚才说的小猫叫什么？」。图片、多气泡、静默回复、默认通道顺序和主动投递结果见[微信与 QQ 收发说明](channels/README.md)。

## 启用 Dream 长期记忆

根目录模板已为聊天服务配置 `HINDSIGHT_BASE_URL=http://localhost:8888` 和 `HINDSIGHT_BANK_ID=AMeng`。另从 `hindsight/.env.example` 创建 `hindsight/.env`，为记忆服务填写模型密钥。选择下表中的一条路线，两种方式默认占用同一组端口。

| 方式 | 启动方式与说明 |
| --- | --- |
| [Windows 原生安装](hindsight/README.md#windows-原生安装) | 在 Conda 环境安装服务端后，从项目根目录运行 `.\hindsight\start-native.ps1`。管理页面另开终端用 `npx.cmd` 启动。 |
| [Docker Desktop](hindsight/README.md#docker-desktop) | 在项目根目录运行 `.\hindsight\start.ps1`，容器同时提供 API 和管理页面。数据保存在命名卷中。 |

两个入口共用 `hindsight/model/hindsight-models/` 中的向量和重排模型，首次启动会补齐缺失文件。已有 Docker 容器切换时需保留原数据库卷并重建一次。[模型准备与目录](hindsight/README.md#两种方式共用的本地模型)

先按[独立验证记忆读写](hindsight/README.md#验证记忆写入和查询)在测试库里验证一次写入和查询。要验证聊天服务与 Hindsight 的连接，在 Web 交互页面向 `POST /api/chat` 提交 `{"message":"/dream"}`，再提交 `{"message":"/dream status"}` 查看归档、切片、上传和摘要进度。Dream 会处理真实共享会话。只有当前一个聊天批次时，最新批次完整保留，本地归档成功、切片和上传均为 0 是预期结果。

要观察首次入库，在第一批测试聊天结束后，隔**超过批次间隔**（默认 60 分钟）再发一条普通来信，然后执行 `/dream`。有符合导出条件的旧对话时，首次上传会创建 `AMeng` 记忆库；等上传完成可在管理页面核对。之后可在聊天里请助手回忆先前的事，在 `data/logs/tools.log` 核对 `reflect_memory` 的调用。[归档和聊天批次](memory/README.md#归档和聊天批次)

## 停止、重启和备份

在聊天服务的终端按 **Ctrl+C** 并等待退出。再次使用时，从项目根目录激活 `py312ameng` 并执行 `python main.py`；需要长期记忆时先恢复同一个 Hindsight 实例。使用模板路径部署时：

| 位置 | 内容与备份 |
| --- | --- |
| `data/databases/` | 聊天 checkpoint、个人资料、提醒数据库。关停聊天服务后整体备份，保留目录内 SQLite 配套文件。 |
| `data/chat_archive/`、`data/media/images/` | 本地归档库、导出的 TXT 切片、按编号引用的聊天原图。换机器时随聊天数据库一起复制。 |
| 根目录 `.env`、`hindsight/.env` | 分别保存主程序和记忆服务配置，包含个人凭证，应单独保管。 |
| `data/logs/` | 本人聊天收发、工具及 Dream 日志，适合本机排查，公开问题时请先隐去个人内容。 |
| Hindsight PostgreSQL | 原生数据库与 Docker 卷各自保存提取后的记忆，备份及模型缓存的位置见[数据位置](hindsight/README.md#数据位置与备份)。 |
