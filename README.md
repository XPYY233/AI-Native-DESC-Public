# AI-Native DESC v0.1.0

科研人员可以在自己的 Agent 里用中文导入公开的 D 型或 HELIOTRON 输入，再用任务号读回磁通、边界、剖面和原文件摘要。服务把记录保存在你选择的目录。本版面向 Linux x86_64 或 WSL2 x86_64 后端，使用 CPython 3.12。两份示例和对应的上游 DESC 读取器随包提供。下载、安装与本机首试都无需 GitHub 账号或项目组服务器。

[公开下载](https://github.com/XPYY233/AI-Native-DESC-Public/releases/tag/v0.1.0) · [安装与接入](docs/INSTALL.md) · [客户端配置](docs/CLIENTS.md) · [反馈与参与开发](CONTRIBUTING.md)

## 复制给自己的 Agent

~~~text
请为我安装公开版 AI-Native DESC v0.1.0 并接入当前 Agent。使用 https://github.com/XPYY233/AI-Native-DESC-Public/releases/tag/v0.1.0 的附件及同标签 docs/INSTALL.md、docs/CLIENTS.md。先识别我的操作系统和实际客户端（Codex、Claude Code、DSH 或其他 MCP 客户端），检查本机、已有 WSL2 或已获准远端哪些环境可运行服务，然后按实情选用连接方式。能自动识别的配置请直接核对，只有需要我选择主机、目录或处理登录时才问我。
请核对发布版本、源码和附件摘要，在新目录安装，保留已有服务与研究数据。请从当前对话实际发现工具，导入 DSHAPE，再用刚返回的任务号读回磁通、原文件 SHA-256 和能否执行，保存两张回执，告诉我在哪里能再找到它们。首试到读回为止，求解保持关闭。
~~~

## 第一次读回什么

D 型示例的磁通为 **1.0 Wb**。文件 SHA-256 为 `9debab289215fe57eb09d8edf8c9c1db73b29f3a3c1d6d652b5cc69e8e5c46ca`。首次导入会写入任务记录；通过回执中的 `task_id` 可以再次查询，核对 `raw_sha256` 和 `physics_sha256`。同一个案例也可在第二个独立目录重做。第二个公开案例使用标识 `HELIOTRON`。

默认提供八项 MCP 工具。本版首试只启用输入登记与查询，提交和执行权限关闭。两份原始案例的 `executable` 均为 `false`。已有维护者冻结验收协议时，服务另提供可选的规范化输入登记；它只接受显式 SI 单位、固定旋转变换和完整的数值计划。科学运行需独立配置计算后端、核对运行卡和取得明确授权。首试的科学验证状态为 `not_evaluated`。

## 科学来源

磁通、边界和剖面由 **DESC v0.17.4 的原始输入读取器** 从随包提供的公开案例字节解析。AI-Native DESC 增加了普通 Agent 可调用的 MCP 接口、受约束的任务服务和可追溯回执。感谢 DESC 开发者以 MIT 许可开放实现和研究资料。版本和上游来源随发行记录保存。[上游 DESC](https://github.com/PlasmaControl/DESC) · [许可](LICENSE)
