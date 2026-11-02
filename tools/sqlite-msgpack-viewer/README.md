# SQLite MessagePack Viewer

独立的 VS Code 数据库查看插件，用于按数据库、表和列解码 MessagePack、LangGraph checkpoint 和 JSON。SQLite 连接使用读写模式，使最后一个连接正常关闭时能够由 SQLite 自动清理 WAL/SHM；界面提供数据查看功能。

它与 SQLite Explorer 并存，不修改、不替换原插件，也不会把解码结果写回数据库。查看界面在单独的编辑器标签页中；无法给另一个插件的 `[BLOB]` 单元格直接注入显示功能。

## 安装与使用

1. VS Code 中按 `Ctrl+Shift+P`，执行 **Extensions: Install from VSIX...（扩展：从 VSIX 安装）**，选择交付的 `sqlite-msgpack-viewer-0.1.5.vsix`。已有旧版时可直接安装新版，按 VS Code 提示重载窗口。
2. 在文件资源管理器中右键 `.db` 文件，选择 **用 MessagePack 查看器打开数据库**。也可以在命令面板搜索同名命令，或使用“重新打开方式 / Reopen Editor With”选择本插件。
3. 左侧选择 `checkpoints` 表，点击 `checkpoint` 单元格。右侧“解码 JSON”中展开 `channel_values → messages`，查看每条消息的 `content`、`additional_kwargs.reasoning_content` 和 `response_metadata`。
4. 列名旁的 **解码方式：当前方式** 显示该列配置，点击可选择 LangGraph MessagePack、普通 MessagePack、JSON、自动或原始数据。自动模式显示 `自动（type）` 或自定义类型列，详情区显示当前单元格实际采用的方式。配置会保存到工作区设置（数据库不在工作区时保存到用户设置）。
5. “打开完整 JSON”在只读编辑器中打开结果，支持查找、折叠；“复制 JSON”复制完整成功解码的结果。原始和 Hex 页签始终显示独立的原始预览。
6. 聊天程序产生新记录后，点击 **刷新**。插件通过 SQLite 读取，也能读取有效 WAL 中已提交的数据；不要手工删除数据库的 WAL/SHM 文件。

无需卸载或禁用原来的 SQLite Explorer。安装 VSIX 只发生在你手动执行以上操作时。

## 左侧设置入口与打开方式

点击 VS Code 左侧活动栏的 **SQLite MessagePack** 数据库图标，打开“设置与工具”。可直接打开数据库、选择设置范围、管理列解码规则及打开 VS Code 插件设置。

打开方式提供两个独立复选框，可同时勾选：

- **双击 `.db` 时使用本插件打开**：通过 VS Code 的 `workbench.editorAssociations` 设置 `*.db` 的默认编辑器。当前 `E:/AMeng` 项目已配置此关联；其他项目可在侧栏勾选。这里指 VS Code 文件资源管理器中的打开操作。
- **右键菜单中显示本插件入口**：控制“用 MessagePack 查看器打开数据库”的右键菜单项。命令面板和侧栏的打开按钮始终可用。

“当前工作区”仅影响当前项目；“用户设置”可供其他项目继承。取消默认打开时只移除所选范围中本插件的关联，不删除其他编辑器或其他扩展名的关联；若仍继承上层的本插件关联，会显示实际勾选状态并提示切换范围修改。VS Code 中更具体的文件路径或 glob 仍有更高匹配优先级，已打开的数据库标签页需关闭后重开。

“列解码规则”按优先级列出数据库、表、列与解码方式。点击规则或编辑图标修改，点击删除图标删除；添加或编辑后规则置于前面。输入中途取消不会写配置。自动模式可填写同行类型列名称。更改规则会刷新已经打开的数据库查看页。

侧栏显示和编辑用户/工作区规则。多根工作区中，文件夹级规则可覆盖这些配置；可在对应数据库的列头修改文件夹规则，或在 VS Code 设置中选择该文件夹查看。

## 独立详情与字段表格

