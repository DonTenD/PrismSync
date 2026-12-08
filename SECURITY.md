# 安全策略

## 支持范围

| 版本 | 安全更新 |
|---|---|
| 0.3.x | ✅ |
| 0.2.x | ✅（仅严重问题） |
| ≤ 0.1 | ❌ |

## 报告漏洞

**请不要通过公开 Issue 报告安全问题。** 请使用仓库的
[GitHub Security Advisories](https://github.com/DonTenD/PrismSync/security/advisories/new)
私密提交，或邮件联系维护者（见 `pyproject.toml` 中的作者邮箱）。

报告中请包含：

- 受影响的版本与运行环境（OS / Python）；
- 最小复现步骤或 PoC；
- 影响评估（例如「可在输出目录外写入任意文件」）；
- 是否已在真实 CDN 上验证。

我们会在 7 天内确认收到，并在修复发布后于 `CHANGELOG.md` 中致谢（除非你要求匿名）。

## 安全边界（设计承诺）

PrismSync 会下载并写入游戏资源文件，因此以下边界属于**安全承诺**，
任何破坏它们的行为都应视为漏洞：

1. **路径约束**：catalog 提供的名字不能逃逸输出目录。实现见
   `catalog_client.sanitize_relative()` 与 `catalog_entry_to_asset()`：
   拒绝 `..`、绝对路径、盘符、Windows 保留名与非法字符，并在 `.resolve()`
   后校验 `is_relative_to(root_output)`。
2. **完整性**：落盘前必须校验 stored size、`x-goog-hash` MD5 或 ETag，
   转换后计算 SHA-256 并写入状态，供 `--deep` 复核。
3. **外部工具**：`hosttools` 以 `shell=False` 调用提取器，且只接受满足
   全部安全判据（40 位小写 hex、`confidence=high`、唯一候选等）的结果。
4. **不内置凭据**：仓库不包含任何设备凭据、账号或版本哈希；
   `version_profiles.json` 被 `.gitignore` 排除。

## 已知的非目标

- `--base-url` 允许指向任意 http(s) 主机（便于镜像与本地测试），
  **明文 http 不提供机密性**。生产环境请使用 https。
- 通过环境变量（`HTTP(S)_PROXY`）配置的代理默认生效；使用 `--no-proxy` 关闭。
- 本工具不负责游戏资源本身的授权与合规，见 `README.md` 的许可证说明。
