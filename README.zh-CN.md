# r2-snapshot-backup

[![smoke](https://github.com/CMIMG/r2-snapshot-backup/actions/workflows/smoke.yml/badge.svg)](https://github.com/CMIMG/r2-snapshot-backup/actions/workflows/smoke.yml)

[English](README.md) | 简体中文

**基于快照清单的 Cloudflare R2 备份工具（也可用本地目录）：每份清单都是一份完整快照，但只上传变更过的文件——没有增量链，也不需要周期性全量重传。**

**为 AI 智能体工作区而生**——智能体的记忆、技能、提示词和生成成果每几小时都在变，丢了又无法重建——同时也适用于任何同形态的小型部署。

纯 Python 3 标准库实现。零依赖、无守护进程、无数据库。

## 要解决的问题

小服务器、家庭实验室和个人部署，备份通常只有两个坏选择：

- **镜像同步**（rclone 式）：快，但删除和损坏也会被同步过去——昨天的好副本就这么没了。
- **经典增量备份**：恢复要重放一份全量加一串增量；链会烂，而且多数工具要求周期性全量重传「保平安」，这正是计量或慢速链路上想省掉的流量。

本工具走第三条路：**以哈希寻址的清单（manifest）本身就是快照**。恢复任意时间点只需查一份清单，一轮备份只搬动真正变了的字节。

## 适用场景

- **AI 智能体 / AI 编程工作区（首要场景）**：智能体的记忆、配置、技能、提示词和生成文档体积小、变化频繁，且一旦磁盘或虚拟机丢失便无法再生。本工具就是为这件事造的，并在生产环境中承担这项工作（见下文实测）。
- **独立开发者与家庭实验室**：一台小机器上的项目文件夹、笔记和配置，用 R2 免费额度备份，不必上重型备份栈。
- **想要可审计备份的人**：快照是纯 JSON，`cat` 就能看——你和你的数据之间没有私有仓库格式。

## 工作原理

```mermaid
flowchart LR
    A[扫描分层文件] --> B[逐文件算 SHA-256]
    B --> C{与上一份清单比对}
    C -->|未变| D[继续指向已有数据包]
    C -->|新增 / 变更| E[打包为 tar.gz<br/>约 200 MB 一包]
    E --> F[上传数据包]
    F --> G[回下载并校验 SHA-256]
    G -->|一致| H[写入清单<br/>再更新 latest.json]
    G -->|不一致| X[中止：清单绝不写入]
```

每一轮：

1. 扫描该分层配置的路径，逐文件算 SHA-256。
2. 与上一份清单比对，未变文件继续指向已持有它的数据包。
3. 只把新增/变更文件打包成 `tar.gz`（按可配置目标切分，默认按 200 MB 源数据一包）。
4. 上传每个包后，**再把它下载回来比对 SHA-256**。校验失败则整轮中止、不写清单——上一份快照仍是权威版本。
5. 写入新清单（一份完整的文件 → 数据包映射），再更新 `latest.json`。

桶内对象布局：

```
<分层>/packs/<时间戳>-NNN.tar.gz
<分层>/manifests/<时间戳>.json
<分层>/latest.json
```

恢复时只读一份清单、只下载它引用的包、解包，并**逐文件重新校验哈希**。全部文件对上，恢复才算成功。

维护模式（`--maintain`）会回下载并校验全部被引用的包，报告孤儿包（被剪枝快照遗留下来的），加上 `--prune --gc` 后按保留策略剪枝并回收孤儿。

### 值得知道的细节

- **符号链接**按目标内容存储（dereference，恢复为普通文件），且每轮强制重打包——链接目标会变而链接路径不变，链接本身的哈希证明不了任何事。
- **密钥文件按模式排除**（示例配置含 `.env*`、`*secret*`、`*credential*`、`.git`、`node_modules` 等）。R2 自身的凭据只走环境变量，本代码从不将其落盘。
- **暂存目录可配置**（`work_dir`）。在 `/tmp` 是小 tmpfs 的主机上，200 MB 的包根本放不下——请把暂存放到真实文件系统。崩溃残留的暂存目录会在下一轮自动清理。

## 与 restic / rclone 的区别

| | rclone 同步 | restic | r2-snapshot-backup |
|---|---|---|---|
| 时间点快照 | ❌（镜像） | ✅ | ✅ |
| 恢复模型 | 拷回 | 仓库 + 索引 | **一份 JSON 清单** |
| 周期性全量重传 | 不适用 | 不需要（块级去重） | **不需要** |
| 快照内块级去重 | ❌ | ✅ | ❌（仅文件级） |
| 加密 | 可选（crypt） | 内置 | **暂无**（见限制） |
| 依赖 | Go 二进制 | Go 二进制 | **仅 Python 3 标准库** |
| 状态可肉眼检查 | 文件 | 仓库格式 | **纯 JSON 清单** |

本工具刻意不做 restic 在大型去重负载上的竞争者。它针对的是：想要能用 `cat` 审计的快照、恢复路径无需重放链条、且工具小到一次能读完（约 600 行）的场景。

## 快速开始

### 1. 本地演示（无需云账号）

```bash
git clone <本仓库> && cd r2-snapshot-backup
mkdir -p demo-data/notes
echo "important" > demo-data/notes/todo.txt
cp config.example.json config.json   # 把 root/include 路径改到 demo-data
python3 backup.py --config config.json --backend local --storage-dir ./store --layer critical

# 改一个文件再跑一次——只上传那一个文件
echo "more" >> demo-data/notes/todo.txt
python3 backup.py --config config.json --backend local --storage-dir ./store --layer critical

# 把最新快照恢复到别处并校验
python3 backup.py --config config.json --backend local --storage-dir ./store \
    --layer critical --restore latest ./restore-out
```

完整实录（首次备份 → 单文件增量 → 恢复 → 哈希对照）见 [SMOKE_TEST.md](SMOKE_TEST.md)。

### 2. Cloudflare R2

建桶、签发一个对该桶有读写权限的 API 令牌，然后：

```bash
export CLOUDFLARE_ACCOUNT_ID="..."
export R2_BUCKET="my-backups"
export CLOUDFLARE_API_TOKEN="..."
python3 backup.py --config config.json --backend r2 --layer critical
python3 backup.py --config config.json --backend r2 --layer critical --dry-run   # 只扫描 + 比对
python3 backup.py --config config.json --backend r2 --maintain                    # 只巡检，不删任何东西
python3 backup.py --config config.json --backend r2 --maintain --prune --gc       # 剪枝 + 回收孤儿
```

### 配置

```json
{
  "root": ".",
  "work_dir": ".backup-work",
  "pack_target_bytes": 209715200,
  "layers": [
    {"name": "critical", "include": ["notes", "settings.json"],
     "exclude": ["*.tmp", ".env*", "*secret*", "*credential*", ".git", "node_modules"]}
  ]
}
```

路径相对 `root`（`root` 本身相对配置文件所在目录）。各分层是独立的快照系列——例如小而关键的一组每几小时一轮、大归档一组每天一轮，下面的生产部署正是这样跑的。

## 生产实测

本工具自 **2026-12-05** 起在生产环境无人值守运行，为一处个人 AI 智能体部署做定时备份（关键层每 6 小时、归档层每天、每月维护）。实测数据：

| 运行 | 范围 | 结果 |
|---|---|---|
| 关键层恢复演练 | 74 个文件 / 1.56 MB | **2.8 秒**恢复，**74/74 SHA-256 全对** |
| 归档层首次运行 | 9,003 个文件 / 1.18 GB | 上传 **6 包 / 1.09 GB** |
| 归档层全量恢复演练 | 9,003 文件的快照 | **9,010/9,010 文件哈希全对，耗时 560.7 秒** |
| 归档层增量轮 | 21 个变更文件 | **83 秒**完成，只打包变更文件 |
| 归档层日轮（2026-12-11） | 扫描 19,916 个文件，53 个变更 | 上传 **1 包 / 81 MB**，哈希校验通过，耗时 **178 秒** |

归档层已从 9,003 个文件长到约 19,900 个；因为只搬变更文件，日轮仍在几分钟内完成。

## 保留策略

由 `--maintain --prune` 执行：

- 14 天内的快照全保留
- 之后按 ISO 周保留最新一份，留 8 周
- 再之后按月保留最新一份，留 6 个月

只被已剪枝清单引用的包会成为孤儿，由 `--gc` 回收。

## 限制

- **未加密**。清单里如实记录 `"encrypted": false`。桶必须设为私有、令牌必须保管好。客户端加密在路线图上，不在代码里——别把规划当功能。
- **单机、文件级粒度**。无块级去重、无多机协调、无数据库在线快照。
- **恢复以分层为单位全量恢复**（暂无单文件恢复命令；用清单 + `tar` 可手工完成）。

## 路线图

- 可选客户端加密（age 或 AES-GCM），清单只保留文件元数据可读
- 单文件恢复
- 对大而慢变文件的内容定义分块
- S3 兼容后端（存储接口已隔离在 `storage.py`）

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。简而言之：只用 Python 3 标准库、清单保持可读的纯 JSON、校验环节绝不削弱。

## 许可证

MIT — 见 [LICENSE](LICENSE)。
