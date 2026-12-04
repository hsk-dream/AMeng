# 聊天归档与记忆处理

本页集中说明 `memory` 包的归档、导出、Hindsight 同步与单轮 Dream。所有命令均从项目根目录执行；项目启动和聊天功能见 [项目 README](../README.md)。下文中的配置与数据路径均以项目根目录为基准。

## 手动归档与数据库分批

在 `E:\AMeng` 项目根目录运行：

```powershell
python -m memory archive
```

脚本只读当前会话主命名空间的最新 checkpoint，把未归档的消息追加到独立 SQLite 数据库，不调用模型。源库由 `AMENG_PROJECT_ROOT`、`AMENG_DB_DIR`、`AMENG_CHECKPOINT_DB_NAME` 指定；归档库由 `AMENG_PROJECT_ROOT`、`AMENG_CHAT_ARCHIVE_DIR`、`AMENG_CHAT_DB_NAME` 指定，当前为 `E:\AMeng\data\chat_archive\ameng_chat_archive.db`。

同一会话按 `message_id` 去重，只保留首次归档的内容。原消息后来被修改或从 checkpoint 中移除，都不会改写或删除已归档记录。首次归档也只读最新快照，不回溯旧 checkpoint；因此必须在压缩或清理聊天内容前先成功归档。当前仍需手动执行，尚未接入压缩前触发或定时任务。

归档模块创建前两张表；导出和入库模块按需在同一个数据库中建立各自的日志表：

| 表 | 内容 |
| --- | --- |
| `archive_messages` | 消息及其有效时间、时间来源、批次编号。 |
| `archive_logs` | 每次实际新增消息的成功归档日志，也用于定位上次成功归档的 checkpoint。 |
| `chunk_export_logs` | 每次成功导出的 chunk 清单、来源批次和新增消息范围，同时保存导出进度。 |
| `hindsight_upload_logs` | 固定入库请求、文档 ID、操作 UUID 和处理状态，支持中断后查询原任务。 |

`archive_messages` 保存 `seq`、`thread_id`、`message_id`、`message_type`、`text_content`、`payload_type`、`payload`，以及 `sent_at`、`time_source`、`batch_no`。`seq` 表示首次归档顺序，`text_content` 便于直接查看。读取 `payload` 可还原消息正文、原始字段和工具结果。

微信和 QQ 的图片编号格式为 `YYYY-MM-DD_<64位小写十六进制SHA-256>`，日期取首次收图时的北京时间。检查点在消息正文和 `additional_kwargs["image_ids"]` 中保存完整编号。图库位于项目根目录的 `data/media/images/`，原图文件名为完整编号加扩展名。

首次归档图文消息时，程序保留配文和全部图片编号，并按 `image_ids` 的顺序把附件放入归档消息的 `payload`。能读取的原图以完整图片块保存。若某张原图丢失，对应位置保存文字标记 `[原图缺失：<完整图片编号>]`，随后继续归档其余图片和后面的消息。

缺图标记记录的是首次归档时的附件状态。`text_content` 仍取自原聊天正文，供 TXT 导出和 Hindsight 使用。增量归档会跳过已有消息 ID，因此日后找回原图放回图库后，在线聊天可以重新读图，已归档消息仍保留首次记录的标记。

备份在线聊天数据时，同时保存检查点数据库和 `data/media/images/`，以便阿梦日后仍能通过编号查看旧图。恢复图库时保留原文件名，日期也是检查点引用的一部分。

新消息写入 `text_content` 前，先将 CRLF（`\r\n`）和单个 CR（`\r`）统一为 LF（`\n`），再把每一个实际 LF 换行替换为一个普通空格。连续两个实际换行会得到两个空格，不合并其他空白，不移除原有空格或制表符；正文中由反斜杠与字母 `n` 组成的字面文本 `\n` 保持不变。

因此，归档消息中的多行代码和段落在 `text_content` 中会变为单行，原有缩进空格仍保留；需要还原原始多行正文时，应读取未改变的完整 `payload`。

时间解析使用替换换行前的原文，只从消息开头的项目时间前缀提取，例如 `[2026-12-02 09:00][wechat]: ...`，正文中提到的日期不作为发送时间。`sent_at` 使用带北京时间偏移的 ISO 8601 字符串，例如 `2026-12-02T09:00:00+08:00`。

| `time_source` | 含义 |
| --- | --- |
| `explicit` | 消息本身具有可解析的时间前缀。 |
| `inherited` | 本条没有有效时间，沿用前一条归档消息的有效时间，包括跨次运行的继承。 |
| `unknown` | 本条没有有效时间，也没有可继承的时间；`sent_at` 为 `NULL`。 |

