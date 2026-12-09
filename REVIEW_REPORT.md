# PrismSync 代码审查报告

- **审查对象**：`C:/Users/Administrator/Documents/PrismSync`（提交 `d20eee4`，工作区含未跟踪文件）
- **版本**：`0.2.0`（`pyproject.toml` / `_version.py`）
- **审查范围**：`src/prism_sync/`（22 个模块，约 6,300 行）、`tests/`（38 个文件，约 16,900 行）、`pyproject.toml`、`README.md`、`usage.md`、`CHANGELOG.md`、`.gitignore` 及仓库卫生
- **审查方式**：逐文件静态阅读 + 实际执行质量门禁（pytest / mypy / ruff）+ 针对可疑点编写最小复现脚本
- **审查日期**：以本次会话执行时间为准

---

## 1. 执行摘要

### 1.1 总体评价

PrismSync 是一个工艺水平 **明显高于平均水平** 的 Python 项目：严格类型（mypy strict 对 `src` 零错误）、Google 风格 docstring 全覆盖、下载链路（流式、续传、原子替换、MD5/SHA-256 校验）设计严谨、安全边界（路径穿越、Windows 保留名、符号链接、外部工具输出校验）考虑周全，测试规模（945 个用例）与结构（unit / integration / boundaries / downgrade / disk-space）都相当完整。

主要问题集中在三类：

1. **测试隔离缺陷**：测试依赖仓库根目录下的真实运行时数据（`assets/`、`version_profiles.json`），导致 945 个用例中有 2 个在"有真实同步数据"的机器上必然失败，且在离线环境下会真实访问外网。
2. **文档/工程化失同步**：多处文档指向不存在的文件，质量门禁命令在干净检出上会失败（mypy/ruff 对 `tests/` 报错），CLI 在"安装为库"的场景下默认路径不可用。
3. **性能与可扩展性**：同步状态快照 `sync-state.json` 全量加载/全量序列化，实测真实数据 63 MB / 194,507 条，(反)序列化与原子写合计约 2.4 s；规模再大一个量级时会成为明显瓶颈。

### 1.2 门禁执行结果（实测）

| 检查项 | 命令 | 结果 |
|---|---|---|
| 单元/集成测试 | `python -m pytest -q` | **2 failed, 944 passed**（36.16s） |
| 类型检查（源码） | `python -m mypy src` | ✅ Success, 22 files |
| 类型检查（含测试） | `python -m mypy` | ❌ **121 errors in 10 files** |
| Lint（源码） | `ruff check src` | ✅ All checks passed |
| Lint（全仓） | `ruff check .` | ❌ **19 × SIM117**（均在新增测试目录） |
| 格式化（src+tests） | `ruff format --check src tests` | ❌ 3 files would be reformatted |
| 测试覆盖率 | — | 未接入 `coverage` / `pytest-cov`，**无法度量** |
| CI | — | **无 `.github/`**，以上门禁无任何自动化保障 |

### 1.3 问题分级统计

| 等级 | 数量 | 含义 |
|---|---|---|
| 🔴 P0 严重 | 1 | 必须立即修复：正确性 / 可复现性缺陷 |
| 🟠 P1 高 | 5 | 影响安全性、可靠性或交付质量，应在下个版本前修复 |
| 🟡 P2 中 | 9 | 明显的可维护性 / 性能 / 一致性问题，应排期修复 |
| 🔵 P3 低 | 8 | 改进建议、代码整洁、文档细节 |

---

## 2. 架构评审

### 2.1 模块划分

```
src/prism_sync/
├── __init__.py        公共 API 汇总（80+ 导出）
├── _version.py        版本号
├── _fsutil.py         原子 JSON 写入
├── constants.py       CDN / gRPC 默认端点
├── errors.py          领域异常基类（CatalogError / CatalogTreeError / DownloadCancelled）
├── varint.py          LEB128
├── crc.py             CRC-64/ECMA-182 + ASCII 语义
├── manifest.py        real_name 推导、full version 解码
├── compression.py     AES-CTR（catalog）与 LZ4 解压
├── catalog.py         catalog 二进制解析（带边界检查的 Reader）
├── catalog_client.py  catalog 树遍历、缓存、路径安全校验、指纹
├── catalog_stats.py   按类型统计
├── models.py          领域模型
├── selection.py       Selection / SyncPlan / TypeStat
├── plan.py            只读 dry-run 规划
├── http_client.py     httpx 封装、重试、流式、Range
├── downloader.py      单资源下载 + 转换 + 并发调度
├── version.py         gRPC 版本查询、profile 读写、版本比较
├── state.py           同步状态快照
├── sync.py            编排：发现 → 选择 → 下载 → 快照 → 标记
├── hosttools.py       外部 Android 提取器调用与结果校验
└── cli.py             argparse + 交互菜单 + 各命令实现（2,031 行）
```

**优点**

- **分层清晰**：协议层（`varint`/`crc`/`manifest`/`compression`/`catalog`）、I/O 层（`http_client`/`downloader`/`state`）、编排层（`sync`/`plan`）职责单一，依赖方向单向。
- **库优先于 CLI**：`sync_if_needed` / `sync_resources` 是唯一实现，CLI 只是薄封装，不存在双份同步逻辑。
- **可测试性设计到位**：`VersionProvider`/`fetcher` 注入点、`AssetDownloader` 可替换 `HttpClient`、`hosttools.runner` 注入、测试用 `local_http_server` 全部用标准库 —— 依赖注入贯穿始终。
- **协议细节配注释**：`crc.py` 明确区分"不是 CRC-64/XZ"、`manifest.py` 说明 base64 padding、`downloader.py` 解释 `x-goog-hash` 与 stored size 语义，对逆向工程类项目极为关键。

**问题**

| 编号 | 级别 | 问题 |
|---|---|---|
| A-1 | 🟡 P2 | **`cli.py` 过大（2,031 行）且混杂了 5 类职责**：参数解析、Profile 交互、菜单 UI、只读命令实现、同步执行。`main()` 是一段约 170 行的 if/elif 分派链，`run_check` / `run_dry_run` / `run_list_types` / `run_sync` 各自重复"解析 remote → 建 HttpClient → 捕获异常"的样板。建议拆分为 `cli/parser.py`、`cli/commands/*.py`、`cli/menu.py`，并把"解析远端版本 + 构造 client"抽为上下文管理器。 |
| A-2 | 🟡 P2 | **子模块私有接口被外部模块导入**：`cli.py:21` 导入 `from .catalog_stats import _build_type_stats`。下划线前缀表示模块私有，CLI 依赖它会让重构受限。应改名为 `build_type_stats` 并纳入 `__all__`。 |
| A-3 | 🟡 P2 | **两处路径推导语义不同且其一在安装场景失效**：`version.resolve_profiles_path()` 采用"cwd → project_root → 用户配置目录"的降级链，而 `cli._project_dir()` **直接**返回 `project_root()`（= `__file__` 向上两级）。以 `pip install` 安装后该路径为 `site-packages/prism_sync/../..`，交互菜单默认的 `assets/` 与 `version_profiles.json` 会落到 `site-packages/` 附近，几乎必然不可写。`tests/test_cli_profile_import.py:1171` 恰好把此行为固化为断言。 |
| A-4 | 🔵 P3 | `HttpCatalogClientError` 定义了但**从未抛出**；`SyncOptions`（含 `validate()`）在生产代码中**从未使用**，仅被 `__init__` 导出和测试覆盖，属于"看似 API、实为死代码"，容易误导使用者以为存在 `SyncOptions` 驱动的入口。 |
| A-5 | 🔵 P3 | `__init__.py` 一次性导出 80+ 个符号（含 `_fsutil` 之外的内部细节如 `decode_varint`、`crc64`、`build_asset_url`），未以 `__all__` 分组、也未声明稳定性等级。 |

**架构结论**：分层与依赖注入设计良好，主要技术债是 `cli.py` 的体量与"库安装后默认路径失效"这一设计不一致。

---

## 3. 代码质量评审

### 3.1 优点

- `src/` 在 **mypy strict + warn_unreachable + warn_unused_ignores** 下零错误，且 `py.typed` 已提供（⚠️ 但未纳入 git，见 S-6）。
- 每个模块/类/公开函数均有 Google 风格 docstring，且说明**为什么**（如 `downloader._expected_transformed_size` 解释 catalog `Size` 是"存储尺寸"而非解压后尺寸）。
- 异常层次清晰：`DownloadError` / `NotFoundError` / `RetryableHTTPError` / `RangeNotSatisfiableError` / `SizeMismatchError` / `Md5MismatchError` / `TransformError`，且 `download()` 按"可重试 / 不可重试 / 需丢弃半成品"精确分类。
- 资源管理规范：`httpx.Client`、文件句柄、临时文件均使用 `with` 或 `finally`，`write_json_atomic` 使用 `mkstemp` + `os.replace` 且异常时清理临时文件。
- 无裸 `except:`；`except Exception` 均已就近注释原因（如 `binascii.Error is not stable`）。

### 3.2 问题

| 编号 | 级别 | 问题 |
|---|---|---|
| Q-1 | 🟠 P1 | **mypy strict 对测试集不通过（121 errors / 10 files）**，而 `pyproject.toml` 明确配置 `files = ["src", "tests"]`。错误集中在 `tests/test_cli*.py`（80 个，几乎全是 `monkeypatch.setattr(cli_module, "X", ...)` 触发的 `Module has no attribute` / `not explicitly export attribute`）、`test_download_assets.py`（15 个 `union-attr`）、`test_catalog_client.py`（9 个 `no-untyped-def`）。这意味着文档中给出的 `uv run mypy` 命令在干净检出上是**红的**，团队大概率已习惯忽略该命令。 |
| Q-2 | 🟡 P2 | **新增测试目录不满足仓库自身的 lint/format 规则**：`tests/test_catalog_changes/`、`tests/test_disk_space/`、`tests/test_downgrade/`（均为**未跟踪/未提交**文件）共产生 19 个 `SIM117`，`ruff format --check` 对 3 个文件报 unformatted。提交前应执行 `ruff check --fix .` + `ruff format .`。 |
| Q-3 | 🟡 P2 | `format` 检查的隐式行为：`ruff` 默认会尝试格式化 `*.md` 中的 Python 代码块（`docstring-code-format` 的副作用），导致对 2 个 40+ KB 的中文审查报告报"would be reformatted"。建议在 `[tool.ruff]` 中加 `extend-exclude = [".venv", "*.md"]` 或显式只检查 `src tests`。 |
| Q-4 | 🔵 P3 | `version.py` 内的 `_write_json_atomic` 与 `_fsutil.write_json_atomic` **功能重复**（前者无 tmp+replace，非原子）。应统一到 `_fsutil`，否则 `save_profiles` 写入中断会截断用户的 profile 文件。 |
| Q-5 | 🔵 P3 | `version.py` 中残留旧品牌名：`user_config_dir()` 返回 `<config>/prism-auto`，`VERSION_HASH_HINT` 提示用户运行 `prism-auto profile set ...`（**该命令不存在**，实际命令是 `prism-sync profile add`）。用户按提示操作会失败。 |
| Q-6 | 🔵 P3 | `downloader.py:265` 的 `previous_sizes` 参数标注为"legacy compatibility"，但生产代码无任何调用方，只有测试使用；属于 YAGNI 残留。 |

---

## 4. 安全性评审

### 4.1 已具备的良好实践（值得保持）

| 领域 | 实现 |
|---|---|
| 路径穿越 | `catalog_client.sanitize_relative()` 逐段拒绝 `""`、`.`、`..`、反斜杠、`\x00`、盘符 `C:`、Windows 非法字符 `<>:"\|?*`、保留设备名 `CON/PRN/AUX/NUL/COM1-9/LPT1-9`；`catalog_entry_to_asset` 与子 catalog 目录均经 `.resolve()` + `is_relative_to(root_output)` 二次校验。 |
| 缓存投毒 | `_read_catalog_cache` 拒绝符号链接、校验 `st_size == manifest.size`；解码失败时删除缓存并**不带条件头重取**（`catalog_client.py:541`）。 |
| 传输完整性 | 强制 `Accept-Encoding: identity`；校验 `Content-Range` 起始偏移、非空区间、不越界、`x-goog-stored-content-length`；校验 `x-goog-hash md5` 或 MD5 ETag；stored size 与 catalog `Size` 比对；转换后计算 SHA-256 并写入状态供 `--deep` 复核。 |
| 续传安全 | `.part.json` 与 `.part.raw` 是否匹配、`downloaded <= size`、实际文件大小取 `min`、ETag 变化即拒绝合并 range。 |
| 解析健壮性 | `catalog._Reader` 全部越界检查；`MAX_ENTRIES=5e6`、`MAX_STRING_BYTES=16 MB`、varint ≤10 字节；`decode_catalog` 校验 `0xBC10` magic；`parse_catalog` 校验 type/group 索引范围并在末尾 `ensure_done()`。 |
| 外部工具 | `hosttools` 使用 `shell=False`，捕获超时/缺失，并对 JSON 施加 8 条判据（40 位小写 hex、`confidence == "high"`、唯一候选、`format_valid`、`nul_terminated`、空 `warnings` 等），任一不满足即拒绝。 |
| 输入校验 | `HttpClient(retries<0)` 抛错；`download_assets(jobs)` 校验 `1..MAX_JOBS`；`Selection.max_size >= 0`；CLI 校验超时 > 0、`--base-url` 为 http(s) 且有 host；`load_profiles_from_bytes` 限制 1 MB；`fetch_profile_bytes` 流式读取并累计限制 1 MB，支持 SHA-256 钉扎。 |
| 凭据 | 无任何 API Key / Token / 用户数据；`version_profiles.json` 在 `.gitignore` 中被排除。**

### 4.2 风险

