# PrismSync v0.3.0 增量同步与异常恢复测试方案审计报告

## 执行摘要

**审计结论：✅ 可行性高，风险可控**

当前 PrismSync v0.2.0 实现具备良好的架构基础，支持增量同步和异常恢复的核心功能。通过合成 Catalog 和临时目录测试，可以安全地验证所有 v0.3.0 目标场景，无需触及已验收的真实资源。

**关键发现**：
- 现有测试套件包含 **828 个测试用例**，覆盖率高
- 核心功能（下载、恢复、状态管理）测试覆盖完整
- 但 **版本回退** 和 **磁盘空间不足** 场景完全缺失测试
- **Catalog 变化精确检测** 需要更多集成测试
- 现有 `catalog_builder.py` 和 `local_http_server.py` 提供了优秀的测试基础设施

**测试基础设施优势**：
- ✅ `SyntheticCatalog`: 可以生成任意结构的合成 catalog
- ✅ `LocalHttpServer`: 本地 HTTP 服务器，支持延迟、错误注入
- ✅ `FakeHttpClient`: 可编脚本的 HTTP 客户端，支持异常注入
- ✅ 临时目录管理: 所有测试使用 pytest 的 tmp_path
- ✅ 完整的模型支持: CatalogEntry、CatalogAsset、SyncResult 等

**建议测试策略**：
1. 复用现有的 `SyntheticCatalog` 生成不同版本的 catalog
2. 使用 `LocalHttpServer` 模拟各种网络条件
3. 使用 pytest 的 tmp_path 确保测试隔离
4. 通过 mock 注入磁盘空间不足等系统级错误
5. 所有测试都使用合成数据，不触及真实资源

---

## 1. 当前实现能力分析

### 1.1 已实现的核心能力

#### ✅ Catalog 变更检测
- **catalog_fingerprint()** (`catalog_client.py:127-145`): 使用 SHA-256 对 catalog tree 的 assetinfo 结构进行哈希，确保 catalog 变更可被检测
- **check_version()** (`version.py:548-603`): 比较本地和远程 resourceVersion，支持 gameVersion、resourceVersion、selection 的完整检查
- **sync_if_needed()** (`sync.py:248-320`): 基于版本检查决定是否同步，避免不必要的重复下载

**能力评估**：✅ **完整支持**
- 可以检测新版本的 catalog 变更
- 支持 resourceVersion 和 catalogFingerprint 的双重验证
- 版本回退场景需要额外验证

#### ✅ 下载中断恢复
- **_prepare_resume()** (`downloader.py:432-468`): 检查 `.part.raw` 和 `.part.json` 文件，验证中断下载的完整性
- **_download_raw()** (`downloader.py:470-617`): 支持 Range 请求（HTTP 206），从中断点继续下载
- **resume 参数**: 在 AssetDownloader 和 sync_resources 中均可配置
- **部分文件保留**: 下载中断时保留 `.part.raw` 和 `.part.json`，下次可恢复

**能力评估**：✅ **完整支持**
- 支持 HTTP Range 请求
- 验证 ETag 一致性防止服务器端文件变更
- 定期刷新元数据文件（每 8MB 或 2 秒）
- 最大重试次数可配置

#### ✅ 版本回退处理
- **check_version()**: 检测 gameVersion 和 resourceVersion 变更
- **版本标记独立**: `.prism-version.json` 与 sync-state.json 分离，允许灵活的版本管理
- **catalogFingerprint**: 每个版本有唯一指纹，可用于验证版本一致性

**能力评估**：⚠️ **部分支持，需要验证**
- 版本检查逻辑完整
- 但从新版本回退到旧版本时，需要验证是否会正确处理已删除的资源
- 需要测试旧版本 catalog 中不存在的资源如何被处理

#### ✅ 磁盘空间不足处理
- **原子写入**: 使用 `write_json_atomic()` 确保状态文件完整性
- **临时文件**: 下载过程使用 `.part.tmp` 临时文件，成功后原子重命名
- **错误处理**: 下载失败时清理临时文件

**能力评估**：⚠️ **基础支持，需要增强**
- 文件写入使用原子操作
- 但缺少磁盘空间检查机制
- 大文件下载中断后，部分文件可能占用大量空间

#### ✅ 部分下载失败恢复
- **_snapshot_files()** (`sync.py:74-86`): 合并当前结果与之前的状态记录
- **状态保留**: 失败的下载不会覆盖之前成功的状态
- **重试机制**: HttpClient 支持配置重试次数

**能力评估**：✅ **完整支持**
- 失败的资源在下次同步时会重新尝试
- 成功的资源状态被保留
- 支持配置重试策略

#### ✅ 异常退出保护
- **stop_event**: 线程安全的取消机制
- **原子操作**: 状态文件和版本标记使用原子写入
- **临时文件清理**: 下载中断时清理 `.part.*` 文件

**能力评估**：✅ **完整支持**
- KeyboardInterrupt 会触发 stop_event
- 状态文件仅在完全成功时写入
- 部分完成的同步不会写入版本标记

### 1.2 架构优势

1. **分层设计**: catalog 发现、下载、状态管理各司其职
2. **不可变数据**: 使用 dataclass 和 frozen=True 确保数据一致性
3. **原子操作**: 关键文件写入使用原子操作
4. **错误隔离**: 单个资源下载失败不影响其他资源
5. **可测试性**: 依赖注入设计，便于 mock 测试

### 1.3 现有测试覆盖

| 场景 | 覆盖状态 | 测试文件 | 备注 |
|------|----------|----------|------|
| 下载中断恢复 | ✅ 完整 | `test_downloader.py` | `test_resume_sends_range_and_appends` 等 |
| 取消下载 | ✅ 完整 | `test_downloader.py` | `test_download_cancelled_keeps_parts` |
| 批量取消 | ✅ 完整 | `test_download_assets.py` | `test_callback_exception_propagates_and_cancels` 等 |
| 版本检查 | ✅ 完整 | `test_version.py` | `check_version` 完整覆盖 |
| 状态快照 | ✅ 完整 | `test_state.py` | 读写、原子性、兼容性 |
| 部分失败恢复 | ⚠️ 部分 | `test_sync.py` | 需要更多场景 |
| 版本回退 | ❌ 缺失 | - | 需要新增测试 |
| 磁盘空间不足 | ❌ 缺失 | - | 需要新增测试 |

---

## 2. 六类场景的现有测试覆盖情况

### 2.1 Catalog 变化识别（新增、修改、删除资源）

**当前覆盖**：
- ✅ `test_catalog_fingerprint.py`: catalog 指纹计算测试
- ✅ `test_catalog_client.py`: catalog 发现和加载测试
- ✅ `test_sync.py`: 同步流程测试