继承时间不是精确发送时间。项目来信前缀记录的是程序处理来信的时间，历史主动消息的前缀记录当时确认发送的时间。开头未知的时间不事后补填；显式时间早于上一条时原样保存，并作为下一条的继承依据，不重新排序历史消息。

分批间隔在 `.env` 中设置：

```dotenv
AMENG_CHAT_BATCH_GAP_MINUTES=60
```

`batch_no` 在每个会话中从 `1` 开始，只有同时满足以下条件才为新消息创建下一批：

1. 当前消息与上一条消息的有效时间均已知，且间隔**严格超过 60 分钟**；刚好 60 分钟不分批。
2. 加入当前消息之前，当前批次已经同时包含用户和阿梦两方的消息。

用户参与方由 `human` 消息确认；阿梦参与方由有非空白文本且没有 `tool_calls` 的 `ai` 消息确认。工具调用、工具结果和其他类型消息照常归档并分配批次，但不作为用户或阿梦参与的依据。只有一方或没有有效参与方的批次会继续向后合并，即使间隔跨天也不单独切分。

例如，09:00 和 11:30 只有阿梦的消息，两条都属于批次 1；14:00 用户回复时仍加入批次 1，补齐双方。若之后一条消息到 16:00 才出现，才会开始批次 2。一次运行结束时不封闭末批，下次会从归档库恢复末条时间和末批参与方继续判断，已有消息的批次编号不变。修改间隔配置只影响后续新增消息，不重新划分历史。

`archive_logs` 每次追加以下字段：

| 字段 | 用途 |
| --- | --- |
| `log_id`、`thread_id` | 日志顺序和所属会话。按 `log_id` 查找该会话最新日志。 |
| `archived_at` | 本次成功归档记录时间，使用北京时间；不是消息发送时间。 |
| `checkpoint_id` | 本次开始读取时固定的最新 checkpoint。 |
| `start_message_id`、`end_message_id` | 本次实际新增的第一条、最后一条消息 ID。 |
| `start_seq`、`end_seq` | 上述新增消息对应的归档序号，按插入顺序确定。 |
| `start_batch_no`、`end_batch_no` | 本次实际新增的第一条、最后一条消息分别所属的批次编号。 |
| `added_messages` | 本次实际新增消息条数。 |
| `added_batches` | 本次实际新创建的批次数，不是本次涉及的批次数；仅向已有末批追加或补齐另一方时为 0。 |

例如，本次从已有第 5 批追加到新建的第 7 批，`start_batch_no = 5`、`end_batch_no = 7`，实际新建第 6、7 批，因此 `added_batches = 2`。

只有 `added_messages > 0` 才追加日志；无新增消息时不写日志，即使 checkpoint 已变化。后一种情况在下次运行时可能再次读取相同 checkpoint 并去重。新增消息和日志在同一事务中提交，任一步失败都会一起回滚，不留下部分归档或虚假的成功日志。

运行结束会显示本次新增消息数、本次新增批次数、当前会话累计归档消息数、最近一次有新增消息的成功归档 checkpoint，以及归档库路径。第一次运行遇到空快照时不会创建日志，显示暂无归档日志。

归档实现位于 `memory/archive.py`。可通过 `python -m memory archive --help` 查看入口；帮助命令不加载配置、不访问数据库。

## 从归档库直接导出 chunk

在 `E:\AMeng` 项目根目录、`py312ameng` 环境中按顺序运行：

```powershell
python -m memory archive
python -m memory export
```

依赖 `python-dotenv` 和 `langchain-text-splitters`。第二步只读取已有归档消息、写 chunk 和成功日志，不调用模型，不自动上传。

项目 `.env` 中配置：

```dotenv
# 归档数据库目录和文件名；目录相对于项目根目录。
AMENG_CHAT_ARCHIVE_DIR=data/chat_archive
AMENG_CHAT_DB_NAME=ameng_chat_archive.db
# chunk 根目录；脚本自动追加北京时间的导出日期。
AMENG_CHAT_EXPORT_DIR=data/chat_archive/chunks
# 必须大于 0；Python len() 计算的字符数，包含角色、标点、转义和换行。
MAX_CHUNK_CHARS=7000
```

目录结构如下，归档数据库与 chunks 保存在同一归档目录中：

