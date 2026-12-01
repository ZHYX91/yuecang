# 开发与验证

## 运行

需要 Git、Python 3.12 或更高版本，以及 Node.js 和 npm。先取得源码，在项目根目录运行后续命令。以下示例使用 Windows PowerShell。

```powershell
git clone https://github.com/ZHYX91/yuecang.git
cd yuecang
```

使用明确的 Python 解释器创建专用环境。可用 uv 按 uv.lock 安装，也可用 pip 安装带哈希锁定的运行依赖。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
```

构建前端会把静态文件写入 Python 包的 web/dist，然后启动本机服务。

```powershell
cd frontend
npm ci
npm test
npm run build
cd ..
.\.venv\Scripts\python.exe -m yuecang --project D:\Books\Development serve
```

## 检查

安装开发依赖并执行测试。测试使用临时目录和合成材料，涵盖内容哈希、来源区间、并发编辑、提案校验、任务租约、格式安全、导出、备份恢复和缓存保护。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

`tests/ui/acceptance.py` 使用 Playwright 对已运行的本机服务执行交互流程；参数见脚本帮助。需要独立空书库与浏览器环境。实际浏览器验收和 HTTP 模拟模型测试应分别记录，模拟服务不能冒充真实模型。

`tests/ui/original_writing_acceptance.py` 使用真实浏览器和可暂缓响应的本机 HTTP 模型替身，覆盖新建原创稿、连续保存、段旁建议和人工采纳。模型只接收合成段落。

`tests/luna_scenario.py` 生成合成离线审阅请求并校验返回提案，用于有明确授权的真实模型验收。它不会调用云服务或读取现有书库。

`tests/test_encoding_recovery.py`、`test_source_analysis.py`、`test_v020_integration.py` 覆盖编码恢复、混书提醒、同版对齐和请求持久化。`tests/test_legacy_doc.py` 包含真实 LibreOffice 转换用例及进程生命周期检查；缺少平台或转换器时会明确跳过，应单独报告未验证范围。`tests/ui/v020_acceptance.py` 可自启一次性服务，使用现有 Playwright 与 LibreOffice 验证新功能界面，执行参数见 `--help`。测试仅生成合成书籍，不下载真实图书。

`tests/test_organization.py`、`tests/test_curation.py` 和 `tests/test_guided_api.py` 验证归属纠错、计划快照、事务检查、按底本顺序组稿以及备份恢复。`tests/ui/guided_acceptance.py` 使用现有 Playwright 与 Chromium 自启一次性服务，验证导入合成资料、批量归属、组稿和导出。用明确的 Python 解释器执行脚本，参数见 `--help`。浏览器验收会在指定的新目录建立独立书库。

`tests/test_guided_quality.py` 检查独立合成样例中的归属匹配、待核范围、异文、来源可追溯性、历史目录访问和长文本预算。`tests/quality_scenarios.py` 可在新建的临时目录生成同类测试材料并写出 JSON 指标。评估记录应分别说明命中、错配、待核和预算截断，标注所用样本及实测规模。

新增的段落修订和 AI 选区审阅可用 `tests/test_structure.py`、`test_editorial_review.py`、`test_editorial_tools.py` 与 `test_page_preview.py` 验证。在一次性书库启动本机服务并构建前端后，运行 `tests/ui/editorial_acceptance.py` 可核查 AI 断行提案、合拆段及下载 TXT 的实际内容；`tests/ui/editorial_tools_acceptance.py` 覆盖 TXT 预览、勾选替换和按章送审。两个脚本均使用合成输入，参数见各自的 `--help`。

批注、术语与导出预检可用 `tests/test_editorial_checks.py` 验证，`tests/ui/editorial_checks_acceptance.py` 在真实浏览器核对同一选区的字符位置、批注待核状态与导出前提示。原件对照的浏览器流程见 `tests/ui/source_witness_acceptance.py`，包括 PDF 原页与窄屏阅读。

### 长稿性能基准

用开发环境的 Python 在新目录生成合成书稿，分别计量定版前的来源校验、编辑器首屏接口与按原文反查整理稿位置的耗时。

```powershell
.\.venv\Scripts\python.exe tools/benchmark_manuscript.py prepare bench-fixture --blocks 1000 --edits 20
.\.venv\Scripts\python.exe tools/benchmark_manuscript.py run bench-fixture --repeat 3
```

比较两个提交时，用旧版代码生成一次样本，复制目录后，在两套环境中分别用同一版脚本执行 `run`。输出包含冻结稿哈希、校验耗时样本、单独一次校验的 Python 分配峰值与读取计数，以及编辑器接口首次与后续请求时间、响应字节和块数。首请求使用新应用实例，后续请求复用实例。编辑器接口计时包含本机 HTTP 测试客户端开销。原文反查逐次选取同一修订中的不同来源块，查完全部分页，分别记录首次请求和复用索引后的耗时。文件系统缓存和机器负载会影响结果。

`tests/ui/workspace_requests_acceptance.py` 在一次性书库中用真实浏览器检查首屏传输、任务事件触发的页面请求、重新进入来源目录和未保存正文的恢复。参数为 `--base-url` 和 `--browser`。

## 打包

`tools/build_portable.py` 使用显式指定的已有 Windows CPython 运行时，按锁文件构建自包含目录。输出必须为新的目录；不复用维护者私有环境，不自动下载 Python，不从源码目录外寻找用户资料。打包前先构建前端，详见脚本 `--help`。

`.github/workflows/verify.yml` 在拉取请求和主分支更新时执行，也可从 Actions 手动运行。在 Linux 与 Windows 上执行 Python 测试、前端检查与构建，然后从仓库外验证独立安装的 wheel，包括原生依赖、导入、编辑、导出、关闭服务、备份与恢复。Windows 便携包另外经过迁移安装目录后的同类验收，并执行真实 Chromium 写作流程。

通过的 Windows 构建上传 `yuecang-windows-x64-提交号前12位`，保留 30 天。其中包含 `yuecang-版本-windows-x64.zip`、`SHA256SUMS.txt` 和本次包内验收的 `smoke-report.json`。安装 ZIP 内的 `build-manifest.json` 记录版本、完整源码提交号和文件校验值。发布时从已验证的提交选择包，在发布说明记录对应提交、校验值、可选组件和已验证的平台。

本地构建候选也应从仓库外启动，以包内 Python 验证安装、原生依赖、工作台、导入导出及恢复。

## 修改原则

保持单体服务与少量清晰模块，不引入不需要的消息队列或数据库服务器。耗时工作交给持久任务队列，网络请求与解析不占数据库写事务。源码变更应有风险对应的测试；仅文档调整无需重跑全部验收。
