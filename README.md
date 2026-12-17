# MiniHarness

MiniHarness 是一套本地运行的 Python Agent 框架。你可以在桌面画布上把文件和笔记连到任务，查看工具调用、审批文件修改，也可以在终端里完成同样的任务。执行中断后，可以从检查点继续。默认模型请求发往 DeepSeek。

[桌面端启动](#桌面画布) · [终端启动](#本地对话) · [会话与存储](#会话任务与归档)

![桌面端示例：画布上的文件、任务与结果节点，以及右侧对话中的工具调用](frontend/desktop/preview.png)

CLI 和 Electron 桌面端通过本机回环地址上的 JSON Lines 接口连接 App Server。多个终端可以连接同一独立实例。FastAPI 只在 `interfaces/api` 中作为可选的本机 HTTP 接入。

```text
Electron 界面 → preload → 主进程 ─┐
                                ├→ 本地 JSON Lines → App Server → Harness Core → 本地工具
CLI ────────────────────────────┘                       └→ SQLite 检查点与事件、JSONL 会话历史
```

App Server 在自己的进程内启动 Worker 线程。`harness/runtime/worker.py` 从 SQLite 队列领取任务，调用 `runtime/engine.py` 每次推进一个步骤，并提交检查点和事件。一次连续执行在领取时还原内存状态，每步核对版本和中断标记。运行一次 CLI 即可启动这条执行链。

### 核心模块如何协作

`harness/tools/` 按用途组织工具。文件查询、读取和编辑在 `filesystem/`，整数加法在 `math/`，中断任务的查询和恢复在 `tasks/`，用户长期记忆的操作在 `memory/`。根目录的 `registry.py` 统一校验参数和分发调用。App Server 在会话中有可恢复任务时注册恢复工具，并为它们绑定当前会话的查询函数和当前任务的恢复函数。

以一次文件读取任务为例，各模块在以下环节协作。

| 模块 | 谁在什么时候调用 | 职责 |
|---|---|---|
| `harness/context/` | 新建任务、准备模型请求、恢复对话时调用 | 组装系统指令、用户消息、助手回复及工具结果，并在输入预算内选择历史 |
| `harness/memory/` | 每轮开始时加载，记忆工具通过服务端绑定的用户目录访问 | 跨工作区保存、更新、检索和移除用户长期记忆 |
| `harness/security/` | 工具注册表查询审批规则，运行时核对审批凭证，文件工具在访问前检查路径 | 将审批绑定到具体调用及参数，检查工作区边界，限制敏感文件读取 |
| `harness/recovery/` | 存储层处理中断、续跑或服务重启时调用；Worker 遇到执行异常时也会查询 | 冻结剩余时间、恢复检查点，判断工具能否安全重试或需人工核对 |
| `harness/observability/` | 存储层提交一步执行结果时调用 | 从状态中提取事件字段，用调用摘要关联工具的开始与结果 |
| `harness/persistence/` | App Server 处理任务请求、Worker 保存执行进度时调用 | 在同一个 SQLite 事务中提交任务状态、检查点和对应事件 |

系统指令位于模型输入的开头。每次请求保留当前任务目标及本轮已发生的所有调用和结果，剩余预算按最近的完整对话轮次分配。预算不足时可以省略较早的历史轮次。若系统指令、当前任务消息和工具定义本身已超出预算，任务按预算耗尽结束。裁剪只影响该次请求。检查点保存本轮消息和系统指令，并通过会话 ID 与该任务的历史截止字节位置引用此前的完整轮次。恢复时，最新会话历史接在原任务目标和工具记录之前。

## 桌面画布

在项目根目录用 Node.js 24、npm 和 uv 启动，当前终端需要设置 `DEEPSEEK_API_KEY`。首次安装会下载 Electron。

```powershell
uv sync --locked
npm.cmd --prefix frontend/desktop ci
npm.cmd --prefix frontend/desktop start
```

再次打开已构建的版本可运行 `npm.cmd --prefix frontend/desktop run desktop`。首次启动时点击「选择工作区」指定文件夹。以后自动打开上次手动选择的目录，点击顶部文件夹可切换工作区。若目录已移走，启动时会重新显示选择页。

### 在画布上执行任务

1. 从左侧拖入一个 UTF-8 文件，或用底部工具栏添加笔记和任务。按住 Ctrl 多选或在空白处框选。右侧输入框显示本轮引用，点击引用可移除。
2. 在右侧输入「总结选中的文件」，或从文件节点右侧拖线到任务卡左侧，填写任务后点击「执行」。任务卡会同时引用选中的节点和连入该卡的节点。
3. 文件引用只传递相对路径。批准读取后，模型才能看到文件内容。展开工具名称可查看参数与结果。修改文件时可先检查差异，再选择「允许一次」或「拒绝」。
4. 回复会生成结果节点。点击消息旁的图钉也能把单条消息固定到画布。执行中按 Esc 中断，点击「继续任务」恢复原任务。

### 关闭与重新打开

桌面端为所选工作区独占启动本地服务。如果 CLI 已占用同一任务库，先退出该 CLI。切换工作区或关闭窗口时，桌面端请求中断活动任务。重新打开后，可在对应会话中继续任务。若写操作的结果尚未确认，请核对实际变化后再提交结果。

| 数据 | 保存位置 |
|---|---|
| 上次选择的目录、当前画布、节点、连线、缩放、视角和输入草稿 | Electron 用户数据目录，Windows 下通常为 `%APPDATA%\miniharness-desktop\` |
| 任务状态、检查点与事件 | 工作区内的 `.miniharness/runs.sqlite3` |
| 已归档的对话、工具调用及结果 | 工作区内的 `.miniharness/runs.sqlite3.sessions/` |

画布按工作区绝对路径和会话 ID 关联。仅复制工作区目录时，画布布局和草稿仍保留在原电脑的 Electron 用户数据目录。

## 本地对话

从项目根目录运行，确保当前终端已加载 `DEEPSEEK_API_KEY`。

```powershell
uv sync --locked
uv run mini-harness
```

CLI 自动启动本地 App Server。依次输入「列出 harness/runtime 目录」和「读取 loop.py 和 engine.py，按行号解释循环何时结束」。App Server 默认使用启动目录作为工作区，读取文件前会在终端请求审批。文件内容由本地工具读取，读到的片段作为工具结果发给 DeepSeek。

执行中按 Ctrl+C 会请求 App Server 中断当前任务并保存已提交的进度，终端随后接收下一轮输入。可以继续聊天，也可以用自然语言请模型接着做。模型可以查询本会话的中断任务，并调用恢复工具从检查点继续。已发出的同步模型请求可能仍需等到返回或超时，其未保存的结果会丢弃。

输入 `/resume` 可浏览当前服务工作区在当前任务库中保存的会话，按最近活动排序。输入编号切换，回车取消。选中后显示最近的用户和助手消息，后续输入沿用该会话。仅有中断任务的会话也可选择，打开会话后可通过对话请模型继续任务。升级前的任务缺少工作区标记，首次打开旧库时归入当时的工作区。

输入 `/exit` 退出，任务检查点保存在 `.miniharness/runs.sqlite3`，已完成的会话历史保存在同级的 `runs.sqlite3.sessions/`。可使用 `--session <会话ID>` 继续此前的会话，下一轮会带上已完成的对话历史，模型也能查询该会话可恢复的任务。

单次任务也可作为参数传入。用 `--max-steps`、`--timeout` 和 `--max-tokens` 控制每轮的模型调用次数、时间与 Token 预算。可通过 `HARNESS_WORKSPACE` 和 `HARNESS_DB` 指定本地工作区及数据库。

## 会话、任务与归档

同一工作区可以有多段会话。`session_id` 标识会话，`run_id` 标识一次任务执行。一次普通输入创建一个 run，它可以包含多次模型请求和工具调用。

| 阶段 | 数据保存在哪里 | 如何使用 |
|---|---|---|
| 正在执行、等待审批或中断 | SQLite 的 `runs.checkpoint` 保存系统指令、本轮消息、待执行调用和预算，`history_end` 引用此前已完成的会话历史 | Worker 领取时还原状态，中断后可以沿用原 run 继续 |
| 会话任务完成 | 消息和工具结果追加到该会话的 JSONL 并刷盘。随后 SQLite 在一个事务中提交历史游标、完成状态和事件，把 `checkpoint` 置为 `NULL` | `runs` 保留标题、用量和该轮文件起止位置。CLI 凭 `run_id` 读取该轮最终答案 |
| 未指定会话 ID 的单次调用 | 该任务的结果保存在 SQLite 检查点 | 按任务 ID 查询结果 |

每个会话使用独立的 JSONL 文件，文件名取会话 ID 的 SHA-256。备份时请一起保留数据库和同级的 `<数据库文件名>.sessions/` 目录。升级旧库时，存储层按已提交的会话归档核对最终答案，释放能核实的完成检查点。

## 跨工作区的用户长期记忆

长期记忆写入当前操作系统用户的 `~/.miniharness/MEMORY.md`（Windows 为 `%USERPROFILE%\.miniharness\MEMORY.md`）。同一用户的所有工作区共享这份文件。每轮开始时 App Server 重新读取它，切换项目、会话 ID 或任务数据库后也可以直接使用。需要自定义位置时，将服务端环境变量 `HARNESS_HOME` 设为绝对目录。

可以直接编辑 Markdown，也可以说「记住，我习惯用 uv 管理 Python 依赖」。工具以二级标题标记主题，默认模式下经批准后保存。例如：

```markdown
# 用户记忆

## 依赖管理

使用 uv 管理依赖。
```

自动载入的正文最多为 8192 个 UTF-8 字节，且不超过本轮 Token 预算数值的四分之一（按字节保守估算）。长文取开头并标注节选；模型可用 `search_memory` 按主题和内容检索完整条目。手写前言也会纳入正文。只读模式允许载入和检索。

旧工作区的本地记忆可按需导入。运行 `uv run mini-harness --import-memory "D:\旧项目"` 会将指定工作区的旧 Markdown 和尚未迁移的 SQLite 条目合并到用户文件，同名主题保留用户文件里的值。普通启动只加载用户目录中的长期记忆。

要移除一条约定，可以说「忘掉我用 uv 管理依赖的偏好」。模型查询后通过 `forget_memory` 提交具体主题和内容，输入 `y` 后才会删除匹配记录。如果另一会话已更新该条目，需要重新查询和确认。该删除对共享这份记忆的所有工作区生效；以前的聊天和任务检查点仍保留原记录。

## 文件编辑与权限等级

默认模式 `default` 下，`edit_file` 只能对工作区已有 UTF-8 文件作一次精确替换。原文须唯一匹配。CLI 会显示目标路径和实际差异，输入 `y` 只批准这一次修改，直接回车表示拒绝。如果审批时文件内容发生变化，仍能唯一匹配的修改会重新展示差异，否则该次编辑失败。

只读模式 `read-only` 禁止文件修改。权限等级由启动 App Server 的进程决定，同一服务器的客户端共享该等级。两个等级下，列目录可直接执行，读取文件仍需审批。

```powershell
$env:HARNESS_PERMISSION_MODE = "read-only"
uv run mini-harness
```

切回默认模式时，将此变量设为 `default` 并重新启动 App Server。若服务在写入后、结果保存前退出，可使用同一数据库运行 `uv run mini-harness --review <任务ID>`。对照差异检查本地文件，再提交实际结果，Worker 会从核对后的位置继续。

## 独立运行本地 App Server

如果需要多个终端连接同一个 App Server，可先单独启动服务，再连接其回环端口。两个窗口的 `HARNESS_LOCAL_TOKEN` 必须相同。密钥 `DEEPSEEK_API_KEY` 由 App Server 读取。

```powershell
# 服务端窗口
$env:HARNESS_LOCAL_TOKEN = [guid]::NewGuid().ToString('N')
uv run mini-harness-server --port 8765
```

```powershell
# 客户端窗口，先设置与服务端相同的 HARNESS_LOCAL_TOKEN
uv run mini-harness --connect 8765 --session my-session
```

本地协议按行交换 JSON。每个数据库由一套执行端领取任务，连接独立 App Server 的客户端退出后，服务仍可继续处理队列。

| 接口 | 用途 |
|---|---|
| `workspace/list` | 列出工作区相对目录的直接子项 |
| `session/list`、`session/open`、`session/turns` | 列出会话、预览对话、分页查看任务和工具记录 |
| `turn/start`、`turn/status`、`turn/events` | 创建任务、查询状态、按事件 ID 补读执行进度 |
| `turn/approve` | 批准或拒绝当前工具调用 |
| `turn/interrupt`、`turn/continue` | 中断任务、按原任务 ID 继续执行 |
| `turn/resume` | 提交待核对工具的实际执行结果 |

对话中恢复原任务时，模型可以调用 `list_interrupted_tasks` 和 `resume_task`。存储层在同一事务中将当前轮次转交给原任务，并将原任务重新入队。Worker 按原任务 ID 继续执行，复用检查点里已有的工具结果。

如果服务在有副作用的工具执行期间退出，重启后无法确认调用结果时，任务进入 `uncertain`。协议中的 `turn/resume` 用于提交人工核对的工具结果。

## 验证

```powershell
uv run python -m unittest discover -s tests/unit -v
uv run python -m unittest discover -s tests/integration -v
npm.cmd --prefix frontend/desktop run build
```

默认集成测试通过本机连接验证文件读取、审批、任务中断、自然语言恢复与会话历史。
