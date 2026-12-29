# Windows Shell 沙箱

Windows 默认启用。询问审批模式下，每条命令都需要用户批准。自动审批只放行不申请文件的简单内建查询，其他命令逐次确认。CLI 和桌面端共用 App Server 的配置。
如需关闭，在启动服务前设置 `$env:HARNESS_SHELL = "0"`。只读模式及非 Windows 平台不注册此工具。
沙箱启动失败时不会改用宿主机执行。当前仅适合受控测试。

## 调用示例

```json
{"command":"find /v \"\" < \"%WORKSPACE%\\main.py\"","files":["main.py"]}
```

工作目录是一次性可写目录。`%WORKSPACE%` 是真实项目根目录，只对申请的普通文本文件添加读权限。
单次最多申请 16 个文件，每个不超过 1 MiB。目录枚举、通配符和部分命令（例如 `type`）需要额外权限，
可使用上面的输入重定向方式。PATH 仅包含 System32，不能假定宿主机的 Python、pytest 或其他开发环境可用。

## 执行流程

1. SecurityPolicy 在默认模式要求单次审批，只读模式禁止执行。审批绑定命令和路径列表，
   读取的是执行时的版本。输出会进入会话并发送给模型。
2. Windows 创建随机 AppContainer 身份，为临时目录授予修改权限。检查输入路径、实际句柄路径、
   硬链接数量和文本内容，拒绝凭据路径、内部状态和私钥等。打开文件时只允许共享读取。
3. 锁定文件并记录授权意图，再给容器 SID 添加只读访问控制项。服务账户需要修改文件 ACL 的权限。
   未向整个项目目录授予权限。正常结束、超时和异常时重新读取 ACL，撤销本次 SID 的条目。
4. 通过 CreateProcessW 挂起启动 cmd.exe，在创建时绑定 Job Object。仅传入标准流句柄和
   白名单环境变量，核对 AppContainer 身份和空能力列表后恢复执行。作业最多 8 个进程，总提交内存上限 256 MiB。
5. 命令限时 10 秒，不含初始化及清理。合并标准输出和错误输出，只保留前 16 KiB。
   非零退出码作为工具失败返回。超时或进程失联时 Worker 要求人工核对，不自动重放。

## 生命周期与异常恢复

沙箱使用独立的用户级账本 `~/.miniharness/sandbox/ledger.sqlite3`，不依赖工作区任务检查点。
`sessions` 记录身份、临时目录标识、当前阶段和清理错误，`grants` 记录路径、卷与文件 ID、授权状态。
不保存命令和输出。取得账本锁时保留最近 128 条已关闭记录和全部未关闭记录。

- `PREPARING → READY → RUNNING → CLEANING → CLOSED`。准备或启动失败也进入清理。
  先终止作业并核对活动进程数，再撤权、删除容器配置和临时目录。
- `PENDING → GRANTED → REVOKING → REVOKED`。修改 ACL 前先提交意图，撤销前先提交撤销状态。
  恢复时重新读取实际 ACL，只删除与随机 SID、权限掩码和标志相符的单条授权。
  如果授权未写入或已撤销，核实后直接完成。
- 清理失败进入 `RECOVERY_REQUIRED`。服务启动时即使 Shell 关闭也会重试。
  每次执行前也会重试，恢复过程不会重新运行命令。无法核对时不再启动新命令，其他工具仍可使用。
- 同一用户目录下的不同工作区共用跨进程独占锁。并发 Shell 会立即返回忙，避免误清理活动会话。

遇到恢复失败，可只读查询以下记录。若文件曾被移动，确认后将原文件移回原位置并重启服务。
同名新文件不会被修改。不要直接删除账本或批量重置文件权限。

```sql
SELECT s.id, s.phase, s.error, g.path, g.status
FROM sessions AS s LEFT JOIN grants AS g ON g.session = s.id
WHERE s.phase <> 'CLOSED';
```

## 边界与限制

- 启动前检查工作区根、根下敏感项、获准文件、账本及其目录。若常规 ACL 允许项已向所有应用包或所有受限应用包开放，拒绝启动。
  检查不递归扫描子目录，也不推算所有 Windows 有效访问权限。AppContainer 仍可能访问系统已开放的其他资源。
  不应在向应用容器开放了敏感数据或写权限的工作区启用。禁止向 Shell 传递密钥。
- 没有申请网络能力。已测试本机 IPv4 回环连接，公网、局域网和代理未单独验证。
- 工作区修改使用 edit_file 单独审批。沙箱不回写临时文件。尚未配置磁盘配额。
- 强制结束宿主进程后到下次恢复前，临时授权和目录可能残留。外部程序并发编辑 ACL、原文件丢失或账本损坏可能需要人工核对。

## 设计参考

参考 [Codex Windows ACL 操作](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/acl.rs)
和[旧版受限令牌后端的读取限制](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/lib.rs#L746-L755)。
MiniHarness 独立调用 Windows API，无需安装 Codex CLI。

## 实机测试

在 Windows 本机的 PowerShell 中运行。测试会创建一次性配置、临时文件和本机监听端口。

~~~powershell
$env:MINIHARNESS_TEST_APPCONTAINER = "1"
try {
    .venv\Scripts\python.exe -m unittest discover -s tests/integration -p test_windows_sandbox.py -v
} finally {
    Remove-Item Env:MINIHARNESS_TEST_APPCONTAINER
}
~~~
