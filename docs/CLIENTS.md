# 把服务接入当前使用的 Agent

先确认**客户端进程运行在哪个系统**，再确认**服务和科研数据放在哪里**。Codex、Claude Code、DSH 和其他支持启动本地 stdio 命令的 MCP 客户端均可按本指南配置。仅接受 HTTP 地址的客户端需要可启动 stdio 的连接端；本版交付的服务使用 stdio。安装及连接方式见[同标签安装指南](INSTALL.md)。

| 客户端实际位置 | 选择的服务位置 | 提供给客户端的启动方式 |
|---|---|---|
| Linux，或在 WSL2 终端中启动的 Agent | 同一个 Linux 环境 | 直接使用安装器生成的 Python 命令及参数 |
| Windows 原生应用或 PowerShell 中启动的 CLI | 本机 WSL2 | 先用 `wsl.exe --list --verbose` 找到自己安装的 WSL2 发行版，再用指南的 `--wsl-distro` 生成配置；实际程序是 `wsl.exe`，参数包含发行版与 Linux 内的解释器路径 |
| Windows、macOS 或 Linux 客户端 | 本人选择的另一台受支持 Linux 主机 | 用已有 SSH 连接和指南的 `--ssh-alias` 生成配置；客户端使用自己的 SSH 程序路径，远端命令保留为一个参数 |

下载依赖面向 Linux x86_64/WSL2 x86_64、CPython 3.12。客户端与后端可以处于不同系统。Windows 安装了 WSL2 时可以本机使用，无需 SSH。已有多个后端时让用户选择数据保存位置。[微软 WSL 命令说明](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)

## 从生成的配置注册

让 Agent 从对应拓扑的配置文件取出 `mcpServers["ai-native-desc"]`。该对象的 `command` 是可执行程序，`args` 是有序参数数组。请用进程参数数组传递，每项分别传入 CLI；路径可能含空格，SSH 的远端命令必须整体传递。先查已有同名服务，保留已有的其他连接。以下尖括号表示取自真实配置的值。

| 客户端 | 注册 | 确认 |
|---|---|---|
| Codex CLI | `codex mcp add ai-native-desc -- <command> <args…>` | `codex mcp get ai-native-desc` 可核对配置；在启用该配置的对话中列出工具并导入 DSHAPE |
| Claude Code | `claude mcp add --scope local --transport stdio ai-native-desc -- <command> <args…>` | 在选定项目执行 `claude mcp get ai-native-desc` 查看连接；在对话的 `/mcp` 中确认，然后导入 DSHAPE |
| DSH | 根据安装指南用 `config --dsh` 为选定拓扑生成配置片段，按该客户端的 bundle 流程安装 | 在 DSH 的当前对话查看工具并读回本次任务 |
| 其他 MCP 客户端 | 选择 stdio，将 `command` 和 `args` 填入其服务配置；若其使用 `mcpServers` 格式，可合并本版唯一条目 | 按客户端提示重新载入服务，主动发现工具并读取本次输入 |

例如在 **Windows PowerShell** 中，把为本机 WSL2 生成的 JSON 复制到当前项目目录，使用下列语句。先按你实际所用客户端选择最后两行中的一条。没有安装 CLI 的图形客户端可直接按上表填写连接配置。

~~~powershell
$config = Get-Content -Raw ./mcp-client.json | ConvertFrom-Json
$server = $config.mcpServers.'ai-native-desc'
$program = $server.command
$serverArgs = [string[]]$server.args
# Codex
codex mcp add ai-native-desc -- $program @serverArgs
# Claude Code
claude mcp add --scope local --transport stdio ai-native-desc -- $program @serverArgs
~~~

[Claude Code 官方 MCP 说明](https://code.claude.com/docs/en/mcp)。Codex 的本机 CLI 可用 `codex mcp add --help` 查询对应版本的用法。

## 首次连接是否成功

在你使用的客户端说：“列出 AI-Native DESC 的工具，导入 DSHAPE，用返回的任务号读回磁通、原文件 SHA-256 和能否执行。保存回执后停下来。” 成功时能看到工具列表、实际返回的任务号、1.0 Wb、两处相同的原文件摘要，以及 `executable=false`。安装器提供的独立 MCP 客户端可用于定位连接故障。不同客户端的交互体验，以各自在此步骤取得的回执为准。公开发布页记录本次实际验证的组合。

首次求解可在同一连接使用第九项工具 `register_native_input` 登记本人提供的规范化物理题。本人批准运行卡后，现有 `submit_solve` 工具接入固定物理后端。请按[从预览到导出](SOLVE.md)逐步取得实际回执。