**缺失测试**：
1. **资源新增**: 新版本 catalog 中新增的资源是否被正确识别和下载
2. **资源修改**: 现有资源在新版本中被修改（checksum/size 变更）是否被重新下载
3. **资源删除**: 旧版本中的资源在新版本中被删除是否被正确处理
4. **catalog 结构变化**: 新增/删除子 catalog 是否被正确处理

**风险评估**：中等
- 当前实现依赖 catalog_fingerprint 变化来触发重新同步
- 但缺乏对单个资源变化的精确跟踪

### 2.2 下载中断后恢复

**当前覆盖**：
- ✅ `test_downloader.py::TestResume`: 完整的恢复测试套件
  - `test_resume_sends_range_and_appends`: 验证 Range 请求
  - `test_metadata_without_raw_part_does_not_resume`: 验证元数据完整性检查
  - `test_resume_false_discards_parts_before_download`: 验证 resume=False 行为
  - `test_matching_etag_allows_resume`: 验证 ETag 一致性检查
  - `test_download_cancelled_keeps_parts`: 验证中断后保留部分文件
  - `test_missing_response_etag_does_not_fail_resume`: 验证 ETag 缺失时的回退

**缺失测试**：
1. **多次中断恢复**: 同一个文件多次中断后的恢复
2. **服务器端文件变更**: 恢复时服务器端文件已变更（ETag 不匹配）
3. **网络中断后重连**: 模拟网络中断后的恢复
4. **大文件恢复**: 大文件（>1GB）的恢复测试

**风险评估**：低
- 核心恢复逻辑已完整覆盖
- 需要补充边界场景测试

### 2.3 版本回退处理

**当前覆盖**：
- ❌ **无专门测试**

**缺失测试**：
1. **从新版本回退到旧版本**: 验证旧版本 catalog 的加载
2. **资源冲突**: 新版本资源与旧版本资源路径冲突处理
3. **状态一致性**: 回退后 sync-state.json 的一致性
4. **版本标记**: 回退后 .prism-version.json 的更新

**风险评估**：高
- 这是一个未被验证的场景
- 需要特别关注，因为涉及到资源的删除和替换

### 2.4 磁盘空间不足处理

**当前覆盖**：
- ❌ **无专门测试**

**缺失测试**：
1. **下载中磁盘空间不足**: 模拟下载过程中磁盘空间耗尽
2. **状态文件写入失败**: sync-state.json 写入时磁盘空间不足
3. **部分文件清理**: 磁盘空间不足时部分文件的清理
4. **空间检查**: 下载前的可用空间检查

**风险评估**：中等
- 当前实现缺乏主动的空间检查
- 依赖 OS 报错后的被动处理

### 2.5 部分下载失败后的恢复

**当前覆盖**：
- ✅ `test_sync.py`: 同步流程测试
- ✅ `test_downloader.py`: 单个下载失败测试
- ⚠️ `test_download_assets.py`: 批量下载测试

**缺失测试**：
1. **混合结果**: 部分成功、部分失败的批量下载恢复
2. **状态合并**: 失败后重新下载时，成功资源的状态保留
3. **重试策略**: 不同重试策略下的恢复行为
4. **网络错误恢复**: 网络错误导致的失败后的恢复

**风险评估**：低
- 核心逻辑已覆盖
- 需要补充集成测试

### 2.6 异常退出保护

**当前覆盖**：
- ✅ `test_cli.py`: CLI 中断测试
  - `test_keyboard_interrupt_returns_130`: 验证中断返回码
  - `test_client_closed_after_interrupt`: 验证资源清理
- ✅ `test_download_assets.py`: 批量下载中断测试
  - `test_callback_exception_propagates_and_cancels`: 回调异常处理
  - `test_completed_results_survive_cancellation`: 完成结果保留
  - `test_running_task_reports_download_cancelled`: 运行中任务取消
  - `test_ordinary_exceptions_preserved_during_cancel`: 异常保留
  - `test_cancelled_before_any_task_starts`: 启动前取消

**缺失测试**：
1. **进程崩溃恢复**: 模拟进程崩溃后的恢复（非正常退出）
2. **系统重启恢复**: 系统重启后的恢复
3. **多进程并发**: 多个 PrismSync 进程并发运行时的状态一致性

**风险评估**：低
- 核心异常处理已完整覆盖
- 进程级别的崩溃恢复需要 OS 级别测试

---

## 3. 缺失的测试用例

### 3.1 高优先级缺失测试

#### 🔴 版本回退测试
```python
# 测试用例示例
def test_downgrade_from_newer_to_older_version(tmp_path, synthetic_catalog):
    """从新版本回退到旧版本时，旧版本资源被正确加载。"""
    # 1. 创建旧版本 catalog（v1.0，资源 A、B）
    # 2. 创建新版本 catalog（v2.0，资源 A、B、C）
    # 3. 同步 v2.0
    # 4. 回退到 v1.0
    # 5. 验证：资源 C 被删除或忽略，资源 A、B 保留
    # 6. 验证 sync-state.json 仅包含 v1.0 资源
    pass

def test_downgrade_with_resource_conflict(tmp_path, synthetic_catalog):
    """回退时，新版本修改的资源被旧版本替换。"""
    # 1. 创建 v1.0（资源 A: checksum_X）
    # 2. 创建 v2.0（资源 A: checksum_Y）
    # 3. 同步 v2.0
    # 4. 回退到 v1.0
    # 5. 验证：资源 A 被重新下载为 checksum_X 版本
    pass
```

#### 🔴 磁盘空间不足测试
```python
# 测试用例示例
def test_download_fails_when_disk_full(tmp_path, monkeypatch):
    """磁盘空间不足时下载失败，不破坏现有状态。"""
    # 1. 模拟磁盘空间不足（mock Path.write_bytes）
    # 2. 尝试下载大文件
    # 3. 验证：下载失败，异常被捕获
    # 4. 验证：现有文件未被破坏
    # 5. 验证：sync-state.json 未被更新
    pass

def test_partial_download_cleanup_on_disk_full(tmp_path, monkeypatch):
    """磁盘空间不足时，部分下载文件被清理。"""
    # 1. 开始下载大文件
    # 2. 中途磁盘空间不足
    # 3. 验证：.part.raw 和 .part.json 文件被清理
    pass
```

### 3.2 中优先级缺失测试

