"""刷流种子评分。

候选种子（站点 RSS + 详情接口）和存量种子（qBittorrent 任务）用同一个 `rate`
函数打分，两侧的数据来源不同但口径一致，因此分数可以互相比较：候选分高的优先
添加，存量分低的腾出空间给下一轮的高分候选。

评分形状参考 ptool 的刷流算法（reference/ptool/cmd/brush/strategy/strategy.go
的 RateSiteTorrent），差异见下面各常量与 `rate` 的注释。
"""

from __future__ import annotations

from typing import Any

GIB = 1024**3

DISCOUNT_FACTORS = {
    "FREE_2X": 2.0,
    "_2X_FREE": 2.0,
}

# 体积系数：小种子下载快、周转快，单位磁盘时间的产出更高，因此体积越小系数越大。
# 与 ptool 的差异：ptool 的 ≤1 GiB 档是 ×10，这里下调为 ×3。×10 会让几百 MB 的
# 种子压过体积更大、下载者更多的高产种子，而刷流的磁盘预算同时受
# brush_disk_space_limit_gb 和 brush_max_unfinished_downloads 两道闸限制，
# 系数过陡会把预算全部花在微型种子上。
SIZE_FACTORS = (
    (1 * GIB, 3.0),
    (10 * GIB, 2.0),
    (20 * GIB, 1.0),
    (50 * GIB, 0.5),
    (100 * GIB, 0.1),
)

# 超过 100 GiB 的种子不再按体积算，改看下载人数，人数不够直接判 0。
HUGE_SIZE_TIERS = (
    (1000, 100.0),
    (500, 50.0),
    (100, 10.0),
)


def size_factor(size_bytes: Any, leechers: int) -> float:
    try:
        size = int(size_bytes or 0)
    except (TypeError, ValueError):
        return 1.0
    if size <= 0:
        return 1.0
    for limit, factor in SIZE_FACTORS:
        if size <= limit:
            return factor
    for threshold, factor in HUGE_SIZE_TIERS:
        if leechers >= threshold:
            return factor
    return 0.0


def discount_factor(discount: Any) -> float:
    # 未识别的优惠一律按 1.0 计，避免元数据缺失把种子分数直接打成 0 而被误删。
    return DISCOUNT_FACTORS.get(str(discount or "").upper(), 1.0)


def rate(seeders: Any, leechers: Any, discount: Any, size_bytes: Any) -> float:
    """单个种子的预期刷流收益分。

    没有下载者就没有上传需求，此时直接判 0。ptool 相反，它会在做种人数为 0 时给出
    最高的基础分 50。对存量种子来说，swarm 里没人下载是最明确的淘汰信号，所以不采纳
    那个做法。
    """
    try:
        seeders = max(0, int(seeders or 0))
        leechers = max(0, int(leechers or 0))
    except (TypeError, ValueError):
        return 0.0
    if leechers <= 0:
        return 0.0
    base = 50 if seeders <= 1 else 30 if seeders <= 3 else 10
    return round(
        (base + leechers) * discount_factor(discount) * size_factor(size_bytes, leechers), 2
    )


# 存量收益分的刻度：达到参照效率记 100 分，两倍记 200 分。
EFFICIENCY_SCALE = 100.0


def torrent_efficiency(actual_bytes_per_hour: Any, size_bytes: Any) -> float | None:
    """单位磁盘的实测上传量，即每小时每字节磁盘产出多少字节上传。

    刷流真正受限的资源是磁盘，所以用效率而不是绝对上传量来衡量价值：一个大种子
    即便绝对上传量不低，只要摊到每 GB 上不如别人，就该排在后面。
    """
    if actual_bytes_per_hour is None:
        return None
    try:
        size = max(1, int(size_bytes or 0))
        actual = max(0.0, float(actual_bytes_per_hour))
    except (TypeError, ValueError):
        return None
    return actual / size


def efficiency_reference(
    efficiencies: list[float | None],
    minimum_samples: int,
) -> float | None:
    """取所有有产出任务的效率中位数作为参照值。

    用中位数而不是最大值：实测里最高值能到第二名的 8 至 11 倍，拿它当基准等于让
    一个任务给整库定标，其余任务会被统一压到很低的分数上。中位数不会被单个离群值
    带走，而且「100 分等于中位水平」这个刻度好解释。
    """
    positive = sorted(value for value in efficiencies if value and value > 0)
    if len(positive) < minimum_samples:
        return None
    middle = len(positive) // 2
    if len(positive) % 2:
        return positive[middle]
    return (positive[middle - 1] + positive[middle]) / 2


def efficiency_score(
    actual_bytes_per_hour: Any,
    size_bytes: Any,
    reference_efficiency: float | None,
) -> float | None:
    """存量任务的收益分，按效率相对参照值归一化。

    参照值缺失（有产出的任务太少）或者拿不到实测速率（历史不足）时返回 None，
    调用方应把它当作「无从判断」，既不淘汰也不显示数字。
    """
    if reference_efficiency is None or reference_efficiency <= 0:
        return None
    efficiency = torrent_efficiency(actual_bytes_per_hour, size_bytes)
    if efficiency is None:
        return None
    return round(EFFICIENCY_SCALE * efficiency / reference_efficiency, 2)


def swarm_counts(task: dict[str, Any]) -> tuple[int, int] | None:
    """从 qBittorrent 任务里取 swarm 的（做种数, 下载数）。

    用 num_complete / num_incomplete（swarm 总数），不用 num_seeds / num_leechs。
    后两者只是当前已连接的对端数量，对正在做种的任务通常只有 0-3 个，不能代表 swarm
    规模，也无法和站点侧报的 swarm 数比较。

    字段缺失、或做种数和下载数同时为 0 时返回 None，调用方应跳过这一次评分，而不是
    按 0 计算：swarm 数为 0 会走到「没有下载者」分支得到 0 分，被误判成待淘汰。同时
    为 0 只说明 tracker 还没报到（实测刚加入的任务会出现这种状态，此时已连接对端
    可能已经有几个），无法和「swarm 真的死掉」区分，因此按数据缺失处理。
    """
    complete = task.get("num_complete")
    incomplete = task.get("num_incomplete")
    if complete is None or incomplete is None:
        return None
    try:
        seeders = max(0, int(complete))
        leechers = max(0, int(incomplete))
    except (TypeError, ValueError):
        return None
    if seeders == 0 and leechers == 0:
        return None
    return seeders, leechers
