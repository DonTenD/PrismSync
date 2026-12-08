# 修复完成摘要

> 本文件记录 2026 年这次代码审查后发现问题的**自动修复结果**。
> 详细分级、证据与复现命令见 [`REVIEW_REPORT.md`](REVIEW_REPORT.md)（第 11 节为修复记录）。

## 一、最终门禁状态

```
uv run ruff check src tests        ✅ All checks passed!
uv run ruff format --check src tests ✅ 66 files already formatted
uv run mypy                        ✅ Success: no issues found in 66 source files
uv run pytest -q --cov             ✅ 1034 passed, 覆盖率 88.37%（CI 阈值 85%）
```

CI（`.github/workflows/ci.yml`）：

- 3 OS（ubuntu / windows / macos）× Python 3.11 / 3.12 / 3.13
- 四次门禁 + `--cov-fail-under=85`
- 独立 job 以 `--disable-socket` 复核"测试不得联网"

## 二、关键结果

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 测试 | **2 failed** / 944 passed | **1034 passed** / 0 failed |
| mypy（含 tests） | **121 errors** / 10 files | **0 errors** / 66 files |
| ruff（全仓） | **19 errors** | **0 errors** |
| ruff format | 3 files unformatted | 66 files formatted |
| 覆盖率 | 未度量 | **88.37%**（分支覆盖，`source = src/prism_sync`） |
| 真实联网测试 | 存在（2 个用例会在含真实 profile 的机器上打 gRPC） | **全部禁止**（`--disable-socket`） |
| 状态快照**写盘**（195k 条 / 63 MB） | 2.70 s | **1.14 s（−58%）** |
| 状态快照**读取**（195k 条 / 63 MB） | 0.84 s | **0.84 s（未优化，见注）** |
| `--force` 分类的 `stat` 调用 | 每资源 3 次 | **0 次** |

> **注（重要）**：P-1 只修复了**写路径**。`SyncStateStore.load()` 仍然整文件
> `json.load()`，每次 `sync` / `--dry-run` 都要全量解析约 63 MB（实测 0.84 s，
> 峰值内存约原始 JSON 的 3–5 倍）。读路径要真正解决需要迁移到 SQLite 或
> 分片存储，这属于格式变更，会破坏现有 `sync-state.json` 的兼容性，因此
> **未在本次修复中处理**，已保留在 `REVIEW_REPORT.md` 的“仍未处理”清单。

## 三、按严重级别汇总

- **P0（1 项）全部修复**：测试与真实环境数据解耦。
- **P1（9 项）全部修复**：类型/格式门禁、网络隔离、快照**写**性能（读路径未优化，见上表注）、gRPC 与 HTTP 重试单测、死链、CI。
- **P2（14 项）全部修复**：CLI 拆分、私有接口公开、配置目录改名（含旧目录回退）、明文 HTTP 警告、
  `stat` 去重、覆盖率、未提交测试、审计文档归档、错误命令名。
- **P3（13 项）全部处置**：原子写入统一、品牌名、子进程输出上限、`py.typed`（文件已存在且会随 wheel 发布，**但需你 `git add` 后才入库**）、`etag` 去重、
  有界调度、`SECURITY.md` / `CONTRIBUTING.md`、版本号 0.3.0、依赖上下界。

**6 项有意保留**（需要产品决策，自动修改风险高于收益），已在 `REVIEW_REPORT.md`
第 11 节末尾逐条列出原因：

| 项 | 保留原因 |
|---|---|
| P-1 读路径 | 需迁移 SQLite / 分片存储，会改变状态文件格式与外部工具兼容性 |
| P-3 catalog 并行加载 | 会改变 `catalog_fingerprint` 的遍历顺序语义；目前仅 3 个 catalog |
| A-4 删除 `SyncOptions`/`HttpCatalogClientError` | 公开 API 破坏性变更 |
| E-2 菜单默认目录 | 改 `XDG_DATA_HOME` 会改变用户可见行为，需随 0.4 提供迁移说明 |
| P-5 无状态文件的判定 | 会改变 `--dry-run` 语义 |
| `tests/test_cli*.py` 的 mypy override | 彻底消除需把录制闭包改成有类型的 dataclass，属独立重构 |

## 四、新增与迁出的文件

新增：

```
.github/workflows/ci.yml           CI 流水线
AGENTS.md                          开发规范（usage.md 的死链目标）
CONTRIBUTING.md                    贡献流程
SECURITY.md                        安全策略与漏洞报告渠道
docs/audits/README.md              过程文档索引
src/prism_sync/_console.py         Console + 退出码（从 cli.py 拆出）
tests/conftest.py                  测试隔离（路径 + 远端版本 + 无网络）
tests/helpers/outcomes.py          SyncOutcome/VersionCheck 构造器
tests/test_grpc_version.py         16 用例：GetVersion 全链路
tests/test_http_client_retry.py    25 用例：重试/退避/状态分类
tests/test_profiles_path.py        9 用例：profile 发现与原子保存
```

