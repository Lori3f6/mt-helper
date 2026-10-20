# 剩余空间来源与预算口径

## 数据来源

网页剩余空间与空间准入检查通过 `QBitClient.free_space()` 读取 qBittorrent：

```text
GET {qbit_url}/api/v2/sync/maindata
server_state.free_space_on_disk
```

单位为字节。无有效数值时驱动报错，不使用网页服务所在主机的磁盘空间代替。接口报告的空间不按每个任务保存目录单独查询。

通用设置 `common_min_free_space_gb` 按 `1024³` 转为字节。

## 刷流：物理预算与容量额度分开

| 项目 | 口径 |
| --- | --- |
| 网页实际剩余空间 | qBittorrent 报告的真实剩余字节。 |
| 现有任务的物理可用预算 | 实际剩余空间减去所有任务待下载的字节；包括刷魔、手动任务和保留任务，不加回其他任务的已占用空间。 |
| 新增任务准入 | 在物理可用预算中继续扣除待确认添加的空间预留和新种大小，并检查总任务数、未完成任务数及本站/总刷流容量额度。 |
| 自动回收触发 | 后台常规回收在现有任务的物理可用预算小于或等于下限时触发；为新种回收仅在扣除新种大小后预算低于下限时触发。新种必须先通过优惠、大小、实际种子文件校验与哈希防重检查，才允许回收。 |
| 回收顺序 | 仅在当前站点内按 qBittorrent 的 `added_on` 从早到晚选择已完成任务；缺失时使用数据库添加时间，再以 hash 稳定排序。 |
| 每次删除后 | 重新读取任务和真实空间，确认任务移除且可用预算增加后才考虑下一次；为候选腾空间时，扣除新种大小后预算大于或等于下限即停止并添加；后台常规回收在现有预算超过下限时停止。未确认释放时持久化等待状态，重启后先确认上一次删除。 |
| 本站/总刷流容量额度 | 按未保留的受管刷流任务完整大小核算，仅限制新增，不触发自动删除；额度为 0 表示不限。 |
| 手动保留 | 网页单个/批量保留或检测到分类变化后，不参与自动删除、刷流容量额度和首页刷流空间统计；实际磁盘占用和待下载字节仍受物理预算约束。 |

全站空间回收与网页保留操作共用锁；每次删除前重新检查分类与保护状态。本站没有可清理的已完成任务时停止回收并暂缓下载，不删除其他站点或受保护任务。

## 刷魔

刷魔保种与替换策略不随本次刷流重构改变。刷魔新增和替换等请求继续使用共享下载准入检查；其空间清理仍使用刷魔自身策略。

## 代码位置

- 空间来源：[drivers/qbittorrent.py](../webapp/drivers/qbittorrent.py) 的 `free_space()`。
- 新增准入：[download_admission.py](../webapp/download_admission.py)。
- 刷流预算：[brushing/cycle.py](../webapp/brushing/cycle.py)、[brushing/policy.py](../webapp/brushing/policy.py)。
- 本站回收：[brushing/retention.py](../webapp/brushing/retention.py) 的 `reclaim_space()`。
- 保留状态：[storage/brush.py](../webapp/storage/brush.py)、[tasks.py](../webapp/tasks.py)。
