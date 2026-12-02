# 安装、连接和首次读回

下列命令在自己的 Linux x86_64 或 WSL2 x86_64 终端执行。需要 Git、curl、Bash、sha256sum、CPython 3.12 和对应的 venv 模块。客户端可以在同一 Linux 或 WSL2 中，也可以从 Windows 或 macOS 连接。数据保存在运行服务的 Linux 主机。此处安装任务服务及输入读取器。真实求解需要另外设置[科学计算后端](SOLVE.md)。第三方任务服务依赖可离线安装；也可在其他机器下载同一标签的源码及附件，连同保留标签的 Git 工作副本转到离线主机。

## 1. 下载并安装公开附件

选择一个新的工作目录，在同一 Bash 会话执行以下命令。若目录已存在，选新目录或从以前记录的安装步骤恢复。可把 `trial` 改到个人可写的数据盘。

~~~bash
set -euo pipefail
trial="$HOME/ai-native-desc-first-trial"
mkdir -m 700 -- "$trial"
cd "$trial"
git clone --depth 1 --branch v0.1.1 https://github.com/XPYY233/AI-Native-DESC-Public.git source
mkdir -m 700 assets
url=https://github.com/XPYY233/AI-Native-DESC-Public/releases/download/v0.1.1
for name in ai_native_desc-0.1.1-py3-none-any.whl desc-pilot-deps-cp312-linux-x86_64.tar.gz release-manifest.json SHA256SUMS; do
  curl --fail --location --retry 2 --output "assets/$name" "$url/$name"
done
bash source/scripts/install-pilot.sh "$trial/assets" "$trial/pilot"
~~~

安装器会核对附件摘要、标签、清单及已安装包的源码提交，创建独立 Python 环境，并验证每个依赖的哈希。安装输出会给出客户端配置和私有数据目录。若安装中断，保留终端错误和现有目录，使用新的安装目录重新执行最后一行；成功的安装可直接继续连接。

## 2. 连接自己的 Agent

先确认客户端进程实际运行在哪里。使用桌面软件时，请同时确认其 Agent 进程是否已经运行于 WSL2。[按客户端注册 Codex、Claude Code、DSH 或其他 MCP 客户端](CLIENTS.md)。

**Agent 与服务在同一个 Linux 或 WSL2 发行版**　打开 `pilot/mcp-client.json`，将其中的 `ai-native-desc` 服务添加到客户端原有的 MCP 配置。支持 `mcpServers` 的客户端可直接合并该条目。其他客户端在其 stdio 设置中逐项填入相同的 `command` 和 `args`。重新加载这一项连接。

**Windows 原生客户端通过本机 WSL2**　在 PowerShell 用 `wsl.exe --list --verbose` 取得刚才安装服务的实际发行版名称，确认其 VERSION 为 2。在该 WSL2 的安装会话中执行下列命令，按提示粘贴准确名称。输出的客户端命令是 `wsl.exe`，参数依次为 `-d`、完整发行版名、`--exec`、venv 内的 Linux Python 绝对路径和服务实参。每个参数作为独立数组元素，含空格的名称与路径也不会拆开。

~~~bash
read -r -p 'Windows 列出的 WSL2 发行版名: ' distro
"$trial/pilot/venv/bin/python" -I "$trial/source/scripts/pilot.py" config "$trial/pilot" --wsl-distro "$distro"
~~~

把这条服务合并到 Windows 上当前客户端的配置。使用 DSH 时，在命令末加 `--dsh`，将结果作为配置型 bundle 的 `cordis.patch.yml`。如果客户端根本不在 Windows 主机上，这个 Windows 命令不适用。

**macOS 或其他客户端通过已有 SSH 连接**　使用当前客户端机器已有的 SSH 别名。登录与主机指纹由本人在普通终端核对。先在客户端主机运行 `ssh -T -o BatchMode=yes "$alias" true` 并确认成功（变量 `alias` 取实际别名）。随后在 Linux 服务的安装会话运行下列命令，输入**客户端机器上**已验证的别名。

