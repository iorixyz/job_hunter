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

## 本地数据与隐私

仓库只含程序、合成测试样本和通用配置模板。实际配置、密钥、简历、匹配缓存、岗位历史、求职反馈、生成报告与日志都应保留在本地，并已加入 `.gitignore`。

发布版不内置搜索密钥。ASML 使用官网动态 token；需要旧版备用认证时只能在本地配置中自行提供。

启用模型会把所选 JD 和简历文本提交给你配置的模型后端。测试中的候选人名称与能力清单为虚构样本。
