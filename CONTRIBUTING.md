# 参与贡献

感谢你花时间改进 PrismSync。开始之前请先读 [`AGENTS.md`](AGENTS.md)——
它列了环境、门禁、代码与测试规范；本文件只给最短路径。

## 快速开始

```bash
git clone https://github.com/DonTenD/PrismSync.git
cd PrismSync
uv sync

# 四条门禁（与 CI 完全一致）
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy
uv run pytest -q
```

## 提交前检查清单

- [ ] 四个门禁全绿
- [ ] 新行为有对应测试（成功路径 + 失败路径）
- [ ] 覆盖率未下降（`uv run pytest --cov`，CI 要求 ≥ 85%）
- [ ] 没有测试尝试真实联网（`pytest` 默认 `--disable-socket`）
- [ ] `CHANGELOG.md` 已更新（行为/用法变化时）
- [ ] 相关文档（`README.md` / `usage.md`）已同步
- [ ] 新增文件已 `git add`（未跟踪的测试目录不会被 CI 执行）

## 提交信息

遵循 [Conventional Commits](https://www.conventionalcommits.org/)：

```
feat(sync): resume interrupted downloads across runs
fix(cli): keep --dry-run from writing the catalog cache
docs: document the exit code table
test(catalog): cover truncated varint input
chore(deps): bump httpx lower bound
```

## 报告问题

- 功能缺陷 / 改进建议 → GitHub Issues
- **安全问题** → 请走 [`SECURITY.md`](SECURITY.md) 的私密渠道，不要开公开 Issue
