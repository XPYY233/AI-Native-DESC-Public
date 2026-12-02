# 从物理输入到真实 DESC 运行

先按[安装](INSTALL.md)和[连接](CLIENTS.md)准备本版任务服务。普通用户用自己的 Agent 完成登记、查询和提交。下面的命令行流程通过相同的协议提供对应的公开 stdio MCP 调用，便于复核或恢复操作。所有命令在选定 Linux/WSL2 后端运行。数据、审批和科学求解都发生在该主机。

## 1. 确认后端和工程算例

按[科学后端安装](BACKEND.md)准备固定提交的上游 DESC、求解器 Python 环境和 systemd 用户资源控制。需由当前用户运行自己的服务。以下命令沿用安装指南的 `trial` 工作目录，后端 Python 和源码路径从实际安装结果取得。公开服务 wheel 可离线安装；完整上游求解器有单独的依赖。若已安装，可用 `bash scripts/install-solver.sh --check EXISTING_BACKEND_PYTHON EXISTING_CLEAN_SOURCE` 核对。全新安装用 `bash scripts/install-solver.sh NEW_ABSOLUTE_DIRECTORY`，完成后路径分别为其下的 `venv/bin/python` 和 `source`。

~~~bash
p="$trial/pilot"
src="$trial/source"
py="$p/venv/bin/python"
physics="$src/examples/dshape-physics.json"
plan="$src/examples/dshape-plan.json"
read -r -p '上游 DESC 源码绝对目录：' backend_src
read -r -p '求解器 venv 中 Python 的绝对路径：' backend_py
~~~

`examples/dshape-physics.json` 是独立定义的固定边界工程题。其原始字节和符号约定随源码公开。环向磁通 1 Wb，NFP=1，R 模式为 (0,0,3.51)、(1,0,1)、(2,0,0.106)，Z 模式为 (−1,0,−1.47)、(−2,0,0.16)，距离单位为米。压强为 1600(1−ρ²)² Pa，ι=1−0.67ρ²。上游 raw DSHAPE 原始文件与这个项目题的旋转变换符号不同。选择这个工程题时直接采用它自己的系数，保留上游文件及其归档任务。

计划写明 L=M=4、N=0，格点阶数 8/8/0，lsq-exact，最大 30 次迭代，ftol、xtol、gtol 均为 1e-6，最多两个 CPU 核、600 秒。首次示例的运行卡内存上限为 5120 MiB，swap 为 0。准备用其他算例时，研究者负责审查自己的物理输入和计划；文件名及上述示例数值不构成授权。

## 2. 登记和预览

~~~bash
"$py" -I "$src/scripts/pilot.py" preview "$p" --input "$physics" --plan "$plan" --receipt "$trial/preview.json"
task=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["task_id"])' "$trial/preview.json")
gate=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["gate_id"])' "$trial/preview.json")
request=$("$py" -c 'import uuid; print("request-"+uuid.uuid4().hex)')
printf '本次请求号 %s\n' "$request"
~~~

取得原始字节 SHA-256、固定物理对象、完整计划、冻结协议全文及标识。对照自己的文件检查预览，特别是边界方向、磁通、ι 和压力剖面。数值计划有变更时重新预览并审卡。同一请求号用于提交和重试，保存在审卡回执中。

**自己的输入**使用 UTF-8 JSON（`desc-native-product/v1`），显式给出 Psi、NFP、sym=true、R、Z、pressure、iota，单位为 SI，闭合为 fixed_iota。R/Z 每行是 [m,n,系数]；压力与旋转变换每行是 [ρ 幂次,系数]。采用 DESC 实数积模式，带符号的模式决定正弦或余弦；服务校验对称性、偶次幂剖面和边界谱截断。用 `examples/circular-physics.json` 和同一计划可试第二种输入的预览，不会自动提交。正式三维案例应使用能覆盖该边界的 M、N 和相应格点。已保存的历史平衡对象和 raw import-only 任务均不具有此次执行权限。数据转换需要显式审阅。

## 3. 核对运行卡，由本人单独批准

~~~bash
"$py" -I -m desc_execution.operator review "$p" \
  --task-id "$task" --gate-id "$gate" --request-id "$request" \
  --plan "$plan" --backend-source "$backend_src" --backend-python "$backend_py" \
  --memory-mib 5120 > "$trial/review.json"
cat "$trial/review.json"
review=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["review_sha256"])' "$trial/review.json")
~~~

核对实际物理参数、完整计划、运行库、后端解释器与代码、输出目录、时间/CPU/内存等资源。确认同意时，本人在终端运行下面一行，再按提示确认本次完整摘要。Agent 应停在审批前，交给研究者操作。审批只适用于这张卡指定的输入、请求、环境及预算。

~~~bash
"$py" -I -m desc_execution.operator approve "$p" --review "$review"
~~~

## 4. 提交、查询与取回

~~~bash
"$py" -I "$src/scripts/pilot.py" submit "$p" --preview "$trial/preview.json" \
  --request-id "$request" --receipt "$trial/submission.json"
run=$("$py" -c 'import json,sys; print(json.load(open(sys.argv[1]))["id"])' "$trial/submission.json")
printf '本次真实运行号 %s\n' "$run"
~~~

用 Agent 的 `inspect_run` 工具查询这个 run_id；`unknown` 期间保留运行号，继续检查轨迹与运行状态。不要以新请求重复发起。提交回执遗失时，可用同一张仍有效的卡和同一个请求号重查提交；已经保存的成功或拒绝回执均可直接读取，拒绝后重新提交时选择新回执文件名。终态出现后调用 `read_results` 查看日志、资源与文件，`verify_run` 查询科学状态。以下命令一次取得这些回执，并使用 `run_package` 将结果导出到新私有目录后验证内容摘要。

~~~bash
"$py" -I "$src/scripts/pilot.py" collect "$p" --run-id "$run" \
  --workspace-id "export-$run" --receipt "$trial/result-receipt.json"
~~~

完成时在 `$p/state/workspace/export-$run/` 取得证据包；有平衡文件时，`result.h5` 与 `manifest.json` 记录的 SHA-256 对应。远程客户端可通过自己的文件传输工具将该目录取回，在所用位置重新核对摘要。向其他人分享前脱敏路径、输入和运行数据。失败时报告原因、已有日志和资源记录；未知状态继续保留以便核查。校验字节完整性、优化器的终止状态、独立科学认证是三个不同结论。当前 `verify_run` 会显示 `not_evaluated`，不授予 P/B 阶段或能力等级。

## 首次自然语言请求

> 请登记我选择的规范化物理输入，逐项展示磁通、边界、压力、旋转变换、拟用计划和冻结验收协议。向我出示运行卡和最高资源用量，由我在自己的终端批准这一个请求；确认完成后再提交。用真实运行号报告状态，把结果文件、日志、输入谱系和验证状态保存到我的目录，并告诉我如何重新打开。
