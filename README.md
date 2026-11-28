# job_hunter

抓取官方招聘网站的岗位，按城市和日期筛选，去重后生成 HTML/Excel 报告，可选用本地简历进行证据匹配。

- 支持 43 家公司招聘源（见 `jobseeker/scrapers/__init__.py`）。
- 公司抓取和模型复核分别支持 1–8 个 worker，空闲后自动领取下一项任务。
- 模型判定核验 JD 与简历引文，复用有效缓存；单岗位引用校验失败保留粗筛，网络/权限故障有停止保护。
- 报告支持公司/城市筛选、搜索与排序，来源失败时保留已有岗位。

## 安装与运行

需要 Python 3.10 或更新版本。macOS/Linux：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp config.example.json config.json
./scripts/run_scan.sh
```

Windows 可双击 `setup_windows.bat`，然后将 `config.example.json` 复制为 `config.json`，执行 `run.bat`。

编辑本地 `config.json` 的城市、来源和并发数。示例配置默认关闭模型和通知；启用模型前应自行配置所需后端与认证。

将自己的简历放到 `resume/resume.docx`。没有简历也可以抓取和生成报告；技术分不代表录用概率。

```bash
.venv/bin/python run.py --source apple ti
.venv/bin/python run.py --top 15
.venv/bin/python run.py --report-only
.venv/bin/python run.py --rescore
.venv/bin/python -m unittest discover -s tests
```

报告在 `output/jobs.html` 与 `output/jobs.xlsx`。`--report-only` 不重新抓取；`--rescore` 只重算匹配。

## 升级检测

使用 Git 克隆/初始化的项目可以直接运行通用脚本（仅依赖 Python 标准库与 Git）：

```bash
python3 update_check.py
python3 update_check.py --repo-dir /path/to/another-project --remote origin --branch main
python3 update_check.py --no-popup --json
```

也可以使用 `python3 run.py --check-updates`。Windows 将 `python3` 换为 `python`，或运行 `run.bat --check-updates`。

日常运行 `run.py` 默认在独立后台进程中检查，网络检查默认最多 8 秒，不等待弹窗关闭即可继续扫描。远端有新提交时弹窗提示，“查看更新”打开 GitHub 提交页面；同一本地/远端版本组合在启动时只提醒一次，手动检查仍可提醒。无图形桌面时手动命令输出文字结果。

本地领先时提示无需升级；已分叉时说明需要先合并。检查只更新专用 Git 引用和 `.git` 内的提醒记录，不执行 pull、reset、安装依赖或覆盖本地代码、暂存区、配置与简历。确认变更后可自行运行 `git pull --ff-only`，本地分叉时该命令会停止。

`config.json` 可以增加：

```json
"updates": {"check_on_startup": true, "timeout": 8, "remote": "origin"}
```

可选 `branch` 指定远端分支；未指定时优先使用当前分支的上游。禁用启动检查可设置 `check_on_startup: false`，本次跳过可加 `--no-update-check`；`--offline`、CI 环境或 `JOBSEEKER_NO_UPDATE_CHECK=1` 也会跳过。认证由 Git 自身处理，私有仓库需先在本机完成 Git 认证；脚本不会收集密码或 token。ZIP 下载副本没有 Git 版本历史，需要先使用 Git 克隆仓库。

个人工作区尚未初始化 Git、而 `release/` 是发布仓库时，工作区的启动入口会检测该 `release` 仓库。

## 本地数据与隐私

仓库只含程序、合成测试样本和通用配置模板。实际配置、密钥、简历、匹配缓存、岗位历史、求职反馈、生成报告与日志都应保留在本地，并已加入 `.gitignore`。

发布版不内置搜索密钥。ASML 使用官网动态 token；需要旧版备用认证时只能在本地配置中自行提供。

启用模型会把所选 JD 和简历文本提交给你配置的模型后端。测试中的候选人名称与能力清单为虚构样本。
