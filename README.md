<div align="center">

# MiniHarness · Agent Infra

**面向长程任务的本地 Agent 运行时，支持分支对话、工具审批与中断恢复。**

[快速启动](#快速启动) · [画布操作](#画布操作) · [中断与恢复](#中断与恢复) · [系统架构](#系统架构) · [系统设计文档](Agent_Harness_系统设计.docx) · [开发与验证](#开发与验证)

</div>

MiniHarness 是用 Python 实现的智能体基础设施（Agent Infra）项目。CLI 和 Electron 桌面端共用同一套 **Agent Runtime**。这套 **Agent Harness** 负责组装模型上下文、调度工具、检查权限，并在每一步提交执行状态。

如果任务在文件修改后中断，运行时会复用已保存的工具结果。如果文件可能已经写入、执行结果却还没保存，任务会停下来等待人工核对，避免重复修改。

在桌面画布上，你可以把文件和笔记连到任务，双击任意已完成的回答继续提问。每条分支沿父任务链读取上文，工具参数和结果可以逐步展开查看。

![从同一份文件分别追问颜色描述和十六进制色值](frontend/desktop/preview.png)

在上图中，两次追问都从「项目的颜色是什么」这条回答出发。询问色值时，模型能看到最初的文件读取结果，另一条分支里的文案不会自动带入。

## 快速启动

准备 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。桌面端还需要 [Node.js 24](https://nodejs.org/) 和 npm。以下命令使用 Windows PowerShell，启动前请在当前终端设置 `DEEPSEEK_API_KEY`。

```powershell
git clone https://github.com/shuimqy/MiniHarness.git
cd MiniHarness
uv sync --locked
```

### 桌面端

Windows 下可双击仓库根目录的 [start-desktop.cmd](start-desktop.cmd)。双击前请将 `DEEPSEEK_API_KEY` 设置为用户环境变量。脚本会补齐缺失的虚拟环境、桌面依赖和前端构建，之后直接使用已有构建。修改前端源码后，运行 `npm.cmd --prefix frontend/desktop run build` 再打开。

点击右上角 **×** 会请求中断当前工作区的活动任务，关闭桌面端启动的本地服务和执行线程，然后退出 Electron。独立启动的 CLI 和服务不受影响。

也可以在终端安装并启动桌面端。

```powershell
npm.cmd --prefix frontend/desktop ci
npm.cmd --prefix frontend/desktop start
```

首次安装会下载 Electron。启动后点击 **选择工作区**，指定要处理的文件夹。下次打开会恢复上次选择的目录、画布和视角。点击顶部文件夹可切换工作区。已构建的版本可以直接运行 `npm.cmd --prefix frontend/desktop run desktop`。

### 终端

```powershell
uv run mini-harness
```

试着输入「列出 harness/runtime 目录」，接着问「读取 loop.py 和 engine.py，解释循环何时结束」。输入 `/resume` 切换历史会话，`/exit` 退出。

两个客户端都在本机运行工具和保存历史。默认模型请求发往 DeepSeek，发送的内容包括选入上下文的消息、长期记忆和工具返回的文件片段。桌面端独占所选工作区的任务库，切换客户端前请先退出占用同一任务库的进程。

## 画布操作

| 想做什么 | 如何操作 |
| --- | --- |
| 引用文件或笔记 | 从左侧拖入文件，用底部工具栏添加笔记。框选材料后点击 **新对话**，也可以连入任务卡再执行 |
| 预览材料 | 双击笔记放大编辑。双击文件可在本机预览 1 MiB 以内的 UTF-8 文本、Markdown、PNG、JPEG、GIF 和 WebP |
| 阅读完整回答 | 双击对话节点打开聚焦窗口，右上角可最大化。展开工具名查看参数和结果 |
| 从某一轮分支 | 在聚焦窗口追问生成子节点。回到原节点再问一次，即可生成并列分支 |
| 检查文件修改 | 核对路径与差异，选择 **允许一次** 或 **拒绝**。文件在审批期间发生变化时，原批准失效 |
| 返回画布 | 在聚焦窗口按 `Esc`。回到画布后再按 `Esc` 会中断正在执行的任务 |

**节点连线与对话历史**　执行前，连入任务卡的材料会作为引用。文件引用只提供相对路径，模型可读取工作区内允许访问的普通文本。执行后，SQLite 记录父任务 ID，移动卡片或调整连线不会改写这轮对话的历史。

<details>
<summary>从旧版画布升级</summary>

首次打开旧画布时，桌面端以 `.before-branches` 后缀备份原布局。同一次执行的任务卡和结果卡合并成一张对话卡，外部连线转到合并后的节点。原有线性对话可从指定轮次继续分支。

</details>

## 中断与恢复

执行中按桌面画布的 `Esc` 或终端的 `Ctrl+C` 请求中断。桌面端切换工作区或关闭窗口时也会请求中断活动任务。已发出的同步模型请求可能需要等到返回或超时。

| 执行状态 | 恢复方式 |
| --- | --- |
| 已保存检查点 | 点击 **继续任务**，或在终端对话中请模型继续。运行时沿用原 `run_id` 和已保存的工具结果 |
| 写操作可能已生效，结果尚未保存 | 任务进入 `uncertain`。核对文件或外部状态后提交实际结果，避免重复执行 |
| 会话任务已完成 | 完整消息归档到 JSONL，释放执行检查点。双击原节点即可从该回答发起新任务 |

例如，文件已写入后进程意外退出，SQLite 里可能只记录了「开始修改」。此时先检查文件是否包含预期改动，再在桌面端确认结果，或在终端运行 `uv run mini-harness --review <任务ID>`。

## 系统架构

```mermaid
flowchart LR
    Desktop[Electron 桌面端] -->|IPC| Main[Electron 主进程]
    Main -->|JSON Lines| Server[本地 App Server]
    CLI[终端 CLI] -->|JSON Lines| Server
    Server --> Worker[Worker 线程]
    Worker --> Engine[执行状态机]
    Engine --> Context[上下文管理]
    Context -->|推理或摘要请求| Model[模型适配器]
    Engine --> Tools[工具注册表]
    Tools --> Executor[工具执行器]
    Tools --> Policy[权限策略]
    Executor --> Policy
    Worker --> Store[任务存储]
    Server --> Store
    Store --> DB[(SQLite)]
    Store --> History[JSONL 会话历史]
```

App Server 在本机回环地址接收请求。Worker 从 SQLite 领取任务，执行状态机每次推进一个步骤，提交时核对任务版本和中断标记。桌面端通过 Electron 主进程访问这套接口，模型密钥由本地服务读取。

| 模块 | 职责 |
| --- | --- |
| [frontend/desktop](frontend/desktop/) | React 画布、聚焦对话、工作区切换和布局保存 |
| [interfaces](interfaces/) · [service](service/) | CLI、JSON Lines 传输、参数校验与任务接口 |
| [runtime](harness/runtime/) | 领取任务、调度模型与工具、控制步数、时间和 Token 预算 |
| [context](harness/context/) | 每次推理前估算窗口用量，增量更新历史摘要，保留当前目标和完整的近期工具调用组 |
| [tools](harness/tools/) | 注册表查找工具并校验参数，执行器生成预览、复核权限并调用工具 |
| [security](harness/security/) | 决定放行、询问或拒绝，绑定单次审批，检查工作区访问边界 |
| [persistence](harness/persistence/) · [recovery](harness/recovery/) | 跟踪父任务、保存检查点、归档历史、处理重启与不确定状态 |
| [memory](harness/memory/) · [observability](harness/observability/) | 管理用户长期记忆，记录任务事件和工具调用标识 |

## 数据与存储

| 数据 | 默认位置 |
| --- | --- |
| 任务、父子关系、检查点、预算与事件 | 工作区 `.miniharness/runs.sqlite3` |
| 已完成的会话消息、工具调用与结果、增量摘要 | 工作区 `.miniharness/runs.sqlite3.sessions/` |
| 画布布局、连线、视角、草稿和上次选择的工作区 | Electron 用户数据目录，Windows 下通常为 `%APPDATA%\miniharness-desktop\` |
| Windows 沙箱身份和临时授权记录 | `~/.miniharness/sandbox/ledger.sqlite3` |
| 共享的用户长期记忆 | `~/.miniharness/MEMORY.md` |

同一工作区可以有多个会话。`session_id` 标识会话，`run_id` 标识一次任务。桌面端的一张画布可以包含多条分支，`parent_run_id` 将每次追问指向选中的父任务。恢复分支时，运行时按父任务链读取对应的归档区间，再接入当前任务的检查点。

会话任务完成时，存储层先追加 JSONL 并刷盘，再用 SQLite 事务提交字节游标、完成状态和事件，将 `checkpoint` 置为 `NULL`。未指定会话 ID 的单次任务仍通过 SQLite 检查点保留结果。

备份时请一起保留数据库和同级的 `<数据库文件名>.sessions/` 目录。画布布局按工作区绝对路径与会话 ID 关联，迁移电脑时还需单独保存 Electron 用户数据。

## 上下文管理

每次模型推理前，MiniHarness 估算系统指令、长期记忆、历史摘要、消息和工具定义的总用量。默认超过 **112K** 时，使用当前模型同步总结较早的消息。摘要请求不提供工具。再次压缩时，只合并上次摘要与新覆盖的原文。单轮任务中多次调用工具也会触发检查。

| 服务端环境变量 | 默认 Token 数 | 用途 |
| --- | ---: | --- |
| `HARNESS_CONTEXT_WINDOW` | 131072 | 单次请求的窗口上限，需与实际模型匹配 |
| `HARNESS_RESERVE_TOKENS` | 16384 | 从窗口上限扣除后得到触发阈值 |
| `HARNESS_KEEP_RECENT_TOKENS` | 16384 | 近期原文的目标保留量 |
| `HARNESS_MAX_SUMMARY_TOKENS` | 4096 | 每次摘要的输出上限 |

四个值均为正整数。近期保留量与摘要上限之和必须小于触发阈值。新任务读取配置，中断恢复沿用原配置。
上下文保留系统前缀、当前用户要求和最新一组完整消息。一次助手发出的多个工具调用和全部返回值始终作为一组。
不可拆分的内容可能占用预留区，超出硬上限时停止并保留原文。摘要作为助手参考消息发送，不会覆盖系统指令。

单任务累计预算默认 **256K**（`--max-tokens 262144`）。摘要和推理都消耗调用次数、时间和 Token。
预算不足时停止执行，不通过删除原文来降低费用。请求前按字符和消息结构估算，结算优先采用模型报告的用量。
压缩会增加一次或多次模型调用及等待时间，可在任务事件中查看 `compaction_started` 和 `compaction_completed`。

执行中，SQLite 检查点保存当前摘要与覆盖位置。任务完成后，最新摘要写入该轮 JSONL 的 `compaction` 字段，
和消息原文共用提交游标。画布分支只使用祖先链上的摘要，恢复时核对原文指纹。未压缩的旧会话可继续使用。

## 配置与接口

<details>
<summary>终端会话与执行预算</summary>

输入 `/resume` 可浏览当前服务工作区在当前任务库中保存的会话，按最近活动排序。输入编号切换，回车取消。选中后显示最近的用户和助手消息，后续输入沿用该会话。仅有中断任务的会话也可选择，打开会话后可通过对话请模型继续任务。升级前的任务缺少工作区标记，首次打开旧库时归入当时的工作区。

输入 `/exit` 退出，任务检查点保存在 `.miniharness/runs.sqlite3`，已完成的会话历史保存在同级的 `runs.sqlite3.sessions/`。可使用 `--session <会话ID>` 继续此前的会话，下一轮会带上已完成的对话历史，模型也能查询该会话可恢复的任务。

单次任务也可作为参数传入。用 `--max-steps`、`--timeout` 和 `--max-tokens` 控制每轮的模型调用次数、时间与 Token 预算。可通过 `HARNESS_WORKSPACE` 和 `HARNESS_DB` 指定本地工作区及数据库。

</details>

<details>
<summary>会话权限与工具审批</summary>

CLI 输入 `/permissions` 打开选择器，也可以输入 `/permissions read-only`、`/permissions ask` 或 `/permissions auto`。桌面端在左侧栏底部切换。设置按工作区和会话保存在 SQLite，同一画布的分支共用设置，重新打开会话时沿用。

| 操作 | 只读 `read-only` | 询问审批 `ask`（默认） | 自动审批 `auto` |
| --- | --- | --- | --- |
| 列出目录、读取普通文本、检索用户记忆 | 允许 | 允许 | 允许 |
| 修改工作区内常规文本和源码 | 禁止 | 询问 | 允许 |
| 修改其他可编辑文件、写入或删除长期记忆 | 禁止 | 询问 | 询问 |
| 不带文件授权的 `ver`、`cd`、简单 `echo` | 禁止 | 询问 | 允许 |
| 其他 Shell 命令及申请文件授权的命令 | 禁止 | 询问 | 询问 |

`edit_file` 仅支持精确替换已有 UTF-8 文件中的一处唯一匹配。手动批准时先查看差异，CLI 输入 `y` 仅批准一次，直接回车拒绝。自动编辑也要复核版本，文件若在预检后变化，本次自动修改取消。隐藏目录、硬链接、配置文件和未列入[自动审批规则](harness/security/risk.py)的修改仍需询问。敏感路径和工作区边界限制在所有模式下生效。仅在信任项目和任务内容时开启自动审批。

模型推理期间切换权限，后续工具预检使用新设置。切换会取消当前待审批或已批准但还在排队的调用，旧批准凭证失效。工具调用正在执行时需等其结束。模型无法通过工具自行调整权限。

**Windows Shell（实验性，默认启用）** 可输入「用 Shell 执行 `ver`，告诉我 Windows 版本」。只读模式下不提供 Shell。如需统一关闭，在启动本地服务前设置 `$env:HARNESS_SHELL = "0"`。自动审批不会解除沙箱限制。

命令在独立 AppContainer 临时目录内运行，临时为指定的真实文件添加只读 ACL，输出会交给模型。服务启动和下一次命令前自动核对残留授权，无法确认文件身份时暂停 Shell。系统已有权限仍可能允许访问其他资源。仅用于受控测试，详见[隔离范围与限制](harness/security/sandbox/README.md)。

```powershell
$env:HARNESS_PERMISSION_MODE = "read-only"
uv run mini-harness
```

启动时设置 `read-only` 会锁定整个服务为只读。设为 `ask`（兼容旧值 `default`）或 `auto` 并重启服务，可为尚未设置权限的会话指定默认值。若服务在写入后、结果保存前退出，可使用同一数据库运行 `uv run mini-harness --review <任务ID>`。对照差异检查本地文件，再提交实际结果，Worker 会从核对后的位置继续。

</details>

<details>
<summary>长期记忆的保存、检索与移除</summary>

长期记忆写入当前操作系统用户的 `~/.miniharness/MEMORY.md`（Windows 为 `%USERPROFILE%\.miniharness\MEMORY.md`）。同一用户的所有工作区共享这份文件。每轮开始时 App Server 重新读取它，切换项目、会话 ID 或任务数据库后也可以直接使用。需要自定义位置时，将服务端环境变量 `HARNESS_HOME` 设为绝对目录。

可以直接编辑 Markdown，也可以说「记住，我习惯用 uv 管理 Python 依赖」。工具以二级标题标记主题，默认模式下经批准后保存。例如：

```markdown
# 用户记忆

## 依赖管理

使用 uv 管理依赖。
```

自动载入的正文最多为 8192 个 UTF-8 字节，且不超过上下文窗口数值的四分之一（按字节保守估算）。长文取开头并标注节选；模型可用 `search_memory` 按主题和内容检索完整条目。手写前言也会纳入正文。只读模式允许载入和检索。

旧工作区的本地记忆可按需导入。运行 `uv run mini-harness --import-memory "D:\旧项目"` 会将指定工作区的旧 Markdown 和尚未迁移的 SQLite 条目合并到用户文件，同名主题保留用户文件里的值。普通启动只加载用户目录中的长期记忆。

要移除一条约定，可以说「忘掉我用 uv 管理依赖的偏好」。模型查询后通过 `forget_memory` 提交具体主题和内容，输入 `y` 后才会删除匹配记录。如果另一会话已更新该条目，需要重新查询和确认。该删除对共享这份记忆的所有工作区生效；以前的聊天和任务检查点仍保留原记录。

</details>

<details>
<summary>独立启动 App Server 与 JSON Lines 接口</summary>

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
| `workspace/list`、`workspace/preview` | 列出工作区目录、在本地预览文件 |
| `session/list`、`session/open`、`session/turns` | 列出会话、预览对话、分页查看任务和工具记录 |
| `turn/start`、`turn/status`、`turn/events` | 创建任务、查询状态、按事件 ID 补读执行进度 |
| `permissions/list` | 查看当前服务提供的权限选项 |
| `permissions/get`、`permissions/set` | 查询和设置会话权限 |
| `turn/approve` | 批准或拒绝当前工具调用 |
| `turn/interrupt`、`turn/continue` | 中断任务、按原任务 ID 继续执行 |
| `turn/resume` | 提交待核对工具的实际执行结果 |

对话中恢复原任务时，模型可以在同一对话位置调用 `list_interrupted_tasks` 和 `resume_task`。存储层在同一事务中将当前轮次转交给原任务，并将原任务重新入队。Worker 按原任务 ID 继续执行，复用检查点里已有的工具结果。

如果服务在有副作用的工具执行期间退出，重启后无法确认调用结果时，任务进入 `uncertain`。协议中的 `turn/resume` 用于提交人工核对的工具结果。

</details>

## 开发与验证

在项目根目录完成依赖安装后运行以下命令。

```powershell
uv run python -m unittest discover -s tests/unit -v
uv run python -m unittest discover -s tests/integration -v
npm.cmd --prefix frontend/desktop run build
```

默认集成测试通过本机连接验证文件读取、会话权限切换、审批失效、任务中断、自然语言恢复、分支隔离与会话归档。Windows AppContainer 实机测试需要[单独启用](harness/security/sandbox/README.md#实机测试)。
