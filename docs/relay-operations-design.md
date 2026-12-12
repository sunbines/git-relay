# 中转缓存、续传与批量操作设计

这些功能适合反复克隆同一仓库、通过不稳定链路传输大仓库，以及轮换中转地址的场景。Windows 图形界面和 Linux 命令行共用传输、流量计量和配置逻辑。

## 源码配置与入口

| 功能 | 命令行 | Windows Options |
| --- | --- | --- |
| 克隆缓存 | `git-relay clone --cache URL DEST` | **Connection → Reuse remote clone cache** |
| 断点续传 | `git-relay clone --resume URL DEST` | **Connection → Resume interrupted clone transfers** |
| 月度流量 | `git-relay traffic --month current` | **Traffic → This month** |
| 中转配置 | `git-relay --profile office check` | **Profiles → Load / Save as…** |
| 批量拉取 | `git-relay fetch-all --dry-run` | **Repositories → Fetch all** |

缓存和续传可以同时开启。两项默认关闭，可通过 `[clone]` 持久化。命令行的 `--no-cache` 和 `--no-resume` 可以临时关闭配置中的默认值。

```toml
[remote]
host = "relay.example.com"
user = "git"
traffic_budget_bytes = 53687091200

[clone]
cache = true
resume = true
resume_max_bytes = 5368709120

[git]
repositories = ["./project-a", "./project-b"]
```

## 克隆镜像缓存

完整历史且没有启用递归子模块的克隆可以复用镜像。镜像位于中转机的 `<cache_dir>/clone-mirrors/`，按仓库 URL 和 Git 可执行文件生成键，使用每个镜像独立的文件锁。`cache_dir` 可以通过 `[git].cache_dir` 设置，默认使用中转用户的 `~/.cache/git-relay`。

首次克隆建立裸镜像。后续克隆从上游刷新引用和新增对象，更新默认 `HEAD`，再从中转机本地镜像创建并打包工作副本。发给客户端的仓库保留上游 URL 作为 `origin`。上游刷新失败时，克隆会报错。

浅克隆和递归子模块继续直接从上游获取，从而保留原有的深度和相对子模块地址语义。镜像和可续传归档占用的是不同的磁盘空间。镜像长期保留，应使用中转账号专用的缓存目录，并按需清理无需再访问的镜像。

## 克隆归档续传

1. 客户端根据目标路径、中转连接和克隆选项确定本地任务键，在用户状态目录保存任务 ID 和已收到的部分归档。
2. 中转机在 `<cache_dir>/transfers/` 创建归档及其 SHA-256。归档和校验值都准备好后才作为续传来源。每次传输返回完整大小和摘要。
3. 断线后，客户端按当前文件大小继续读取同一归档。自动尝试仍未完成时，可以重跑同一条克隆命令。恢复依据是归档 ID，续传中的内容来自同一个快照。
4. 客户端先验完整文件长度和 SHA-256，再解包到暂存目录。归档过期会从头建立快照，校验不符会丢弃部分文件并重试。解包后清理本地归档并尝试释放中转机归档。

未完成归档保留约 48 小时，在下一次续传操作时清理。本地锁阻止同一任务的并发写入。远端归档以独立目录和文件锁管理，默认最多保留约 5 GiB，可用 `clone.resume_max_bytes` 调整。生成归档需要额外临时空间，应给中转机预留足够磁盘。Linux 中转机需要 `flock`、`sha256sum`、`tail` 及现有 Git 和归档工具。

已有的 `--force` 规则继续适用。用户显式要求覆盖时，已有目标目录会在开始克隆前删除。

## 流量周期与提醒

每次中转传输同时更新累计值和按本机日期分桶的每日值，均按使用的中转地址分组。已有累计值会保留，从支持每日记录的版本开始可按日期查询。

```bash
git-relay traffic
git-relay traffic --month previous
git-relay traffic --month 2026-12
git-relay traffic --from 2026-12-01 --to 2026-12-15
```

`remote.traffic_budget_bytes` 按当前配置的中转地址汇总当月下载、回传和上传的内容字节。跨过 80% 或 100% 时，在本次操作结束时提醒。设置为 `0` 关闭提醒。查看各方向的统计口径和导出方式，请参见[中转可靠性与运维功能设计](中转可靠性与运维功能设计.md)。

## 中转配置和批量 Fetch

配置文件旁的 `profiles/` 目录保存命名配置。例如 `profiles/office.toml` 是一份完整的独立配置，可用 `git-relay --profile office ...` 选择。`git-relay profiles` 列出名称。Windows 可以在 **Profiles** 页保存当前设置或加载其他配置。不同配置可以各自指定中转地址、SSH 私钥、默认仓库、批量列表及提醒额度。保存时会省略密码。

批量 Fetch 按 `[git].repositories` 的顺序处理仓库，列表中的相对路径以配置文件所在目录为基准。多个路径指向同一个 Git 工作树时只处理一次。某个仓库失败后会继续处理剩余仓库，最终用失败退出码提示。批量命令执行的是 `fetch`，现有分支合并和推送仍通过各自的命令完成。

## 验证场景

- 对无新提交的同一上游连续执行两次 `clone --cache`，第二次的上游 pack 字节为零，回传仍有记录。
- 上游新增提交后再次克隆，结果应包含新提交，下载量只包括刷新镜像所需的数据。
- 模拟两次回传断线后重新执行同一命令，从保留的字节继续，并校验最终归档摘要。
- 检查旧累计数据、当月与自定义范围、额度阈值和多地址统计。
- 使用两个配置切换中转设置，验证批量列表中的重复仓库和单个失败路径。