迁出：

```
AUDIT_COMPLETE.md
COMPLIANCE_CHECK.md
PrismSync_v0.3.0_审计摘要.md
PrismSync_v0.3.0_测试方案审计报告.md
PrismSync_v0.3.0_实施前复核报告.md
PrismSync_v0.3.0_复核摘要.md
PrismSync_v0.3.0_Phase1_实施报告.md
        ↓ 全部移入 docs/audits/
```

## 五、建议的提交拆分

工作区改动尚未暂存/提交。如果希望保留可回溯的历史，建议按以下顺序拆分：

```bash
# 1) 测试隔离与门禁恢复（P0 + Q-1/Q-2/Q-3 + S-1）
git add tests/conftest.py tests/helpers/ pyproject.toml \
        tests/test_cli.py tests/test_cli_profile_import.py tests/test_cli_readonly.py \
        tests/test_catalog_client.py tests/test_catalog_discovery.py \
        tests/test_download_assets.py tests/test_plan.py tests/test_sync.py \
        tests/test_sync_if_needed.py tests/test_disk_space tests/test_downgrade \
        tests/test_catalog_changes tests/helpers/local_http_server.py
git commit -m "test: isolate the suite from host state and the network"

# 2) 性能（P-1 / P-2 / P-6 / P-4）
git add src/prism_sync/state.py src/prism_sync/downloader.py src/prism_sync/sync.py \
        tests/test_state.py
git commit -m "perf(state): stream large snapshots and classify with one stat"

# 3) 新增测试（T-2 / T-3 / 回归用例）
git add tests/test_grpc_version.py tests/test_http_client_retry.py \
        tests/test_profiles_path.py tests/test_package.py
git commit -m "test: cover the gRPC version call and HTTP retry policy"

# 4) 结构与安全（A-1/A-2/A-3、S-3、S-4、Q-4/Q-5）
git add src/prism_sync/cli.py src/prism_sync/_console.py src/prism_sync/catalog_stats.py \
        src/prism_sync/version.py src/prism_sync/hosttools.py src/prism_sync/__init__.py
git commit -m "refactor(cli): extract console layer and fix profile discovery"

# 5) 文档与工程化（D-* / E-*）
git add README.md usage.md CHANGELOG.md AGENTS.md CONTRIBUTING.md SECURITY.md \
        docs src/prism_sync/_version.py src/prism_sync/py.typed \
        .github uv.lock REVIEW_REPORT.md FIXES_SUMMARY.md
git commit -m "docs: add contributor, security and CI documentation"
```

## 六、明早快速验证

```bash
git status                      # 预期：全部改动仍在工作区，未提交
uv run pytest -q                # 预期：1034 passed
uv run mypy                     # 预期：Success
uv run ruff check src tests     # 预期：All checks passed!
```

如果只想确认"之前失败的两个用例"：

```bash
uv run pytest tests/test_cli_profile_import.py::TestInteractiveMenu -q
```
## 七、复核后追加修正

复审脚本（`mypy` 配置 / 覆盖率口径 / P-1 读路径 / socket 放行 / 工作区 / 版本一致性）
发现的 4 个问题已全部修正：

| 项 | 修正 |
|---|---|
| P-1 只修了写路径却被写成"已修复" | 结果表新增"读取 0.84 s（未优化）"一行，并加注说明读路径需迁 SQLite；`REVIEW_REPORT.md` 同步标注。 |
| `py.typed` 被误称"已纳入版本控制" | 改为"文件已存在且随 wheel 发布，但需 `git add` 后才入库"；`REVIEW_REPORT.md` 三处同步修正。 |
| CI 矩阵缺 3.14（`pyproject` 已声明 classifier） | 矩阵加 `"3.14"` + `allow-prereleases: true`。 |
| `tests/conftest.py` 的 `SOCKET_POLICY` 死代码且名字误导 | 已删除（实际放行逻辑在 `local_http_server._sockets_enabled()`，只绑 `127.0.0.1`）。 |

额外修正（复核第 6 项顺带发现）：`CHANGELOG.md` 中 `[0.2.0]`、`[0.1.0]` 标记为"未发布"，
但仓库**已有 `v0.1.0` / `v0.2.0` tag**，已按 tag 提交日期补正为 `2026-11-21` / `2026-11-23`。

同时把 `mypy` override 明确列入"有意保留"清单，避免被误读为"完全零放宽"。

修正后门禁：`ruff` ✅ / `format` ✅ / `mypy` ✅ / `pytest` 1034 passed / 88.37%。