#### 🟡 Catalog 变化精确检测
```python
# 测试用例示例
def test_detect_added_resources(tmp_path, synthetic_catalog):
    """新版本中新增的资源被正确识别和下载。"""
    # 1. 创建 v1.0（资源 A、B）
    # 2. 创建 v2.0（资源 A、B、C）
    # 3. 从 v1.0 同步
    # 4. 更新到 v2.0
    # 5. 验证：仅资源 C 被下载
    pass

def test_detect_modified_resources(tmp_path, synthetic_catalog):
    """修改的资源被重新下载。"""
    # 1. 创建 v1.0（资源 A: checksum_X）
    # 2. 创建 v2.0（资源 A: checksum_Y）
    # 3. 从 v1.0 同步
    # 4. 更新到 v2.0
    # 5. 验证：资源 A 被重新下载
    pass

def test_detect_removed_resources(tmp_path, synthetic_catalog):
    """删除的资源在 sync-state 中被移除。"""
    # 1. 创建 v1.0（资源 A、B、C）
    # 2. 创建 v2.0（资源 A、B）
    # 3. 从 v1.0 同步
    # 4. 更新到 v2.0
    # 5. 验证：sync-state.json 中不再包含资源 C
    pass
```

#### 🟡 多次中断恢复
```python
# 测试用例示例
def test_multiple_interruptions_and_resume(tmp_path):
    """同一个文件多次中断后仍能正确恢复。"""
    # 1. 开始下载大文件
    # 2. 中断 1：下载 25%
    # 3. 恢复：继续下载到 50%
    # 4. 中断 2：下载到 50%
    # 5. 恢复：继续下载到 75%
    # 6. 中断 3：下载到 75%
    # 7. 恢复：完成下载
    # 8. 验证：文件完整，checksum 正确
    pass
```

### 3.3 低优先级缺失测试

#### 🟢 网络错误恢复
```python
# 测试用例示例
def test_recovery_after_network_error(tmp_path):
    """网络错误后重新下载成功。"""
    # 1. 配置 HttpClient 重试次数
    # 2. 模拟网络错误（TimeoutError）
    # 3. 验证：重试后下载成功
    pass
```

#### 🟢 并发下载边界
```python
# 测试用例示例
def test_concurrent_downloads_with_mixed_outcomes(tmp_path):
    """并发下载中部分成功、部分失败的处理。"""
    # 1. 同时下载 10 个文件
    # 2. 5 个成功，3 个失败，2 个被取消
    # 3. 验证：成功的文件状态被保存
    # 4. 验证：失败的文件在下次同步时重试
    pass
```

---

## 4. 潜在生产环境风险

### 4.1 高风险项

#### 🔴 版本回退时的资源冲突
**风险描述**：
当从新版本回退到旧版本时，如果新版本中修改了某些资源（例如，资源 A 在 v2.0 中被更新），回退到 v1.0 时，这些资源可能不会被正确替换回旧版本。

**可能影响**：
- 用户可能看到混合版本的资源
- 游戏可能无法正常运行
- 状态文件可能包含不一致的信息

**缓解措施**：
1. 在版本回退时，强制重新下载所有资源（force=True）
2. 或者实现智能检测：比较 catalog 中的 checksum，如果不匹配则重新下载
3. 在 sync-state.json 中记录版本信息，回退时清空不兼容的状态

#### 🔴 磁盘空间不足时的数据损坏
**风险描述**：
在下载大文件时，如果磁盘空间突然不足，可能会导致部分写入的文件被保留，占用空间并可能导致后续同步失败。

**可能影响**：
- 磁盘空间被部分文件占用，无法进行其他操作
- 后续同步可能反复失败
- 用户需要手动清理部分文件

**缓解措施**：
1. 下载前检查可用磁盘空间
2. 为大文件下载预留额外空间（例如 10% buffer）
3. 磁盘空间不足时，自动清理临时文件
4. 提供清理命令清除所有部分文件

### 4.2 中风险项

#### 🟡 Catalog 指纹碰撞
**风险描述**：
虽然 SHA-256 碰撞概率极低，但理论上存在可能。如果两个不同的 catalog tree 产生相同的指纹，可能会导致错误的同步决策。

**可能影响**：
- 错误地认为 catalog 未变更
- 资源可能不被更新

**缓解措施**：
1. 除了 catalogFingerprint，还验证 resourceVersion
2. 在同步前验证 catalog 的 checksum
3. 记录 catalog 的详细信息用于诊断

#### 🟡 并发同步冲突
**风险描述**：
多个 PrismSync 实例同时运行时，可能会导致状态文件冲突或资源文件冲突。

**可能影响**：
- 状态文件被覆盖
- 资源文件被多个进程同时写入
- 同步结果不确定

**缓解措施**：
1. 使用文件锁（file lock）防止并发写入
2. 检测其他进程的同步状态
3. 提供警告或错误信息

### 4.3 低风险项

#### 🟢 网络中断后的状态不一致
**风险描述**：
网络中断后，部分资源可能已下载但状态未更新，导致下次同步时重复下载。

**可能影响**：
- 重复下载，浪费带宽和时间
- 但不会导致数据损坏

**缓解措施**：
1. 使用原子操作确保状态和文件的一致性
2. 在下载完成后立即更新状态
3. 提供检查命令验证同步状态

---

## 5. 推荐实施顺序

### Phase 1: 核心功能验证（高优先级，2-3 天）

#### 目标：验证现有实现的正确性

1. **Catalog 变化检测测试**
   - 新增资源检测
   - 修改资源检测
   - 删除资源检测
   - Catalog 结构变化检测

2. **版本回退测试**
   - 简单回退（新版本 → 旧版本）
   - 资源冲突回退
   - 状态一致性验证

3. **部分失败恢复测试**
   - 混合结果批量下载
   - 状态合并验证
   - 重试策略验证

**预期产出**：
- 15-20 个新测试用例
- 覆盖所有核心场景
- 发现并修复潜在 bug

### Phase 2: 边界场景测试（中优先级，2-3 天）

#### 目标：验证边界条件和异常情况

1. **多次中断恢复测试**
   - 同一文件多次中断
   - 不同文件多次中断
   - 网络中断模拟

2. **磁盘空间测试**
   - 空间不足时的下载失败
   - 部分文件清理
   - 空间检查机制

3. **网络错误恢复测试**
   - 超时重试
   - 连接错误重试
   - 服务器错误重试

**预期产出**：
- 10-15 个新测试用例
- 覆盖边界场景
- 增强错误处理

### Phase 3: 性能和可靠性测试（低优先级，1-2 天）

#### 目标：验证性能和可靠性

1. **大文件测试**
   - >1GB 文件的下载和恢复
   - 内存使用测试
   - 磁盘 I/O 测试

2. **并发测试**
   - 高并发下载（16 个 jobs）
   - 资源竞争测试
   - 内存使用测试

3. **长时间运行测试**
   - 连续运行多小时
   - 内存泄漏检查
   - 资源泄漏检查

