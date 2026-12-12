# 开发与验证

## 安装并运行

验证工作流使用 CPython 3.12 x64、Node.js 24 和随 Node 安装的 npm。源码开发还需 Git 和 uv。以下命令在仓库根目录执行，示例使用 Windows PowerShell。

```powershell
git clone https://github.com/ZHYX91/yuecang.git
cd yuecang
uv sync --locked --extra dev --python 3.12
npm ci --prefix frontend
npm run build --prefix frontend
uv run --no-sync python -m yuecang --project D:\Books\Development serve
```

构建产物位于 `src/yuecang/web/dist`，包含界面资源和浏览器依赖的许可文本。前端开发可以用 `npm run dev --prefix frontend` 启动 Vite，在命令输出的地址打开界面。Vite 将 `/api` 转发到 `127.0.0.1:8765`，同一时间单独启动 Python 服务，使用测试用书库。

仅需运行时可使用已有的 CPython 3.12 创建独立环境。先按照下文打包步骤生成 wheel，然后安装带哈希的运行时依赖和该 wheel。将示例中的解释器、产物和书库路径替换为实际位置。

```powershell
& 'C:\Path\To\Python312\python.exe' -m venv 'D:\Build\YueCang-runtime'
$python = 'D:\Build\YueCang-runtime\Scripts\python.exe'
$wheel = (Get-ChildItem -LiteralPath 'D:\Build\YueCang-dist' -Filter 'yuecang-*.whl' -File).FullName
& $python -m pip install --require-hashes --only-binary=:all: -r requirements.lock
& $python -m pip install --no-deps $wheel
& $python -m yuecang --project D:\Books\Development serve
```

## 自动检查

```powershell
npm test --prefix frontend
npm run check --prefix frontend
uv run --no-sync python -m pytest -ra
```

更新 Python 依赖后，提交 `uv.lock` 和从它生成的 `requirements.lock`。后者供 wheel 独立安装和便携包构建使用，CI 会重新导出并比对。

```powershell
uv lock
uv export --locked --no-dev --no-emit-project --format requirements-txt --output-file requirements.lock
```

自动测试使用临时目录和合成材料。修改格式适配时查阅 `tests/test_formats.py`、`test_encoding_recovery.py`、`test_legacy_doc.py` 和 `test_ocr_integration.py`。涉及 LibreOffice 或 Tesseract 实际运行的测试会按环境跳过，记录结果时注明跳过范围。

## 浏览器场景

安装 Playwright 与 Chromium，按场景要求使用独立书库。各脚本的 `--help` 会说明如何传入浏览器和服务地址，以及是否需先启动服务。

```powershell
uv sync --locked --extra dev --extra browser --python 3.12
uv run --no-sync python -m playwright install chromium
uv run --no-sync python tests/ui/original_writing_acceptance.py --help
```

| 需要验证的流程 | 场景 |
| --- | --- |
| 来源导入、分归、以底本组稿与导出 | `tests/ui/guided_acceptance.py`、`tests/ui/v020_acceptance.py` |
| 原创写作、草稿、时间线、段旁建议 | `tests/ui/original_writing_acceptance.py`，使用本机 HTTP 模型替身 |
| 段落操作、选区审阅、替换、疑难批注和质量检查 | `tests/ui/editorial_acceptance.py`、`tests/ui/editorial_tools_acceptance.py`、`tests/ui/editorial_checks_acceptance.py` |
| PDF 原页、原件定位和窄屏 | `tests/ui/source_witness_acceptance.py` |
| 首屏传输、事件同步、目录返回和正文草稿 | `tests/ui/workspace_requests_acceptance.py` |

浏览器流程、本机模型替身和真实模型效果分别记录。需要独立验证模型时，可用 `tests/luna_scenario.py` 生成合成离线请求并校验返回提案。脚本由调用者提供响应 JSON。

## 性能与算法样例

用开发环境的 Python 在新目录生成合成书稿，分别计量定版前的来源校验、编辑器首屏接口与按原文反查整理稿位置的耗时。