- 点击详情右上角 **弹出详情**，在独立详情页中查看当前单元格。VS Code 支持且该页仍处于活动状态时，自动移动到浮动窗口；否则保留独立标签页，也可手动拖出主窗口。
- 独立详情跟随主表选择，不会重复打开数据库连接。点击 **嵌回主窗口** 或关闭详情页，恢复右侧详情及原分栏比例；关闭主数据库页会一起关闭详情窗口。
- 在 **解码 JSON / 原始文本 / Hex / 字段表格** 四个同级页签中选择 **字段表格**，选择数据节点。LangGraph checkpoint 默认选择 `channel_values.messages`；每条消息是一行。
- 左侧勾选 `type`、`content`、`additional_kwargs.reasoning_content` 等字段作为列；可搜索字段，用上下箭头调整列顺序，拖动表头右侧调整列宽。长文本点击展开后分段查看，缺失字段显示 `—`，JSON 空值显示 `null`。
- 同一数据库、表和列内保留节点、字段顺序和列宽，切换单元格、刷新及弹出/嵌回时继续使用。字段偏好保存在当前查看会话中，关闭主查看页后重置，不保存聊天正文。
- 字段表格每页 50 行，最多勾选 24 列。字段发现检查前 200 行、最多 3000 个节点及 128 个字段；数组节点发现最多 64 个入口、2000 个节点及 12 层，每个数组只扫描前 5 项。达到扫描限制会提示，完整内容仍可通过 JSON 树或“打开完整 JSON”查看。

## 调整布局

- 将鼠标移到列头右边缘，出现左右调整光标后按住拖动，即可改变这一数据列的宽度（96–1600px）；其他列保持原宽度，表格过宽时可水平滚动，行号列保持固定宽度。
- 拖动表格与详情之间的中间竖线，可调整左右占比；两侧至少保留 240px，避免内容区消失。
- 双击拖动柄恢复默认尺寸；选中拖动柄后也可用左右方向键微调。
- 当前查看页会保留各表列宽和左右比例，刷新、翻页、切回原表时继续使用。布局状态只包含尺寸与数据库/表/列标识，不保存聊天正文，也不改变数据库内容。
- 窗口宽度不超过 720px 时自动上下排列并隐藏中间竖线；放宽窗口后恢复左右布局。

## 默认配置

仅文件名为 `ameng_checkpoints.db` 的数据库自动应用以下规则。其他数据库通过列旁按钮设置，或编辑 VS Code 的 `sqliteMsgpack.columnDecoders`：

```json
"sqliteMsgpack.columnDecoders": [
  { "database": "ameng_checkpoints.db", "table": "checkpoints", "column": "checkpoint", "decoder": "langgraph" },
  { "database": "ameng_checkpoints.db", "table": "checkpoints", "column": "metadata", "decoder": "json" },
  { "database": "ameng_checkpoints.db", "table": "writes", "column": "value", "decoder": "auto", "typeColumn": "type" }
]
```

- `database` 可为文件名或路径 glob，支持 `*`、`**`，Windows 路径可写成 `E:/AMeng/ameng_checkpoints.db`。
- 表名、列名按名称匹配；规则顺序优先，首条匹配生效。设为 `none` 可关闭指定列解码。
- `auto` 查看同行的 `type` 列：`msgpack` 使用 LangGraph 解码，`json` 使用 UTF-8 JSON；其他格式显示原始内容。`typeColumn` 可指定其他类型列。
- 配置为 `[]` 可关闭所有自动解码。

## 数据处理和限制