```text
data/chat_archive/
├─ ameng_chat_archive.db
└─ chunks/
   ├─ 2026-12-02/
   │  ├─ 2026-12-02_000_c_0001.txt
   │  ├─ 2026-12-02_000_c_0002.txt
   │  └─ 2026-12-02_001_c_0001.txt
   └─ 2026-12-03/
      └─ 2026-12-03_000_c_0001.txt
```

日期取本轮导出时的北京时间，整轮固定一次，消息发生日期不影响目录。同一归档库同一天的导出轮次从 `000` 递增，跨会话、跨输出目录共享，chunk 序号每轮从 `0001` 开始；宽度为最小宽度，超过 `999` 或 `9999` 后继续增长。当前目录中的失败残留和数据库中当天所有成功日志都保留编号，已登记但被删除的文件不会导致编号复用。

脚本按 `thread_id` 过滤、按数据库原有 `batch_no` 分组，批次内按 `seq` 顺序读取，不重新计算分批。`human` 映射为 `user`，`ai` 映射为 `assistant`，其他角色保留。每条消息格式为两个 JSON 字符串组成的 `"角色":"正文"` 键值对，没有外层大括号：

```text
"user":"[2026-12-02 09:00][wechat]: 早上好"
"assistant":"早上好，今天有什么安排？"

"user":"[2026-12-02 11:30][wechat]: 出去走走"
"assistant":"好呀，想去哪里？"
```

消息间用一个实际 LF，batch 间用两个实际 LF。正文使用已有 `text_content`，保留空白、引号、字面量 `\n` 和时间、渠道前缀；JSON 字符串编码负责必要转义。原始多行消息和图片等其他字段保留在 `payload`，本脚本不处理它们。文件使用 UTF-8，不额外添加末尾换行或标题。

正常 batch 按顺序贪心合并；把下一个 batch 连同两个换行加入后超过上限，就另起一个 chunk，恰好达到上限可保留。一个 batch 本身超限时，结束前面的块，再按消息换行拆分和合并；只有单条消息超限才使用 LangChain 递归尝试中英文句末标点 → 分号/逗号 → 空格 → 按字符。超长 batch 的尾块不与下一个 batch 合并。成功导出后记录超长批次的真实 batch_no、字符数、上限，以及超长单条消息的 seq 警报。无 overlap，发布前验证每块非空且不超限，并验证分片结合边界记录可以原样还原超长 batch。长消息被拆开后，片段不保证仍是完整的角色键值对，其来源由日志中的字符区间记录。

恰好达到上限的消息不会因为附带行尾被拆开。边界换行尽量留在相邻文件中；两侧都没有空间时，换行保存为后一块日志项的 `separator_before`，不生成纯换行文件。还原一个超长 batch 时顺序连接各项的 `separator_before + 文件正文`，即可恢复包括边界换行的完整文本。

首次导出包含全部现有归档；后续按成功日志中的 `new_end_seq` 找到新增消息涉及的 batch，再导出这些 batch 的完整快照。没有新增消息时不生成文件、不创建日期目录、不新增成功日志。末批后续追加时会再次导出完整末批，因此不同轮次可能重复消息，不能将所有历史 TXT 直接当成互不重复的数据上传。chunk 序号也不是跨轮稳定 ID。

新增消息涉及的 batch、各批新增数量和最大 `seq` 由同一次分组查询取得，据此确定本轮导出上界；后续仍读取这些 batch 的完整快照。

`chunk_export_logs` 每轮一条成功记录，包含会话、导出时刻、日期目录、轮次、新增消息序号范围、实际消息数、字符上限、batch 编号、超长警报和 `files_json` 文件清单。每个清单项包含完整路径、字符数、来源 batch、来源 batch 的 seq 范围及分片在序列化 batch 中的字符区间 `[start_char, end_char)`。普通 chunk 的各来源为完整 batch，超长 chunk 的来源区间可以定位被拆开的内容；文本自身不重复写入日志。

脚本通过 `BEGIN IMMEDIATE` 固定读取范围并串行提交进度，先逐个写同目录临时文件、无覆盖地发布 TXT，再提交成功日志。文件系统与 SQLite 不是一个整体事务：写文件、日志或提交失败都不推进进度，但已经发布的文件可能保留为未登记产物；重试从旧游标读取并使用新轮次。后续操作以成功日志中的清单为准。成功文件后来被人为删除时不会自动重新导出。

导出实现位于 `memory/chunk_export.py`，纯格式化和分块算法位于 `memory/chunking.py`。已删除的专用测试文件不再作为运行前提；验收使用临时数据库、合成消息和模拟客户端，不操作真实聊天或远端记忆库。

