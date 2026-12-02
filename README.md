# AI-Native DESC v0.1.1

用自己的 MCP 客户端登记物理输入、审阅边界和求解计划。负责人在计算主机上批准一张具体运行卡后，Agent 可以提交给原版 DESC，取得运行号，查询状态、轨迹与日志，取回并校验保存的平衡文件。Linux x86_64 或 WSL2 x86_64 后端使用 CPython 3.12；Mac、Windows、Linux 客户端按实际位置选择本机 stdio、WSL2 或已有 SSH 连接。实际验收范围与结果见本版本发布说明。

[公开下载](https://github.com/XPYY233/AI-Native-DESC-Public/releases/tag/v0.1.1) · [安装](docs/INSTALL.md) · [连接客户端](docs/CLIENTS.md) · [真实求解与运行卡](docs/SOLVE.md) · [反馈与开发](CONTRIBUTING.md)

## 复制给自己的 Agent

~~~text
请帮我安装公开版 AI-Native DESC v0.1.1，接入我当前使用的 MCP 客户端。使用 https://github.com/XPYY233/AI-Native-DESC-Public/releases/tag/v0.1.1 和同标签指南。先识别我的系统、客户端、已有 Linux/WSL2 或获准的远程 Linux。核对安装包与标签的摘要，保留已有服务和研究数据。遇到必须由我选择的主机、存储或登录步骤再问我。

让我选择读取原始案例、用随版的低阶 D 型工程示例做第一次真实计算，或使用我自己的受支持物理输入。需要求解时，依据 docs/SOLVE.md 安装或核对真正的 DESC 后端，保留原始输入字节。为我登记输入并展示物理量、单位、模式和剖面、数值计划、资源上限、数据位置及冻结协议。让我亲自审阅并在计算主机批准这张运行卡；不要代我确认。批准后才提交对应请求，告诉我真实运行号、结果或失败原因，以及如何查询、取回、校验和导出。把回执保存在我的目录。遇到未完成或未验证的环节请据实说明。
~~~

## 选择输入

| 我的任务 | 产品入口 | 可核对的结果 |
|---|---|---|
| 读原版公开 DSHAPE、HELIOTRON 文件 | `import_task` → `inspect_task` | 原件 SHA-256、物理对象摘要、边界、磁通及剖面。原始登记对象保持 `import-only` |
| 求解规范化物理输入 | `register_native_input` → `prepare_desc_plan` → 本人审批 → `submit_solve` | 原件/物理/计划/协议摘要、真实运行号、状态、日志、结果和验证状态 |
| 查询已发生的运行 | `inspect_run`、`read_results`、`verify_run`、`run_package` | 绑定同一运行号的证据和导出路径 |

输入范围是恒定环向磁通、恒星器对称、给定旋转变换的固定边界平衡，采用明确的 SI 单位和 DESC 实数模式。支持的非轴对称输入可指定非零环向模式和相应的数值分辨率。首次求解示例是一个明确给出的低阶 D 型物理题。算例接线验收、优化器停止条件和独立物理验收分别记录，独立证书尚未签发时返回 `not_evaluated`。

感谢 DESC 开发者以 MIT 许可开放求解器、解析器与科研案例。随包的两份公开原件与原始读取器来自 DESC v0.17.4，真实运行使用经校验的上游代码。[上游 DESC](https://github.com/PlasmaControl/DESC/tree/v0.17.4) · [许可](LICENSE)