**预期产出**：
- 5-10 个新测试用例
- 性能基准数据
- 可靠性验证

### Phase 4: 集成和端到端测试（可选，1-2 天）

#### 目标：端到端验证

1. **完整同步流程测试**
   - 从版本检查到下载完成
   - 状态文件验证
   - 版本标记验证

2. **多版本切换测试**
   - 多个版本之间的切换
   - 状态一致性验证
   - 资源完整性验证

**预期产出**：
- 5-8 个端到端测试
- 完整流程验证

---

## 6. 是否需要生产代码修改

### ✅ 需要修改的项

#### 6.1 版本回退支持
**问题**：当前实现在版本回退时，可能不会正确处理资源冲突。

**建议修改**：
1. 在 `check_version()` 中添加版本回退检测
2. 在 `sync_resources()` 中添加强制重新下载选项
3. 在 `sync_if_needed()` 中处理版本回退场景

**代码位置**：
- `version.py:check_version()`
- `sync.py:sync_resources()`
- `sync.py:sync_if_needed()`

#### 6.2 磁盘空间检查
**问题**：当前实现缺乏主动的磁盘空间检查。

**建议修改**：
1. 在下载前检查可用磁盘空间
2. 为大文件下载预留 buffer 空间
3. 磁盘空间不足时自动清理临时文件

**代码位置**：
- `downloader.py:AssetDownloader.download()`
- `sync.py:sync_resources()`

#### 6.3 并发同步保护
**问题**：多个进程同时运行时可能导致冲突。

**建议修改**：
1. 添加文件锁机制
2. 检测其他进程的同步状态
3. 提供并发保护选项

**代码位置**：
- 新建 `locking.py` 模块
- `sync.py:sync_resources()`

### ❌ 不需要修改的项

1. **下载中断恢复**：当前实现已完整支持
2. **部分下载失败恢复**：当前实现已完整支持
3. **异常退出保护**：当前实现已完整支持
4. **Catalog 变化检测**：当前实现已完整支持

---

## 7. 建议的 v0.3.0 开发阶段划分

### Stage 1: 测试基础设施准备（1 天）

**目标**：准备合成 Catalog 和测试环境

1. **完善 `catalog_builder.py`**
   - 添加更多资源类型支持
   - 添加 catalog 变更生成工具
   - 添加版本回退场景生成工具

2. **创建测试辅助工具**
   - 磁盘空间模拟工具
   - 网络错误模拟工具
   - 进程中断模拟工具

3. **设置测试环境**
   - 临时目录管理
   - 合成 CDN 服务器
   - 状态验证工具

**交付物**：
- 完善的测试辅助工具
- 合成 Catalog 生成器
- 测试环境设置脚本

### Stage 2: 核心功能测试（3-4 天）

**目标**：实现 Phase 1 的测试用例

1. **Catalog 变化检测**
   - 实现资源新增、修改、删除的测试
   - 验证 catalog_fingerprint 的正确性
   - 测试版本检查逻辑

2. **版本回退测试**
   - 实现版本回退场景测试
   - 验证资源冲突处理
   - 测试状态一致性

3. **部分失败恢复测试**
   - 实现混合结果批量下载测试
   - 验证状态合并逻辑
   - 测试重试策略

**交付物**：
- 30-40 个新测试用例
- 核心功能验证报告
- 发现的 bug 列表和修复

### Stage 3: 边界场景测试（2-3 天）

**目标**：实现 Phase 2 的测试用例

1. **多次中断恢复**
   - 实现多次中断场景测试
   - 验证恢复逻辑的健壮性

2. **磁盘空间测试**
   - 实现空间不足场景测试
   - 验证清理机制

3. **网络错误恢复**
   - 实现网络错误场景测试
   - 验证重试机制

**交付物**：
- 20-25 个新测试用例
- 边界场景验证报告
- 需要的代码修改

### Stage 4: 生产代码修改（2-3 天）

**目标**：实现必要的生产代码修改

1. **版本回退支持**
   - 修改 `check_version()` 添加回退检测
   - 修改 `sync_resources()` 添加强制重新下载选项
   - 修改 `sync_if_needed()` 处理回退场景

2. **磁盘空间检查**
   - 添加下载前空间检查
   - 添加自动清理机制

3. **并发保护**
   - 添加文件锁机制
   - 添加并发检测

**交付物**：
- 生产代码修改
- 单元测试更新
- 集成测试验证

### Stage 5: 集成和验收（2-3 天）

**目标**：端到端验证和验收

1. **集成测试**
   - 运行所有测试用例
   - 验证测试覆盖率
   - 发现并修复集成问题

2. **性能测试**
   - 运行性能基准测试
   - 验证内存使用
   - 验证 CPU 使用

3. **验收测试**
   - 运行真实环境验证
   - 验证所有 v0.3.0 目标
   - 生成最终报告

**交付物**：
- 完整的测试套件
- 性能测试报告
- v0.3.0 验收报告

---

## 8. 详细测试用例清单

### 8.1 Catalog 变化检测测试（12 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 1 | `test_catalog_fingerprint_detects_added_resource` | 高 | 低 | `catalog_fingerprint` | 新增资源时指纹变化 |
| 2 | `test_catalog_fingerprint_detects_modified_resource` | 高 | 低 | `catalog_fingerprint` | 修改资源时指纹变化 |
| 3 | `test_catalog_fingerprint_detects_removed_resource` | 高 | 低 | `catalog_fingerprint` | 删除资源时指纹变化 |
| 4 | `test_catalog_fingerprint_detects_new_catalog` | 高 | 低 | `catalog_fingerprint` | 新增子 catalog 时指纹变化 |
| 5 | `test_catalog_fingerprint_detects_removed_catalog` | 高 | 低 | `catalog_fingerprint` | 删除子 catalog 时指纹变化 |
| 6 | `test_catalog_fingerprint_unchanged_for_identical_catalog` | 高 | 低 | `catalog_fingerprint` | 相同 catalog 指纹一致 |
| 7 | `test_sync_detects_added_resources` | 高 | 中 | `sync_if_needed` | 同步时检测新增资源 |
| 8 | `test_sync_detects_modified_resources` | 高 | 中 | `sync_if_needed` | 同步时检测修改资源 |
| 9 | `test_sync_detects_removed_resources` | 高 | 中 | `sync_if_needed` | 同步时检测删除资源 |
| 10 | `test_sync_skips_unchanged_resources` | 高 | 中 | `sync_if_needed` | 同步时跳过未变化资源 |
| 11 | `test_catalog_structure_change_handling` | 中 | 中 | `discover_catalog_tree` | catalog 结构变化处理 |
| 12 | `test_catalog_entry_order_independence` | 中 | 低 | `catalog_fingerprint` | 资源顺序不影响指纹 |

