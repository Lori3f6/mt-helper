"""Brush policy constants."""

import re
from datetime import timedelta, timezone

SHANGHAI_TIMEZONE = timezone(timedelta(hours=8))
ID_IN_NAME = re.compile(r"\[(\d+)\]")
# 低分淘汰的删除原因前缀，同时用作冷却原因标识。
SCORE_REASON_PREFIX = "预计收益分 "
# 未完成且失去免费优惠的删除原因前缀。
NOT_FREE_REASON_PREFIX = "未完成且非免费："
# M-Team 上算作「免费」的优惠档位。
FREE_DISCOUNTS = frozenset({"FREE", "_2X_FREE", "FREE_2X"})
# 优惠状态的复查间隔与每批数量。查询要走 M-Team API 且与刷流共用同一个线程，
# 因此每批有上限；免费优惠很少提前结束，半小时一轮足够。
DISCOUNT_REFRESH_INTERVAL_SECONDS = 30 * 60
DISCOUNT_REFRESH_BATCH_SIZE = 15
# 保种检查的执行间隔。它跑在自己的线程里，不受刷流周期时长影响。
RETENTION_INTERVAL_SECONDS = 60
# Tracker 状态定期检查间隔（每 5 分钟检查一次失效种子）。
TRACKER_CHECK_INTERVAL_SECONDS = 5 * 60
TRACKER_UNREGISTERED_MARKER = "torrent not registered with this tracker"
# Reannounce scheduling is kept separate from the brush cycle and runs only when enabled.
AUTO_REANNOUNCE_SCAN_INTERVAL_SECONDS = 15
# 实测上传速率的统计窗口，与「最近一小时上传增量」这个设置同名同义。
UPLOAD_RATE_WINDOW_SECONDS = 3600
# 效率参照值取有产出任务的中位数。样本太少时中位数没有代表性，少于这个数量就
# 不给存量任务打分，它们既不显示分数也不会被淘汰。
EFFICIENCY_MIN_SAMPLE_TASKS = 3
# 磁盘超限淘汰的删除原因前缀。
EVICT_REASON_PREFIX = "磁盘超限淘汰 "
# Retry the original request three more times before skipping an RSS item.
DETAIL_RETRY_COUNT = 3
