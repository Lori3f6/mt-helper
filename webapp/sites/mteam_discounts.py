"""M-Team discount refresh for tracked brush torrents."""

from __future__ import annotations

from ..brushing.constants import DISCOUNT_REFRESH_BATCH_SIZE
from ..brushing.rss import parse_datetime
from ..brushing.runtime import BrushRuntime
from ..cancellation import BrushStopped
from ..drivers.http_audit import request_scope
from ..errors import ApiError


class DiscountRefresh:
    def __init__(self, runtime: BrushRuntime):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings

    def _run_discount_refresh(self) -> None:
        with self.runtime._http_cancellation_scope():
            self._run_discount_refresh_inner()

    @request_scope("brush.discount_refresh")
    def _run_discount_refresh_inner(self) -> None:
        """分批刷新刷流任务的优惠状态。

        加种时就记录了免费到期时间，但升级前加入的任务没有这份数据，
        需要补查；免费优惠偶尔也会提前结束，所以定期复查一遍。运行在刷流和保种检查
        所在的同一个线程里，因此每批都有数量上限，避免长时间占住线程。
        """
        self.runtime._check_stopped()
        rows = self.state.discount_refresh_batch(DISCOUNT_REFRESH_BATCH_SIZE)
        if not rows:
            return
        values = self.settings.load()
        mt = self.runtime._mteam_client(values)
        delay_min = float(
            values.get("common_api_delay_min_seconds", values.get("brush_api_request_delay_min", 3))
            or 0
        )
        delay_max = float(
            values.get("common_api_delay_max_seconds", values.get("brush_api_request_delay_max", 5))
            or delay_min
        )
        for row in rows:
            mteam_id = str(row.get("mteam_id", "")).strip()
            if not mteam_id:
                continue
            try:
                self.runtime._delay(delay_min, delay_max)
                details = mt.detail(mteam_id)
                self.runtime._check_stopped()
                status = details.get("status") if isinstance(details.get("status"), dict) else {}
                discount = str(status.get("discount") or details.get("discount") or "").upper()
                free_end = parse_datetime(status.get("discountEndTime"))
                # 没有到期时间时写 0 而不是 NULL：0 表示「免费且不会到期」，与「还没查过」
                # 区分开，否则永久免费的种子每次都会被重新查询。
                self.state.update_discount(
                    mteam_id, discount, free_end.timestamp() if free_end else 0.0
                )
            except BrushStopped:
                raise
            except Exception as exc:  # noqa: BLE001 - 单个任务查不到不该拖住整批
                # 仍然标记成已查询：这批是按「最久没查过」排序的，失败的任务如果一直
                # 排在队首，后面的任务就永远轮不到。
                self.state.mark_discount_checked(mteam_id)
                if isinstance(exc, ApiError) and self._is_torrent_not_found_error(exc):
                    self._record_discount_warning(mteam_id, exc)
                else:
                    self.runtime._record_background_error(exc, activity="discount")

    @staticmethod
    def _is_torrent_not_found_error(exc: ApiError) -> bool:
        message = str(getattr(exc, "message", exc)).replace("種", "种")
        return "种子未找到" in message

    def _record_discount_warning(self, mteam_id: str, exc: ApiError) -> None:
        try:
            self.state.record_message(
                source="刷流",
                event_type="background_warning",
                severity="warning",
                title="优惠状态复查警告",
                message=f"M-Team 中找不到种子 {mteam_id}，已跳过本次优惠状态复查。",
                details="刷流后台任务：discount",
                payload={"mteam_id": mteam_id, "upstream_message": str(exc)},
            )
        except Exception:
            pass  # Warnings must not interrupt the background refresh loop.
