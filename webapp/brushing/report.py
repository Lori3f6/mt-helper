"""Per-cycle candidate outcomes shared by live progress and persisted notifications."""

from __future__ import annotations

from typing import Any


class BrushCycleReport:
    def __init__(self, runtime, run_id: int):
        self.runtime = runtime
        self.run_id = run_id
        self.items: list[dict[str, Any]] = []
        self.status = "running"
        self.reason = "正在准备本轮刷流"
        self.publish()

    def begin(self, items: list[dict[str, Any]]) -> None:
        self.items = [
            {
                "position": index + 1,
                "torrent_id": str(item.get("id", "")),
                "name": str(item.get("title") or f"种子 {item.get('id', '')}"),
                "result": "pending",
                "reason": "等待筛选",
                "cached": False,
                "qualified": None,
                "retry_count": 0,
            }
            for index, item in enumerate(items)
        ]
        self.reason = "正在筛选 RSS 候选"
        self.publish()

    def update(self, index: int, **values: Any) -> None:
        self.items[index] = {**self.items[index], **values}
        self.publish()

    def phase(self, reason: str) -> None:
        self.reason = reason
        self.publish()

    @property
    def added_count(self) -> int:
        return sum(item["result"] == "added" for item in self.items)

    def finish(self, status: str, reason: str) -> dict[str, Any]:
        self.status = status
        self.reason = reason
        for index, item in enumerate(self.items):
            if item["result"] not in {"pending", "checking", "qualified", "adding"}:
                continue
            if status == "stopped":
                outcome, detail = "skipped", "本轮已停止，未完成处理"
            elif status == "error":
                outcome = "failed" if item["result"] in {"checking", "adding"} else "skipped"
                detail = f"本轮异常中止：{reason}"
            else:
                outcome, detail = "skipped", "本轮未添加"
            self.items[index] = {**item, "result": outcome, "reason": detail}
        self.publish()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "site_id": self.runtime.site_policy.site_id,
            "run_id": self.run_id,
            "status": self.status,
            "reason": self.reason,
            "items": [dict(item) for item in self.items],
        }

    def publish(self) -> None:
        # Replace the snapshot; readers never observe a list being mutated in place.
        self.runtime._set_status(cycle_report=self.snapshot())
