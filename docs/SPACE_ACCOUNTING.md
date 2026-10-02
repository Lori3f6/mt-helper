# 剩余空间来源与预算口径

## 数据来源

网页设置中的剩余空间、刷流空间判断和刷魔空间判断，都通过 `QBitClient.free_space()` 读取：

```text
GET {qbit_url}/api/v2/sync/maindata
server_state.free_space_on_disk
```

单位为字节。接口没有有效数值时驱动报错，网页会显示不可用；网页后端没有用自身主机的 `disk_usage`、`statvfs` 或 `df` 替代这个值。显示的是 qBittorrent 报告的空间，不是针对每个自定义保存路径分别查询。

通用设置 `common_min_free_space_gb` 是用户配置的下限，按 `1024³` 转成字节；实际剩余空间才来自 qBittorrent。

## 当前判断方式

| 使用位置 | 当前口径 |
| --- | --- |
| 通用设置的剩余空间显示 | 直接显示 qBittorrent 返回值。 |
| 刷魔候选添加、替换和手动添加 | 按 qBittorrent 剩余空间扣除新任务大小，与通用下限比较；相关流程也检查刷魔任务配额。 |
| 刷魔保种清理 | qBittorrent 剩余空间低于通用下限时，触发受管任务的空间清理规则。 |
| 刷流筛选和添加 | 使用调整后的预算：`qBittorrent 剩余空间 + 非刷流任务已占用的逻辑字节 - 未完成刷流任务待下载字节`；加入候选前再扣除候选大小，与通用下限比较。 |
| 刷流任务空间配额 | 同时检查总刷流上限 `common_brush_max_space_gb` 和当前站点独立上限（默认 M-Team 使用 `brush_max_space_gb`），按任务总大小核算；两个上限都大于 0 时，按各自已占用额度判断。 |
| 刷流按收益分清理之后 | 刷流配额减去删除任务的大小，可用预算加上该预计释放量，然后继续判断。 |

因此，**刷流目前的下限是调整后的预算下限，不能保证 qBittorrent 实际剩余空间始终高于设置值**。非刷流任务占用被加回，以及文件删除尚未真正释放空间时，预算都可能高于实际剩余空间。

总刷流空间和各站点空间是任务配额，不是 qBittorrent 报告的实际磁盘剩余空间。各站分别统计已追踪任务，全站任务合计受总上限限制；任一上限设为 0 时，该项不限制。刷流周期串行执行，避免不同站点同时占用同一份总额度。设置页会比较总上限与各站上限之和。

若统一为严格物理下限，应将它与刷流任务配额分开：物理预算从 qBittorrent 实际剩余空间扣除待下载量和新增任务大小，清理后重新读取实际空间。这个调整会改变空间不足时的添加、清理行为。

## 代码位置

- 来源：[drivers/qbittorrent.py](../webapp/drivers/qbittorrent.py) 的 `free_space()`。
- 网页显示：[tasks.py](../webapp/tasks.py) 的 `qbit_free_space()`。
- 刷流：[brushing/cycle.py](../webapp/brushing/cycle.py)、[brushing/policy.py](../webapp/brushing/policy.py) 的空间核算及 `_over_space_budget()`。
- 刷流清理：[brushing/retention.py](../webapp/brushing/retention.py) 的 `_evict_for_space()`。
- 刷魔：[magic_farming/candidates.py](../webapp/magic_farming/candidates.py)、`replacements.py`、`manual.py` 和 `retention.py`。