仓库根目录的 `openwiki/` 继续作为代码文档保留；聊天归档和导出不依赖 OpenWiki。

## Hindsight 增量入库

在项目根目录运行，沿用当前 `.env` 中的 `HINDSIGHT_BASE_URL` 和 `HINDSIGHT_BANK_ID`：

```powershell
python -m memory sync
python -m memory sync --date 2026-12-02
python -m memory sync --wait-seconds 0
python -m memory sync --retry-failed
```

`--date` 限定来源导出日期，默认处理当前用户会话全部日期。`--wait-seconds` 默认 60，控制轮询等待预算；设为 0 仍会提交新请求，然后查询一轮。网络请求本身的耗时不受该轮询预算限制。`--retry-failed` 显式重试服务器上已失败或取消的原任务，继续使用原操作 UUID。

TXT 保存受影响 batch 的完整快照，Hindsight 只接收对应成功导出窗口的新增消息。例如上轮 batch 8 已保存消息 101～110，本轮又追加 111～112，则本轮 TXT 保存 101～112，入库正文只包含 111～112。`hindsight_sync.py` 根据成功导出日志的新增 seq 范围回读归档，再调用共用算法切分入库正文；不能将所有历史 TXT 直接扫描后追加上传。

分块首次格式化消息时同时记录字符区间，每个 chunk 直接携带来源 `message_seqs`，入库复用该结果写入已有的 `message_seqs_json`，不再逐片重新格式化整批消息。单条长消息跨多个 chunk 时，每片均登记该消息序号；分隔换行不计入来源。TXT 正文和导出文件清单格式保持不变。

首次准备请求时，先在写事务外收集目录中的 TXT。取得写锁后，验证成功清单中的来源文件存在，并在同一事务内查重和登记入库分片。事务结束后，才把扫描到的文件与所有会话在该目录中的成功清单对照。这样能识别扫描时正在发布的文件，导出回滚后遗留的 TXT 只作日志提示。

准备完成后，正文、`CHAT_CONTEXT` 说明、来源 seq、文档 ID、操作 UUID、哈希和字符上限固定下来；后续修改配置、提示词或删除 TXT 不改变这些请求，也不影响它们按原任务 ID 恢复。上下文说明保存在 `memory/hindsight_sync.py`。

文档 ID 采用 `2026-12-02_000_c_0001`，依次表示来源导出日期、导出轮次、入库分片号，不含 `.txt`。这个分片号属于重新组织的新增消息，不能据此认定与同名完整批次 TXT 内容一致。操作任务仍使用独立 UUID。

若新准备或本轮待发送请求的文档 ID 与同一服务、记忆库中的其他本地请求记录冲突，本轮停止发送并报告冲突，已提交任务仍可查询；不会自动改写已冻结的文档名。配置中的服务地址和记忆库必须非空，避免错误地把缺失目标解释成没有待办。

| 本地状态 | 含义和处理 |
| --- | --- |
| `prepared` | 请求已固定保存在本地，后续可提交。 |
| `submitting` | 已记录开始发送；中断后只查询原任务。 |
| `submitted` | 服务器接受了任务，后续查询进度。 |
| `completed` | retain 完成，后续跳过；不表示全库后续整合完成，也不等于固定数量的记忆。 |
| `failed`、`cancelled` | 服务器明确报告失败或取消，仅在显式重试时处理原任务。 |
| `unknown` | 请求接收结果或任务状态不确定，保留原 UUID 查询，不自动重新发送。 |

只有需要实际发送时才检查记忆库，并仅在明确返回 404 时自动建库。单纯查询任务不会建库、准备新请求或重试。查询异常、轮询等待结束不被当作远端任务失败；`not_found` 可能表示任务历史已清理，因此保留 `unknown` 供核对。

同步时按状态读取任务明细：提交读取 `prepared`，显式重试时再加入 `failed`、`cancelled`；查询读取 `submitting`、`submitted`、`unknown`。当前范围内的累计数量由 SQLite 按状态汇总，已完成任务仍参与统计，但不再整批加载到 Python 中筛选。明细与统计共用服务、记忆库、会话和可选导出日期条件；本次新提交、新完成数量仍逐项记录。

本轮只维护一份 `stats`，提交和查询直接累加本次数量与错误；独立的 `uncertain_ids` 集合用于协调本轮接收结果不确定的提交，避免随后的查询覆盖这类待核对结果。

## 手动运行一次 Dream

```powershell
conda activate py312ameng
Set-Location E:\AMeng
python -m memory dream
```