~~~bash
read -r -p '客户端已验证的 SSH 别名: ' alias
"$trial/pilot/venv/bin/python" -I "$trial/source/scripts/pilot.py" config "$trial/pilot" --ssh-alias "$alias" --dsh > "$trial/cordis.patch.yml"
~~~

把这一个文件带回客户端主机。请 DSH Agent 按其内置 `dsh-doc/references/mcp-bundle.md` 与 `templates/mcp/` 创建独立的配置型 bundle（例如 `@local/ai-native-desc-public`），将 `dsh.bundle.patch` 指向生成的 `./cordis.patch.yml`，通过 `plugin_manager` 安装并启用。保留已有 MCP 插件。生成的 SSH 参数表末项是一整段已经引用过的远端命令。默认使用 Unix 客户端的 `/usr/bin/ssh`；若从 Windows 原生客户端经 SSH 连接，使用该客户端实际安装的 OpenSSH 程序路径，保留参数数组。对于其他支持 stdio 的桌面客户端，可去掉上例的 `--dsh`，按输出配置同一连接。

## 3. 在对话中首次试用

~~~text
请列出 AI-Native DESC 工具。导入公开 DSHAPE，用刚返回的任务号读回物理输入，告诉我磁通、原件 SHA-256、能否执行，以及两张回执里的摘要是否一致。请只登记和读回。
~~~

预期 `import_task({"case_id":"DSHAPE"})` 返回 `task_id`、原文件摘要、物理对象摘要与 `executable=false`。再调用 `inspect_task({"task_id":"上一步返回的实际值"})`，对照 `data.body.spec.raw_sha256`、`data.sha256` 和 `data.body.spec.native_candidate.Psi`。新安装默认发现九项工具（含 register_native_input）；公开 D 型的磁通是 1.0 Wb。要读回三维 HELIOTRON，只需把第一句中的案例名换为 `HELIOTRON`。如果客户端发现或调用工具失败，保留原始错误并检查连接；安装完成和客户端实际读回分别记录。

**可独立复核的命令行回执**　在 Linux 终端执行下方命令。脚本启动普通 MCP 客户端，实际调用相同的登记、查询接口，核对原件和物理对象摘要、记录数，并将两张回执写到新文件。该步骤适合排查连接或留档；你自己的 Agent 对话仍应亲自发起一次首试。回执可能包含本地文件路径，分享前先脱敏。

~~~bash
"$trial/pilot/venv/bin/python" -I "$trial/source/scripts/pilot.py" smoke "$trial/pilot" --case DSHAPE --receipt "$trial/dshape-receipt.json"
~~~

## 4. 数据、恢复与版本范围

`pilot/state/tasks.sqlite` 保存已登记输入，原文件和物理对象各有摘要。安装包的来源可通过 `release-manifest.json` 和包内 `task_service/candidate_build.json` 核对。科研数据默认保存在你的主机。若换电脑，先在原机停用连接，按自己的数据管理规则备份完整工作目录和回执，再恢复或新建环境。卸载时先从客户端停用这个专用连接。请保留需要留档的任务库和回执。

本版支持的离线依赖组合为 CPython 3.12、Linux x86_64。公开原件的这一入口仅供登记与读回。运行规范化物理输入请继续[后端与本人批准流程](SOLVE.md)。系统未取得该次请求的实际运行卡前会拒绝提交。未配置 SSH 时可以直接在 Linux 本机使用。遇到安装或使用障碍，请附平台、版本和脱敏后的错误步骤。[反馈入口](https://github.com/XPYY233/AI-Native-DESC-Public/issues)

**从 v0.1.0 迁移。** 请保留原目录和历史记录，将 v0.1.1 安装到新的专用目录，按新配置注册服务，核对版本及九项工具。此前的零运行安装配置可继续读回历史。需要计算时，用本版在新目录重新登记用户物理原件并重新审查运行卡。