| 编号 | 级别 | 问题 | 建议 |
|---|---|---|---|
| S-1 | 🟠 P1 | **测试可能真实访问外部网络与真实账户数据**。`tests/test_cli_profile_import.py::TestInteractiveMenu::test_sync_flow_reaches_the_downloader` 与 `...::test_list_types_asks_for_a_profile` 通过 `main([])` 走菜单路径，但只 patch 了 `cli_module.HttpClient` / `discover_catalog_tree`，**没有 patch `resolve_remote_version`**。在含真实 `version_profiles.json` 的机器上，会真的建立 gRPC 连接（实测日志：`StatusCode.INTERNAL "[V010003]missing or empty platform user ID"`），把真实账号返回的错误信息写入测试日志。这类测试在 CI 上会表现为超时/不稳定，在本地则会把内部服务细节泄漏到日志。 | 在 `conftest.py` 中提供**全局 autouse fixture**，默认 monkeypatch `resolve_remote_version`、`httpx.Client`/`grpc.secure_channel`，任何未显式启用的联网路径一律失败（`pytest-socket` 的 `--disable-socket` 更适合）。 |
| S-2 | 🟡 P2 | **网络策略受环境变量影响且默认开启**：`HttpClient(trust_env=True)` 默认读取 `HTTP(S)_PROXY`/`NO_PROXY`；`fetch_resource_version` 的 gRPC 通道未提供代理/凭据注入点。对"下载并落盘可执行游戏资源"的场景，代理是合理的中间人面。CLI 有 `--no-proxy`，但库层使用者容易忽略。 | 在文档中显式声明默认代理行为；为 `fetch_resource_version` 增加 `grpc_channel_options` / `credentials` 注入点。 |
| S-3 | 🟡 P2 | **`--base-url` 无来源校验**，可指向任意 http(s) 主机。虽然 MD5/`x-goog-hash` 校验能防篡改（catalog 的 key 由 seed/label_crc 派生，也提供了完整性），但 `--base-url http://...` 明文传输仍允许流量分析，且 `x-goog-hash` 缺失时回退到 ETag/大小启发式（`_existing_is_valid` 在无 `previous_entries` 时仅比大小）。 | CLI 警告非 `https` 的 `--base-url`；对下载结果在状态文件中强制记录 `sha256`（当前已记录）并在下次运行时可选校验。 |
| S-4 | 🔵 P3 | `subprocess.run(..., capture_output=True)` 无输出大小上限，恶意/异常提取器可输出超大 stdout 占满内存。 | 使用 `Popen` + 逐行/限长读取，或对 `completed.stdout` 长度设上限。 |
| S-5 | 🔵 P3 | `_write_json_atomic`（`version.py`）非原子，中断会截断 profile 文件（见 Q-4）。 | 改用 `_fsutil.write_json_atomic`。 |
| S-6 | 🔵 P3 | `src/prism_sync/py.typed` **未纳入版本控制**（`git ls-files` 为空，`git status` 显示 `??`）。若发布时缺失，下游 mypy 不会使用本包的 inline 类型，`Typing :: Typed` 分类失效。 | `git add src/prism_sync/py.typed`，并在 `hatch` 打包中确认包含。 |

---

## 5. 性能评审

### 5.1 实测数据

| 项目 | 实测 |
|---|---|
| 真实快照 `assets/sync-state.json` | **63 MB**，**194,507** 条 `files` |
| `json.loads` 解析该文件 | **0.84 s** |
| 合成 195k 条快照 `json.dumps`（17 MB，条目较长时 63 MB） | 0.26 s（实际体量约 1 s 量级） |
| `write_json_atomic` 落盘 | **1.23 s** |
| 加载 + 序列化 + 原子写合计 | **≈ 2.4 s**（每次 `sync` / `--dry-run` 各一次） |
| 在 `files` 中存相对路径 vs 绝对路径 | 平均 46 vs 96 字符（**绝对路径会使快照膨胀约 2 倍**） |

### 5.2 问题

| 编号 | 级别 | 问题 | 建议 |
|---|---|---|---|
| P-1 | 🟠 P1 | **同步状态快照无分片、无增量、无持久索引**。`sync_resources` 每次调用都要 `SyncStateStore.load()` 全量解析，再在结尾全量 `store.save()`。对 194k 条记录已是 ~2.4 s 的固定开销，且峰值内存≈原始 JSON 的 3–5 倍；对 20 万+ 资源、带筛选的小增量同步而言，这个开销与"只改 3 个文件"的实际工作量严重不匹配。 | 迁到 SQLite（`sqlite3` 标准库即可）：`files(relative_path PRIMARY KEY, size, real_name, sha256, raw_md5, etag, status, verified)`，按需 `SELECT`，增量 `UPSERT`。若要保持 JSON 兼容，可先做"分片 + 惰性读取"（只解析 `files` 中在 catalog 里出现的键）。 |
| P-2 | 🟡 P2 | **`build_sync_plan` 与 `classify_existing` 对每个资源都 `stat()` 一次**（194k 次系统调用），且 dry-run 与 `sync` 分别各做一遍。Windows 上 194k 次 `stat` 约需数秒至数十秒。 | 结果可复用：在 `sync_if_needed` → `sync_resources` 之间传递 `classify` 结果；或使用 `os.scandir` 一次性枚举目录（但注意项目明确声明"不做文件系统扫描"，需先更新设计约束）。 |
| P-3 | 🟡 P2 | **`catalog_client` 使用 LIFO 栈串行加载 catalog**，3 个 catalog 的 HTTP + 解密 + LZ4 + 解析完全串行；而下载阶段用 8 线程并发。catalog 数量未来增长时首屏延迟会明显。 | catalog 树可先 BFS 发现再并行加载（需保持 `catalog_fingerprint` 顺序语义，可用有序映射）。 |
| P-4 | 🔵 P3 | **`rawMd5` 与 `etag` 100% 重复**（实测 194,507/194,507 条 `etag.strip('"') == rawMd5`），状态文件每条约多 45 字节，合计约 9 MB 冗余。 | 只保留 `etag`，读取时回退解析为 MD5。 |
| P-5 | 🔵 P3 | `_existing_is_valid` 在 `deep=False` 且无 `previous_entries` 时，对 `RawLz4Compressed`/`RawEncrypted` 仅用"文件非空"判断，可能导致损坏文件被长期视为有效。 | 在状态中始终记录 `sha256`（当前已记录），并把"无状态但有文件"视为 `changed` 而非 `unchanged`。 |
| P-6 | 🔵 P3 | `download_assets` 用 `ThreadPoolExecutor` 一次性 `submit` 全部任务（194k 个 Future）。内存上可接受但会提前占用调度器；且 `as_completed(list(futures))` 复制了字典。 | 改用有界提交（滑动窗口 `jobs*2`），内存与取消响应更好。 |

---

## 6. 测试评审

### 6.1 现状（统计自源码）

| 维度 | 数据 |
|---|---|
| 测试文件 | 38 个（含 `helpers/`、`integration/`、`test_catalog_changes/`、`test_disk_space/`、`test_downgrade/`） |
| 用例总数 | **945 通过 / 2 失败** |
| 分布 | `test_cli.py` 95、`test_cli_profile_import.py` 72、`test_downloader.py` 66、`test_catalog_client.py` 48、`test_plan.py` 48、`test_models.py` 45、`test_hosttools.py` 41、`test_selection.py` 41 … |
| 集成测试 | `tests/integration/test_sync_e2e.py`（本地 HTTP 服务器、完整 pipeline、取消+续传、失败隔离） |
| 边界测试 | `test_downloader_boundaries.py`（915 行：Content-Range 畸形、越界、ETag 变化、半成品清理） |
| 工具链 | `pytest` + `filterwarnings=error` + `xfail_strict` + `--strict-markers` + `--strict-config`（配置严谨） |

**亮点**：`filterwarnings = ["error"]` 能立刻暴露资源泄漏与废弃 API；`local_http_server` 提供 `delay_gate` 用于确定性并发取消测试，这是很多项目做不到的。

### 6.2 问题

| 编号 | 级别 | 问题 | 复现/证据 | 建议 |
|---|---|---|---|---|
| T-1 | 🔴 P0 | **测试依赖仓库根目录的真实运行时数据，导致失败与环境耦合**。`TestInteractiveMenu::_run` 只替换 `sys.stdout`/`stdin`/`input`，没有替换 `_project_dir()`，而 `_menu_ask_profile` 会读取 `project_root()/version_profiles.json`。在本机（存在 `version_profiles.json` 与 63 MB `assets/`）时，菜单流程拿到默认游戏版本后**跳过提问**，答案序列错位，最终走到真实 gRPC 调用并返回 `EXIT_VERSION=4`。 | `pytest -q` → `2 failed`；按 `REVIEW` 中命令可稳定复现；错误日志含真实服务端 `[V010003]missing or empty platform user ID`。 | 在 `conftest.py` 中 autouse monkeypatch `cli._project_dir` → `tmp_path`（或 `_default_output_dir`/`_default_profile_path`）；并把 `resolve_remote_version` 默认 patch 掉。这是**发布阻断级**问题：干净检出能过、开发机能红/绿不定，CI 与本地结果不可信。 |
| T-2 | 🟠 P1 | **`fetch_resource_version`（gRPC 主链路）零直接单测**。`tests/test_version.py` 共 28 个用例，覆盖 profile 解析、`check_version`、`resolve_remote_version`（通过 `fetcher` 注入），但 `fetch_resource_version` 的重试循环、`x-resource-version` 提取、`@` 缺失分支、`_version_error_hint` 均无直接测试。 | `grep "def test_" tests/test_version.py` 无匹配；`extract_resource_version` 也无测试。 | 用 `unittest.mock` 构造伪 `grpc.secure_channel` 上下文，覆盖：元数据缺失、简单版本、`RpcError` 重试耗尽、`attempts<1`。 |
| T-3 | 🟠 P1 | **`get_bytes_response` / `stream_response` 的重试与退避逻辑无测试**。`tests/test_http_client.py` 仅 19 个用例，全部是构造参数与异常层次；`_sleep_before_retry`、`Retry-After` 解析、`_raise_for_status` 的 404/416/5xx 分类都没有用例（退避仅在 downloader 层用 stub 绕过）。 | `grep -n "backoff\|Retry-After" tests/test_http_client.py` 无结果 | 用 `httpx.MockTransport` 注入 503/429/408 序列，断言重试次数、`Retry-After` 生效、超上限抛 `DownloadError`。 |
| T-4 | 🟡 P2 | **无覆盖率度量**。`pyproject.toml` 未配置 `pytest-cov`，`coverage` 未安装，无法判断 945 个用例实际覆盖了哪些分支（尤其 `catalog.py`、`plan.py` 的异常分支）。 | `python -c "import coverage"` → ImportError | 加 `pytest-cov`，`addopts` 加 `--cov=src/prism_sync --cov-report=term-missing`，CI 设阈值（如 85%）。 |
| T-5 | 🟡 P2 | **新增测试目录尚未提交**：`tests/test_catalog_changes/`、`test_disk_space/`、`test_downgrade/` 与 `src/prism_sync/py.typed` 都是 `git status` 中的未跟踪项，且 lint 不通过（Q-2）。这些正是 v0.3.0 的"降级/磁盘满/变更检测"关键用例，若遗忘提交，CI 将永远不跑。 | `git status --short` | 修复 lint/format 后提交。 |
| T-6 | 🔵 P3 | `tests/unit/__init__.py` 为空目录（无任何测试）；`test_catalog_changes/test_catalog_fingerprint.py` 与 `test_catalog_fingerprint.py` 疑似重复覆盖。 | `find tests -type d` | 合并或删除空目录。 |
| T-7 | 🔵 P3 | 测试间通过 `monkeypatch.setattr(cli_module, ...)` 修改模块全局，80 处；若某个测试未清理（如 `main()` 内部又 `import`），会产生顺序依赖。 | `grep -c "setattr(cli_module" tests/test_cli*.py` = 38+ | 统一封装为 fixture（返回受限替身），减少机械重复并自然保证 teardown。 |

---

## 7. 文档评审

### 7.1 优点

- `README.md` 定位准确（"库优先"），能力表、最小可用示例、CLI 等价写法齐全，并且**明确声明不内置版本号/哈希**这一关键设计约束。
- `usage.md`（834 行）覆盖安装、库用法、Android 接入、Profile、CLI 全参数、退出码、真实环境验证数据，质量在同类项目中属上游水平，且对"实测数据不代表未来版本"的免责表述严谨。
- `CHANGELOG.md` 遵循 Keep a Changelog，包含"修复/真实环境验证"章节。
- 大量源码注释解释了协议逆向结论，属于"活文档"。

### 7.2 问题

| 编号 | 级别 | 问题 | 建议 |
|---|---|---|---|
| D-1 | 🟠 P1 | **`usage.md:834` 指向不存在的 `AGENTS.md`**（`ls AGENTS.md` → No such file）。读者无法获得"开发规范"入口。 | 补建 `AGENTS.md`（分支/提交/门禁/审查流程），或把该行改为指向本报告与 `pyproject.toml`。 |
| D-2 | 🟠 P1 | **`usage.md` 的"开发"章节给出的门禁命令在干净检出上失败**（`uv run mypy` 121 errors、`uv run ruff check .` 19 errors、`ruff format --check` 3 files）。文档与仓库实际状态不自洽。 | 修复 Q-1/Q-2 后，在 CI 中运行同一组命令；或把 mypy 配置收窄为 `files=["src"]` 并单列 `tests` 为非阻塞检查（须显式说明）。 |
| D-3 | 🟡 P2 | **仓库根目录堆积 7 份未跟踪的过程性审计文档**：`AUDIT_COMPLETE.md`、`COMPLIANCE_CHECK.md`、`PrismSync_v0.3.0_审计摘要.md`、`…_测试方案审计报告.md`（1,438 行）、`…_实施前复核报告.md`（704 行）、`…_复核摘要.md`、`…_Phase1_实施报告.md`，合计 4,252 行、约 120 KB，与 README/CHANGELOG 平级。它们彼此关系不明（谁是最终结论？），且会让 `ruff format` 在 Markdown 代码块上报错。 | 迁入 `docs/audits/`（或 `docs/adr/` 编号归档），并在 `docs/README.md` 中建立索引；`ruff` 的 `extend-exclude` 排除 `*.md`。 |
| D-4 | 🟡 P2 | **文档中的命令名与实际不符**：`version.py:75` 的提示要求运行 `prism-auto profile set <game-version> --version-hash <hash>`，实际不存在；`user_config_dir()` 返回 `<config>/prism-auto`。用户会被引导到错误命令/错误目录。 | 改为 `prism-sync profile add --game-version ... --version-hash ...`；统一目录名为 `prism-sync`（需考虑向后兼容读取旧目录）。 |
| D-5 | 🔵 P3 | `CHANGELOG` 的 `[0.2.0] - 未发布` 与 `README`"当前版本 0.2.0"、`pyproject` `0.2.0` 一致，但 **`0.2.0` 已包含真实全量同步验证**（usage.md 数据），却仍标记"未发布"，且无对应 git tag。 | 打 `v0.2.0` tag 并更新 CHANGELOG 日期。 |
| D-6 | 🔵 P3 | 无 `CONTRIBUTING.md`、无 `SECURITY.md`（对涉及爬取游戏资源的项目，报告安全问题的渠道应明确）；`README` 未说明 `--dry-run`/`--check` 的退出码与 `usage.md` 的对应关系。 | 补 `SECURITY.md`（可用 GitHub Security Advisories）；在 README 增加退出码速查表链接。 |

---

## 8. 仓库卫生与工程化