```powershell
.\.venv\Scripts\python.exe tools/benchmark_manuscript.py prepare bench-fixture --blocks 1000 --edits 20
.\.venv\Scripts\python.exe tools/benchmark_manuscript.py run bench-fixture --repeat 3
```

比较两个提交时，用旧版代码生成一次样本，复制目录后，在两套环境中分别用同一版脚本执行 `run`。输出包含冻结稿哈希、校验耗时样本、单独一次校验的 Python 分配峰值与读取计数，以及编辑器接口首次与后续请求时间、响应字节和块数。首请求使用新应用实例，后续请求复用实例。编辑器接口计时包含本机 HTTP 测试客户端开销。原文反查逐次选取同一修订中的不同来源块，查完全部分页，分别记录首次请求和复用索引后的耗时。文件系统缓存和机器负载会影响结果。

`tests/quality_scenarios.py` 在新建目录生成合成归属和组稿样例，并写出命中、错配、待核以及预算截断等指标。报告中注明样本规模和实测范围。

## 打包

先构建前端，再以 `uv build` 生成 wheel 和带界面的源码发行包。Windows 便携包也使用同一 wheel 构建入口，另需现有的 CPython 3.12 x64 完整安装目录和 uv 可执行文件。以下示例分别使用仓库外的新目录存放构建结果。

```powershell
npm run build --prefix frontend
uv build --python 3.12 --out-dir D:\Build\YueCang-dist
uv run --no-sync python tools/build_portable.py --python-runtime C:\Path\To\Python312 --output D:\Build\YueCang
uv run --no-sync python tools/archive_portable.py --candidate D:\Build\YueCang --archive D:\Build\yuecang-windows-x64.zip --extract-to 'D:\Build\测试安装'
uv run --no-sync python tools/smoke_release.py --python 'D:\Build\测试安装\YueCang\runtime\python.exe' --work-dir 'D:\Build\测试书库' --browser auto
```

便携构建的 `--offline` 会同时限制 wheel 构建和运行时安装。缓存需提前包含 setuptools 构建依赖和锁定的运行时依赖。便携包自带运行时、锁定的依赖和许可证。安装 ZIP 内的 `build-manifest.json` 记录版本、源码提交号、工作树状态及文件校验值。归档脚本会解压 ZIP，并核对实际解压结果的文件集合和 SHA-256。

验证工作流 `.github/workflows/verify.yml` 在拉取请求、主分支更新及手动触发时运行。Linux 和 Windows 测试拉取请求的合并结果，在仓库外用独立安装的 wheel 验证导入、编辑、导出、关闭服务、备份与恢复。Windows 便携候选对应触发提交，或拉取请求的分支提交。便携验收在从最终 ZIP 解压出的 Unicode 路径运行启动器、Python 服务和 Chromium，覆盖写作及混合来源整理。

手动触发时，Linux 作业还在临时运行器上安装 LibreOffice Writer、Tesseract 和中英语言包，验证真实 DOC 转换、图像和扫描 PDF 的 OCR、默认中英识别及临时资源清理。任一格式用例被跳过会使这一步失败。

通过的 Windows 候选上传 `yuecang-windows-x64-提交号前12位`，保留 30 天。工件包含版本 ZIP、`SHA256SUMS.txt` 和 `smoke-report.json`。

## 正式发布

首次正式发布前，确定版本标签格式，并在 GitHub 配置标签保护规则。每次发布前确认规则覆盖拟用的正式版本标签，禁止修改或删除。为已验证的主分支提交创建标签，在发布说明中记录提交号、校验值、可选组件和实测平台。发布后如需修正代码，使用新版本和新标签。

## 修改原则

保持单体服务与少量清晰模块，不引入不需要的消息队列或数据库服务器。耗时工作交给持久任务队列，网络请求与解析不占数据库写事务。源码变更应有风险对应的测试；仅文档调整无需重跑全部验收。
