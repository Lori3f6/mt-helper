"""刷流种子评分。

候选种子（站点 RSS + 详情接口）和存量种子（qBittorrent 任务）用同一个 `rate`
函数打分，两侧的数据来源不同但口径一致，因此分数可以互相比较：候选分高的优先
添加，存量分低的腾出空间给下一轮的高分候选。

评分形状参考 ptool 的刷流算法（reference/ptool/cmd/brush/strategy/strategy.go
的 RateSiteTorrent），差异见下面各常量与 `rate` 的注释。
"""

from __future__ import annotations

from typing import Any

GIB = 1024 ** 3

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

    没有下载者就没有上传需求，此时直接判 0 —— 这一条与 ptool 不同（ptool 会在
    做种人数为 0 时给出最高的基础分 50），因为对存量种子来说「swarm 里没人下载」
    是最明确的淘汰信号。
    """
    try:
        seeders = max(0, int(seeders or 0))
        leechers = max(0, int(leechers or 0))
    except (TypeError, ValueError):
        return 0.0
    if leechers <= 0:
        return 0.0
    base = 50 if seeders <= 1 else 30 if seeders <= 3 else 10
    return round((base + leechers) * discount_factor(discount) * size_factor(size_bytes, leechers), 2)


# 交付因子的下限。产出为 0 时返回这个值而不是 0：因子为 0 会让任何正数的
# `brush_score_min` 都立刻判它出局，不给任何回旋余地；留一档下限相当于「打到一折」
# 而不是「直接归零」，分数高但暂时没产出的种子还能靠基础分扛过去。
DELIVERY_FLOOR = 0.1


def delivery_factor(actual_bytes_per_hour: Any, reference_bytes_per_hour: Any) -> float:
    """实际产出相对参考速率的完成度，把 [0, 1] 线性映射到 [DELIVERY_FLOOR, 1]。

    参考速率由调用方给出（刷流服务传的是「所有任务里的最大上传量」按基准缩放后的
    值）。种子分数乘上这个因子后，光有 swarm 需求但实际没上传量的种子会被压低，
    从而被淘汰掉。

    返回上限是 1.0，所以存量分永远不会超过同等条件下候选种子的分 —— 两边还在同一个
    刻度上，`brush_score_min` 这个阈值不会因为引入实测数据而失真。

    参考值 <= 0（功能未开启）或拿不到实测速率（历史不足一小时、刚加入的种子）时返回
    1.0，也就是不惩罚，行为与引入这个因子之前完全一致。
    """
    try:
        reference = float(reference_bytes_per_hour or 0)
    except (TypeError, ValueError):
        return 1.0
    if reference <= 0 or actual_bytes_per_hour is None:
        return 1.0
    try:
        actual = max(0.0, float(actual_bytes_per_hour))
    except (TypeError, ValueError):
        return 1.0
    ratio = min(1.0, actual / reference)
    return DELIVERY_FLOOR + (1 - DELIVERY_FLOOR) * ratio


def score_for_task(task: dict[str, Any], record: dict[str, Any] | None = None) -> float | None:
    """算一个 qBittorrent 任务当前的收益分。

    保种清理判定和任务列表展示共用这一个入口，页面上看到的分数就是判定用的分数。
    `record` 是 `brush_torrents` 里的记录，提供加种时的优惠和体积；非刷流任务没有
    这份记录，优惠按 1.0 计。swarm 数据缺失时返回 None，调用方应显示为空而不是 0。
    """
    counts = swarm_counts(task)
    if counts is None:
        return None
    seeders, leechers = counts
    stored = record or {}
    size_bytes = stored.get("size_bytes") or task.get("size")
    return rate(seeders, leechers, stored.get("discount"), size_bytes)


def swarm_counts(task: dict[str, Any]) -> tuple[int, int] | None:
    """从 qBittorrent 任务里取 swarm 的（做种数, 下载数）。

    用 num_complete / num_incomplete（swarm 总数），不用 num_seeds / num_leechs
    ——后两者只是「当前已连接的」对端数量，对正在做种的任务通常只有 0-3 个，
    不能代表 swarm 规模，也无法和站点侧报的 swarm 数比较。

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