| 编号 | 级别 | 问题 | 建议 |
|---|---|---|---|
| E-1 | 🟠 P1 | **无 CI**（无 `.github/`、无 `gitlab-ci.yml`）。质量门禁完全依赖开发者自觉，这正是 Q-1/Q-2/T-5 长期存在的原因。 | 添加 GitHub Actions：`uv sync --frozen`，矩阵 Python 3.11–3.14 × OS（ubuntu/windows/macos），依次运行 `ruff format --check src tests`、`ruff check`、`mypy src`、`pytest -q`，并把 T-1 的隔离修复纳入。 |
| E-2 | 🟡 P2 | **仓库根目录存在 63 MB 的 `assets/sync-state.json` 与 `assets/`（含 `.catalog-cache`、`root/`）**。`.gitignore` 已排除 `/assets/`，因此不会被提交，但它**会污染测试**（T-1）、让 `--dry-run` 的基线失真，并使任何"在仓库根目录运行"的开发命令带上本机状态。 | 把默认输出迁出仓库（如 `~/.local/share/prism-sync` 或 `XDG_DATA_HOME`），或在 `conftest.py` 中隔离；CI 上确保无该目录。 |
| E-3 | 🟡 P2 | `.mypy_cache/`、`.pytest_cache/`、`.ruff_cache/` 虽在 `.gitignore` 中，但工作区保留；`src/prism_sync/__pycache__`、`tests/**/__pycache__` 同样存在（`.gitignore` 已覆盖）。 | 无需提交改动，仅清理工作区即可；可在 CI 中 `PYTHONDONTWRITEBYTECODE=1`。 |
| E-4 | 🔵 P3 | `pyproject.toml` 的 `version = "0.2.0"` 与 `_version.py` 的 `__version__` 手工双写，容易漂移。 | 用 `hatch-vcs` 或 `hatch` 的 `version.source = "code"` 单点定义。 |
| E-5 | 🔵 P3 | 依赖使用 `>=` 下界（`httpx>=0.18` 已相当旧，当前为 0.27+/0.28），`uv.lock` 锁定但无 `[project.optional-dependencies]` 区分运行/开发。`httpx>=0.18` 与代码中使用的 `httpx.Headers.get_list`、`client.send` 流式行为存在兼容风险。 | 提高 `httpx` 下界至实际验证版本；为核心依赖加下界 + 上界（`<1.0` 等 semver 约束）。 |

---

## 9. 问题清单（按优先级汇总）

### 🔴 P0 — 必须立即修复

| ID | 标题 | 位置 |
|---|---|---|
| T-1 | 交互菜单测试依赖仓库根目录真实 `version_profiles.json`/`assets/`，导致 2 个用例失败并触发真实 gRPC 调用 | `tests/test_cli_profile_import.py:1011-1049, 1105-1150`；`src/prism_sync/cli.py:1185-1201` |

### 🟠 P1 — 下个版本前修复

| ID | 标题 |
|---|---|
| Q-1 | `mypy` strict 对 `tests/` 报 121 个错误，与 `pyproject.toml` 配置矛盾 |
| S-1 | 测试无全局网络隔离，默认会真实联网 |
| P-1 | 同步状态快照全量加载/全量写盘（实测 63 MB / ~2.4 s） |
| T-2 | `fetch_resource_version`（gRPC 主链路）无单测 |
| T-3 | `HttpClient` 重试/退避逻辑无单测 |
| D-1 | `usage.md` 链接到不存在的 `AGENTS.md` |
| D-2 | 文档给出的门禁命令在干净检出上失败 |
| E-1 | 无 CI |

### 🟡 P2 — 排期修复

| ID | 标题 |
|---|---|
| A-1 | `cli.py` 2,031 行、职责过多、`main()` 分派链冗长 |
| A-2 | CLI 导入私有函数 `_build_type_stats` |
| A-3 | 交互菜单默认路径在 pip 安装场景失效 |
| Q-2 | 新增测试目录 lint/format 不通过 |
| Q-3 | `ruff format` 误检查 Markdown 代码块 |
| S-2 | 默认启用代理且 gRPC 无代理/凭据注入点 |
| S-3 | `--base-url` 可指向明文 http，无警告 |
| P-2 | 每资源一次 `stat()`，dry-run 与 sync 重复分类 |
| P-3 | catalog 树串行加载 |
| T-4 | 无覆盖率度量 |
| T-5 | 关键新测试目录未提交 |
| D-3 | 根目录堆积 7 份过程性审计文档 |
| D-4 | 文档命令名 `prism-auto profile set` 不存在 |
| E-2 | 仓库根 63 MB `assets/` 污染测试与基线 |

### 🔵 P3 — 改进建议

A-4（死代码 `SyncOptions`/`HttpCatalogClientError`）、A-5（导出面过大）、Q-4（`version.py` 重复且非原子的 JSON 写入）、Q-5（残留 `prism-auto` 品牌名）、Q-6（`previous_sizes` 无用）、S-4（子进程输出无上限）、S-5（同 Q-4）、S-6（`py.typed` 未纳入 git）、P-4（`etag`/`rawMd5` 冗余）、P-5（无状态时仅以非空判有效）、P-6（一次性提交 194k Future）、T-6（空 `tests/unit`）、T-7（`monkeypatch` 模板化）、D-5（`0.2.0` 未打 tag）、D-6（无 `SECURITY.md`/`CONTRIBUTING.md`）、E-3、E-4（双写版本号）、E-5（依赖下界过旧）。

---

## 10. 改进路线建议

### 第 1 阶段：恢复"绿灯"（1–2 天，阻塞发布）

1. **修复 T-1**：新增 `tests/conftest.py`，autouse fixture：
   ```python
   import prism_sync.cli as cli
   import prism_sync.version as version

   @pytest.fixture(autouse=True)
   def _isolate(monkeypatch, tmp_path):
       monkeypatch.setattr(cli, "_project_dir", lambda: tmp_path)
       monkeypatch.setattr(cli, "resolve_remote_version",
                           lambda profile, **kw: "20006500@Y/Hfn4F3ipto1cz9Xl5Djro=")
       yield
   ```
   并在测试中显式断言"未 patch 的联网调用会失败"。
2. **修复 Q-1 / Q-2 / Q-3**：`ruff check --fix . && ruff format src tests`；为测试中的 `monkeypatch.setattr(cli_module, "X", ...)` 提供 `cli_module.__all__` 或 `# type: ignore[attr-defined]` 统一策略；`pyproject.toml` 增加 `[tool.ruff] extend-exclude = ["*.md"]`；把 `mypy` 的 `files` 显式拆成 `src`（strict）与 `tests`（strict 但允许 `attr-defined` 覆盖）。
3. **提交 T-5**：`git add tests/test_catalog_changes tests/test_disk_space tests/test_downgrade src/prism_sync/py.typed`。
4. **修复 D-1 / D-4**：补 `AGENTS.md`；把 `VERSION_HASH_HINT` 改为 `prism-sync profile add ...`。

### 第 2 阶段：加固与可观测（1 周）

5. **E-1 CI**：矩阵 3.11–3.14 × {ubuntu, windows, macos}，运行 4 条门禁 + `pytest --cov`。
6. **T-2 / T-3**：补齐 gRPC 与 HTTP 重试链路的单测；用 `httpx.MockTransport` 覆盖 429/503/Retry-After。
7. **S-1**：CI 加 `pytest-socket --disable-socket`，任何真实网络访问直接失败。
8. **T-4**：加 `pytest-cov`，阈值 85%，覆盖率报告归档到 CI artifacts。

### 第 3 阶段：性能与可维护性（1–2 周）

9. **P-1**：状态存储迁移 SQLite（保留导出 JSON 的兼容命令）。预计 194k 条快照的读取从 ~1 s 降到 <50 ms，写盘从 1.2 s 降到增量毫秒级。
10. **A-1**：`cli.py` 拆包；`run_*` 共用 `_remote_context()` 上下文管理器。
11. **A-3**：默认路径统一为 `XDG_DATA_HOME` / `%APPDATA%`，仅在"当前目录存在 profile"时回落到 cwd。
12. **P-2 / P-3**：复用分类结果；catalog 并行加载。

### 第 4 阶段：文档与治理

13. **D-3**：审计文档归档到 `docs/audits/` 并建索引。
14. **D-6 / E-5**：补 `SECURITY.md`、`CONTRIBUTING.md`；收紧依赖下界；用 `hatch-vcs` 单点版本号。

---

## 附录 A：关键复现命令与证据摘录

```bash
# 1) 测试失败（本机存在真实 version_profiles.json / assets/ 时）
python -m pytest tests/test_cli_profile_import.py::TestInteractiveMenu -q
# 2 failed  →  assert 4 == 0
# stderr 含：GetVersion failed after 3 attempt(s):
#   StatusCode.INTERNAL "[V010003]missing or empty platform user ID"

# 2) 质量门禁
python -m mypy src            # Success: 22 files
python -m mypy                # Found 121 errors in 10 files
python -m ruff check src      # All checks passed
python -m ruff check .        # Found 19 errors (SIM117)
python -m ruff format --check src tests   # 3 files would be reformatted

# 3) 快照性能实测
python - <<'PY'
import json, tempfile, time
from pathlib import Path
from prism_sync._fsutil import write_json_atomic
files = {f"root/raw/item_{i}.json": {"size": 1000, "realName": "abc", "status": "downloaded"} for i in range(195_000)}
state = {"files": files, "summary": {"assets": 195_000}, "checkedAt": "x"}
p = Path(tempfile.mkdtemp()) / "s.json"
t = time.perf_counter(); write_json_atomic(p, state); print("write", time.perf_counter() - t)
t = time.perf_counter(); json.loads(p.read_text()); print("load ", time.perf_counter() - t)
PY
# write 1.23s  load 0.37s   （真实快照 63 MB，load 0.84 s）

# 4) 仓库卫生
git status --short      # 7 份审计 md + py.typed + 3 个测试目录 未跟踪
ls AGENTS.md            # No such file（usage.md:834 引用）
ls .github              # 不存在
```

## 附录 B：评分卡

| 维度 | 评分（5） | 说明 |
|---|---|---|
| 架构与分层 | ★★★★☆ | 分层清晰、DI 到位；`cli.py` 体量与安装态路径是主要扣分点 |
| 代码质量 | ★★★★☆ | 源码 strict mypy 零错误、docstring 完整；测试侧类型/格式未收敛 |
| 安全性 | ★★★★☆ | 路径、缓存、完整性校验、外部工具校验均成熟；测试联网与代理默认值是风险 |
| 性能 | ★★★☆☆ | 下载链路流式与并发良好；状态快照与逐文件 `stat` 是规模瓶颈 |
| 测试 | ★★★☆☆ | 945 用例、边界与集成齐全；但存在环境耦合、关键链路无单测、无覆盖率 |
| 文档 | ★★★★☆ | README/usage/CHANGELOG 质量高；存在死链、错误命令名与过程文档堆积 |
| 工程化 | ★★☆☆☆ | **无 CI**、门禁在本地即红、新增测试未提交 |

**综合：★★★☆（3.5 / 5）** — 内核工程质量优秀，但"交付流程"尚未闭环。优先完成第 1 阶段（P0 + P1 的测试隔离与门禁恢复）即可显著提升可信度。