`dream` 顺序运行归档 → 分块导出 → 准备请求 → 提交 → 查询，并支持 `--wait-seconds` 和 `--retry-failed`。每个阶段独立提交进度。归档或导出新增为 0 时，仍检查之前的积压；本地归档、导出或请求准备失败时，本轮不再发送任何请求（包括旧 `prepared` 和显式重试），但仍尝试查询此前已发送的任务。若归档数据库不可读取，会报告恢复不可用。

配置由入口执行 `load_dotenv(override=True)`，各阶段使用 `os.getenv()` 按需读取。归档和导出不依赖 Hindsight 配置或 SDK；Dream 中远端配置故障不会撤销本地成功。导出目录或字符上限配置出错时，仍可用归档位置、用户和 Hindsight 目标配置查询旧任务。

运行结果区分本次归档、导出、新准备、新提交、新完成的数量，以及当前范围内的历史任务状态。历史 `completed` 不计入本次新完成。汇总状态为 `idle`（无待办）、`completed`（本轮工作完成）、`pending`（仍待处理/查询）、`needs_review`（结果待核对）或 `failed`（阶段失败或远端任务失败）。命令退出码为 0（正常完成、无待办或仍在等待）、1（失败）、2（待核对）。需要判断远端是否全部处理完成时，应查看任务状态，而非只看退出码。

`memory/status.py` 集中维护同步状态、阶段状态合并和退出码映射，独立 `sync` 与 Dream 共用同一套规则。Dream 只输出阶段进展，并在抛异常时保留异常类型和安全栈位置；CLI 输出最终状态、Dream 运行时间、同步数量与任务分布。同步返回的错误摘要只在最终汇总中输出一次，CLI 不再重复打印各阶段状态和已记录的异常。

控制台与 `data/logs/dream.log` 记录阶段结果和安全的错误摘要。SQLite 写事务不跨越网络请求；本地阶段在工作线程内独立打开并关闭连接，异步客户端在同步结束时关闭。当前导出仍使用 `BEGIN IMMEDIATE` 覆盖本地文件发布过程，锁优化单独处理。

这一入口只运行一次。自动定时、闲置触发、压缩前归档和聊天时 Hindsight 检索尚未接入；现有聊天与 SqliteStore 用户资料继续使用。正式 `memory` 包不依赖 `examples`，代码中没有旧脚本兼容入口。Hindsight 容器的配置与启动脚本集中在 [hindsight/README.md](../hindsight/README.md)，服务端读取 `hindsight/.env`，主程序继续读取根目录 `.env`，后续删除示例目录不影响这两个入口。

### 在应用中调用一轮 Dream

从项目根目录运行自己的应用入口，导入并等待 `memory.dream.run_dream_once()`：

```python
import asyncio

from dotenv import load_dotenv

from memory.dream import run_dream_once


async def main():
    # 每次调用只执行一轮归档、导出与同步，不注册后台调度任务。
    result = await run_dream_once()
    # 嵌入应用时由调用者读取返回结果，决定如何展示或处理。
    print(result.status)
    print(result.stages["sync"].stats)


if __name__ == "__main__":
    # 配置加载属于应用入口；run_dream_once 本身不加载 .env。
    load_dotenv(override=True)
    asyncio.run(main())
```

已有事件循环的异步应用直接 `await run_dream_once()`，无需再调用 `asyncio.run()`。可通过 `wait_seconds` 和 `retry_failed` 参数调整本轮等待预算与显式重试；`logger` 可接收应用已有的日志记录器。

函数返回 `DreamResult`，包含 `status`、`started_at`、`finished_at` 和 `stages`；各阶段结果提供 `status`、`stats`、`error`。函数记录阶段进展，CLI 负责命令行最终汇总；自行嵌入的调用者应读取返回结果完成自己的展示与后续处理。函数仅执行本轮工作，不注册定时任务或其他后台调度。

## 从哪里读代码

| 文件 | 职责 |
| --- | --- |
| [memory/archive.py](archive.py) | 从最新 checkpoint 追加聊天、有效时间和连续批次。 |
| [memory/chunking.py](chunking.py)、[memory/chunk_export.py](chunk_export.py) | 共用分块算法，以及完整 batch 快照的 TXT 导出与日志。 |
| [memory/hindsight_sync.py](hindsight_sync.py) | 新增消息请求冻结、提交、查询和恢复。 |
| [memory/dream.py](dream.py)、[memory/cli.py](cli.py)、[memory/config.py](config.py)、[memory/status.py](status.py) | 一次 Dream 编排、正式命令入口、分阶段配置和共用状态规则。 |
