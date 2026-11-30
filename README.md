# MiniHarness

MiniHarness 是在个人电脑上供单用户运行的 Python Agent Harness。终端客户端、App Server、Harness Core、工具与 SQLite 都在本机运行。默认模型请求发往 DeepSeek。当前工具包括整数加法、列出目录和按行读取 UTF-8 文件。

CLI 是当前的用户入口。App Server 监听本机回环地址，多个终端可以连接同一实例。如果将来需要本地网页界面，FastAPI 只在 `interfaces/api` 中作为可选的本机 HTTP 接入。网页端也使用同一套 App Server 操作。

```text
CLI → 本地 JSON Lines 接口 → App Server → Harness Core → 本地工具
                                           └────────────→ SQLite 检查点与事件
```

## 本地对话

从项目根目录运行，确保当前终端已加载 `DEEPSEEK_API_KEY`。

```powershell
uv sync --locked
uv run mini-harness
```

CLI 自动启动本地 App Server。依次输入「列出 harness/runtime 目录」和「读取 loop.py 和 engine.py，按行号解释循环何时结束」。App Server 默认使用启动目录作为工作区，读取文件前会在终端请求审批。文件内容由本地工具读取，读到的片段作为工具结果发给 DeepSeek。

执行中按 Ctrl+C 会请求 App Server 中断当前任务并保存已提交的进度，终端随后接收下一轮输入。可以继续聊天，也可以用自然语言请模型接着做。模型可以查询本会话的中断任务，并调用恢复工具从检查点继续。已发出的同步模型请求可能仍需等到返回或超时，其未保存的结果会丢弃。

输入 `/exit` 退出，会话和检查点保存在 `.miniharness/runs.sqlite3`。可使用 `--session <会话ID>` 继续此前的会话，下一轮会带上已完成的对话历史，模型也能查询该会话可恢复的任务。

单次任务也可作为参数传入。用 `--max-steps`、`--timeout` 和 `--max-tokens` 控制每轮的模型调用次数、时间与 Token 预算。可通过 `HARNESS_WORKSPACE` 和 `HARNESS_DB` 指定本地工作区及数据库。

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

本地协议按行交换 JSON，公开操作包括 `turn/start`、`turn/status`、`turn/events`、`turn/interrupt`、`turn/approve` 和 `turn/resume`。事件按 ID 补读。每个数据库由一套执行端领取任务，连接独立 App Server 的客户端退出后，服务仍可继续处理队列。

审批绑定任务、工具调用及参数。如果带副作用的工具在结果持久化前中断，任务进入 `uncertain`，待人工核对结果后继续。

## 验证

```powershell
uv run python -m unittest discover -s tests/unit -v
uv run python -m unittest discover -s tests/integration -v
```

默认集成测试通过真实本机连接测试文件读取、审批、取消和会话历史。早期设计文档中的服务器部署方案和 `deploy/` 下的配置属于历史资料。当前范围以本说明中的本机单用户运行方式为准。
