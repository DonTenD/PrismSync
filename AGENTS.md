# AGENTS.md — 开发规范

本文件面向所有向 PrismSync 提交代码的人（以及自动化代理）。它只约束
**怎么改**，不重复产品用法；用法见 [`README.md`](README.md) 与
[`usage.md`](usage.md)。

---

## 1. 环境

```bash
uv sync            # 创建 .venv 并以可编辑模式安装本项目
```

- Python **>= 3.11**（见 `.python-version`）。
- 依赖与工具链由 `uv` 管理；**不要**手工 `pip install`。
- 所有工具配置集中在 `pyproject.toml`，它是唯一权威入口。

## 2. 提交前必须通过的四个门禁

与 CI（`.github/workflows/ci.yml`）完全一致，本地先跑一遍：

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q
```

补充约定：

- **覆盖率不得低于 85%**（CI 用 `--cov-fail-under=85` 强制执行）。
  本地可用 `uv run pytest --cov` 查看逐文件缺口。
- `pytest` 默认带 `--disable-socket`：**任何测试一旦尝试真实联网就会失败**。
  需要监听本地端口时，只能通过 `tests/helpers/local_http_server.py::serve`，
  它只绑定 `127.0.0.1`。
- 不允许为了让门禁通过而削弱配置；确需放宽时必须在该处写明原因
  （参见 `pyproject.toml` 中 `tests.test_cli*` 的 mypy override）。

## 3. 代码规范

- **类型**：源码在 `mypy --strict` 下必须零错误；公开 API 全部带注解。
- **文档字符串**：Google 风格（`D` 规则集），说明「为什么」而不只是「做什么」。
- **异常**：不要裸 `except:`；捕获 `Exception` 时必须就近注释原因。
- **资源**：文件、HTTP 客户端、临时文件一律 `with` 或 `finally` 释放。
- **写入**：需要落盘的 JSON 走 `prism_sync._fsutil.write_json_atomic`
  （`mkstemp` + `os.replace`），不要直接 `write_text`。
- **路径安全**：来自 catalog 的名字必须先经
  `catalog_client.sanitize_relative()`，并校验 `is_relative_to(root)`。
- **编码**：所有文本读写显式 `encoding="utf-8"`。

## 4. 测试规范

- 用例分层：`tests/test_*.py`（单元）、`tests/integration/`（端到端）、
  `tests/test_*_boundaries.py`（边界与错误路径）。
- **禁止真实网络**：用 `tests/helpers/local_http_server.py` 或
  `httpx.MockTransport`。
- `tests/conftest.py` 有一条 autouse fixture，把 CLI 默认路径与远端版本查询
  重定向到临时目录与固定值。**不要绕过它**；需要真实行为时显式 monkeypatch。
- 回归测试至少覆盖：新分支的成功路径、失败路径，以及「不该发生时没有发生」
  （例如 `test_plan.py::TestClassificationCost` 断言 `--force` 不触发 `stat`）。
- 测试函数简短，命名描述行为；不必给测试写 docstring（已 per-file ignore）。

## 5. 提交与分支

- 提交信息遵循 Conventional Commits：
  `feat(scope): ...`、`fix(scope): ...`、`docs: ...`、`test: ...`、`chore: ...`。
- 一个提交只做一件事；重构与行为变更分开提交。
- 不得提交本地运行时数据：`assets/`、`.catalog-cache/`、`version_profiles.json`、
  `sync-state.json` 均已在 `.gitignore` 中排除。
- 新增测试目录、`py.typed` 等文件必须 **`git add` 后再提交**，
  否则 CI 不会运行它们。

## 6. 文档

- 行为变化 → 更新 `CHANGELOG.md`（Keep a Changelog 格式）。
- 用法变化 → 更新 `usage.md`；退出码表必须与 `prism_sync/_console.py` 一致。
- 过程性审计/复核文档放入 `docs/audits/`，不要堆在仓库根目录。
- 引用其他文件前先确认文件存在（CI 不检查死链，只能靠人）。

## 7. 安全底线

- 不引入设备工具链（Frida、adb）作为库依赖；外部提取器只能通过
  `hosttools.extract_android_version_hash()` 调用，且必须通过其 8 条判据。
- 不在日志中输出 profile 的 `versionHash` 之外的敏感信息。
- 下载内容必须经过 size / MD5 / SHA-256 校验后才 `os.replace` 到最终路径。
