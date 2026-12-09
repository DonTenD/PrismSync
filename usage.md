# PrismSync 使用指南

本文件是 PrismSync 的完整使用说明。项目简介与许可证见 [README](README.md)。

- **Python 包名**：`prism_sync`
- **CLI 命令**：`prism-sync`
- **项目形态**：可独立使用的 Python 库 + 独立 CLI

PrismSync 首先是一个 Python 库，其次才是 CLI 工具。两者共享同一套业务实现。

## 主要能力

| 能力 | 入口 |
|---|---|
| 完整资源同步（增量、续传、校验、原子写入） | `prism_sync.sync_if_needed()` / `prism-sync sync` |
| 只读版本检查 | `--check` |
| 同步预演（预计下载量与磁盘余量） | `--dry-run` |
| 按资源类型统计 | `--list-types` |
| 从 Android 设备读取 `versionHash` 并写入 profile | `profile import-device` |
| 手动输入 `versionHash` 与游戏版本 | `profile add` |

只读命令不会下载实际资源，也不会写入 `.prism-version.json`、`sync-state.json`
或 Catalog 缓存。`--check` 不访问 Catalog；`--dry-run` / `--list-types` 会读取
已有 Catalog 缓存，缓存缺失时在线获取但不回写。

## 环境要求

- Python >= 3.11（开发环境使用 3.11，见 `.python-version`）
- [uv](https://docs.astral.sh/uv/) 用于依赖管理与命令执行
- Git

## 获取与初始化

### 1. 克隆仓库

```bash
git clone https://github.com/DonTenD/PrismSync.git
cd PrismSync
```

### 2. 在项目根目录初始化

```bash
uv sync
```

这一步会：

- 按 `.python-version` 准备 Python 解释器（若尚未安装）；
- 创建 `.venv/` 并安装 `pyproject.toml` 与 `uv.lock` 锁定的依赖；
- 以**可编辑模式**安装本项目自身，因此项目根目录下的修改会立即生效。

### 3. 验证

```bash
uv run prism-sync --help
uv run python -c "import prism_sync; print(prism_sync.__version__)"
```

`uv run` 会在项目虚拟环境中执行命令，不必手动激活环境。

### 找不到 `prism-sync` 命令时

`prism-sync` 只存在于本项目的 `.venv` 中，并未安装到全局 PATH。
两种方式都能调用它：

```bash
# 推荐：在项目根目录通过 uv run 调用
uv run prism-sync sync --help

# 或先激活虚拟环境，再直接使用命令
# Windows PowerShell
.venv/Scripts/Activate.ps1
# macOS / Linux
source .venv/bin/activate

prism-sync sync --help
```

Windows 下也可直接调用可执行文件：`.venv/Scripts/prism-sync.exe`。

### 在其他项目中使用本库

请引用本地路径：

```bash
# 在另一个项目目录中执行
uv add --editable /path/to/PrismSync
```

或在该项目的 `pyproject.toml` 中声明：

```toml
[tool.uv.sources]
prism-sync = { path = "../PrismSync", editable = true }
```

## Python 库

最小可用流程：读取 Profile → 查询远端资源版本 → 同步 → 检查结果。

```python
from pathlib import Path

from prism_sync import HttpClient, load_profiles, resolve_remote_version, sync_if_needed

# 1. 读 Profile（库不内置游戏版本，必须显式提供文件）
profiles, default_name = load_profiles("./version_profiles.json")
profile = profiles[default_name]

# 2. 查询远端资源版本（一次 gRPC 调用）
remote_version = resolve_remote_version(profile)

# 3. 同步
with HttpClient() as client:
    outcome = sync_if_needed(
        client,
        remote_version,
        game_version=profile.game_version,
        output=Path("./assets"),
    )

# 4. 检查结果
if outcome.result is None:
    # 本地已是最新，没有执行下载
    print("已经是最新版本")
else:
    result = outcome.result
    if result.failed:
        # 有资源下载失败：本次不算成功，版本标记不会写入
        print(f"{result.failed} 个资源下载失败")
    if not outcome.marker_written:
        # 本次运行未完成（取消、部分失败等），下次会重试
        print("版本标记未更新")
    if result.failed == 0 and outcome.marker_written:
        print(f"完成：下载 {result.downloaded}，跳过 {result.skipped}")
```

要点：

- `HttpClient` 支持 `with`，异常路径也会关闭连接。
- `sync_if_needed()` **不会**自己查询远端版本，`remote_version` 必须由调用方传入。
- `outcome.result is None` 表示本地已是最新，没有执行下载。
- `outcome.result.failed > 0` 表示有资源下载失败，此时不要当作成功。
- `outcome.marker_written` 为 `False` 说明本次运行没有完成（取消、部分失败等），
  版本标记不会被更新；只有 `failed == 0` 且 `marker_written` 为 `True` 时才是一次
  完整成功的同步。

如果已知资源版本串，可以跳过 gRPC：

```python
with HttpClient() as client:
    outcome = sync_if_needed(
        client,
        "YOUR_RESOURCE_VERSION",  # "<simple>@<base64>" 形式
        game_version="YOUR_GAME_VERSION",
        output=Path("./assets"),
    )
```

也可以直接用 `Selection` 收窄范围：

```python
from prism_sync import Selection

selection = Selection(types=frozenset({"txt"}), max_size=64 * 1024)
```

> `sync_if_needed()` 是推荐的入口；需要跳过版本比较时用 `sync_resources()`，
> 两者参数一致，只是后者不做本地版本判断。

## 从 Android 设备读取 VersionHash

`versionHash` 是客户端内置的编译期常量，藏在加密的 `global-metadata.dat` 里，
只能从**运行中的游戏进程**内存中读出。这项取证需要 root、Frida 与一台真机，
因此**不在本库的职责范围内**；PrismSync 只通过 `subprocess` 调用一个外部提取器，
并严格校验它的输出。

### 前置条件

以下条件全部由用户自己准备，PrismSync 不会代劳：

- 单独安装 [PrismVersionHashExtractor](https://github.com/DonTenD/PrismVersionHashExtractor)（或等价工具），
  并从源码初始化：

  ```bash
  git clone https://github.com/DonTenD/PrismVersionHashExtractor.git
  cd PrismVersionHashExtractor
  uv sync
  ```

- Android 设备已用 USB 连接，`adb devices` 能看到它。
- 设备**已 root**，并且 `frida-server` 已在运行。
  **未 root 的设备无法使用**：Frida 在 jailed Android 上只能注入 debuggable 应用。
- 游戏**已启动**并完成了 IL2CPP 初始化（通常需要等 30–40 秒）。

PrismSync 不负责安装 Frida、不负责启动游戏，也不管理设备状态。

### 调用方式

```python
from prism_sync.hosttools import extract_android_version_hash

result = extract_android_version_hash(
    [
        "uv",
        "run",
        "--project",
        "C:/path/to/PrismVersionHashExtractor",
        "prism-version-hash",
    ],
    timeout=300.0,
)

print(result.version_hash)  # d157435e...（40 位小写十六进制）
print(result.game_version)  # "2.20.0"，读取不到时为 None
print(result.device)  # "Redmi K30 Pro Zoom Edition"，可能为 None
```

拿到哈希后，填进 `VersionProfile` 或 `version_profiles.json` 即可走正常流程：

```python
profile = VersionProfile(
    game_version=result.game_version, version_hash=result.version_hash
)
```

### 校验规则

只有**同时**满足下列条件，结果才会被接受，否则抛出 `ExtractorInconclusive`：

| 条件 | 说明 |
|---|---|
| `version_hash` 是字符串 | 类型正确 |
| 严格匹配 `^[0-9a-f]{40}$` | 40 位小写十六进制 |
| `confidence == "high"` | 提取器自身的置信度 |
| `candidates` 长度为 1 | 不存在多个候选 |
| 候选 `value` 与 `version_hash` 一致 | 两份数据互相印证 |
| 候选 `format_valid is True` | 格式校验通过 |
| 候选 `nul_terminated is True` | 是独立 NUL 终止字符串 |
| `warnings` 为空 | 提取器没有报告任何告警 |

**退出码 0 不代表结果有效**，仍然会执行上述全部校验。任何一项不满足都会拒绝：

- 启动失败、超时、非零退出码 → `ExtractorUnavailable`
- 输出为空、不是合法 JSON、顶层不是对象、任一校验失败 → `ExtractorInconclusive`

`game_version` 与 `device` 允许缺失或为 `null`，此时返回 `None`，不影响哈希的有效性。

### 命令行：导入到 profile 文件

除了在 Python 里调用，也可以直接用 CLI 把提取结果写入 profile 文档：

```bash
# 指定提取器项目目录（最简形式）
prism-sync profile import-device \
    --profile ./version_profiles.json \
    --extractor-project "C:/path/to/PrismVersionHashExtractor"

# 或显式给出完整命令（每个参数一次 --extractor）
prism-sync profile import-device \
    --profile ./version_profiles.json \
    --extractor uv --extractor run --extractor prism-version-hash
```

执行后依次：

1. 调用提取器（用**真实设备**，不使用 mock）；
2. 校验哈希与游戏版本（`confidence`、`candidates`、`warnings` 等由
   `extract_android_version_hash()` 负责）；
3. 显示设备、游戏版本、版本哈希和将要使用的 profile 名；
4. **询问确认**，只有在回答 `y` 后才写入文件。

常用参数：

| 参数 | 说明 |
|---|---|
| `--profile FILE` | 要更新的 profile 文档（不存在则创建），必填 |
| `--name NAME` | profile 名，默认用提取到的游戏版本 |
| `--extractor-project DIR` | 等价于 `uv run --project DIR prism-version-hash` |
| `--extractor CMD` | 直接给出命令，可重复以传多个参数 |
| `--timeout SECONDS` | 提取器超时，默认 300 |
| `--replace` | 允许覆盖同名 profile |
| `--yes` | 跳过确认提示 |
| `--check-remote` | 额外用新哈希查询一次 gRPC，显示 resource version |

### 冲突与安全行为

| 情况 | 行为 |
|---|---|
| 同名 profile 已存在 | **拒绝**，提示使用 `--replace`；文件不被修改 |
| 哈希已存在于其他 profile | **警告**但仍写入（不阻断） |
| `game_version` 为 `null` 或空 | **拒绝**，不写入文件、不发起 gRPC |
| 提取器不可用 / 结果不确定 | **拒绝**，退出码 `4` |
| 用户取消确认 | 退出码 `2`，文件不被修改 |
| 写入失败 | 退出码 `3`，`save_profiles()` 使用原子写入，不会留下半截文件 |
| 已有其他 profile | **保留**，只追加或覆盖目标条目；已存在的 `default` 不被改动 |

### 与 `sync` 的关系

**Profile import 与远端版本查询是两个独立操作**：

- `profile import-device` 只**提取并保存** `VersionProfile`；
- 加 `--check-remote` 才会额外查询一次 gRPC 并显示 `resourceVersion`；
- **`sync` 命令永远不会自动启动提取器**，也不会因为导入而自动下载任何资源。

### `--check-remote` 的执行顺序与失败语义

命令按以下固定顺序执行：

1. 调用提取器取得 hash；
2. **写入 profile 文件**（原子写入）；
3. 若给了 `--check-remote`，才查询 gRPC。

因此 **profile 的保存早于远端查询**。如果第 3 步失败：

```
prism-sync profile import-device: remote lookup failed: ...
prism-sync profile import-device: warning: profile 'NAME' was already saved
    to PATH; the remote lookup failure does not affect it
```

| 项 | 行为 |
|---|---|
| 退出码 | **4**（远端版本查询失败） |
| profile 文件 | **已保存，不回滚** |
| 是否重复写入 | ❌ 否 |
| 用户该做什么 | 直接检查已保存的 profile 即可，**无需因为查询失败而重新导入** |

远端查询失败**不等于**导入失败：导入已经成功，只是附加的查询没成功。

### 当前范围

`extract_android_version_hash()` 本身不写任何文件；写入只发生在
`prism-sync profile import-device` 且用户确认之后。二者都**不会**：

- 修改 `.prism-version.json` 或 `sync-state.json`；
- 执行资源下载或同步。

## 版本配置

PrismSync **不内置任何游戏版本或 VersionHash**：这两项随游戏更新变化，硬编码在库里
只会让调用方拿到一个已经过期的配置。调用方必须显式提供 `VersionProfile`。

```python
from prism_sync import VersionProfile

# 版本信息由调用方负责获取；下面的值是占位符，不可直接连接服务端
profile = VersionProfile(
    game_version="YOUR_GAME_VERSION",
    version_hash="YOUR_VERSION_HASH",
)
```

拿到 profile 后即可向 gRPC 服务查询当前资源版本：

```python
from prism_sync import HttpClient, VersionProfile, resolve_remote_version

profile = VersionProfile(
    game_version="YOUR_GAME_VERSION",
    version_hash="YOUR_VERSION_HASH",
)

with HttpClient() as client:
    remote_version = resolve_remote_version(profile)
```

如果已知资源版本串，可以完全跳过 gRPC，直接同步：

```python
from pathlib import Path

from prism_sync import HttpClient, sync_if_needed

with HttpClient() as client:
    outcome = sync_if_needed(
        client,
        "YOUR_RESOURCE_VERSION",  # "<simple>@<base64>" 形式
        game_version="YOUR_GAME_VERSION",
        output=Path("./assets"),
    )
```

`sync_if_needed()` 不使用 `VersionProfile`，`game_version` 单独传入，并同时用于根
Catalog 的 label CRC。

## Profile 文件

`load_profiles(path)` **必须**指定配置文件路径。文件缺失、无法读取或字段不全都会
抛出 `VersionError`；函数不会回退到任何内置默认值。传 `None` 会抛出 `TypeError`。

```json
{
  "default": "YOUR_GAME_VERSION",
  "profiles": {
    "YOUR_GAME_VERSION": {
      "gameVersion": "YOUR_GAME_VERSION",
      "versionHash": "YOUR_VERSION_HASH"
    }
  }
}
```

### 交互式写入：profile add

手写 JSON 容易出错，可以用 `profile add` 逐步输入：

```bash
uv run prism-sync profile add --profile ./version_profiles.json
```

执行后会依次提示：

1. `gameVersion`（已有 profile 时会给出建议值，回车即采纳）；
2. `versionHash`——若文档里已有哈希，会列出来让你按编号选用，
   也可以选择「enter a new hash」重新输入；
3. 确认写入。

```text
$ uv run prism-sync profile add --profile ./version_profiles.json
gameVersion [2.19.1]: 2.20.0
prism-sync profile add: known hashes:
prism-sync profile add:   1. f116097fd1d91dce705ad7604c3d044210389be8
prism-sync profile add:   2. enter a new hash
choose 1-2 [1]: 2
versionHash: d157435ece8674102c7fbd4867ce593e26cc5d22
prism-sync profile add: game version: 2.20.0
prism-sync profile add: version hash: d157435ece8674102c7fbd4867ce593e26cc5d22
prism-sync profile add: profile name: 2.20.0
write profile '2.20.0' in ./version_profiles.json? [y/N] y
prism-sync profile add: wrote profile '2.20.0' to ./version_profiles.json
```

| 参数 | 说明 |
|---|---|
| `--profile FILE` | 要写入的 profile 文档（不存在则创建），必填 |
| `--name NAME` | profile 名，默认用输入的游戏版本 |
| `--game-version VERSION` | 直接给出游戏版本，跳过该提示 |
| `--version-hash HASH` | 直接给出哈希，跳过该提示 |
| `--replace` | 允许覆盖同名 profile |
| `--yes` | 跳过写入前的确认 |

行为约束：

- 哈希必须为 **40 位十六进制**，大小写均可，存储时统一为小写。
- 游戏版本不能为空；空输入视为放弃并退出（退出码 `2`），文件不被修改。
- 同名 profile 已存在时需 `--replace`，否则拒绝（退出码 `3`）。
- 输入中断（`Ctrl-C` 或 `Ctrl-D`）等同放弃，不会留下半截文件。
- 已有的 `default` 不会被改动；首个 profile 会同时成为默认项。

## 命令行

### 无参数启动：交互菜单

直接运行 `prism-sync`（不带任何子命令）时，会在交互式终端上列出可用操作：

```text
$ uv run prism-sync
PrismSync - choose an action:

  1. sync            synchronize resources into an output directory
  2. check           compare the remote version with the local marker (read-only)
  3. dry-run         show what a sync would add, change or remove (read-only)
  4. list-types      print per-type catalog totals (read-only)
  5. profile-add     enter a gameVersion and versionHash
  6. profile-import  read the versionHash from a connected Android device
  q. quit

select 1-6: 5
profile document [./version_profiles.json]:
gameVersion: 2.20.0
versionHash: d157435ece8674102c7fbd4867ce593e26cc5d22
profile name [2.20.0]:
profile '2.20.0' was written to ./version_profiles.json
```

输入编号后，该操作所需的参数会被逐项询问（方括号里是默认值，直接回车即采纳）。

| 菜单项 | 会问什么 |
|---|---|
| `sync` | 输出目录、profile 文档、gameVersion、versionHash |
| `check` | 输出目录、profile 文档、gameVersion、versionHash |
| `dry-run` | 输出目录、profile 文档、gameVersion、versionHash |
| `list-types` | 输出目录、profile 文档、gameVersion、versionHash |
| `profile-add` | profile 文档、gameVersion、versionHash、profile 名 |
| `profile-import` | profile 文档、提取器项目目录 |

#### 默认路径

`output directory` 与 `profile document` 的默认值都是**项目根目录下的绝对路径**，
而不是当前工作目录：

```text
output directory [<project root>/assets]:
profile document [<project root>/version_profiles.json]:
```

直接回车即采用该路径；文件/目录不存在时会按需创建。这样无论从哪个目录启动
`prism-sync`，同步结果都落在同一个位置。

#### 已存在时的提示

采用默认值之前会先检查该位置的状态，有内容时打印一行提示（不会阻止继续）：

| 情况 | 提示 |
|---|---|
| 目录不存在 | 无提示 |
| 目录已存在但为空 | `... already exists (empty)` |
| 目录非空且没有 `sync-state.json` | `... already exists and is not empty` |
| 目录含有同步记录 | `... already holds a sync (N recorded files, resourceVersion ...)` |
| state 文件损坏 | `... already contains a sync state (unreadable)` |
| profile 文件已存在 | `... already holds N profile(s): a, b` |

看到提示后可以回车沿用，也可以输入另一个路径。若换成别的路径，同样会检查该路径。

已有的 profile 还会被用作建议值：`gameVersion` 的默认值取文档中最近的一个，
`versionHash` 会编号列出来供选取，输入新编号则可重新输入。

#### 取消与返回

在任意一步回车放弃，或按 `Ctrl-C` / `Ctrl-D`，都会**回到菜单**而不是退出程序，
可以重新选择。只有菜单里的 `q` 才会结束会话。

```text
select 1-6: 2
prism-sync sync: no gameVersion is known yet, please type one
gameVersion:            <- 直接回车
prism-sync sync: warning: cancelled; back to the menu

PrismSync - choose an action:      <- 菜单再次出现
```

`gameVersion` 是**必需**的（它参与根 Catalog 的 CRC 计算），当文档里还没有任何
profile 时无法用回车跳过，必须先输入一个版本号。

#### 输入的 profile 会被保存

`sync` / `check` / `dry-run` / `list-types` 只需要一个 profile，但输完就会问一句：

```text
save this profile to C:\...ersion_profiles.json? [y/N] y
prism-sync sync: wrote profile '2.20.0' to C:\...ersion_profiles.json
```

保存后，下一次选任何命令都会自动带出 `gameVersion` 与已列出的 `versionHash`，
不必重新输入 40 位哈希。

如果不保存，值只在本次操作内有效，回到菜单后仍需重新输入。

已存在的条目不会被静默改写：

| 情况 | 行为 |
|---|---|
| 文件里已有同版本、同哈希 | 不再询问，也不重写 |
| 文件里已有同版本、不同哈希 | 提示「different hash」并保持文件不变 |
| 文件里没有该版本 | 询问后追加，已有条目与 `default` 都保留 |

> 菜单**只在交互式终端**且**没有传入任何参数**时出现。重定向输入或传入子命令时
> （例如脚本、CI）仍然是原来的 argparse 行为，不会意外阻塞。

安装后 `prism-sync` 会出现在 PATH 中；在仓库内也可以用 `uv run prism-sync` 调用。

```bash
prism-sync --help
prism-sync sync --help
```

### 基本同步

```bash
prism-sync sync --output ./assets --profile ./version_profiles.json
```

`--output` 是必填项。`--profile` 省略时会依次在当前目录、项目根目录和用户配置
目录中查找 `version_profiles.json`。文档里有多个 profile 时需要 `--profile-name`。

### 全量同步需要显式确认

资源目录非常大（2.20.0 约有 19.5 万项、合计约 24 GB）。没有筛选条件时 CLI
会拒绝执行，避免误触发全量下载：

```bash
# 被拒绝：未提供任何筛选
prism-sync sync --output ./assets --profile ./version_profiles.json

# 确认要全量同步
prism-sync sync --output ./assets --profile ./version_profiles.json --all
```

### 筛选参数

| 参数 | 说明 |
|---|---|
| `--types LIST` | 逗号分隔的资源类型，如 `txt,png`（大小写不敏感） |
| `--max-size SIZE` | 跳过大于该值的资源，如 `64KB`、`1.5MB` |
| `--include GLOB` | 仅保留匹配的资源（可重复） |
| `--exclude GLOB` | 排除匹配的资源（可重复） |

`--include` / `--exclude` 使用 `fnmatch` 通配符，匹配 `"<label>.<type>"`、
资源的相对路径或裸 label。`--exclude` 优先于 `--include`。

```bash
# 只同步 64 KB 以下的文本资源
prism-sync sync --output ./assets --profile ./version_profiles.json \
    --types txt --max-size 64KB

# 只要某类资源，并排除备份文件
prism-sync sync --output ./assets --profile ./version_profiles.json \
    --include 'music_lyrics_*' --exclude '*.bak'
```

### 同步选项

| 参数 | 说明 |
|---|---|
| `--jobs N` | 并发下载数，取值 1–16，默认 8 |
| `--force` | 即使本地文件可用也重新下载 |
| `--verify` | 对无法从 Catalog 推导大小的资源重新下载并校验 |
| `--deep` | 对已有文件追加 SHA-256 比对，可发现「大小不变但内容被改」的损坏 |
| `--quiet` | 关闭进度与例行输出（错误仍会显示） |
| `--verbose` | 输出每个阶段的细节 |

`--quiet` 与 `--verbose` 互斥。

### 资源版本直传

`--resource-version` 直接使用给定的资源版本串（`"<simple>@<base64>"` 形式），
**跳过 gRPC 版本查询**。适合离线环境、复用历史版本，或已经知道版本号时。

```bash
prism-sync sync --output ./assets \
    --resource-version "YOUR_RESOURCE_VERSION" \
    --game-version "YOUR_GAME_VERSION" \
    --types txt --max-size 64KB
```

- 传入非法版本串会以退出码 `2` 结束。
- 该参数本身不要求 Profile 文件存在；不提供 `--profile` 时可以单独工作。
- 但根 Catalog 的路径由 `game_version` 参与计算，**通常必须同时提供
  `--game-version`**。缺少时会在标准错误输出上给出警告，随后很可能因
  Catalog 路径不匹配而失败。
- 如果显式提供了 `--profile` / `--profile-name`，它们仍会被校验，不会被忽略：
  文件不存在或名称未知都会以退出码 `3` 结束。
- `--game-version` 的优先级高于 Profile 中的 `gameVersion`。

### 连接参数

以下参数覆盖库层的网络默认值；**不提供时完全沿用库默认**。

| 参数 | 说明 | 库默认 |
|---|---|---|
| `--connect-timeout SECONDS` | HTTP 连接超时 | 10.0 |
| `--read-timeout SECONDS` | HTTP 读写超时 | 60.0 |
| `--retries N` | HTTP 请求重试次数（非负整数） | 3 |
| `--base-url URL` | 覆盖 CDN 根地址，必须是 `http`/`https` 绝对地址 | 内置 CDN |
| `--no-proxy` | 忽略代理环境变量（对应 `trust_env=False`） | 使用环境代理 |
| `--grpc-timeout SECONDS` | gRPC 版本查询超时 | 10.0 |
| `--grpc-attempts N` | gRPC 版本查询尝试次数（至少 1） | 3 |

时间类参数必须为正数，`--retries` 不得为负，违反时以退出码 `2` 结束。

**HTTP retries 与 gRPC attempts 是两套独立设置**：前者控制资源下载的重试，
后者控制版本查询的重试，互不影响。

使用 `--resource-version` 时不会发生 gRPC 查询，因此
`--grpc-timeout` / `--grpc-attempts` 在该次运行中不起作用。

### 预演同步：--dry-run

`--dry-run` 分析远端 Catalog 与本地状态，输出**预计的同步计划**，
不下载、不删除、不覆盖任何文件，也不写 `sync-state.json` 或
`.prism-version.json`，不创建输出目录。

```bash
prism-sync sync --dry-run --all --output ./assets \
    --resource-version "YOUR_RESOURCE_VERSION" --game-version "YOUR_GAME_VERSION" \
    --types txt --max-size 64KB
```

输出字段：

| 字段 | 含义 |
|---|---|
| `catalog assets` | Catalog 中的全部资源数（未筛选） |
| `selected` | 经 Selection 筛选后纳入计划的资源数 |
| `added` | 远端有、本地无 —— 预计新增下载 |
| `changed` | 远端有、本地也有但内容不符（大小等校验不通过，或 `--force`） |
| `unchanged` | 本地文件已符合远端要求，不会下载 |
| `removed` | **`sync-state.json` 曾记录过**、但当前 Catalog 已不再包含的条目 |
| `downloads` | 预计下载数量 = `added + changed` |
| `estimated download` | 预计下载数据量 = `added` 与 `changed` 的字节数之和 |
| `free space` | 目标文件系统的可用空间；无法取得时显示 `unavailable` |
| `enough space` | 可用空间是否不少于预计下载量；未知时显示 `unknown` |

要点：

- **Selection 只决定下载范围**：`--types` / `--include` / `--exclude` /
  `--max-size` 只影响 `selected` 与 `added`/`changed`/`unchanged`，
  **不会让未被选中的远端资源变成 `removed`**。`removed` 始终基于完整
  Catalog 与本地记录比较。
- **`removed` 比较的是历史 `sync-state.json` 条目与当前完整 Catalog，
  不扫描输出目录。** 由此产生几条重要推论：
  - 只有此前被 `prism-sync` 记录过的路径才可能被计为 `removed`；
  - 用户手动放入输出目录、从未被记录过的文件**不会**参与统计；
  - **不保证对应文件在磁盘上实际存在**。state 中的
    `status: failed` 条目代表当初下载失败，可能从未生成过最终文件；
  - **不保证条目曾经成功下载**。任何被记录后又从 Catalog 消失的条目都会被
    计入，无论其 `status` 是成功、`skipped` 还是 `failed`；
  - 因此该数字是「工具跟踪范围内已失效的条目数」，既不是磁盘孤儿文件
    总数，也不是成功下载过的文件数。
- **`removed` 不会真的删除任何文件**。它是信息性的：本批次尚未提供
  `--prune`。文件（如果存在）会一直留在磁盘上。
- **`removed` 不是永久历史记录，会随同步生命周期清零。** 正常同步成功后，
  同步实现会依据当前完整 Catalog 重写 state，并丢弃已不在 Catalog 中的旧
  路径。因此：
  - 远端删除资源后、下一次成功同步之前，dry-run 可能统计到它；
  - 下一次成功同步之后，这条旧记录会被清除；
  - 再之后的 dry-run 中 `removed` 可能归零。

  这是当前 sync-state 生命周期的既有行为，不是 dry-run 的缺陷。
- **`unchanged` 不会计入下载量**，`removed` 也不计入。
- `--dry-run` 沿用现有全量保护：未提供筛选参数时仍需显式 `--all`。
- `--dry-run` 不能与 `--check` 或 `--list-types` 同时使用（退出码 `2`）。
- 发现 `added`/`changed`/`removed` **不算失败**，正常完成返回 `0`。
- 磁盘空间**只是估算**：断点续传临时文件、并发下载和压缩/解密后的
  实际落盘量都可能与之不同，不保证下载一定成功。若目标目录尚不存在，
  可用空间取自最近的已存在上级目录（不会为此创建目录）。
- **校验依据**：判断 `changed`/`unchanged` 时默认只比较**文件大小**；
  `--deep` 追加 **SHA-256** 比对；对于无法从 Catalog 推导输出大小的资源
  （LZ4/加密），`--verify` 会保守地判为 `changed`。dry-run 不使用 MD5 ——
  MD5 只在真正下载时用于校验传输完整性（对比 `x-goog-hash`/`ETag`），
  不参与本地文件分类。

### 只读查询：--check 与 --list-types

两个命令都**不下载任何资源**，也不会创建输出目录、`.prism-version.json`
或 `sync-state.json`。

`--check` 比较远端版本与本地标记后立即退出：

```bash
prism-sync sync --check --output ./assets \
    --resource-version "YOUR_RESOURCE_VERSION" --game-version "YOUR_GAME_VERSION"
```

输出远端版本、本地版本与 `status: up-to-date` / `update-available`。
退出码：`0` 已是最新，`1` 有可用更新，`2` 参数错误，`4` 远端查询失败。
无本地标记时按 `update-available` 处理。

`--list-types` 拉取 Catalog 并打印每种类型的数量与字节数，按类型名排序：

```bash
prism-sync sync --list-types --output ./assets \
    --resource-version "YOUR_RESOURCE_VERSION" --game-version "YOUR_GAME_VERSION" \
    --types txt
```

表格列含义：

| 列 | 含义 |
|---|---|
| `type` | 资源类型名 |
| `count` | 该类型在 **Catalog 中全部资源**的数量 |
| `bytes` | 该类型在 **Catalog 中全部资源**的字节数 |
| `selected` | 经 Selection（`--types` / `--include` / `--exclude` / `--max-size`）筛选后**被选中**的数量 |

末行 `total` 是全部资源的数量与字节数合计。未被选中的资源仍计入 `count` 与
`bytes`，只是不计入 `selected`。

两个命令的约束：

- **不执行任何资源下载**，也不创建输出目录、`.prism-version.json` 或
  `sync-state.json`。
- **不需要 `--all`**（不存在「未筛选即全量」的风险），加上它也不会被拒绝。
- **不支持 `--force` 和显式 `--jobs`**：这两个参数只对下载有意义，指定时以
  退出码 `2` 结束。
- `--check` **是全局版本检查**，因此**不支持资源筛选参数**（`--types` /
  `--include` / `--exclude` / `--max-size`）；指定任一筛选参数会以退出码 `2`
  结束，而不是被静默忽略。
- `--check` 与 `--list-types` 不能同时使用，组合时以退出码 `2` 结束。
- `--list-types` 会优先读取已有 Catalog 缓存；缓存缺失时在线下载但
  **不写回缓存**（`writable=False`），因此不会污染缓存目录。

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功，或已经是最新版本 |
| 1 | `--check` 发现有可用更新 |
| 2 | 参数错误（含未提供筛选且未加 `--all`） |
| 3 | Profile 缺失、格式错误、名称不存在，或同名 profile 冲突 |
| 4 | 远端版本查询失败；提取器不可用或结果不确定；`profile import-device` 缺少游戏版本 |
| 5 | 同步过程异常 |
| 6 | 有资源下载失败（部分成功） |
| 130 | 用户中断（已下载的部分会保留，可续传） |

> **Windows 提示**：130 是程序收到 `KeyboardInterrupt` 后的返回值。
> 若控制台控制事件（例如 Ctrl-Break）使操作系统**直接终止进程**，
> 返回的是 NTSTATUS `0xC000013A`（`STATUS_CONTROL_C_EXIT`，十进制
> 3221225786），程序自身的退出码来不及生效。这是 Windows 控制台行为，
> 不是本工具的缺陷；部分下载仍会保留，可续传。
>
> **验证状态**：以上结论来自两项实测——向 `run_sync` 注入
> `KeyboardInterrupt`（得 130），以及发送 `CTRL_BREAK_EVENT`（得
> `0xC000013A`）。**在真实交互终端里按 Ctrl-C 的退出码尚未人工验证**；
> 非交互 shell 无法可靠投递 `CTRL_C_EVENT`，需要人在终端中复核一次。

## 真实环境验证情况

以下数据来自对游戏版本 **2.20.0** 的完整同步实测，只描述这一次的结果，
**不代表其他版本、其他 Catalog 布局或未来资源目录**，也不是网络流量或性能基准：

| 项 | 结果 |
|---|---|
| Catalog 条目 | 194,507（3 个 Catalog 树） |
| 全量同步 | 194,507 / 194,507 成功，0 失败 |
| 落盘资源 | 26,220,322,693 B |
| 独立 SHA-256 校验 | 194,507 / 194,507 匹配，缺失/多余/不符均为 0 |
| 分类型验收 | JSON、USM、PNG 各自完成真实同步 |
| 断点续传 | USM 单文件中断后续传，确认 `Range` 非零偏移与 `206` 响应 |

各资源类型的落盘体积与 Catalog 记录并不总是一致：多数类型是原样透传或
仅剥离固定前缀。`json` 类型的条目包含 `RawLz4Compressed`、`RawEncrypted`
和 `BundlePaddedStart` 等 ResourceType：

- `RawLz4Compressed` —— LZ4 解压；
- `RawEncrypted` —— 先 AES 解密，再 LZ4 解压；
- `BundlePaddedStart` —— 剥离固定的 4 字节前缀。

其中含压缩的条目在解压后体积明显增加。本机对 2.20.0 的全部 `json` 条目
实测，落盘总体积约为 Catalog 记录的 5.2 倍。该比例是全部 `json` 条目的
聚合结果，并非单个文件的膨胀比例，也不适用于其他资源类型或游戏版本。

## 开发

```bash
uv sync                                   # 同步环境
uv run ruff check src tests               # Lint
uv run ruff format --check src tests      # 格式检查
uv run mypy                               # 类型检查（strict，源码 + 测试）
uv run pytest -q                          # 测试
uv run pytest --cov                       # 测试 + 覆盖率（CI 要求 >= 85%）
```

四项门禁在 CI（`.github/workflows/ci.yml`）中以完全相同的形式运行，
矩阵覆盖 Python 3.11–3.13 与 Linux/macOS/Windows。

测试默认以 `--disable-socket` 运行：任何用例一旦尝试真实联网即失败。
唯一允许监听端口的入口是 `tests/helpers/local_http_server.py`，
它只绑定 `127.0.0.1`。

所有工具配置集中在 `pyproject.toml`，它是项目的唯一权威配置入口。
开发规范见 [`AGENTS.md`](AGENTS.md)，参与流程见
[`CONTRIBUTING.md`](CONTRIBUTING.md)，安全问题报告方式见
[`SECURITY.md`](SECURITY.md)。历史上的审计与复核文档归档在
[`docs/audits/`](docs/audits/README.md)。