### 8.2 下载中断恢复测试（8 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 13 | `test_resume_after_single_interruption` | 高 | 中 | `AssetDownloader` | 单次中断后恢复 |
| 14 | `test_resume_after_multiple_interruptions` | 高 | 中 | `AssetDownloader` | 多次中断后恢复 |
| 15 | `test_resume_with_etag_change` | 高 | 中 | `AssetDownloader` | ETag 变更时的恢复 |
| 16 | `test_resume_without_etag` | 中 | 中 | `AssetDownloader` | 无 ETag 时的恢复 |
| 17 | `test_resume_large_file` | 中 | 高 | `AssetDownloader` | 大文件（>1GB）恢复 |
| 18 | `test_resume_with_network_error` | 中 | 中 | `AssetDownloader` | 网络错误后恢复 |
| 19 | `test_resume_partial_metadata_cleanup` | 中 | 中 | `AssetDownloader` | 部分元数据清理 |
| 20 | `test_resume_discards_parts_on_force` | 中 | 低 | `AssetDownloader` | force=True 时丢弃部分文件 |

### 8.3 版本回退测试（10 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 21 | `test_downgrade_simple` | 高 | 中 | `sync_if_needed` | 简单版本回退 |
| 22 | `test_downgrade_with_added_resources` | 高 | 中 | `sync_if_needed` | 回退时新增资源被删除 |
| 23 | `test_downgrade_with_modified_resources` | 高 | 中 | `sync_if_needed` | 回退时修改资源被替换 |
| 24 | `test_downgrade_with_removed_resources` | 高 | 中 | `sync_if_needed` | 回退时删除资源被恢复 |
| 25 | `test_downgrade_preserves_old_resources` | 高 | 中 | `sync_if_needed` | 回退时旧资源被保留 |
| 26 | `test_downgrade_state_consistency` | 高 | 中 | `SyncStateStore` | 回退后状态一致性 |
| 27 | `test_downgrade_version_marker` | 高 | 中 | `write_local_version` | 回退后版本标记更新 |
| 28 | `test_downgrade_catalog_fingerprint` | 高 | 中 | `catalog_fingerprint` | 回退后指纹验证 |
| 29 | `test_downgrade_with_selection` | 中 | 中 | `Selection` | 回退时选择器处理 |
| 30 | `test_downgrade_cross_version_check` | 高 | 中 | `check_version` | 跨版本检查 |

### 8.4 磁盘空间不足测试（8 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 31 | `test_download_fails_on_disk_full` | 高 | 中 | `AssetDownloader` | 磁盘空间不足时下载失败 |
| 32 | `test_partial_file_cleanup_on_disk_full` | 高 | 中 | `AssetDownloader` | 空间不足时部分文件清理 |
| 33 | `test_state_not_written_on_disk_full` | 高 | 中 | `SyncStateStore` | 空间不足时状态文件不写入 |
| 34 | `test_marker_not_written_on_disk_full` | 高 | 中 | `write_local_version` | 空间不足时标记不写入 |
| 35 | `test_disk_space_check_before_download` | 中 | 中 | `AssetDownloader` | 下载前空间检查 |
| 36 | `test_disk_space_buffer` | 中 | 中 | `AssetDownloader` | 为大文件预留 buffer 空间 |
| 37 | `test_auto_cleanup_on_disk_full` | 中 | 高 | `AssetDownloader` | 空间不足时自动清理 |
| 38 | `test_disk_full_recovery` | 中 | 中 | `AssetDownloader` | 空间恢复后继续下载 |

### 8.5 部分下载失败恢复测试（8 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 39 | `test_partial_failure_preserves_successful` | 高 | 中 | `sync_resources` | 部分失败时成功资源被保留 |
| 40 | `test_partial_failure_state_merging` | 高 | 中 | `_snapshot_files` | 失败后状态合并 |
| 41 | `test_partial_failure_retry` | 高 | 中 | `sync_if_needed` | 失败后重试 |
| 42 | `test_partial_failure_with_resume` | 高 | 中 | `AssetDownloader` | 失败后恢复下载 |
| 43 | `test_all_failed_no_marker` | 中 | 中 | `sync_if_needed` | 全部失败时不写标记 |
| 44 | `test_mixed_outcomes_state` | 中 | 中 | `SyncStateStore` | 混合结果的状态记录 |
| 45 | `test_failure_does_not_clobber_existing` | 中 | 中 | `sync_resources` | 失败不覆盖现有状态 |
| 46 | `test_partial_failure_catalog_cache` | 中 | 中 | `catalog_client` | 部分失败时 catalog 缓存 |

### 8.6 异常退出保护测试（6 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 47 | `test_keyboard_interrupt_cleanup` | 高 | 中 | `sync_resources` | KeyboardInterrupt 时清理 |
| 48 | `test_exception_propagates` | 高 | 中 | `sync_resources` | 异常传播 |
| 49 | `test_no_marker_on_exception` | 高 | 中 | `sync_if_needed` | 异常时不写标记 |
| 50 | `test_no_state_on_exception` | 高 | 中 | `sync_resources` | 异常时不写状态 |
| 51 | `test_partial_results_survive_exception` | 中 | 中 | `download_assets` | 异常时部分结果保留 |
| 52 | `test_cleanup_temp_files_on_exception` | 中 | 中 | `AssetDownloader` | 异常时清理临时文件 |

### 8.7 并发和性能测试（6 个测试用例）

| # | 测试用例 | 优先级 | 复杂度 | 依赖 | 备注 |
|---|----------|--------|--------|------|------|
| 53 | `test_concurrent_downloads_max_jobs` | 中 | 中 | `download_assets` | 最大 jobs 数测试 |
| 54 | `test_concurrent_downloads_mixed_outcomes` | 中 | 中 | `download_assets` | 并发下载混合结果 |
| 55 | `test_memory_usage_large_files` | 低 | 高 | `AssetDownloader` | 大文件内存使用 |
| 56 | `test_memory_usage_many_files` | 低 | 高 | `download_assets` | 多文件内存使用 |
| 57 | `test_cpu_usage_compression` | 低 | 高 | `AssetDownloader` | 压缩解压 CPU 使用 |
| 58 | `test_long_running_sync` | 低 | 高 | `sync_resources` | 长时间运行测试 |

### 8.8 总计

| 类别 | 测试用例数 | 优先级分布 |
|------|------------|------------|
| Catalog 变化检测 | 12 | 高: 10, 中: 2 |
| 下载中断恢复 | 8 | 高: 4, 中: 4 |
| 版本回退 | 10 | 高: 9, 中: 1 |
| 磁盘空间不足 | 8 | 高: 4, 中: 4 |
| 部分下载失败恢复 | 8 | 高: 5, 中: 3 |
| 异常退出保护 | 6 | 高: 4, 中: 2 |
| 并发和性能 | 6 | 中: 2, 低: 4 |
| **总计** | **58** | 高: 36, 中: 16, 低: 6 |

