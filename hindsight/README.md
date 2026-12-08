# 部署 Hindsight 长期记忆服务

聊天服务通过本机 HTTP 连接 Hindsight。可选择 [Windows 原生安装](#windows-原生安装)或 [Docker Desktop](#docker-desktop)。两条路线均使用 API 端口 `8888` 和管理页面端口 `9999`，在同一台机器上选一条运行。Web 聊天入口在 `8000`。[AMeng 部署指南](../DEPLOYMENT.md)

## 准备服务端配置

从项目根目录打开 PowerShell，首次部署时复制[服务端模板](.env.example)，填入自己的 `HINDSIGHT_API_LLM_API_KEY`，并核对模型名与供应商。

```powershell
if (-not (Test-Path -LiteralPath .\hindsight\.env)) {
    Copy-Item -LiteralPath .\hindsight\.env.example -Destination .\hindsight\.env
}
notepad .\hindsight\.env
```

| 文件 | 谁读取 | 主要内容 |
| --- | --- | --- |
| 根目录 `.env` | 聊天服务 | `HINDSIGHT_BASE_URL=http://localhost:8888` 和 `HINDSIGHT_BANK_ID=AMeng`。Dream 上传和聊天回忆使用同一个库。 |
| `hindsight/.env` | Hindsight 原生进程或 Docker 容器 | 模型供应商、密钥、本地向量与重排模型路径、worker ID。使用每行 `KEY=value` 的格式。 |

已有安装请在 `hindsight/.env` 中更新以下两项。原生启动脚本会切换到 `hindsight/`，因此项目可以放在任意盘符。Docker 启动脚本会把路径转换为容器内的 `/models/embeddings` 和 `/models/reranker`。

```dotenv
HINDSIGHT_API_EMBEDDINGS_LOCAL_MODEL=./model/hindsight-models/embeddings
HINDSIGHT_API_RERANKER_LOCAL_MODEL=./model/hindsight-models/reranker
```

## 两种方式共用的本地模型

模型保存在项目的 `hindsight/model/hindsight-models/`，已加入 Git 忽略规则。

| 子目录 | Hugging Face 模型 | 用途 |
| --- | --- | --- |
| `embeddings/` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 将文字转换成向量，用于检索记忆。 |
| `reranker/` | `hindsight-ai/hs-rerank-1` | 给检索到的候选记忆重新排序。 |

启动时，[模型准备脚本](prepare_models.py)按固定版本的文件清单检查大小。两个模型都齐全时直接加载，无需访问 Hugging Face。缺少文件或大小不符时，先从执行环境自己的 Hub 缓存复制相同版本的文件，其余文件再下载到对应子目录。原生启动使用 Windows 用户的缓存；Docker 使用临时准备容器可见的缓存。两种方式都优先复用项目里已有的模型。下载中断后重新运行同一启动命令即可。

首次部署可以直接启动，也可以在安装 Hindsight 的 Python 环境中从项目根目录提前备好模型，随后在同一台电脑上选择任一启动方式。

```powershell
python .\hindsight\prepare_models.py .\hindsight\model\hindsight-models
```

如果访问 Hugging Face 时反复出现 `SSL: UNEXPECTED_EOF_WHILE_READING`，可以在当前 PowerShell 中设置以下两项再重试。启动脚本会将它们传给 Docker 下载进程。示例使用第三方镜像，下载的两个模型是公开的，准备脚本使用匿名请求。[Hugging Face 下载说明](https://huggingface.co/docs/huggingface_hub/en/guides/download) · [镜像使用说明](https://hf-mirror.com/)

```powershell
$env:HF_ENDPOINT = "https://hf-mirror.com"
$env:HF_HUB_DISABLE_XET = "1"
```

## Windows 原生安装

### 安装和启动 API

以下步骤使用 Windows x64、Python 3.12 和 Hindsight API 1.3.0。从项目根目录打开 PowerShell，在项目的 Conda 环境中安装一次服务端，随后运行[原生启动脚本](start-native.ps1)。

```powershell
conda activate py312ameng
python -m pip install "hindsight-api==1.3.0"
.\hindsight\start-native.ps1
```

日常启动只需激活环境并运行最后一行。保持终端开着，等出现 `Application startup complete`，用浏览器打开[健康检查](http://127.0.0.1:8888/health)。返回 `status: healthy` 和 `database: connected` 表示 API 与数据库已就绪。DeepSeek 的 API 连接仍需要网络。[官方安装说明](https://hindsight.ai/oss/developer/installation#windows)

### 打开管理页面

安装带 npm 的 Node.js 后，**另开一个 PowerShell**，运行下面的命令。首次使用 `npx.cmd` 时按提示确认安装管理页面包。

```powershell
npx.cmd @vectorize-io/hindsight-control-plane --hostname 127.0.0.1 --port 9999 --api-url http://127.0.0.1:8888
```

打开 [Hindsight Control Plane](http://127.0.0.1:9999)，可查看记忆库、实体和查询结果。新实例首次打开时库列表可以为空。平时关闭时在各自终端按 **Ctrl+C**；下次先启动 API，再启动管理页面。[官方 Control Plane 说明](https://hindsight.ai/oss/developer/installation#control-plane)

## Docker Desktop

1. 启动 Docker Desktop，等待引擎就绪。按上文准备好 `hindsight/.env`。在**项目根目录**打开 PowerShell 运行：

   ```powershell
   .\hindsight\start.ps1
   ```

   [Docker 启动脚本](start.ps1)先用镜像自带的 Python 检查或补齐项目里的模型，Windows 只需安装 Docker Desktop。准备成功后，服务容器以只读方式挂载该目录。容器首次创建时载入 `.env`，已运行的容器会继续提供服务。若 Windows PowerShell 提示脚本执行受限，可仅为本次进程执行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\hindsight\start.ps1`。

2. 首次初始化时可用 `docker logs --tail 100 -f ameng-hindsight-demo` 查看日志。看到 `Application startup complete` 后打开[健康检查](http://127.0.0.1:8888/health)和[管理页面](http://127.0.0.1:9999)。这两个服务由同一个容器提供。跟踪日志时按 **Ctrl+C** 只退出日志查看。
3. 停止时执行 `docker stop ameng-hindsight-demo`。下次启动再运行 `.\hindsight\start.ps1` 即可。

**已有容器切换到项目模型目录。** 首次从旧版切换、移动项目目录，或更改 `hindsight/.env` 后，需要重建一次服务容器。先等现有任务完成并确认数据库备份，再逐条执行下面的命令。已停止的容器可以从第二条开始。请保留 `ameng-hindsight-demo-data` 命名卷和原来的 worker ID。新容器会重新挂载原数据库卷以及项目里的模型。

```powershell
docker stop ameng-hindsight-demo
docker rm ameng-hindsight-demo
.\hindsight\start.ps1
```

## 验证记忆写入和查询

两种部署方式都可以用同一套浏览器测试。打开 [Hindsight API 交互页面](http://127.0.0.1:8888/docs)，每一步展开对应操作，点 **Try it out**，在 `bank_id` 参数中填 `deploy-test`，填写 **Request body** 后点 **Execute**。这会在单独的测试库中写入一条虚构事实。

| 顺序 | 操作 | JSON 正文 | 看什么结果 |
| --- | --- | --- | --- |
| 1 | `PUT /v1/default/banks/{bank_id}` | `{"name":"部署验证"}` | 成功返回库信息，管理页面刷新后可见 `deploy-test`。 |
| 2 | `POST /v1/default/banks/{bank_id}/memories` | `{"items":[{"content":"阿卓把蓝色温度计放进了标着青竹的抽屉。"}],"async":false}` | 等待提取完成，响应应有 `success: true`。 |
| 3 | `POST /v1/default/banks/{bank_id}/reflect` | `{"query":"阿卓把蓝色温度计放在哪个抽屉？"}` | 响应的 `text` 中应能答出“青竹”。 |

健康检查成功、写入或查询报模型连接错误时，查 **Hindsight** 终端或容器日志，核对 `hindsight/.env` 中的密钥、供应商、模型权限和网络。聊天服务在第一次有切片要上传时会创建正式的 `AMeng` 库；联调入口见[在聊天中运行 Dream](../DEPLOYMENT.md#启用-dream-长期记忆)。

## 数据位置与备份

| 内容 | Windows 原生 | 项目 Docker 容器 |
| --- | --- | --- |
| 提取后的记忆 | 默认嵌入式 PostgreSQL 实例名为 `hindsight`，默认数据目录为 `%USERPROFILE%\.pg0\instances\hindsight\data\`。使用自定义 pg0 目录或外部 PostgreSQL 时以其实际目录为准。 | 命名卷 `ameng-hindsight-demo-data` 挂到容器的 `/home/hindsight/.pg0`，可在 Docker Desktop 的 **Volumes** 中查看。 |
| 本地模型文件 | `hindsight/model/hindsight-models/`。 | 同一项目目录只读挂载到 `/models`，重建容器后仍可复用。 |

备份提取后的记忆时，原生部署可在 `hindsight/` 中运行 `hindsight-admin backup` 并指定一个新的 ZIP 输出路径；Docker 可在结束在途任务、停止容器后从 Docker Desktop 导出命名卷。两种部署各自维护 PostgreSQL；即使地址和 bank ID 相同，切换部署也需要单独迁移已有记忆。保留原库备份和本地聊天归档数据，已登记为上传完成的切片不会仅因换成空库自动重传。模型权重可按需重新下载。[pg0 数据目录](https://github.com/hindsightai/pg0#how-it-works) · [聊天服务数据备份](../DEPLOYMENT.md#停止重启和备份)
