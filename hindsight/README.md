# Hindsight 容器启动目录

此目录集中保存 Hindsight 服务端的配置与启动入口，不依赖 `examples`。Docker Desktop 需要处于运行状态，启动容器不需要激活 Conda。

| 文件 | 用途 |
| --- | --- |
| `.env` | 本机实际使用的服务端配置与密钥，已被项目 Git 规则忽略。 |
| `.env.example` | 不含真实密钥的配置模板。 |
| `start.ps1` | 已有容器继续使用；容器不存在时，读取本目录 `.env` 创建容器。 |

服务端配置以本目录 `.env` 为准，保留原有 `HINDSIGHT_API_*` 项，并设置固定的 `HINDSIGHT_API_WORKER_ID`。Docker 在创建容器时读取该文件；以后修改配置后，需要按下文步骤重建容器。

## 启动

在 PowerShell 中执行：

```powershell
& 'E:\AMeng\hindsight\start.ps1'
```

脚本通过自身路径定位 `.env`，不要求先切换工作目录。如果 Windows PowerShell 提示禁止运行脚本，可以只为这次子进程执行指定策略：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'E:\AMeng\hindsight\start.ps1'
```

新克隆的项目不会包含真实 `.env`，需要先复制模板并填写自己的密钥：

```powershell
Copy-Item -LiteralPath 'E:\AMeng\hindsight\.env.example' -Destination 'E:\AMeng\hindsight\.env'
```

已有真实 `.env` 时直接使用，不要用模板覆盖它。

## 验证启动

```powershell
docker logs --tail 100 -f ameng-hindsight-demo
```

看到 `Application startup complete` 和 `Uvicorn running` 后，用另一个 PowerShell 终端检查：

```powershell
Invoke-RestMethod 'http://localhost:8888/health'
```

`status=healthy`、`database=connected` 表示 API 和数据库可用。模型初始化可能耗时数分钟，容器状态为运行中不等于服务已经就绪；健康检查也不代表 DeepSeek 的生成调用已经验证。

- 管理界面：[http://localhost:9999](http://localhost:9999)
- API：[http://localhost:8888](http://localhost:8888)

## 停止和再次启动

```powershell
docker stop ameng-hindsight-demo
```

再次执行 `start.ps1` 即可启动同一容器。脚本不会自动重建已有容器。

## 修改配置后应用

`--env-file` 在创建容器时读取配置；修改、移动配置文件或执行 `docker restart`，不会更新现有容器的环境变量。

修改本目录 `.env` 后，需要在后台任务完成、可以中断服务时，手动重建容器：

```powershell
docker stop ameng-hindsight-demo
docker rm ameng-hindsight-demo
& 'E:\AMeng\hindsight\start.ps1'
```

请逐条确认执行成功后再继续。`docker rm` 移除容器；启动脚本继续挂载同一个数据库卷，不创建另一份记忆库。首次从旧的随机 Worker ID 切换到固定 ID 时，尤其应先确认没有处理中任务，避免遗留旧身份的任务。

## 数据与模型的位置

- 数据库仍位于 Docker 命名卷 `ameng-hindsight-demo-data`，挂载到容器的 `/home/hindsight/.pg0`。它不在 `examples` 中，删除示例目录不会删除该数据卷。
- 模型缓存沿用现有配置，位于容器内 `/home/hindsight/.cache/huggingface`。当前没有单独挂载模型缓存卷；停止、启动同一容器会保留缓存，删除并重建容器可能重新下载自定义模型。
- 本目录保存启动文件，不复制数据库或模型权重。保留数据库时不要删除 `ameng-hindsight-demo-data` 卷。

## 与阿梦主程序的配置关系

`hindsight/.env` 供 Docker 使用，项目根目录 `.env` 供阿梦主程序使用。根目录中已有的客户端连接配置继续保留：

```dotenv
HINDSIGHT_BASE_URL=http://localhost:8888
HINDSIGHT_BANK_ID=你当前使用的记忆库ID
```

以上是格式示意，不要把占位文字写入现有配置。`HINDSIGHT_BANK_ID` 继续使用已有值，避免连接到另一份记忆库。

容器启动与正式 `memory` 包均不依赖 `examples/hindsight/.env`，后续删除示例目录不影响这两个入口。

参考：[Docker 环境变量文件](https://docs.docker.com/reference/cli/docker/container/run/#set-environment-variables--e---env---env-file)、[启动已有容器](https://docs.docker.com/reference/cli/docker/container/start/)。