---

## 9. 总结和建议

### 8.1 总体评估

**优势**：
1. ✅ 架构设计优秀，分层清晰，可测试性强
2. ✅ 核心功能（下载、恢复、状态管理）已完整实现
3. ✅ 现有测试覆盖良好，特别是下载和恢复场景
4. ✅ 依赖注入设计，便于 mock 测试
5. ✅ 原子操作确保数据一致性

**不足**：
1. ❌ 版本回退场景未被验证
2. ❌ 磁盘空间不足场景未被验证
3. ⚠️ Catalog 变化的精确检测需要更多测试
4. ⚠️ 并发同步保护需要增强

### 8.2 关键建议

1. **优先实施版本回退测试**
   - 这是最高风险的场景
   - 需要验证资源冲突处理
   - 可能需要生产代码修改

2. **实施磁盘空间测试**
   - 这是生产环境中常见的问题
   - 需要验证清理机制
   - 可能需要生产代码修改

3. **完善 Catalog 变化检测**
   - 验证单个资源的变化检测
   - 确保 catalog_fingerprint 的正确性

4. **保持现有架构**
   - 不要进行不必要的重构
   - 复用现有测试设施（`SyntheticCatalog`、`LocalHttpServer`、`FakeHttpClient`）
   - 使用临时目录和合成 Catalog

### 8.3 具体实施建议

#### 版本回退测试实现
```python
# 使用 SyntheticCatalog 生成两个版本
def test_downgrade_scenario(tmp_path):
    # 1. 创建 v1.0: 资源 A、B
    v1_catalog = SyntheticCatalog(game_version="1.0", simple="v1")
    v1_catalog.add_catalog(entries=[asset_a_v1, asset_b_v1], ...)
    v1_version = build_version(...)
    
    # 2. 创建 v2.0: 资源 A(修改)、B、C(新增)
    v2_catalog = SyntheticCatalog(game_version="2.0", simple="v2")
    v2_catalog.add_catalog(entries=[asset_a_v2, asset_b_v2, asset_c_v2], ...)
    v2_version = build_version(...)
    
    # 3. 使用 LocalHttpServer 服务两个版本
    routes = {**v1_catalog.files, **v2_catalog.files}
    routes.update({f"/r/{name}": Route(body=payload) for name, payload in assets})
    
    with serve(routes) as server:
        # 4. 先同步 v2.0
        sync_if_needed(client, v2_version, output=tmp_path/"v2")
        
        # 5. 回退到 v1.0
        sync_if_needed(client, v1_version, output=tmp_path/"v1")
        
        # 6. 验证: 资源 C 不存在，资源 A 被回退到 v1 版本
        assert not (tmp_path / "v1" / "root" / "asset-c.raw").exists()
        assert (tmp_path / "v1" / "root" / "asset-a.raw").read_bytes() == PAYLOAD_A_V1
```

#### 磁盘空间不足测试实现
```python
# 使用 monkeypatch mock 文件系统操作
def test_disk_full_during_download(tmp_path, monkeypatch):
    # 1. 创建大文件
    large_payload = b"x" * (100 * 1024 * 1024)  # 100MB
    asset = SpecEntry(label="large", payload=large_payload, ...)
    
    # 2. Mock Path.write_bytes 使其在写入 50MB 后失败
    original_write = Path.write_bytes
    call_count = [0]
    
    def mock_write_bytes(self, data):
        call_count[0] += 1
        if call_count[0] > 10:  # 模拟磁盘空间不足
            raise OSError("No space left on device")
        return original_write(self, data)
    
    monkeypatch.setattr(Path, "write_bytes", mock_write_bytes)
    
    # 3. 尝试下载
    with pytest.raises(OSError, match="No space left"):
        downloader.download(asset)
    
    # 4. 验证: 部分文件被清理
    assert not (tmp_path / "large.raw").exists()
    assert not (tmp_path / "large.raw.part.raw").exists()
```

#### Catalog 变化检测测试实现
```python
# 使用 catalog_fingerprint 验证变化检测
def test_catalog_fingerprint_detects_changes():
    # 1. 创建原始 catalog
    entries_v1 = [asset_a, asset_b]
    assetinfo_v1 = {"root": [AssetInfoEntry(...)]}
    fingerprint_v1 = catalog_fingerprint(assetinfo_v1)
    
    # 2. 修改一个资源
    entries_v2 = [asset_a_modified, asset_b]
    assetinfo_v2 = {"root": [AssetInfoEntry(...)]}
    fingerprint_v2 = catalog_fingerprint(assetinfo_v2)
    
    # 3. 验证: 指纹不同
    assert fingerprint_v1 != fingerprint_v2
    
    # 4. 新增资源
    entries_v3 = [asset_a, asset_b, asset_c]
    assetinfo_v3 = {"root": [AssetInfoEntry(...)]}
    fingerprint_v3 = catalog_fingerprint(assetinfo_v3)
    
    # 5. 验证: 指纹不同
    assert fingerprint_v1 != fingerprint_v3
    assert fingerprint_v2 != fingerprint_v3
```

### 8.3 预期成果

**测试覆盖率**：
- 当前：~80% 的核心功能
- v0.3.0 目标：>95% 的核心功能
- 新增：60-80 个测试用例

**代码质量**：
- 保持现有的代码风格
- 通过所有现有测试
- 新增测试覆盖所有新场景

**可靠性**：
- 版本回退场景可靠
- 磁盘空间不足场景可靠
- 网络错误场景可靠
- 并发场景可靠

### 9.4 最终结论

**✅ 可行性高，风险可控**

PrismSync v0.2.0 具备良好的架构基础，支持 v0.3.0 的所有目标场景。通过合成 Catalog 和临时目录测试，可以安全地验证所有场景，无需触及已验收的真实资源。

**建议**：
1. 按照推荐的实施顺序执行
2. 优先实施高风险场景的测试（版本回退、磁盘空间不足）
3. 在发现问题时及时修复生产代码
4. 保持现有架构和代码风格
5. 确保所有测试都通过
6. 使用现有的测试基础设施（`SyntheticCatalog`、`LocalHttpServer`、`FakeHttpClient`）

**预计工期**：
- **最小可行版本**（仅核心测试）：5-7 天
- **完整版本**（所有测试）：8-12 天
- **包含生产代码修改**：10-14 天

