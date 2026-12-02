# 设置本机 CPU 求解后端

Linux x86_64 或 WSL2 x86_64 的主机需启用 systemd、用户级 systemd 管理器和 cgroup v2。客户端可以在其他系统。用普通账号在服务端运行安装。首次安装从公开的 GitHub 与 PyPI 下载原版 DESC v0.17.4 和固定版本的科学计算依赖，需要网络和单独的磁盘空间。安装需要 Git、Bash 和带 venv 的 CPython 3.12。此目录与 MCP 服务的安装目录分开。

~~~bash
bash scripts/install-solver.sh "$HOME/desc-cpu-0.17.4"
~~~

输出的 `Backend Python` 和 `Backend source` 用于运行卡。在相同后端重用已有环境时，将其绝对路径分别传给检查命令。

~~~bash
bash scripts/install-solver.sh --check "$solver_python" "$upstream_checkout"
~~~

检查会验证上游提交、源码工作区、Python 版本、依赖版本、用户级服务管理器和原版 Equilibrium 导入。源代码由运行卡绑定到上游提交 `3c39221323e16fb19c9f843067c3a170628ad517`。安装或检查不会开始求解。运行时采用 CPU float64，每次批准的运行通过 Linux 控制组限定 CPU、内存和耗时，禁用交换内存，并在开始计算前回读实际限制。每个科学工作单元最多 64 个进程及线程；例如批准两个 CPU 时，64 个线程仍共享这两个 CPU 的配额。

若 `systemctl --user show --property=ControlGroup` 报错，在后端账户的正常登录会话中检查用户管理器；WSL2 须使用已启用 systemd 的发行版。若环境检查报告依赖差异，可保留现有目录，在新的专用目录安装此版环境。物理模型、数值计划、运行号、轨迹与验证状态按[真实求解指南](SOLVE.md)处理。