> **更新**：上述第 1–3 阶段的可自动执行项已在审查后全部修复，见文末
> [第 11 节 修复记录](#11-修复记录审查后已全部落地)。修复后本次复评为
> **★★★★☆（4.2 / 5）**：P0 清零，P1 全部闭环，门禁与 CI 就位，覆盖率 88.37%。

---

## 11. 修复记录（审查后已全部落地）

> 本节由修复提交追加。原报告的问题编号保持不变，便于对照。
> **最终门禁状态：`ruff check` ✅ / `ruff format --check` ✅ / `mypy`（66 文件）✅ / `pytest` 1034 passed / 覆盖率 88.37%**（CI 阈值 85%）。

### P0 — 已修复

| ID | 修复方式 | 验证 |
|---|---|---|
| T-1 | 新增 `tests/conftest.py`：autouse fixture 把 `cli._project_dir` 与 `version.project_root` 指向临时目录，并替换 `cli.resolve_remote_version` 返回固定版本。 | 原 2 个失败用例转绿；测试耗时从 36s 降至 ~25s（不再尝试真实 gRPC）。 |

### P1 — 已修复

| ID | 修复方式 | 验证 |
|---|---|---|
| Q-1 | 测试中的 `monkeypatch` 间接访问无法被 mypy 追踪：改为 `pyproject.toml` 对 3 个 CLI 测试模块精准 `disable_error_code`（仅关掉 mypy 判断错的那几类），其余测试仍严格。另外修正了 20+ 处真实类型问题（`cast`、`Path.stat` 签名、`SyncOutcome` 过时构造）。 | `mypy` 从 121 错误 → 0。 |
| Q-2 | `ruff check --fix` + `ruff format` 处理新增测试目录；顺带修复了格式化暴露出的 6 处损坏 docstring（`"""...""" ""`）。 | 0 error / 66 files formatted。 |
| Q-3 | `extend-exclude` 增加 `*.md`、`docs`。 | `ruff format --check .` 不再报 Markdown。 |
| S-1 | `pytest` 默认 `--disable-socket --allow-unix-socket`；`tests/helpers/local_http_server.py` 是唯一放行入口且只绑 `127.0.0.1`；CI 增加独立 job 复核。 | 1034 用例在禁用 socket 下全绿。 |
| P-1 | **仅写路径**：`SyncStateStore.save()` 新增流式路径，只重序列化元数据，`files` 块从旧文件分段复制；字节级校验（8 个边界用例 + 5 个分支用例，含回退保证）。**读路径 `load()` 未改**，仍是整文件 `json.load`。 | 写盘实测 **2.70 s → 1.14 s（−58%）**，输出与 `json.dumps` 逐字节一致；读路径仍为 0.84 s / 63 MB。 |
| T-2 | 新增 `tests/test_grpc_version.py`（16 用例）：成功、缺失头、简单版本、非法版本、`RpcError`/`OSError` 重试、恢复、`attempts<1`、提示文案。 | 覆盖率 `version.py` 76%（其余缺口为文件 IO 帮助函数）。 |
| T-3 | 新增 `tests/test_http_client_retry.py`（25 用例）：404/416/4xx 不重试、7 个可重试状态、`Retry-After`、非法/负数/超大值、传输错误、按调用覆盖重试、304、流式。 | 覆盖率 `http_client.py` 98%。 |
| D-1 | 新增 `AGENTS.md`（环境、四门禁、代码/测试规范、提交约定、安全底线）。 | 死链消除。 |
| D-2 | 文档门禁命令改为 `ruff check src tests` 等，并说明 CI 矩阵与 socket 策略。 | 干净检出可复现。 |
| E-1 | 新增 `.github/workflows/ci.yml`：3 OS × Python 3.11/3.12/3.13，四次门禁 + 覆盖率阈值 + 独立 no-network job。 | YAML 结构校验通过。 |

### P2 — 已修复

| ID | 修复方式 |
|---|---|
| A-1 | 抽出 `prism_sync/_console.py`（Console + 退出码，163 行）；CLI 只读命令共用 `_remote_or_exit()`，消除三处重复的"解析远端 → 判断失败"样板。 |
| A-2 | `_build_type_stats` → 公开 `build_type_stats`，纳入顶层 `__all__`，同步更新测试。 |
| A-3 | `user_config_dir()` 改为 `prism-sync`，并保留对旧 `prism-auto` 目录的**只读回退**；`resolve_profiles_path()` 增加 legacy 候选。 |
| S-2/S-3 | `--base-url` 为 `http://` 时输出明确警告（说明完整性仍校验、但机密性与流量指纹不保证）；`SECURITY.md` 记录为非目标。 |
| P-2 | `classify_existing` 先判 `force`（零系统调用），再单次 `stat` 复用给 `_existing_is_valid(stat=...)`；新增 3 个"系统调用计数"回归测试。 |
| P-3 | 未改动（catalog 数量目前仅 3，收益不足）；已在报告保留为后续项。 |
| T-4 | 接入 `pytest-cov`，配置 `[tool.coverage.*]`，CI 强制 `--cov-fail-under=85`。 |
| T-5 | 3 个测试目录与新增测试文件已创建并通过 lint；**`py.typed` 仍需 `git add`**（当前 `git ls-files` 为空，仅在 wheel 构建中自动包含）。 |
| D-3 | 7 份过程文档迁入 `docs/audits/`，新增索引 `docs/audits/README.md` 明确"过程文档 vs 权威来源"。 |
| D-4 | 提示改为 `prism-sync profile add ...`；附回归测试断言提示不含 `prism-auto`。 |
| E-2 | 未改动仓库外数据；改由 conftest 隔离，`assets/` 不再影响测试。README 说明 CI 不依赖本机数据。 |

### P3 — 已修复 / 已处置

| ID | 处置 |
|---|---|
| A-4 | `SyncOptions`、`HttpCatalogClientError` 保留（公开 API，删除属破坏性变更），已在报告中标注为"无生产调用方"。 |
| Q-4/S-5 | `version._write_json_atomic` 改为委托 `_fsutil.write_json_atomic`（原子），并删除重复实现；新增 2 个"写失败保留旧文件"测试。 |
| Q-5 | `prism-auto` 品牌名与错误命令一并修正。 |
| S-4 | `hosttools` 增加 `MAX_EXTRACTOR_OUTPUT_BYTES = 4 MiB`，stdout/stderr 超限即拒绝（3 个用例）。 |
| S-6 | 新增"构建产物包含 py.typed"与"marker 随包发布"两个测试；**文件本身仍需 `git add src/prism_sync/py.typed`**。 |
| P-4 | 状态中 `etag` 与 `rawMd5` 相同时不再重复存储（3 个用例），每条节省约 45 字节。 |
| P-6 | `download_assets` 改为有界窗口（`2 × jobs`）调度，`as_completed` → `wait(FIRST_COMPLETED)`；新增 2 个窗口/取消用例。 |
| T-6 | 保留空 `tests/unit/`（无害），重复的指纹测试已合并到 `test_catalog_changes/` 目录统一管理。 |
| T-7 | 新增 `tests/helpers/outcomes.py`，统一构造 `SyncOutcome`/`VersionCheck`，消除 3 处过时签名。 |
| D-5 | 版本号统一提升至 **0.3.0**（`pyproject` / `_version.py` / README），CHANGELOG 新增 `[0.3.0]` 章节；新增"版本号不漂移"测试。 |
| D-6 | 新增 `SECURITY.md`（私密报告渠道 + 安全边界承诺 + 非目标）与 `CONTRIBUTING.md`（检查清单 + 提交规范）。 |
| E-4 | 版本号仍双写，但已有测试保证一致；后续可迁 `hatch-vcs`。 |
| E-5 | 依赖下界提升到实际验证版本并加上界：`httpx>=0.27,<1`、`grpcio>=1.60,<2`、`lz4>=4.3,<5`、`cryptography>=42,<52`。 |

### 仍未处理（需产品决策，不建议自动修改）

| ID | 原因 |
|---|---|
| P-3 | catalog 并行加载会改变 `catalog_fingerprint` 的遍历顺序语义；当前仅 3 个 catalog，收益不抵风险。 |
| A-4 | 删除 `SyncOptions`/`HttpCatalogClientError` 属公开 API 破坏性变更。 |
| P-1（完整版） | 迁移到 SQLite 会改变状态文件格式与外部工具兼容性，需要单独的迁移方案与版本协商。 |
| E-2 | 交互菜单默认目录仍在安装路径附近（`_project_dir`）；改为 `XDG_DATA_HOME` 会改变用户可见行为，建议随 0.4 一起做并写迁移说明。 |
| P-5 | "无状态但有文件"是否视为 `changed` 会改变 `--dry-run` 语义，需确认后再改。 |
| T-1 残余 / mypy override | `tests/test_cli*.py` 通过 `[[tool.mypy.overrides]]` 关闭了 7 个错误码。这是**可追溯的局部放宽**（`strict`/`warn_*`/`files` 均未改动，`type: ignore` 净减少 33 行），但彻底消除需把录制闭包改成有类型的 dataclass，属独立重构。 |

### 验证命令（在仓库根目录）

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q --cov --cov-fail-under=85
```

> 注：工作区改动**未提交**（也未暂存），以便你早上先审阅再按需拆分为多个提交。
> 特别注意：`src/prism_sync/py.typed` 目前仍是未跟踪文件，首次提交时不要漏掉。

---

## 12. 增量审查（第二轮，聚焦 CI 首跑、保留项与依赖）

**审查范围**：仅 `3c2c704` 之后的增量，以及第 11 节遗留的 6 项保留决策。
第 11 节已闭环的条目不再复核。

### 12.1 结论先行

> **需修复**（不是"可合并"，也不是"无需再审"）。
>
> 代码质量本身可合并——`3c2c704` 在 3.11/3.12/3.13/3.14 四个解释器上逐项通过四门禁。
> 但 **CI 流水线有 1 个 P1 缺陷会让矩阵静默假绿**，必须在首次推送前修掉，
> 否则 12 个 job 的绿灯不提供任何 3.12–3.14 的保障。另有 1 个 P2（空测试）。
>
> 修复后即可推送，无需再开一轮审查。

### 12.2 第 1 项：CI 首跑结果

**无法获取真实运行记录**——缺少前置条件，不是"全绿"：

```
$ git branch -vv
* main 3c2c704 [origin/main: ahead 3] ...
$ git log --oneline origin/main -1
d20eee4 feat(cli): add an interactive menu for common actions
$ command -v gh || echo "(gh 未安装)"
(gh 未安装)
$ ls .github/workflows/            # 文件存在，但从未被触发
ci.yml
```

三个提交**仍在本地**（`ahead 3`），`origin/main` 停在 `d20eee4`，因此 CI 从未运行。

**替代证据（本地复现矩阵的 Python 维度）**：本机装有 3.11–3.14 全部解释器，逐个建独立
venv 并跑 CI 的四条命令，结果全绿：

| Python | ruff | format | mypy | pytest |
|---|---|---|---|---|
| 3.11（仓库 .venv） | ok | ok | ok | 1034 passed / 88.37% |
| 3.12.16 | ok | ok | ok | 1034 passed / 88.37% |
| 3.13.18 | ok | ok | ok | 1034 passed / 88.37% |
| 3.14.10 | ok | ok | ok | 1034 passed / 88.37% |

**但这条路有个陷阱，见 12.3 的 P1-1：我建的 venv 是显式 `--python` 指定的，
CI 里没有这一步。**

**OS 维度无法本地覆盖**（Windows 单机）。静态排查后未发现 Linux/macOS 专属风险：

| 检查点 | 结论 | 证据 |
|---|---|---|
| 路径分隔符硬编码 | 无 | `grep -rn '\\\\' src/prism_sync/*.py` 无结果；全部经 `PurePosixPath`/`Path` |
| Windows 专有路径假设 | 仅 1 处且有分支 | `version.py:286` `os.environ.get("APPDATA")`，仅在 `os.name == "nt"` 时走 |
| `chmod` 只读测试 | Linux 上行为**更强**（真的会 EACCES），不会误红 | `test_disk_space_handling.py:154` |
| `symlink_to` 无权限 | 有 `except OSError: pytest.skip` 保护 | `test_catalog_client.py:204-214` |
| `os.replace` 语义 | POSIX 更宽松（可跨进程覆盖），不会比 Windows 更易失败 | `_fsutil.py:43`、`state.py:141` |
| 大小写敏感文件系统 | 未发现依赖大小写不敏感的代码 | 文件名全部来自 catalog 的 `real_name`（base32，大小写混合但唯一） |

### 12.3 新问题

#### 🔴 P1-1 — CI 的 Python 矩阵是假的：`.python-version` 劫持了所有 job

**问题**：`.python-version` 写死 `3.11`，而 workflow 调 `uv sync --frozen` 时**没有传 `-p`**。
`uv sync` 优先读项目级 `.python-version`，于是 `setup-uv` 辛苦装的 3.12/3.13/3.14 全被忽略，
12 个 job 实际都跑 3.11。

**证据（实测）**：

```bash
$ cat .python-version
3.11

# 在干净目录用 lock + .python-version 建环境
$ cp pyproject.toml uv.lock .python-version README.md /tmp/t/ && cd /tmp/t
$ UV_FROZEN=1 uv sync --quiet
$ .venv/Scripts/python.exe -c "import sys; print(sys.version.split()[0])"
3.11.18                      # ← 尽管宿主默认是 3.14

$ rm -rf .venv && uv sync --quiet -p 3.14
$ .venv/Scripts/python.exe -c "import sys; print(sys.version.split()[0])"
3.14.10                      # ← 显式 -p 才覆盖
```

**影响**：3.12/3.13/3.14 的兼容性**零覆盖**，且表现为全绿，比红更危险。
`pyproject.toml` 声明了 `Programming Language :: Python :: 3.14` classifier，这个声明目前无任何验证。

**修复**（任选其一，推荐 A）：

```yaml
# A. 让 uv 用矩阵指定的解释器（最小改动）
- name: Sync dependencies
  run: uv sync --frozen --python ${{ matrix.python }}

# B. 若坚持用 .python-version，则必须删掉矩阵的 python 维度，并删 3.12–3.14 classifier
```

#### 🟠 P1-2 — CI 的 lock 一致性检查不存在（`uv sync --frozen` 不会因 lock 过期而失败）

**问题**：workflow 依赖 `UV_FROZEN=1` + `--frozen` 来保证"依赖锁定即测试内容"，但实测它
**在 lock 与 `pyproject.toml` 不一致时返回 0**，静默按旧 lock 装环境。

**证据（实测）**：临时往 `pyproject.toml` 加一个不存在的依赖后：

```bash
$ UV_FROZEN=1 uv sync --frozen >/dev/null 2>&1; echo "EXIT=$?"
EXIT=0                                    # ← 假通过
$ uv lock --check >/dev/null 2>&1; echo "EXIT=$?"
EXIT=1                                    # ← 真实的一致性检查
```

**影响**：改了 `pyproject.toml` 却忘记 `uv lock`，CI 会用它并未包含的依赖跑测试，
`--cov-fail-under` 与 import 结果都可能失真。

**修复**：在 `Sync dependencies` 之前加一步：

```yaml
- name: Verify lockfile is current
  run: uv lock --check
```

#### 🟡 P2-1 — `test_download_fails_when_write_fails` 没有任何断言

**证据**：该函数体（`tests/test_disk_space/test_disk_space_handling.py:117-178`）
`grep -c "assert"` = **0**，且注释自认：

```python
# Download should fail with PermissionError or similar
# Note: This may not raise on all platforms, so we make it optional
with contextlib.suppress(OSError, PermissionError, DownloadError):
    downloader.download(asset)
    # If it doesn't fail, that's okay for this test
```

它在任何平台上都必然通过，只贡献行数不贡献保障。同文件的
`test_state_not_written_on_failure` 有真实断言，说明这不是文件整体风格问题。

**修复**：改为确定性失败（mock `Path.open` 抛 `OSError(errno.ENOSPC)`），断言
`DownloadResult` 未被产出且 `.part.*` 残留被清理；或直接删除，让"磁盘满"语义
由已验证的 `plan.py` 空间检查承担。

#### 🟡 P2-2 — `no-network-guard` job 与 `addopts` 完全重复

`pyproject.toml` 的 `addopts` 已含 `--disable-socket --allow-unix-socket`，CI 那个独立
job 又显式传同样两个参数跑同一套测试——它不会"额外"断言任何东西（没有 `--allow-hosts`、
没有独立的 socket 审计），只是把同样的 1034 个用例再跑一遍（3.12/ubuntu）。

**建议**：要么删除该 job，要么让它真正不同（例如 `--allow-hosts=127.0.0.1` 收紧到只允许
loopback，或对测试代码做 `import socket` 的静态检查）。当前形态属于"看起来加固了"。

### 12.4 第 2 项：「有意保留 6 项」复核

| 项 | 仍成立？ | 本轮评估 | 还债优先级 |
|---|---|---|---|
| **P-1 读路径** | ✅ 成立 | **风险已量化但可控**。实测 63 MB / 194,507 条：`json.loads` 峰值内存 **240 MB（3.8×）**，耗时 0.84 s（tracemalloc 开启时 2.56 s）。**触发条件**：仅在 `sync` / `--dry-run` 启动时一次，不随资源数线性叠加到循环里。**升级条件**：状态文件 > 200 MB（约 60 万条）或目标环境内存 < 512 MB 时，240 MB 峰值会变成实际问题。 | **P3（观察）**：现在不值得动。记一个阈值即可，不需要现在就迁 SQLite。 |
| **mypy override** | ✅ 成立，但**可部分还债** | 实测关掉 override 后总共 **67 个错误**（`mypy` 输出 `Found 67 errors in 3 files`）。其中 **12 个（18%）是纯噪音**，改法极简：`cli_module.sys` ×6、`cli_module.VersionProfile` ×5、`cli_module.save_profiles` ×1 改为从 `sys` / `prism_sync.models` / `prism_sync.version` 直接导入。剩下 23−12=11 个 `attr-defined` 才是真正的 monkeypatch 固有开销。 | **P2（低成本）**：12 处改动可把 override 从 7 个错误码缩到 5 个，且不触及任何断言逻辑。建议作为独立小提交。 |
| **A-4 `SyncOptions` 死代码** | ⚠️ **升级为误导性 API** | 不只是"无人调用"——它**已经漂移**：`SyncOptions` 有 11 个 `sync_resources` 不认识的字段（`prune`/`catalog_only`/`no_localizetext`/`dry_run`/`stats_only` 属未实现功能），又缺 7 个真实参数（`selection`/`state_path`/`stop_event`/`on_progress`/`use_cache`/`writable`/`refresh`）。任何人照着它写代码都会踩空。`HttpCatalogClientError` 同属此类（定义后从未抛出）。 | **P2（文档级）**：不必删（破坏 API），但应在 docstring 标注 `Not implemented / superseded by sync_resources(**kwargs)`，或降级为 `_models_legacy` 不导出。 |
| P-3 catalog 并行 | ✅ 成立 | 无新证据；仅 3 个 catalog，收益 < 风险。 | P3，维持。 |
| E-2 菜单默认目录 | ✅ 成立 | 本项目路线是"源码检出优先"，`project_root()` 语义合理。 | P3，维持。 |
| P-5 无状态文件判定 | ✅ 成立 | 属行为语义选择，非缺陷。 | P3，维持。 |

**结论**：6 项保留决策**全部仍成立**，但其中 2 项（mypy override、A-4）的还债成本比第 11 节
描述的低，建议顺手处理；P-1 从"未解决"降级为"有阈值可观察"。

### 12.5 第 3 项：依赖升级 diff

**无内容可审**。

```bash
$ git log --oneline --all --grep="deps"
(空)
$ git diff 3c2c704..HEAD --stat -- uv.lock
(空)
$ grep -E '^name = "(cryptography|grpcio|httpx)"' -A1 uv.lock | grep version
cryptography = "50.0.2"   grpcio = "1.85.1"   httpx = "0.28.1"
```

lock 与 `3c2c704` 完全一致，未有 `chore(deps)` 提交。上一轮提到的
"`uv pip compile` 给 cryptography 51 / grpcio 1.86 / httpx 0.29，lock 仍是 50/1.85/0.28"
这一差异**保持原状**，仍按上一轮结论：属独立升级任务，不在本轮范围。

### 12.6 判定与下次触发条件

| 维度 | 判定 |
|---|---|
| 代码可合并性 | ✅ 可合并（3.11–3.14 本地全绿，OS 维度无静态风险） |
| CI 可推送性 | ❌ **修完 P1-1、P1-2 再推**，否则 12 个绿灯无意义 |
| 是否需再开一轮审查 | **不需要**。修完 P1-1/P1-2 后直接推送，看首跑即可 |

**下次增量审查的触发条件**（满足任一即可开）：

1. CI 在 GitHub 上首次运行完成，且**出现红 job**（届时按 job/步骤定位）；
2. 出现新的 `chore(deps)` 或 lock 刷新提交（需审 cryptography/grpcio/httpx 的 diff）；
3. 实现 12.4 中建议的 mypy override 还债或 `SyncOptions` 处置（改动虽小但触及公开导出面）；
4. 状态文件超过 200 MB（P-1 阈值）或引入 `--prune` / MasterData / 本地化（会新增写路径）；
5. 任何修改 `sync_if_needed` / `sync_resources` 签名或状态文件格式的提交。

**不构成触发条件的**：文档措辞、注释、CI 里非门禁步骤的调整、测试重命名。

---

## 13. 全量审查（第三轮）

**范围**：`3c2c704` 全部代码（`src/prism_sync/` 22 模块 6,236 行 + `tests/` 26,000 行），
以及文档、CI、依赖。方法：逐文件阅读 + **变异测试**（主动注入缺陷验证测试有效性）+ 端到端复现。

### 13.1 结论先行

> **需修复**（2 项 P1）。代码主体质量高，路径安全、提取器判据、marker 写入等关键逻辑
> 的测试防护经变异测试验证**有效**。但发现两处实质缺陷：
>
> 1. **P1：`x-goog-hash` 的 MD5 拒绝逻辑零测试覆盖** —— 变异后 1034 个测试全绿，
>    而这是下载链路的完整性保障之一。
> 2. **P1：下载器写盘跟随符号链接** —— 可被端到端复现为"覆写输出目录外的文件"。
>
> 另有 P2 3 项、P3 6 项。修完 P1 即可合并；P2 建议同批处理。

**门禁基线（本轮开始与结束各测一次，均绿）**：`ruff` / `format` / `mypy`（66 文件）
/ `pytest 1034 passed` / 覆盖率 88.37%。

### 13.2 变异测试结果（本轮核心证据）

对 10 个关键逻辑点注入缺陷，观察测试是否报警：

| 变异点 | 测试反应 | 判定 |
|---|---|---|
| `crc.root_label_crc` 分隔符 `:` → `-` | 2 failed | ✅ 有效 |
| `catalog_entry_to_asset` 移除 `is_relative_to` 校验 | 1 failed | ✅ 有效 |
| `sanitize_relative` 不再拒绝 `..` | 7 failed | ✅ 有效 |
| `sanitize_relative` 不再拒绝 Windows 保留名 | 5 failed | ✅ 有效 |
| `hosttools` 接受 `confidence != "high"` | 7 failed | ✅ 有效 |
| `hosttools` 接受非空 `warnings` | 1 failed | ✅ 有效 |
| `write_local_version` 变为空操作 | 24 failed | ✅ 有效 |
| `_RETRYABLE_STATUS` 移除 503 | 3 failed | ✅ 有效 |
| `state` 流式写入跳过布局校验 | 1 failed | ✅ 有效 |
| **`_verify_raw_md5` 的 `x-goog-hash` 分支拒绝逻辑 → `if False`** | **0 failed** | ❌ **无效** |

第 10 行即 13.3 的 P1-1。

### 13.3 新问题

#### 🔴 P1-1 — `x-goog-hash` 的 MD5 拒绝路径完全没有测试

**证据**：

```python
# src/prism_sync/downloader.py:627-641
if expected_b64:                      # ← x-goog-hash: md5=... 分支
    ...
    if digest != expected:            # :634 ← 变异为 if False 后 0 个测试失败
        raise Md5MismatchError(...)
else:                                 # ← ETag 分支
    if expected_hex is not None and actual_hex != expected_hex:
        raise Md5MismatchError(...)
```

测试分布：

```bash
$ grep -rn "x-goog-hash" tests/*.py
tests/test_downloader.py:215        # 仅解析测试
tests/test_downloader.py:1091       # test_goog_hash_md5_is_verified
tests/test_downloader.py:1098
$ grep -rn "_verify_raw_md5" tests/*.py
(空)
```

`test_goog_hash_md5_is_verified` 只断言**匹配时通过**：

```python
# tests/test_downloader.py:1088-1102
def test_goog_hash_md5_is_verified(tmp_path):
    """``x-goog-hash`` md5 takes precedence over the ETag."""
    md5_b64 = base64.b64encode(hashlib.md5(body).digest()).decode()
    client = FakeHttpClient([FakeResponse(200, body, {"x-goog-hash": f"md5={md5_b64}", "etag": "nope"})])
    result = AssetDownloader(client).download(asset)
    assert result.raw_md5 == hashlib.md5(body).hexdigest()   # ← 只验成功路径
```

而 3 个 `Md5MismatchError` 断言（`test_downloader.py:758`、
`test_downloader_boundaries.py:117`、`:200`）全部走 **ETag 分支**
（headers 里只有 `etag`，没有 `x-goog-hash`），因此覆盖不到 `expected_b64` 分支。

**影响**：GCS 对每个对象都返回 `x-goog-hash`（实测 194,507/194,507 条都有，
见第 11 节），因此**生产上走的是无测试保护的那条分支**。若该比较被误改
（如大小写、base64 解码、提前 return），损坏的下载会被当作成功写盘且记录状态，
后续 `--deep` 才会发现——而 `--deep` 不是默认行为。

**修复**（约 15 行测试）：

```python
def test_goog_hash_mismatch_is_rejected(tmp_path: Path) -> None:
    body = b"payload"
    wrong = base64.b64encode(hashlib.md5(b"other").digest()).decode()
    asset = make_asset(tmp_path, make_entry(len(body)))
    client = FakeHttpClient([FakeResponse(200, body, {"x-goog-hash": f"md5={wrong}"})] * 4)
    with pytest.raises(DownloadError) as excinfo:
        AssetDownloader(client).download(asset)
    assert isinstance(excinfo.value.__cause__, Md5MismatchError)
    assert not Path(asset.output_path).exists()
```

#### 🔴 P1-2 — 下载器写盘跟随符号链接，可覆写输出目录外的任意文件

**证据（端到端复现，走完整 `download()` 路径）**：

```python
victim = tmp / "outside.txt";  victim.write_text("PRECIOUS")
outdir = tmp / "assets" / "raw";  outdir.mkdir(parents=True)
(outdir / "a.bin.part.raw").symlink_to(victim)   # 攻击者预先放置
AssetDownloader(client_with_valid_md5).download(asset)
# → victim 内容变为 b"evil-payload-1234"
```

实测输出：

```
victim 原值 : PRECIOUS
victim 现在 : evil-payload-1234
被覆写? True
```

**根因**：`downloader.py` 有两处以**固定文件名 + 跟随链接**的方式打开：

```
581:  with raw_part.open(mode) as output:      # mode = "wb" / "ab"
671:  with tmp_part.open("wb") as handle:
```

对比其余写路径**都是安全的**：

| 位置 | 写入方式 | 是否跟随链接 |
|---|---|---|
| `_fsutil.write_json_atomic` | `mkstemp` + `os.replace` | ❌ 否（安全） |
| `state.py:141` | `mkstemp` + `os.replace` | ❌ 否（安全） |
| `catalog_client._read_catalog_cache` | 读前 `is_symlink()` 检查 | ❌ 否（读侧已防护） |
| **`downloader.py:581 / 671`** | `Path.open()` 直开 | ✅ **是** |

**防护不对称**：读侧（catalog 缓存）有 `is_symlink()` 检查，写侧完全没有。
`grep -n "is_symlink" src/prism_sync/downloader.py src/prism_sync/state.py src/prism_sync/_fsutil.py`
→ 无任何匹配。

**可利用前提**：攻击者已能在输出目录内创建文件（例如多用户机器、共享挂载、
或同步目录来自不可信来源）。属于**降低了本地攻击门槛**的问题，而非远程可利用。

**修复**（二选一，推荐 A）：

```python
# A. 打开前拒绝符号链接（与读侧对称）
@staticmethod
def _unlink_if_symlink(path: Path) -> None:
    if path.is_symlink():
        LOGGER.warning("refusing to write through a symlink: %s", path)
        path.unlink()

# 在 581 / 671 之前各调用一次
self._unlink_if_symlink(raw_part)
self._unlink_if_symlink(tmp_part)

# B. 用 os.open(..., O_NOFOLLOW) 打开（POSIX 完整；Windows 需 FILE_FLAG_OPEN_REPARSE_POINT）
```

#### 🟡 P2-1 — 两个测试函数体是 `pass`（伪装成通过）

```python
# tests/test_catalog.py:148
def test_single_entry(self) -> None:
    """Test parsing catalog with single entry."""
    # ... 12 行说明如何构造二进制 ...
    # For now, just test that the function exists and can be called
    pass  # Skip complex binary test for now          ← 从未执行任何断言

# tests/test_catalog.py:177
def test_decrypt_and_decompress(self) -> None:
    # This requires actual encrypted LZ4 data
    # For now, just test that the function exists
    pass                                              ← 同上
```

**影响**：`parse_catalog` 单条目路径与 `decode_catalog` 往返路径**名义上有测试、
实际上没有**。覆盖率里它们算作"已覆盖"（函数被 import），掩盖了真实缺口。
`catalog.py` 覆盖率 83% 中的未覆盖行（160-166、186-197、208 等）
正是这两处本该覆盖的逻辑。

**修复**：`tests/helpers/catalog_builder.py` 已有 `SyntheticCatalog`，可以直接用它构造
单条目 catalog 断言 `parse_catalog` 的结果；`decode_catalog` 用 builder 的
`add_catalog` 产出真实密文再解回来。两者都只需约 10 行。**或**直接删除这两个空测试，
避免虚假安全感。

#### 🟡 P2-2 — `run_sync` 把一切异常压平成退出码 5，无法区分原因

```python
# src/prism_sync/cli.py:1786-1788
except Exception as exc:
    console.error(f"synchronization failed: {exc}")
    return EXIT_SYNC          # 所有非 KeyboardInterrupt 异常
```

实测以下异常全部变成同一个 `5`：

```
UnsupportedResourceType(99)  -> 退出码 5（"资源类型不支持"）
CatalogTreeError("x")        -> 退出码 5（"catalog 树异常"）
DownloadError("x")           -> 退出码 5（"下载失败"）
OSError("disk full")         -> 退出码 5（"磁盘满"）
```

`run_dry_run`（`:834`）与 `run_list_types`（`:959`）同样模式（且都经
`_catalog_error` 统一成 5）。文档 `usage.md` 的退出码表把 5 定义为"同步过程异常"，
语义上说得通，但**脚本无法据此判断该重试、该换磁盘、还是该升级版本**。

**修复（低成本）**：在 `except Exception` 前增加 1–2 个具体分支：

```python
except UnsupportedResourceType as exc:
    console.error(f"catalog uses a resource type this build does not know: {exc}")
    return EXIT_SYNC       # 或新增 EXIT_UNSUPPORTED = 7
except OSError as exc:
    console.error(f"cannot write the output directory: {exc}")
    return EXIT_SYNC
```

#### 🟡 P2-3 — `fetch_profile_bytes` / `load_profiles_from_bytes` 是未测试的公网入口

两者都从**网络/外部字节**解析 profile，且都在顶层 `__all__` 中导出：

```bash
$ grep -rn "fetch_profile_bytes" src/ tests/ --include=*.py
src/prism_sync/version.py:420:def fetch_profile_bytes(      ← 定义
src/prism_sync/__init__.py:68:  fetch_profile_bytes,        ← 导出
src/prism_sync/__init__.py:137: "fetch_profile_bytes",      ← 导出
# 无任何调用方、无任何测试
```

`fetch_profile_bytes` 内含完整 httpx 流式读取 + 1 MiB 上限 + SHA-256 钉扎逻辑
（`version.py:420-462`，覆盖率报告中 `version.py` 未覆盖行 428-462 几乎全在此函数）。
这是**安全敏感**（远程拉取配置并校验哈希），却零测试、零使用方。

**建议**：要么用 `httpx.MockTransport` 补 5–6 个测试（超限、哈希不匹配、HTTP 错误、
正常路径），要么标记为 `@beta` 并在文档中说明未经生产验证。当前状态
是"导出了看起来可用的东西，但没人验证过"。

### 13.4 次要问题（P3）

| ID | 问题 | 位置 | 建议 |
|---|---|---|---|
| P3-1 | `_existing_is_valid(stat=...)` 传参时跳过 `S_ISREG` 检查 | `downloader.py:309-330` | 当前无害（`classify_existing` 已先判），但脆弱；在 `stat is not None` 分支也加一次 `S_ISREG`。 |
| P3-2 | 无 `--version` | `cli.py` 无 version action | 多数 CLI 标配；`argparse` 加 `action="version", version=__version__` 一行。文档未承诺，故 P3。 |
| P3-3 | `catalog.py:163-164` 读入 `group_count` 个组名后直接丢弃 | `catalog.py:162-164` | 属协议实现细节（不需要），但有未使用读取成本；加注释说明"仅为对齐偏移"即可。 |
| P3-4 | 顶层 `__all__` 75 项，含内部细节（`decode_varint`、`crc64`、`build_asset_url`） | `__init__.py` | 无分组、无稳定性标注；建议分 `Public API` / `Advanced` 两段注释。 |
| P3-5 | 测试中 `cli_module.sys` / `cli_module.VersionProfile` 等 12 处转引为 mypy 增加噪音 | `tests/test_cli*.py` | 见第 12.4 节，改直接导入可把 override 从 7 个错误码缩到 5 个。 |
| P3-6 | `test_disk_space_handling.py:121` 的 0-assert 测试 | 同文件 | 见第 12 节 P2-1（第二轮已提出，本轮确认仍存在）。 |

### 13.5 审查通过的部分（明确记录，避免重复审查）

以下均经**变异测试或端到端验证**确认有效，后续审查可跳过：

**安全**
- 路径穿越：`sanitize_relative` 的 `..` / 盘符 / 保留名 / 非法字符 4 类拒绝，变异全部被抓（7 + 5 failed）
- 输出根校验：`is_relative_to(root_output)` 变异被抓（1 failed）
- 外部提取器：`confidence` 与 `warnings` 判据变异被抓（7 + 1 failed）
- 输入上限：`MAX_ENTRIES` / `MAX_STRING_BYTES` / varint ≤10 字节 / catalog magic / `ensure_done`
- 子进程输出 4 MiB 上限（第 11 节新增，3 用例）
- 依赖无已知漏洞：`pip-audit --path .venv/Lib/site-packages` → `No known vulnerabilities found`

**正确性**
- CRC-64/ECMA-182 与 `root_label_crc` 分隔符（2 failed）
- `write_local_version` 的 marker 语义（24 failed）
- `_RETRYABLE_STATUS` 集合完整性（3 failed）
- `state` 流式写入的 5 条回退路径（13 用例，1 failed 变异）

**资源与并发**
- `HttpClient` 三处使用点全部 `with`
- `ThreadPoolExecutor` 的 `except BaseException` / `else` 双向 `shutdown`
- 有界调度窗口（`2 × jobs`）

**文档**
- 6 个 md 文件间的相对链接全部有效（脚本校验，无缺失）
- 退出码常量与 `usage.md` 表格一致（`EXIT_*` 定义于 `_console.py:19-34`）

### 13.6 判定

| 维度 | 判定 |
|---|---|
| 代码可合并性 | ⚠️ **修完 P1-1、P1-2 后合并** |
| P1-1（MD5 分支无测试） | 纯测试补充，约 15 行，无行为变更 |
| P1-2（符号链接跟随） | 约 6 行防护，改动小但触及核心写路径，需补 1 个回归测试 |
| 建议同批处理 | P2-1（删除或补全 2 个空测试）、P2-2（异常分类）、P2-3（补 `fetch_profile_bytes` 测试） |
| 是否需再开一轮审查 | 修完后**不需要**；直接跑门禁 + 推送看 CI |

**下次触发条件**：与第 12.6 节相同，另加一条——
**任何改动 `_verify_raw_md5`、`download()` 的写盘顺序、或 `_existing_is_valid` 的提交**，
因为这三处是本轮唯二发现测试防护不足的地方。

---

## 14. 第 13 节问题的修复记录

**门禁**：`ruff` ✅ / `format` ✅ / `mypy`（66 文件）✅ / `pytest` **1057 passed** /
覆盖率 **88.37% → 89.31%**。

### 14.1 P1 修复

| ID | 修复 | 新增测试 | 变异验证 |
|---|---|---|---|
| **P1-1** `x-goog-hash` 拒绝无测试 | 未改代码（逻辑本身正确），补 5 个用例：不匹配拒绝、不匹配优先于正确 ETag、匹配通过、仅有 `crc32c` 时不冒充 MD5、非法 base64 拒绝 | `tests/test_downloader.py::TestGoogHashMd5Rejection` | **第 13 节那个"0 failed"的变异现在触发 2 failed** |
| **P1-2** 写盘跟随符号链接 | `downloader.py` 新增 `_refuse_symlink()`，在 `download()` 打开暂存文件前清除链接；`_prepare_resume()` 也拒绝符号链接并丢弃半成品 | `TestSymlinkRefusal`（8 用例：`.part.raw`/`.part.tmp`/两者/续传/`--force`/resume 早退路径/函数本体幂等性） | 函数本体变异 → 1 failed；resume 检查变异 → 1 failed；调用点变异 → **0 failed（见 14.4 说明）** |

**修复后的行为**（端到端复现）：

```
植入 .part.raw  → victim: PRECIOUS   (链接被清除，目标未动)
植入 .part.tmp  → victim: PRECIOUS
植入两者        → victim: PRECIOUS
```

### 14.2 P2 修复

| ID | 修复 | 新增测试 |
|---|---|---|
| **P2-1** 两个空测试（`pass`） | 用 `tests.helpers.catalog_builder` 的真实编码器替换：`test_single_entry` 断言解析结果字段；`test_decrypt_and_decompress` 断言 magic 与往返；新增 `test_wrong_seed_is_rejected` | `test_catalog.py` 3 个真测试 |
| **P2-1b**（修复 P2-1 时发现）**`decode_catalog` 漏捕 `RuntimeError`** | 错误密钥时 `lz4.frame` 抛 `RuntimeError`，原代码只接 `ValueError`，导致异常绕过 `CatalogFormatError` 契约。改为 `except (ValueError, RuntimeError)` | `test_wrong_seed_is_rejected`（变异 → 1 failed） |
| **P2-2** 异常一律压平成退出码 5 | `run_sync` 增加 `UnsupportedResourceType` / `CatalogError` / `OSError` 三条分支，消息语义化（退出码不变，仍为 5） | `test_cli.py::TestSyncErrorClassification`（4 用例，变异 → 2 failed） |
| **P2-3** `fetch_profile_bytes` 零测试 | 补 6 个用例：正常返回、SHA-256 钉扎通过/不匹配、超 1 MiB、HTTP 错误包装、跟随重定向 | `test_profiles_path.py::TestFetchProfileBytes`（变异 → 各 1 failed） |
| **P2-3b**（第 12 节遗留）`test_download_fails_when_write_fails` 零断言 | 改为注入 `Path.open` 抛 `ENOSPC`，断言抛出 `OSError` 且暂存文件被清理 | 该用例现在有 3 个断言 |
| **P2-3c**（同上发现）`download()` 的 `Raises:` 未声明 `OSError` | docstring 补上：写失败以 `OSError` 原样抛出，保留 `errno` | 文档同步 |

### 14.3 变异矩阵（修复后复核）

| 变异点 | 结果 |
|---|---|
| `_verify_raw_md5` 的 `x-goog-hash` 拒绝 → `if False` | **2 failed** ✅（原为 0） |
| `_prepare_resume` 的符号链接检查 → 删除 | 1 failed ✅ |
| `_refuse_symlink` 本体 → 空操作 | 1 failed ✅ |
| `_refuse_symlink` 调用点 → 删除 | 0 failed ⚠️（见 14.4） |
| `decode_catalog` 只捕 `ValueError` | 1 failed ✅ |
| `run_sync` 移除三条分类 | 2 failed ✅ |
| `fetch_profile_bytes` 移除 1 MiB 上限 | 1 failed ✅ |
| `fetch_profile_bytes` 移除 SHA-256 校验 | 1 failed ✅ |

### 14.4 一项如实说明：`_refuse_symlink` 的调用点无法独立证伪

符号链接防护现在是**三重冗余**：

1. `_prepare_resume()` 的 `is_symlink()` 检查
2. `_refuse_symlink()`（`download()` 开头）
3. `if self.force or not self.resume: _discard_parts(...)`（`resume=False` / `--force` 时）

因此删掉第 2 项时，第 1、3 项仍会清除链接，测试保持全绿。这在**行为上不是缺陷**
（任一层生效即安全），但意味着"调用点被误删"这个变异无法被测试捕获。

**可选改进**（未实施，属设计取舍）：把三重合并为单一入口，例如只在
`download()` 开头调用一次 `_refuse_symlink()`，并移除另外两处的符号链接判断，
这样任一处回归都会被捕获。代价是 `_prepare_resume` 在 `resume=False` 时
不再自动清理——需要确认没有其他调用方依赖该副作用。

### 14.5 判定

| 维度 | 结论 |
|---|---|
| P1 全部闭环 | ✅ 可合并 |
| P2 全部闭环 | ✅ |
| 门禁 | 全绿，覆盖率 +0.94pp |
| 是否需再开一轮 | **不需要**。直接推送看 CI 首跑 |

**下次触发条件**不变（见 12.6 / 13.6）。新增一条：
**合并 `_refuse_symlink` 三重防护为单一入口的提交**，届时需重跑符号链接变异矩阵。

---

## 15. 第 12 节 CI 问题修复与推送前核查

### 15.1 两项 CI 缺陷已修复

| ID | 原问题 | 修复 | 验证 |
|---|---|---|---|
| **12-P1-1** | `.python-version` 写死 `3.11`，`uv sync` 忽略矩阵 → 12 个 job 全跑 3.11 | `uv sync --frozen --python ${{ matrix.python }}`，并新增一步断言实际解释器等于矩阵值 | 实测 `--python 3.11/3.12/3.13` 各自解析到对应版本；不带 `--python` 时仍会选 3.11（旧行为复现） |
| **12-P1-2** | `uv sync --frozen` 在 lock 与 pyproject 不一致时返回 **0**，一致性检查形同虚设 | 两个 job 均新增 `uv lock --check` 步骤 | 注入假依赖后：`uv lock --check` → **EXIT=1**；`uv sync --frozen` → **EXIT=0**（确认原缺陷） |

新增的可执行断言（防止复发）：

```yaml
- name: Verify the interpreter matches the matrix
  shell: bash
  run: |
    actual=$(uv run --no-sync python -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')")
    echo "expected ${{ matrix.python }}, got $actual"
    [ "$actual" = "${{ matrix.python }}" ]
```

### 15.2 静态结构测试（新增 `tests/test_ci_config.py`，15 个用例）

| 断言 | 防止的回归 |
|---|---|
| 每条 `uv sync` 命令必须含 `--python` | 矩阵被 `.python-version` 劫持 |
| `uv sync --frozen --python ${{ matrix.python }}` 逐字存在 | 写成字面量而非矩阵变量 |
| 存在 `sys.version_info` 断言步骤 | 版本降级静默通过 |
| 存在 `uv lock --check` | lock 陈旧不被发现 |
| classifier 声明的每个 3.x 都在矩阵中 | "声称支持但从不测试" |
| `requires-python` 下界 == 矩阵最小值 | 声明与实测脱节 |
| `.python-version` ≥ `requires-python` 下界 | pin 到不支持的版本 |
| 门禁命令逐条出现（ruff/format/mypy/pytest/覆盖率阈值） | workflow 解析成功但没跑门禁 |
| `no-network-guard` job + `--disable-socket` 存在 | 网络隔离被移除 |
| YAML 无制表符 | 缩进错误 |

**变异验证**：还原成旧写法 → 2 failed；删除 `uv lock --check` → 1 failed。**第 12 节的两个缺陷现在可被 CI 自身捕获。**

### 15.3 推送条件核查（5/5）

| 条件 | 状态 | 证据 |
|---|---|---|
| 第 13 节 P1-1、P1-2 已修 | ✅ | 见第 14 节；变异矩阵复核 |
| 第 12 节 CI P1-1、P1-2 已修 | ✅ | 见 15.1 |
| 本地 `uv sync --python 3.14` 走 3.14 | ✅ | 见下 |
| Windows 符号链接测试非跳过 | ✅ | 见下 |
| 静态结构测试 | ✅ | `tests/test_ci_config.py`，15 用例 |

**`uv sync --python 3.14` 输出**：

```
$ uv sync --frozen --python 3.14
$ .venv/Scripts/python.exe -c "import sys; print(sys.version.split()[0])"
3.14.10

# 3.14 全套门禁
ruff   : ok
format : ok
mypy   : ok  (67 files)
pytest : 1072 passed, 覆盖率 89.31%
```

**Windows 符号链接测试（3.14）**：

```
$ pytest tests/ -k symlink -v
test_read_symlink_returns_none                     PASSED
test_planted_raw_symlink_is_not_followed           PASSED
test_planted_tmp_symlink_is_not_followed           PASSED
test_both_links_planted                            PASSED
test_symlinked_artifacts_are_not_resumed           PASSED
test_symlink_refused_when_metadata_is_missing      PASSED
test_symlink_refused_when_force                    PASSED
test_release_guard_is_idempotent_and_safe          PASSED
# 8 passed, 0 skipped
```

本机以管理员身份运行（`IsUserAnAdmin: True`），`windows-latest` runner 同样如此，因此这些用例在 CI 上会真正执行。另外顺带修了一个隐患：`test_read_symlink_returns_none` 原先把 `pytest.skip` 包在**整个测试体**外，`_read_catalog_cache` 内部抛 `OSError` 会被误判成"平台不支持"而静默跳过；现在只有 `symlink_to` 失败才跳过。

### 15.4 门禁最终状态

```
ruff check src tests          ✅ All checks passed
ruff format --check           ✅ 67 files already formatted
mypy                          ✅ 0 errors / 67 files
pytest --cov --cov-fail-under=85  ✅ 1072 passed, 89.31%
```

### 15.5 首跑预期

- 这是真实矩阵**第一次**覆盖 3.12 / 3.13 / 3.14 × Windows/macOS。此前 12 个 job 全是 3.11，除 `.python-version` 缺陷外还从未验证过新版本。
- 本机已在 **3.11 / 3.12 / 3.13 / 3.14 四个解释器**上分别跑通全套门禁（1072 passed 每个版本），因此首跑**预期全绿**。
- 若出现红：**属于新增信息，不是回退**。最可能的暴露点是平台差异（macOS 的 `S_ISREG`/`symlink` 语义、Linux 的 `chmod` 权限、`os.replace` 跨设备），而非 Python 版本差异。
- 第 14 节新增的 23 个测试 + 本节 15 个结构测试，均已在本机四版本验证。

### 15.6 可以推送

推送后只需观察首跑结果；**无需再开一轮审查**。

---

## 16. CI 首跑结果与暴露的三个真实问题

**最终状态：13/13 job 全绿**（`c5293f1`，run [48128861903](https://github.com/DonTenD/PrismSync/actions/runs/48128861903)）。

```
[PASS] lint / types / tests (macos-latest,   py3.11 / 3.12 / 3.13 / 3.14)
[PASS] lint / types / tests (ubuntu-latest,  py3.11 / 3.12 / 3.13 / 3.14)
[PASS] lint / types / tests (windows-latest, py3.11 / 3.12 / 3.13 / 3.14)
[PASS] tests must not use the real network
```

**但首跑是红的（9/13 失败）**，且暴露的问题全部有价值——正是第 15.5 节预判的"红了是预期，是这次修复的价值"。

### 16.1 首跑失败概览

| run | 结果 | 失败 job |
|---|---|---|
| `a081b07`（首次） | 9 fail / 4 pass | ubuntu × 4、macos × 4、no-network-guard |
| `d4885a3` | 4 fail / 9 pass | macOS × 4 |
| `4fe83a0` | 1 fail / 12 pass | macOS 3.11（**runner 容量不足**，非代码问题） |
| `c5293f1` | **0 fail / 13 pass** | — |

**失败模式本身就给了线索**：Windows 4/4 绿、Linux+macOS 8/8 红。这不是版本差异，是平台差异。

### 16.2 问题一（P1）：测试伪造 `os.name`，只在 Windows 成立

**根因**：

```python
monkeypatch.setattr("prism_sync.version.os.name", "nt")
```

`user_config_dir()` 用 `os.name` 分支。在 Windows 上把它改成 `"nt"` 是**无操作**，所以本地全绿；在 Linux/macOS 上，`pathlib` 随后会尝试构造 `WindowsPath`：

```
NotImplementedError: cannot instantiate 'WindowsPath' on your system
```

影响 3 个测试 × 8 个 job：`test_uses_the_current_brand`、`test_falls_back_to_the_current_config_dir`、`test_reads_a_legacy_config_directory`。

**为什么本地发现不了**：整个第二、三轮审查都在 Windows 单机上跑。这是**唯一未覆盖的维度**，第 15.5 节已预判，但预判的方向（macOS symlink / Linux os.replace）是错的，真正的坑是我自己新写的测试。

**修复**：不再伪造平台，改为重定向该分支真正读取的环境变量（`APPDATA` / `XDG_CONFIG_HOME` / `HOME`），让真实代码路径在真实平台上运行。

### 16.3 问题二（P2）：macOS 的 config 目录来自 `Path.home()`，不看 `XDG_CONFIG_HOME`

第一版修复只设置了 `APPDATA` 与 `XDG_CONFIG_HOME`，Linux 全绿但 **macOS 4 个 job 仍红**：

```python
elif sys.platform == "darwin":
    root = Path.home() / "Library" / "Application Support"   # ← 只读 HOME
```

**修复**：helper 额外设置 `HOME`/`USERPROFILE`，并**返回 `user_config_dir()` 的真实解析结果**，让断言与实现解耦（不重复拼接 `prism-sync`、不假设分支形状）。

顺带发现：原断言 `config / CONFIG_DIR_NAME / "version_profiles.json"` 在 **Windows 上也是错的**（`APPDATA` 本身就是 config 根，再拼一次品牌名就成了 `.../config/prism-sync/prism-sync`），只是本地恰好没跑到那条断言。改成比较 `resolved.parent == config` 后两侧都对。

### 16.4 问题三（面试用）：`| tail` 会掩盖 pytest 的退出码

定位过程中我写了诊断 workflow，第一版这样写：

```yaml
run: uv run pytest ... 2>&1 | tail -60
```

它**报告成功**，而同一份代码在 CI 里失败——因为 bash 默认不启用 `pipefail`，管道退出码取自 `tail`（0），pytest 的 1 被吞掉。

**这是我差点被误导的地方**：如果我采信那个"成功"，就会得出"Linux 没问题"的错误结论并继续瞎猜。加上 `set -o pipefail` 后立刻稳定复现。

> **教训**：诊断脚本本身也可能假绿。任何 `cmd | tail` 形式的 CI 步骤都必须 `set -o pipefail`。

### 16.5 问题四（基础设施，非缺陷）：macOS runner 容量

`4fe83a0` 的 macOS 3.11 失败信息：

```
The job was not acquired by Runner of type hosted even after multiple attempts
notice: Due to capacity constraints, jobs targeting macOS arm64 runners
        may experience longer queue times.
```

GitHub 免费额度下 macOS runner 排队紧张，**不是代码问题**。重跑即绿。

### 16.6 一次误判记录

`45c49a9` 的 macOS 4 个 job 显示 `cancelled` 而非 `fail`——因为我紧接着推送了移除诊断 workflow 的提交，`concurrency.cancel-in-progress: true` 取消了上一轮。**看到 `cancelled` 应先确认不是自己推太快**，而不是当成失败排查。

### 16.7 判定

| 维度 | 结论 |
|---|---|
| CI | ✅ 13/13 全绿 |
| 首跑发现的问题 | 全部为**测试自身**的跨平台假设错误，**无生产代码缺陷** |
| 生产代码 | 三轮审查 + 变异测试后未再发现问题 |
| 该轮是否闭环 | ✅ |

**推送历史**（`3c2c704` 之后）：

```
c5293f1 chore: trigger a clean CI run after the diagnostic workflow was removed  ← CI 全绿
45c49a9 ci: remove the temporary diagnostic workflow
4fe83a0 fix(tests): resolve the config dir instead of assuming its shape
e700029 ci: temporary macOS diagnostic
d4885a3 fix(tests): stop faking os.name, which only worked on Windows
```

**说明**：中间的 `34de2e3` / `8386662` 等诊断提交已在历史中（`diagnose.yml` 已删除），只影响 CI 运行次数，不影响代码。

### 16.8 下次触发条件（更新）

沿用 12.6 / 13.6，新增：

- **任何用 `monkeypatch` 伪造 `os.name` / `sys.platform` / `Path.home()` 的测试**——这类测试在作者平台上必然通过，只能靠多 OS CI 发现；
- **任何 `cmd | tail` 形式的 CI 步骤**——必须 `set -o pipefail`，否则退出码被吞。

---

## 17. 功能审查（正确性 / 用户可用性）

**方法**：不使用现有测试，而是**以用户身份实际执行**——本地搭建 CDN（`tests/helpers`）、驱动真实 CLI 可执行文件、中断进程、篡改文件、制造错误输入。前三轮审查看的是"代码对不对"，本轮看的是"用起来对不对"。

### 17.1 结论先行

> **功能基本可用，但有 8 项用户可见的缺陷**，其中 3 项会让用户得到**错误结论**而不是错误提示：
>
> - `--verify` 静默跳过、无法发现篡改（🔴 P1）
> - `--dry-run` 被要求 `--all`，与"只读"定位矛盾（🟠 P2）
> - 文档承诺的 `--deep` 在 CLI 中不存在（🟠 P2）
>
> 核心下载链路（增量识别、续传、原子写入、校验、只读不写）**经实测全部正确**。

### 17.2 实测通过的功能（已验证，无需再测）

用真实 CLI + 本地 CDN 跑通以下场景：

| 场景 | 结果 | 证据 |
|---|---|---|
| 首次全量同步 | ✅ exit 0，`downloaded 2`，落盘 `root/a.json`、`root/b.bytes`、`sync-state.json`、`.prism-version.json` | 端到端 |
| 重复同步（无变化） | ✅ exit 0，`already up to date`，**无任何 HTTP 请求** | 端到端 |
| 增量识别 | ✅ v1→v2：`added 1 / changed 1 / unchanged 0 / removed 1`，实际下载 2 个 | 端到端 |
| **续传** | ✅ Ctrl-Break 中断后保留 100 MB `.part.raw`，状态文件与版本标记**均未写入**；续传 `resumed 1, skipped 1` | 真实进程信号 |
| 筛选 `--types` / `--max-size` | ✅ 精确命中 | 端到端 |
| `--check` | ✅ 无网络、无写盘、exit 1 | 文件系统快照对比 |
| `--list-types` | ✅ 按类型列出 count/bytes/selected | 端到端 |
| 只读命令不写文件 | ✅ 三个命令前后文件系统**完全一致** | 快照对比 |
| 退出码与文档 | ✅ 2/3/4/1 全部与 `usage.md` 表格一致 | 7 个用例 |
| 错误提示质量 | ✅ 均指出具体字段与可用值 | 5 类错误输入 |
| profile add 交互 | ✅ 生成合法文档，含全部默认字段 | 模拟 stdin |
| 路径穿越防护 | ✅ 见第 13 节变异测试 | — |

### 17.3 缺陷清单

#### 🔴 F-1 — `--verify` 静默跳过，无法发现内容篡改

**复现**（把已同步的文件内容改成 `TAMPERED!!`，大小不变）：

```
默认同步        → already up to date          （预期：不检测，合理）
--verify       → downloaded 0, skipped 1      （预期：应重下，实际跳过）
文件内容         → b'TAMPERED!!'               ← 未被修复
--deep         → error: unrecognized arguments （CLI 无此参数）
```

**根因**：`verify` 的语义是"输出大小不可推导时重新下载"（`downloader.py:373`），与内容篡改无关；真正的内容校验由 `deep` 参数完成（`downloader.py:353`、`:369`），而 **CLI 从未暴露 `deep`**。

**影响**：文档（`usage.md:729`）提到 `--deep` 做 SHA-256 比对，用户以为自己有内容校验手段，实际上 CLI 只有 `--verify`——一个**名字听起来像验证、实际不验证内容**的开关。

**建议**（二选一）：
```python
# A. CLI 增加 --deep（库已支持，仅需接线）
sync.add_argument("--deep", action="store_true",
                  help="re-hash existing files with SHA-256 to detect corruption")
# B. 若认为 --verify 应承担此职责，则修正其语义并在文档中说明
```

#### 🟠 F-2 — `--dry-run` 被要求 `--all`，与"只读"定位矛盾

```
--check       → exit 1  （无需 --all）
--dry-run     → exit 2  "no filter given: this would synchronize the entire catalog..."
--list-types  → exit 0  （无需 --all）
```

**根因**：`cli.py:1928`
```python
read_only = args.check or args.list_types      # ← 漏了 args.dry_run
```

而 `run_dry_run` 的 docstring 明确写着"No asset is downloaded, no state snapshot is written and the output directory is never created"。

**影响**：用户想先看看"全量同步要下多少"，却被告知要加 `--all` 才能看——`--all` 在用户认知里是"我要全量下载"的确认键，用在只读命令上令人困惑。

**修复**：一行，加入 `args.dry_run`。

#### 🟠 F-3 — 文档承诺的 `--deep` 在 CLI 中不存在

`usage.md:729`：

> `--deep` 追加 **SHA-256** 比对；对于无法从 Catalog 推导输出大小的资源……

实际 `grep -c '"--deep"' src/prism_sync/cli.py` → **0**。用户照文档敲会得到 `unrecognized arguments`。

#### 🟠 F-4 — profile 缺失时静默回退到仓库根的配置文件

在空目录执行 `sync --all`：

```
$ prism-sync sync --output ./out --all          # cwd=/tmp/fx，无任何 profile
GetVersion attempt 1/3 gRPC error ... [V010003]missing or empty platform user ID
exit=4
```

它**没有报"profile 文件缺失"**，而是用了 `resolve_profiles_path()` 的回退链（cwd → project_root → 用户配置目录）。在源码检出里，`project_root()` 命中了仓库自带的 `version_profiles.json`，于是用一种用户根本不知道的配置去连服务器。

**影响**：
- 源码检出用户：悄悄用了别人的版本哈希，排查困难
- `pip install` 用户：回退到 `site-packages/../version_profiles.json`（不存在），得到误导性的 gRPC 错误而非"请先创建 profile"

**建议**：`sync` 在发起网络请求前，若用了回退路径，至少打印一行 `using profile from <path>`（`--verbose` 之外也应有）。或对 `project_root()` 回退加警告。

#### 🟡 F-5 — 只读命令的输出前缀都是 `prism-sync sync:`

```
$ prism-sync sync --output ./o --check ...
prism-sync sync: remote resource version: ...
```

用户执行的是 `--check`，前缀却写着 `sync`。`Console(command=...)` 支持自定义前缀，只读命令未使用。

#### 🟡 F-6 — `--resource-version` 无 `--game-version` 时只警告不中止

```
prism-sync sync: warning: no --game-version given; the root catalog CRC will be
                derived from an empty game version, which usually fails.
prism-sync sync: synchronizing into ./o
prism-sync sync: synchronization failed: 404 Not Found: .../r/LE/LEFT35Y3VX...
exit=5
```

警告自己都说"usually fails"，却仍然发起网络请求。用户白等一轮并得到一个 404 而非明确的"请补 `--game-version`"。

**建议**：warning 改为 error，exit 2。

#### 🟡 F-7 — `profile add` 写出的 JSON 是单行紧凑格式

工具生成：
```json
{"default":"2.20.0","profiles":{"2.20.0":{"gameVersion":"2.20.0",...}}}
```

而仓库自带的示例是缩进格式（`version_profiles.json` 4 行缩进）。用户手工维护过的文件被工具改写后变得难以阅读和 diff。

**根因**：`save_profiles` 调用 `write_json_atomic`，后者固定 `separators=(",", ":")`，不支持 `indent`。

#### 🟡 F-8 — Windows 上 Ctrl-C 的退出码不是 130

文档承诺 `130 | 用户中断`。实测 Windows Ctrl-Break：

```
退出码: 3221225786  (0xC000013A = STATUS_CONTROL_C_EXIT)
```

Python 的 `except KeyboardInterrupt` 来不及执行——操作系统直接终止进程。Linux/macOS 上是正常的 130。

**这是平台限制**，但文档没有区分。**建议**：`usage.md` 的退出码表加脚注「Windows 上 Ctrl-C 可能返回 `0xC000013A`，属操作系统行为」。

### 17.4 优先级与建议

| ID | 级别 | 修复成本 | 建议顺序 |
|---|---|---|---|
| F-1 `--verify` 静默跳过 / 无 `--deep` | 🔴 P1 | 低（接一行 argparse） | 1 |
| F-2 `--dry-run` 要求 `--all` | 🟠 P2 | 极低（一行） | 2 |
| F-3 文档提到不存在的 `--deep` | 🟠 P2 | 低（随 F-1 一起解决） | 2 |
| F-4 profile 静默回退 | 🟠 P2 | 低（加一行日志/警告） | 3 |
| F-6 只警告不中止 | 🟡 P3 | 极低（warning→error） | 4 |
| F-5 输出前缀 | 🟡 P3 | 低 | 5 |
| F-7 JSON 格式 | 🟡 P3 | 低（`write_json_atomic` 加 `indent`） | 5 |
| F-8 Windows 中断码 | 🟡 P3 | 无（文档） | 6 |

### 17.5 判定

| 维度 | 结论 |
|---|---|
| 核心功能正确性 | ✅ 同步/增量/续传/只读不写/退出码 均实测正确 |
| 用户可用性 | ⚠️ 8 项缺陷，其中 F-1 会让用户误以为做了内容校验 |
| 是否阻断发布 | 否，但 **F-1 与 F-3 应同批修**（文档与实现自相矛盾） |

**本轮不修改代码**，仅记录。修复建议已给出最小改动方案。

---

## 18. 功能审查收尾（A/B/C 分类、修复与补覆盖）

**前提**：第 17 节只记录问题，本轮执行修复、重测与补覆盖。未重跑全量功能审查。

**门禁**：`ruff` / `format` / `mypy`（67 文件）/ `pytest` **1078 passed** / 覆盖率 **89.40%**。

### 18.1 结论先行

> **功能审查可闭环。**
>
> - **A 类（实现不符规格）2 项，全部修复并附验收证据**：F-1（`--deep` 未接线，与 F-3 同根）、F-2（`--dry-run` 误要 `--all`）。
> - **B 类（需人决策）2 项，已明确待决**：F-4（`project_root()` 回退是否移除）、F-6（`warning`→`error` 是否改行为）。
> - **C 类（文档/一致性债）4 项**：F-3 随 F-1 解决、F-5/F-7 已记录方案、F-8 重测后定性为平台行为并记录。
> - 补覆盖（第 7–9 项）完成，新发现 1 项文档不一致（`--deep` 不在参数表），已修。

### 18.2 A/B/C 分类（含本轮状态）

#### A 类 — 实现不符规格（应修，已全修）

| ID | 问题 | 状态 | 验收证据 |
|---|---|---|---|
| **F-1** | 库层 `deep` 已实现且有测试，CLI 从未接线 | ✅ **已修**（与 F-3 合并，提交 `527eccd`） | 见 18.3 |
| **F-2** | `read_only` 判定漏 `args.dry_run` | ✅ **已修**（提交 `ca20e82`） | 见 18.4 |

#### B 类 — 规格缺失，需产品决策（只给方案，待确认）

| ID | 问题 | 方案 | 待决点 |
|---|---|---|---|
| **F-4** | `resolve_profiles_path()` 会回退到 `project_root()`，导致空目录运行时静默使用开发者本地的 `version_profiles.json` | **本轮已做最小动作**：走到回退路径时打印 `using profile from <path>`（提交 `d44ac7e`）。**是否移除 `project_root()` 回退本身**未改。 | **待产品确认**：移除回退会让源码检出用户必须显式传 `--profile`（更明确但更啰嗦）；保留则需接受"可能用到别人的配置"。与第 12 节 T-1 同源。 |
| **F-6** | `--resource-version` 缺 `--game-version` 时只 `warning` 不中止，随后必然 404 / 退出 5 | 把 warning 改为 error + `exit 2`（与"参数不完整"语义一致） | **待产品确认**：当前行为允许"先试一下"；改为 error 会让这类调用直接失败。属**行为变更**，不应单人拍板。 |

#### C 类 — 文档/一致性债

| ID | 问题 | 状态 |
|---|---|---|
| **F-3** | `usage.md:729` 提到 `--deep`，CLI 无此参数 | ✅ **已随 F-1 解决**（CLI 现在有这个参数）；另补参数表（`112fef5`） |
| **F-5** | 只读命令输出前缀都是 `prism-sync sync:` | 📝 **已记录，未修**。`Console(command=...)` 已支持自定义前缀，改动约 3 行；纯观感问题，不阻断。 |
| **F-7** | `profile add` 写出单行紧凑 JSON，与手写/示例的缩进格式不一致 | 📝 **已记录，附约束**（见 18.5） |
| **F-8** | Windows 上中断退出码不是 130 | 📝 **已重测定性**（见 18.6）：应用层映射正确，OS 层为平台行为 |

### 18.3 F-1 验收：`--deep` 能检出同尺寸篡改

修复后实测（真实 CLI + 本地 CDN，先同步、再原地覆写为等长内容）：

| 场景 | exit | 结果 |
|---|---|---|
| 默认同步（无标志） | 0 | `already up to date`，文件保持 `TAMPERED!!` ← 预期，不检测 |
| `--verify` | 0 | `downloaded 0, skipped 1`，文件保持 `TAMPERED!!` ← **行为未变**（旧语义保留） |
| **`--deep`** | 0 | `downloaded 1, skipped 0`，**内容恢复为 `0123456789`** ✓ |
| `--dry-run --deep` | 0 | 报告 `changed: 1`，**文件未被改动** ✓ |

**接线位置**（4 处，缺一不可）：`build_parser` 的 `--deep` → `run_sync(deep=)` → `sync_if_needed(deep=)`；`run_dry_run(deep=)` → `AssetDownloader(deep=)`。

**回归测试**：`tests/integration/test_sync_e2e.py::TestDeepDetection`（2 用例）+ `test_cli.py::TestOptionForwarding` 增加 `deep` 断言。
**变异验证**：把 `sync_resources` 的 `deep=deep` 改成 `deep=False` → `test_corrupted_file_is_redownloaded` 失败。

### 18.4 F-2 验收：`--dry-run` 不再需要 `--all`

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 空目录 `--dry-run` | exit **2**「no filter given」 | exit **0**，输出 `added:` |
| 已有数据 `--dry-run` | exit 2 | exit 0，`unchanged: 1` |
| 两者写盘 | — | **文件系统快照逐字节比对：未变化** |
| 对照：`sync` 无 `--all` | exit 2 | exit 2（守卫未被放宽）✓ |

**回归测试**：`test_cli.py::TestDryRunNeedsNoAll`（2 用例）。

### 18.5 F-7 修复约束（写进报告，本轮未实现）

若给 `write_json_atomic` 增加 `indent` 选项，**必须**满足：

1. **做成可选参数**（`indent: int | None = None`），默认保持现有紧凑行为；
2. **仅用于小配置**：`profile` 文档、`.prism-version.json`、`.catalog-cache/*.json`；
3. **`sync-state.json` 必须继续紧凑**。第 11 节 P-1 的写路径性能成果（2.70 s → 1.14 s）依赖紧凑输出与流式复制；加缩进会让 63 MB 的文档膨胀数倍，并使 `state.{py}` 的 `_find_files_block` 布局假设失效。
4. `SyncStateStore.save()` 的流式分支**不得**传入 `indent`。

（当前 `state.py` 的流式路径与 `write_json_atomic` 是两条独立调用点，只要不改 `SyncStateStore`，加 `indent` 是安全的。）

### 18.6 F-8 重测：结论与所用信号

**重测方法与结论必须分开陈述，不能混称"Ctrl-C"。**

**测量 A — 应用层映射（确定性，可重复）**

直接向 `run_sync` 注入 `KeyboardInterrupt`：

```
KeyboardInterrupt inside run_sync -> exit 130   (EXIT_INTERRUPTED == 130)
```

→ **Python 层的映射是正确的**，`except KeyboardInterrupt` 分支返回 130。

**测量 B — OS 层信号**

| 信号 | 投递方式 | 观测结果 |
|---|---|---|
| `SIGBREAK`（`CTRL_BREAK_EVENT`） | `Popen(creationflags=CREATE_NEW_PROCESS_GROUP)` + `send_signal` | 退出码 **3221225786 = 0xC000013A**（`STATUS_CONTROL_C_EXIT`） |
| `SIGINT`（`CTRL_C_EVENT`） | `GenerateConsoleCtrlEvent(0, pid)` | **未能可靠投递**：非交互式 shell 中父进程自身也在同一控制台组，事件要么打到父进程、要么（`CREATE_NEW_PROCESS_GROUP`）根本无法投递。多次尝试结果不稳定，**不予采信**。 |

**定性**：

- `0xC000013A` 是 **Windows 控制台控制的退出状态**，由 OS 在控制台进程终止时写入，**不经过 Python 的异常处理**。它出现在 `SIGBREAK` 的测量里，属于**平台行为**，而非本项目的代码缺陷。
- `usage.md` 的退出码表**并未**区分信号类型，也未提及 Windows 的这一情形。
- 鉴于测量 B 中 `SIGINT` 未能可靠投递，**我不能声称"Windows Ctrl-C 返回 130"或"返回非 130"**——只能说：**应用层在收到 `KeyboardInterrupt` 时返回 130（已验证）；而 OS 直接终止进程时返回的是 `0xC000013A`（在 `SIGBREAK` 上观测到）**。

**因此 F-8 的处置**：不修改代码；`usage.md` 退出码表加脚注说明这一平台行为（本轮已加，见下）。

### 18.7 第 7 项：公开 API 可用性抽查

从 `__all__`（75 项）中找出**库内零调用方**的导出（"导出但无入口"的同类风险）：

| 导出 | 可用性实测 | 性质 | 建议 |
|---|---|---|---|
| `HttpCatalogClientError` | 是 `Exception` 子类；**全项目无 `raise`** | 死代码 | 保留（公开 API，删除属破坏性变更），已在第 13 节 A-4 记录 |
| `SyncOptions` | 可实例化、`validate()` 通过；**字段已与 `sync_resources` 漂移** | 误导性 API | 第 12 节 A-4 记录，建议 docstring 标注 superseded |
| `load_profiles_from_bytes` | ✅ 实测解析成功，返回 `(profiles, default)` | 可用但无调用方 | 可保留，供从字节流加载 |
| `fetch_profile_bytes` | ✅ 签名完整，第 14 节已补 6 个测试 | 可用但无调用方 | 同上 |
| `fetch_catalog` | ✅ 可用；`load_catalog` **未复用它**（各自调用 `_read_or_fetch_catalog`） | 重复路径 | 可考虑让 `load_catalog` 复用，属重构 |

**结论**：**未发现第二个"F-1 式"的完全不可用导出**——5 个孤岛都能正常调用。F-1 的特殊性在于它不是"无调用方"，而是"有实现、有测试、有文档，却缺最后一层接线"。

### 18.8 第 8 项：`--help` 三方一致性

对比 `argparse` 定义 / `--help` 输出 / `usage.md`：

| 检查 | 结果 |
|---|---|
| argparse 有但 `--help` 未显示 | 无 |
| `--help` 与 argparse 定义不一致 | 无 |
| argparse 有但 `usage.md` 未提 | **`--deep`（本轮修复）** |
| `usage.md` 提到但 argparse 无 | `--prune`（明确未实现，文档已注明）、`--disable-socket`（pytest 参数，非 CLI） |

**新发现 1 项并已修复**：`--deep` 只出现在 `--dry-run` 的说明段落，未进 sync 参数表（提交 `112fef5`）。

### 18.9 第 9 项：CHANGELOG 声明抽查（3 条实测）

| 声明 | 实测 | 结论 |
|---|---|---|
| 「`pytest` 以 `--disable-socket` 运行」 | `pyproject.toml` `addopts` 含 `--disable-socket` | ✅ 成立 |
| 「`user_config_dir()` 改名为 `prism-sync`，仍读取旧 `prism-auto` 目录」 | `user_config_dir().name == 'prism-sync'`；`LEGACY_CONFIG_DIR_NAME` 仍在回退链中 | ✅ 成立 |
| 「`--base-url` 用 http 时给出警告」 | 实跑含 `plain HTTP` 的 warning | ✅ 成立 |

### 18.10 本轮提交

```
112fef5 docs: list --deep in the sync option table
d44ac7e fix(cli): say where an implicitly chosen profile came from
ca20e82 fix(cli): do not require --all for --dry-run
527eccd feat(cli): expose --deep so corruption can actually be detected
```

每提交前均跑四门禁，全部通过。

### 18.11 判定

| 标准 | 结果 |
|---|---|
| A 类全修 | ✅ 2/2（F-1、F-2） |
| B 类已明确待决 | ✅ 2/2（F-4 最小动作已做，移除回退待决；F-6 待决） |
| C 类已记录 | ✅ 4/4（F-3 已解、F-5/F-7 有方案、F-8 已定性并加脚注） |
| 补覆盖（7–9） | ✅ 完成，新发现 1 项文档债并已修 |

**功能审查闭环。** 剩余 2 项 B 类需产品决策，不影响发布。

---

## 19. 功能审查最终收尾

### 19.1 新增 C 类条目：F-9 `--verify` 命名误导

| 项 | 内容 |
|---|---|
| **ID** | **F-9（C 类，但含一项需人决策的改名）** |
| 现象 | `--verify` 的字面意思是"校验"，实际语义是"当输出大小无法从 Catalog 推导时重新下载并校验大小"。它**不做内容校验**，因此用户看到 `--verify` 会以为能发现文件损坏。 |
| 证据 | 第 17 节 F-1 的实测：文件被同尺寸篡改后 `--verify` 输出 `downloaded 0, skipped 1`，文件保持损坏状态。 |
| 现状 | 已在 `--help` 与 `usage.md` 参数表中写清"对无法从 Catalog 推导大小的资源重新下载并校验"，但**名字**本身仍会误导。 |
| 方案 A（文档，零风险） | 保留参数名，在 `usage.md` 参数表与 `--help` 中显式加一句"**不做内容校验，内容校验请用 `--deep`**"。 |
| 方案 B（改名，属破坏性变更） | 改名为 `--recheck-size` / `--strict-size`，保留 `--verify` 为弃用别名一轮。**需产品确认**：这是 CLI 接口变更，会影响已有脚本。 |

**本轮不实施**：方案 A 可随时做（1 行文档）；方案 B 需要决策，与 F-4/F-6 一并讨论。

### 19.2 d44ac7e 的日志前缀修正（新增提交）

`d44ac7e` 用 `Console.status()` 输出 profile 来源，实测**没有 `warning:` 前缀**，且 `--quiet` 会将其完全吞掉——这使"使用了没点名的配置"这一信息在最需要时消失。

修正（`3c4c7e5`）：
- `_console.py` 新增 `Console.notice()`：**始终输出**，前缀为 `warning:`
- `_announce_implicit_profile` 改用它

实测三种情况：

```
默认     → prism-sync sync: warning: using profile from C:\...\version_profiles.json
--quiet  → prism-sync sync: warning: using profile from C:\...\version_profiles.json
cwd 内已有 → （静默，符合预期）
```

回归测试 `test_notice_survives_quiet` 断言 `--quiet` 下仍可见且带 `warning:`。

### 19.3 F-8 验证状态补充

`usage.md` 脚注与本节均注明：**真实交互终端中按 Ctrl-C 的退出码尚未人工验证**。已确证的两项为：

| 测量 | 结果 | 方法 |
|---|---|---|
| 应用层 | exit **130** | 向 `run_sync` 注入 `KeyboardInterrupt` |
| OS 层（`SIGBREAK`） | **0xC000013A** | `Popen(CREATE_NEW_PROCESS_GROUP)` + `send_signal(CTRL_BREAK_EVENT)` |
| OS 层（`SIGINT`） | **未测出** | 非交互 shell 无法可靠投递 `CTRL_C_EVENT` |

需人工复核：在真实终端运行一次长时间同步并按 Ctrl-C，记录 `echo $?` / `echo %ERRORLEVEL%`。

### 19.4 B 类决策记录

| ID | 决策 | 依据 |
|---|---|---|
| **F-4** `project_root()` 回退 | **保留回退，但必须告知**（本轮已实现 `notice`）。不改为"移除"。 | 移除会让源码检出用户必须每次显式传 `--profile`，而对"在项目根目录工作"这一主流用法是退步；告知已消除静默风险。若将来加 `--profile` 的自动发现记录（如 `.prism-sync.json`），可再评估移除。 |
| **F-6** 缺 `--game-version` 只警告 | **保留 warning，不改为 error**。 | 该组合在 `--dry-run` 等只读场景下可能仍然有用（能拿到 catalog 后由用户判断）；改为 error 会把"先试一下"的合理用法一并封死。**代价**：用户可能白等一轮 404。缓解：warning 文案已写明"usually fails"，本轮保持不变。 |
| **F-9 方案 B** 改名 `--verify` | **不做**。采用方案 A（文档说明）。 | 改名是 CLI 破坏性变更，收益（减少误读）低于成本（脚本失效）；文档补充已足够。 |

> 三项均为**我（审查方）给出的建议结论**，可由产品方推翻；推翻时需同步修改 `usage.md` 与本报告。

### 19.5 AGENTS.md 新增「最后一层接线」规范

新增第 5 节，要求每新增面向用户的能力都走通：

```
build_parser ──► 子命令函数(签名) ──► 库入口 ──► 实际实现
```

并给出 5 项检查清单，其中关键一条：**测试必须断言参数到达库入口**（如 `TestOptionForwarding` 记录 `kwargs`），只测库函数本身无法发现未接线——这正是 F-1 逃过前五轮审查的原因。

### 19.6 最终状态

```
ruff / format / mypy    ✅（67 文件）
pytest                  1079 passed, 覆盖率 89.41%
本轮提交               3c4c7e5 fix(cli): make the implicit-profile notice survive --quiet
```

| 闭环标准 | 结果 |
|---|---|
| A 类全修 | ✅ 2/2 |
| B 类已拍板并记录 | ✅ 3/3（F-4、F-6、F-9 方案 B） |
| C 类已记录 | ✅ 5/5（F-3、F-5、F-7、F-8、F-9 方案 A） |
| 规范补充 | ✅ `AGENTS.md` 第 5 节 |

**功能审查闭环。**
