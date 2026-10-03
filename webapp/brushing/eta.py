"""Estimate only remaining network work; local/cache skips have zero cost."""
from __future__ import annotations

import time
from typing import Callable


class CandidateETA:
    def __init__(self, costs: dict[int, str | None], initial_seconds: float,
                 *, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        initial = max(0.1, float(initial_seconds))
        self.averages = {'detail': initial, 'download': initial + 1.0}
        self.costs = dict(costs)
        self.active: tuple[int, str, float] | None = None

    def begin(self, index: int, stage: str) -> None:
        self.costs[index] = stage
        self.active = (index, stage, self.clock())

    def finish_request(self) -> None:
        if self.active is None:
            return
        _index, stage, started = self.active
        elapsed = max(0, self.clock() - started)
        self.averages[stage] = self.averages[stage] * 0.65 + elapsed * 0.35
        self.active = None

    def complete(self, index: int) -> None:
        self.costs[index] = None
        if self.active and self.active[0] == index:
            self.finish_request()

    def remaining(self) -> float:
        total = sum(self.averages[stage] for stage in self.costs.values() if stage is not None)
        if self.active:
            index, stage, started = self.active
            if self.costs.get(index) == stage:
                total -= min(self.averages[stage], max(0, self.clock() - started))
        return round(max(0, total), 1)