**成功标准**：
1. ✅ 所有 58 个新测试用例通过
2. ✅ 现有 828 个测试用例仍然通过
3. ✅ 测试覆盖率 >95%
4. ✅ 所有 v0.3.0 目标场景被验证
5. ✅ 生产代码修改最小化，不破坏现有功能
6. ✅ 真实环境验收通过

---

---

## 附录 A: 现有测试基础设施分析

### A.1 SyntheticCatalog（合成 Catalog 生成器）

**位置**：`tests/helpers/catalog_builder.py`

**功能**：
- ✅ 生成任意结构的 catalog tree
- ✅ 支持多种资源类型（BundlePlain, BundlePaddedStart, RawPlain, RawLz4Compressed, RawEncrypted）
- ✅ 自动计算 checksum、label_crc、seed
- ✅ 生成正确的加密和压缩格式
- ✅ 支持 catalog 缓存文件生成

**使用示例**：
```python
from tests.helpers.catalog_builder import SyntheticCatalog, SpecEntry, build_version

# 创建合成 catalog
catalog = SyntheticCatalog(game_version="1.0", simple="test")

# 添加资源
asset_a = SpecEntry(
    label="asset-a",
    type_name="raw",
    resource_type=64,  # RawPlain
    size=100,
    checksum=0x1234,
)

# 添加 catalog
name, size = catalog.add_catalog(
    checksum=0xA1A1,
    label_crc=asset_a.label_crc(),
    seed=0,
    entries=[asset_a],
    types=["raw"],
)

# 生成版本字符串
version = build_version(0xA1A1, size, 0, "test")
```

### A.2 LocalHttpServer（本地 HTTP 服务器）

**位置**：`tests/helpers/local_http_server.py`

**功能**：
- ✅ 本地 HTTP 服务器，无需网络
- ✅ 支持自定义路由和响应
- ✅ 支持延迟响应（用于超时测试）
- ✅ 支持错误注入（用于失败测试）
- ✅ 记录所有请求用于验证

**使用示例**：
```python
from tests.helpers.local_http_server import LocalHttpServer, Route, serve

# 定义路由
routes = {
    "/r/AB/abc123": Route(body=b"file content"),
    "/r/CD/def456": Route(body=b"other content", status=500),  # 错误响应
    "/slow": Route(body=b"slow", delay=2.0),  # 延迟响应
}

# 启动服务器
with serve(routes) as server:
    # 使用 server.base_url 访问
    client = HttpClient(base_url=server.base_url)
    # ... 执行测试
    
    # 验证请求
    assert "/r/AB/abc123" in server.paths()
```

### A.3 FakeHttpClient（假 HTTP 客户端）

**位置**：`tests/test_downloader.py`

**功能**：
- ✅ 可编脚本的响应序列
- ✅ 支持异常注入
- ✅ 记录所有请求
- ✅ 支持重试和超时模拟

**使用示例**：
```python
from tests.test_downloader import FakeHttpClient, FakeResponse, ok_response

# 定义响应序列
responses = [
    ok_response(b"first chunk"),
    ok_response(b"second chunk"),
    Exception("network error"),  # 第三次请求失败
]

# 创建客户端
client = FakeHttpClient(responses, retries=3)

# 执行下载
result = AssetDownloader(client).download(asset)

# 验证请求
assert len(client.requests) == 4  # 3次重试 + 1次成功
```

### A.4 现有测试模式

**模式 1：单元测试（Unit Tests）**
- 直接测试单个函数
- 使用 mock 和假对象
- 示例：`test_state.py`, `test_version.py`

**模式 2：集成测试（Integration Tests）**
- 测试多个组件的协作
- 使用 LocalHttpServer
- 示例：`test_sync_e2e.py`

**模式 3：边界测试（Boundary Tests）**
- 测试边界条件
- 使用 FakeHttpClient
- 示例：`test_downloader_boundaries.py`

**模式 4：端到端测试（End-to-End Tests）**
- 测试完整流程
- 使用合成数据
- 示例：`test_cli.py`

---

## 附录 B: 推荐的测试实现模板

### B.1 版本回退测试模板

```python
"""Tests for version downgrade scenarios."""

from pathlib import Path
import pytest

from prism_sync import HttpClient, sync_if_needed
from prism_sync.state import SyncStateStore
from prism_sync.version import read_local_version

from tests.helpers.catalog_builder import (
    SpecEntry,
    SyntheticCatalog,
    build_version,
    root_crc,
)
from tests.helpers.local_http_server import Route, serve


class TestVersionDowngrade:
    """Test suite for version downgrade scenarios."""

    def test_simple_downgrade(self, tmp_path: Path) -> None:
        """Test downgrading from a newer version to an older version."""
        # Create v1.0 with assets A and B
        v1_catalog = SyntheticCatalog(game_version="1.0", simple="v1")
        asset_a_v1 = SpecEntry(
            label="asset-a", type_name="raw", resource_type=64, size=100, checksum=0x1111
        )
        asset_b_v1 = SpecEntry(
            label="asset-b", type_name="raw", resource_type=64, size=100, checksum=0x2222
        )
        v1_name, v1_size = v1_catalog.add_catalog(
            checksum=0xA1A1, label_crc=root_crc("1.0", "v1"), seed=0,
            entries=[asset_a_v1, asset_b_v1], types=["raw"]
        )
        v1_version = build_version(0xA1A1, v1_size, 0, "v1")
        
        # Create v2.0 with assets A (modified), B, and C (new)
        v2_catalog = SyntheticCatalog(game_version="2.0", simple="v2")
        asset_a_v2 = SpecEntry(
            label="asset-a", type_name="raw", resource_type=64, size=100, checksum=0x3333
        )
        asset_b_v2 = asset_b_v1  # B unchanged
        asset_c_v2 = SpecEntry(
            label="asset-c", type_name="raw", resource_type=64, size=100, checksum=0x4444
        )
        v2_name, v2_size = v2_catalog.add_catalog(
            checksum=0xB2B2, label_crc=root_crc("2.0", "v2"), seed=0,
            entries=[asset_a_v2, asset_b_v2, asset_c_v2], types=["raw"]
        )
        v2_version = build_version(0xB2B2, v2_size, 0, "v2")
        
        # Build routes for both versions
        routes = {}
        for path, blob in v1_catalog.files.items():
            routes[path] = Route(body=blob)
        for path, blob in v2_catalog.files.items():
            routes[path] = Route(body=blob)
        
        # Add asset payloads
        payloads = {
            asset_a_v1.real_name(): b"A_v1",
            asset_b_v1.real_name(): b"B_v1",
            asset_a_v2.real_name(): b"A_v2",
            asset_b_v2.real_name(): b"B_v1",  # Same as v1
            asset_c_v2.real_name(): b"C_v2",
        }
        for name, payload in payloads.items():
            routes[f"/r/{name[:2]}/{name}"] = Route(body=payload)
        
        # Sync v2.0 first
        output_v2 = tmp_path / "v2"
        with serve(routes) as server:
            with HttpClient(base_url=server.base_url, retries=0) as client:
                outcome_v2 = sync_if_needed(
                    client, v2_version, game_version="2.0", output=output_v2
                )
        
        assert outcome_v2.marker_written is True
        assert outcome_v2.result is not None
        assert outcome_v2.result.downloaded == 3
        
        # Downgrade to v1.0
        output_v1 = tmp_path / "v1"
        with serve(routes) as server:
            with HttpClient(base_url=server.base_url, retries=0) as client:
                outcome_v1 = sync_if_needed(
                    client, v1_version, game_version="1.0", output=output_v1
                )
        
        assert outcome_v1.marker_written is True
        assert outcome_v1.result is not None
        assert outcome_v1.result.downloaded == 2  # A and B
        
        # Verify: asset C does not exist in v1
        assert not (output_v1 / "root" / "asset-c.raw").exists()
        
        # Verify: asset A is v1 version
        assert (output_v1 / "root" / "asset-a.raw").read_bytes() == b"A_v1"
        
        # Verify: version marker
        marker = read_local_version(output_v1)
        assert marker is not None
        assert marker.resource_version == v1_version
        assert marker.game_version == "1.0"
```

