# Windows setup

需要 Python 3.10 或更新版本。安装 Python 时勾选 Add Python to PATH。

1. 双击 `setup_windows.bat` 创建虚拟环境、安装依赖并运行测试。
2. 将 `config.example.json` 复制为 `config.json`，按需设置城市和来源。
3. 可将自己的 `resume.docx` 放到 `resume` 目录，本地文件不会提交到 Git。
4. 双击 `run.bat` 扫描岗位；也可使用 `run.bat --list` 或 `run.bat --top 15`。
5. 结果位于 `output/jobs.html` 和 `output/jobs.xlsx`。

如需计划任务，在 PowerShell 中运行 `scripts/install_schedule.ps1`；卸载使用 `scripts/uninstall_schedule.ps1`。

本地配置、认证、简历和生成数据都应留在本机。其他使用说明见 [README](README.md)。