- LangGraph 类型扩展按数据解析，不导入 Python 模块、不调用构造器；无需 Python、DeepSeek API 密钥或联网服务。
- SQLite TEXT 支持 UTF-8、UTF-16LE、UTF-16BE；BLOB 中的 JSON 按 UTF-8 读取，Hex 始终对应原始字节。
- MessagePack 的大整数和二进制使用带类型的 JSON 标签保留精度；未知扩展保留类型编号与 Base64。为避免 JSON 对象键碰撞，MessagePack map 只接受字符串键，其他键明确报错并保留原始预览。JSON 使用标准 JSON 数值语义。
- 每页 50 行，只展示普通表；最多 128 列。网格预览有限，点击单元格时才读取完整内容。
- 完整解码源上限 16 MiB，解码深度上限 64 层、节点预算 100000，格式化 JSON 输出上限 4 MiB。超限会明确报错，不把截断内容冒充完整结果。
- 原始文本/Hex 最多预览 4096 字节，界面会标记截断；此限制不影响范围内的完整 JSON。
- 数据库读取在独立线程中运行。查询超过 15 秒将强制终止线程，重新打开查看器即可重试。
- 正常关闭查看页时，先停止接收查询，通知线程执行 `db.close()`，收到成功确认后等待线程自然退出；插件停用也等待关闭完成。关闭失败或总等待超过 5 秒时才强制终止。
- 数据库连接以读写方式打开；在默认 SQLite 配置且没有其他连接占用时，最后一个连接正常关闭会自动合并 WAL 并清理 WAL/SHM。合并日志可能更新主数据库文件，但不会改变已有记录的逻辑内容。插件不改变日志模式、不手工删除辅助文件；其他连接仍在使用、关闭超时或持久 WAL 设置等情况下，辅助文件仍可能保留。
- 面板中的列过滤/排序、记录编辑和插件内聊天不属于此版本功能；“打开完整 JSON”仍是只读文档。数据库和目录需要允许 SQLite 正常写入及维护辅助文件。
- 要求 VS Code 1.110 或更新版本，扩展主机须提供 `node:sqlite`（Node 22.13+）；本机验证环境为 Node 24.21。

## 从源码构建

需要 Node.js 24 和 npm。在本目录执行：

```powershell
npm ci
npm run build
npm test
npm run typecheck
npm run package
```

构建产物只包含插件运行代码、界面、文档和许可证。不会打包工作区数据库、测试数据库、`.env` 或聊天内容。

## 验证结果

103 项自动测试和 TypeScript 检查通过，覆盖解码、固定读取查询、列配置、主机/工作线程集成、界面交互和关闭流程。设置侧栏新增 19 项测试，覆盖两个复选框独立性、配置范围与继承、快速切换保存顺序、取消、错误、规则并发变更、文件夹覆盖提示及资源释放。查看器测试覆盖配置标签、独立详情选择同步/失效/关闭、四个页签、字段路径/排序/空值/长文本/分页/偏好边界及跨窗口传递，并验证重绘焦点保留与旧显示内容释放。真实 Edge 验证字段选择保留、字段列宽拖动、主/子详情同步及嵌回布局，并继续检查原有拖动、横向滚动、键盘、分页和窄屏行为。

WAL 测试验证最后一个读写连接正常关闭后辅助文件消失且已提交记录完整、日志模式保持 WAL，以及其他连接占用时继续保留辅助文件并允许原连接读写。关闭测试直接验证生产 worker 的 SQLite 关闭先于成功确认，并覆盖重复关闭、未完成请求、超时、关闭失败和线程异常。0.1.5 已在隔离的 VS Code 1.142.0（Node 24.21.0）中确认与 SQLite Explorer 1.8.3 同时激活、打开活动栏设置入口、配置默认关联后普通文件打开使用本插件，以及停用完成和 WAL 清理。新功能测试均使用合成数据；真实 checkpoint 仅在初版交付时只读核对，未将私聊内容保存到测试或交付文件中。

## 实现结构

- `src/column-decoders.js`：通用及 LangGraph MessagePack 解码、列规则匹配。
- `src/database.ts`：读写 SQLite 连接、固定读取查询、分页、精确行定位和完整单元格读取。
- `src/worker.ts`、`src/worker-client.ts`：数据库线程和有超时的请求通道。
- `src/extension.ts`：VS Code 入口、设置、只读 JSON 文档与主/子详情窗口同步。
- `src/sidebar.ts`：活动栏设置树、独立打开方式复选框、配置范围与规则管理。
- `src/webview.js`、`media/`：独立表格和 JSON 树界面。
- `src/layout.js`：列宽、左右分栏拖动及当前查看页的布局状态。
- `src/field-table.js`：JSON 数组节点、字段选择/顺序、表格分页、列宽与显示偏好。
- `tests/`：仅合成数据的单元及集成测试。

本插件独立实现，使用 ISC 许可的 `@msgpack/msgpack`，完整依赖许可见 `THIRD_PARTY_NOTICES`；LangGraph 扩展格式依据其 `JsonPlusSerializer`。它不是 SQLite Explorer 或 LangChain 的官方产品。