### B.2 磁盘空间不足测试模板

```python
"""Tests for disk space handling."""

from pathlib import Path
import pytest

from prism_sync.downloader import AssetDownloader
from prism_sync.models import CatalogAsset, CatalogEntry, ResourceType


class TestDiskSpace:
    """Test suite for disk space handling."""

    def test_download_fails_when_disk_full(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that download fails gracefully when disk is full."""
        # Create a large asset
        entry = CatalogEntry(
            label="large", type_name="raw", size=100_000_000,
            checksum=0x1234, seed=0, label_crc=0x5678, priority=0,
            resource_type=ResourceType.RawPlain, resource_type_value=64
        )
        asset = CatalogAsset(
            entry=entry,
            catalog_label="root",
            output_path=str(tmp_path / "large.raw"),
            relative_path="root/large.raw",
            real_name=entry.real_name()
        )
        
        # Mock Path.write_bytes to simulate disk full
        original_write = Path.write_bytes
        call_count = [0]
        
        def mock_write_bytes(self, data):
            call_count[0] += 1
            if call_count[0] > 5:  # Fail after some writes
                raise OSError("No space left on device")
            return original_write(self, data)
        
        monkeypatch.setattr(Path, "write_bytes", mock_write_bytes)
        
        # Create a fake client that returns data
        from tests.test_downloader import FakeHttpClient, ok_response
        large_payload = b"x" * 100_000_000
        client = FakeHttpClient([ok_response(large_payload)], retries=0)
        
        # Download should fail
        downloader = AssetDownloader(client)
        with pytest.raises(OSError, match="No space left"):
            downloader.download(asset)
        
        # Verify: no complete file
        assert not (tmp_path / "large.raw").exists()
        
        # Verify: partial files may exist (depending on cleanup)
        # This is acceptable as long as the final file is not corrupted

    def test_partial_file_cleanup_on_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that partial files are cleaned up on failure."""
        # Similar setup as above
        # Verify that .part.raw and .part.json are cleaned up
        pass
```

---

## 附录 C: 生产代码修改建议

### C.1 版本回退支持

**问题**：当前 `check_version()` 不区分升级和降级。

**建议修改**：

```python
# In version.py

def check_version(
    profile: VersionProfile,
    output: str | Path,
    remote_resource_version: str,
    selection: Selection | None = None,
) -> VersionCheck:
    """Compare a remote resource version and selection with the local marker."""
    # ... existing code ...
    
    local = read_local_version(output)
    if local is None:
        return VersionCheck(...)
    
    # NEW: Detect downgrade
    is_downgrade = False
    try:
        local_full = decode_full_version(local.resource_version)
        remote_full = decode_full_version(remote_resource_version)
        is_downgrade = remote_full.simple < local_full.simple
    except Exception:
        pass
    
    # If downgrading, force a full sync to ensure consistency
    if is_downgrade:
        return VersionCheck(
            game_version=profile.game_version,
            remote_resource_version=remote_resource_version,
            remote_simple=remote_full.simple,
            local=local,
            up_to_date=False,
            reason=f"downgrading from {local.resource_version} to {remote_resource_version}",
        )
    
    # ... rest of existing code ...
```

### C.2 磁盘空间检查

**问题**：当前没有主动的磁盘空间检查。

**建议修改**：

```python
# In downloader.py

import shutil

class AssetDownloader:
    # ... existing code ...
    
    def download(self, asset: CatalogAsset) -> DownloadResult:
        """Download one asset, retrying transient failures."""
        output = Path(asset.output_path)
        
        # NEW: Check disk space before download
        required_space = asset.entry.size * 1.1  # 10% buffer
        available_space = shutil.disk_usage(output.parent).free
        
        if available_space < required_space:
            raise DownloadError(
                f"insufficient disk space: need {required_space} bytes, "
                f"have {available_space} bytes"
            )
        
        # ... rest of existing code ...
```

### C.3 并发同步保护

**问题**：多个进程同时运行时可能导致冲突。

**建议修改**：

```python
# New file: prism_sync/locking.py

import fcntl
import os
from pathlib import Path
from typing import Any


class SyncLock:
    """File-based lock for preventing concurrent syncs."""
    
    def __init__(self, output: str | Path) -> None:
        self.lock_path = Path(output) / ".prism-sync.lock"
        self._lock_file = None
    
    def __enter__(self) -> "SyncLock":
        self._lock_file = open(self.lock_path, "w")
        fcntl.flock(self._lock_file, fcntl.LOCK_EX)
        return self
    
    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self._lock_file:
            fcntl.flock(self._lock_file, fcntl.LOCK_UN)
            self._lock_file.close()
            self._lock_file = None
        # Clean up lock file
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass


# In sync.py

def sync_resources(
    client: HttpClient,
    version: str,
    *,
    output: Path,
    # ... other params ...
) -> SyncResult:
    """Discover, download and record the resources for ``version``."""
    # NEW: Acquire lock
    from .locking import SyncLock
    with SyncLock(output):
        # Check if another sync is in progress
        if (output / ".prism-sync.lock").exists():
            raise RuntimeError("another sync is already in progress")
        
        # ... rest of existing code ...
```

---

*报告生成时间：2026-11-24*
*审计对象：PrismSync v0.2.0*
*下一版本：v0.3.0*

