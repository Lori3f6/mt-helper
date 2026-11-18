"""Shared reservations for every application-owned qBittorrent addition.

Snapshots and HTTP requests run outside the reservation lock. Accepted additions
remain reserved until visible in a newer snapshot; ambiguous failures remain
reserved until qBittorrent confirms their outcome, including across restarts.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from uuid import uuid4

from .cancellation import OperationCancelled
from .errors import ApiError, TorrentAlreadyExists, WebAppError
from .files import atomic_write_json
from .formatting import format_bytes

GIB = 1024**3


def _integer(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _limit_bytes(values: Mapping[str, Any], key: str) -> int:
    try:
        return max(0, int(float(values.get(key, 0) or 0) * GIB))
    except (TypeError, ValueError, OverflowError) as exc:
        raise WebAppError(f"容量设置无效：{key}") from exc


def _task_hashes(task: Mapping[str, Any]) -> set[str]:
    return {str(task.get(key) or "").lower() for key in ("hash", "infohash_v1", "infohash_v2")
            if str(task.get(key) or "").strip()}


def _pending_bytes(task: Mapping[str, Any]) -> int:
    if task.get("amount_left") is not None:
        return _integer(task["amount_left"])
    size = _integer(task.get("size"))
    try:
        progress = float(task.get("progress", 0) or 0)
        if not math.isfinite(progress):
            return size
        return max(0, math.ceil(size * (1 - min(1, max(0, progress)))))
    except (TypeError, ValueError):
        return size


def _unfinished(task: Mapping[str, Any]) -> bool:
    if _pending_bytes(task) > 0:
        return True
    try:
        progress = float(task.get("progress", 0) or 0)
        return not math.isfinite(progress) or progress < 1
    except (TypeError, ValueError):
        return True


@dataclass
class _Reservation:
    token: str
    client_id: str
    site_id: str
    purpose: str
    torrent_id: str
    size_bytes: int
    info_hashes: list[str]
    name: str
    status: str = "reserved"
    seen: bool = False


@dataclass
class _Snapshot:
    sequence: int
    tasks: list[dict[str, Any]]
    free_bytes: int
    owners: list[dict[str, Any]] = field(default_factory=list)


class DownloadAdmission:
    def __init__(
        self, ownership_provider: Callable[[], Iterable[dict[str, Any]]] | None = None,
        *, state_path: Path | str | None = None,
    ) -> None:
        self.ownership_provider = ownership_provider or (lambda: ())
        self.state_path = Path(state_path) if state_path is not None else None
        self._lock = threading.RLock()
        self._sequence = 0
        self._snapshots: dict[str, _Snapshot] = {}
        self._reservations: dict[str, _Reservation] = {}
        self._active_submissions: set[str] = set()
        if self.state_path is not None and self.state_path.exists():
            try:
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                if saved.get("version") != 1 or not isinstance(saved.get("reservations"), list):
                    raise ValueError("unknown reservation state")
                for item in saved["reservations"]:
                    entry = _Reservation(**item)
                    # A process may have exited just after sending the request.
                    if entry.status in {"reserved", "submitting"}:
                        entry.status = "uncertain"
                    self._reservations[entry.token] = entry
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                raise WebAppError("下载准入状态文件无法读取，请保留文件并检查待确认任务", 500) from exc
            self.state_path.chmod(0o600)

    @staticmethod
    def client_id(values: Mapping[str, Any]) -> str:
        # Persist only a digest, never the URL, username, password or API key.
        identity = str(values.get("qbit_url") or "").strip().rstrip("/").lower()
        username = str(values.get("qbit_username") or "")
        return hashlib.sha256((identity + "\0" + username).encode()).hexdigest()

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(entry) for entry in self._reservations.values()]

    def resolve(
        self, *, values: Mapping[str, Any], qbit: Any, token: str,
        confirm_absent: bool = False,
    ) -> dict[str, Any]:
        """Reconcile an ambiguous addition, optionally acknowledging its absence.

        Releasing a never-observed request requires an explicit operator choice;
        passing time alone cannot prove that an upstream add was rejected.
        """
        client_id = self.client_id(values)
        with self._lock:
            entry = self._reservations.get(token)
            if entry is None or entry.client_id != client_id:
                raise WebAppError("下载预留不存在", 404)
            if token in self._active_submissions or entry.status in {"reserved", "submitting"}:
                raise WebAppError("添加请求尚在执行，不能解除预留", 409)
        self._refresh(values, qbit)
        with self._lock:
            if token in self._active_submissions:
                raise WebAppError("添加请求尚在执行，不能解除预留", 409)
            matched = self._match(entry, self._snapshots[client_id].tasks)
            if matched:
                return {"status": "present", "hash": str(matched.get("hash") or ""),
                        "message": "qBittorrent 中已存在此种子，保留原任务"}
            if not confirm_absent:
                return {"status": "absent", "message": "最新任务列表未出现此种子，请确认后解除预留"}
            self._release(entry)
            return {"status": "released", "message": "已确认任务不存在并解除预留，可以重新提交"}

    def _persist(self) -> None:
        if self.state_path is not None:
            atomic_write_json(self.state_path, {
                "version": 1,
                "reservations": [asdict(entry) for entry in self._reservations.values()],
            })

    @staticmethod
    def _match(entry: _Reservation, tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
        hashes = set(entry.info_hashes)
        return next((task for task in tasks if hashes.intersection(_task_hashes(task))), None)

    def _refresh(self, values: Mapping[str, Any], qbit: Any) -> _Snapshot:
        client_id = self.client_id(values)
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        # Capture the generation before I/O so an older slow response cannot
        # overwrite a newer snapshot that already saw an accepted addition.
        reader = getattr(qbit, "tasks", None) or qbit.list_tasks
        tasks = [dict(task) for task in reader()]
        free_bytes = qbit.free_space()
        if isinstance(free_bytes, bool) or not isinstance(free_bytes, (int, float)) or not math.isfinite(free_bytes) or free_bytes < 0:
            raise WebAppError("无法确认 qBittorrent 真实磁盘剩余空间，暂停新增任务")
        owners = [dict(owner) for owner in self.ownership_provider()
                  if not owner.get("client_id") or owner["client_id"] == client_id]
        snapshot = _Snapshot(sequence, tasks, int(free_bytes), owners)
        with self._lock:
            current = self._snapshots.get(client_id)
            if current is not None and current.sequence > sequence:
                return current
            self._snapshots[client_id] = snapshot
            changed = False
            for token, entry in list(self._reservations.items()):
                if entry.client_id != client_id:
                    continue
                matched = self._match(entry, tasks)
                if matched:
                    if not entry.seen:
                        entry.seen = True
                        changed = True
                    known_owner = any(
                        str(owner.get("qbit_hash") or "").lower() in _task_hashes(matched)
                        and owner.get("site_id") == entry.site_id
                        and owner.get("purpose", "brush") == entry.purpose
                        and max(_integer(matched.get("size")), _integer(owner.get("size_bytes"))) >= entry.size_bytes
                        for owner in owners
                    )
                    foreign = entry.name and str(matched.get("name") or "") != entry.name
                    if entry.status in {"accepted", "uncertain"} and (known_owner or entry.purpose == "manual" or foreign):
                        del self._reservations[token]
                        changed = True
                elif entry.seen and entry.status in {"accepted", "uncertain"}:
                    # A newer complete snapshot confirms that a previously
                    # observed task has since been removed.
                    del self._reservations[token]
                    changed = True
            if changed:
                self._persist()
            return snapshot

    def space_snapshot(self, values: Mapping[str, Any], qbit: Any) -> dict[str, Any]:
        """Read the same physical budget used by final download admission."""
        self._refresh(values, qbit)
        client_id = self.client_id(values)
        with self._lock:
            return self._physical_budget(client_id, self._snapshots[client_id])

    def _physical_budget(self, client_id: str, snapshot: _Snapshot) -> dict[str, Any]:
        entries = [item for item in self._reservations.values() if item.client_id == client_id]
        unseen = [item for item in entries if self._match(item, snapshot.tasks) is None]
        pending_bytes = 0
        for task in snapshot.tasks:
            pending = _pending_bytes(task)
            if not _integer(task.get("size")) and _unfinished(task):
                # During metadata loading qBittorrent can report zero size and
                # amount_left. Keep our verified payload size reserved.
                hashes = _task_hashes(task)
                known_sizes = [item.size_bytes for item in entries if hashes.intersection(item.info_hashes)]
                known_sizes.extend(_integer(row.get("size_bytes")) for row in snapshot.owners
                                   if str(row.get("qbit_hash") or "").lower() in hashes)
                pending = max([pending, *known_sizes])
            pending_bytes += pending
        reserved = sum(item.size_bytes for item in unseen)
        return {"tasks": snapshot.tasks, "free_bytes": snapshot.free_bytes,
                "pending_bytes": pending_bytes, "reserved_bytes": reserved,
                "available_bytes": snapshot.free_bytes - pending_bytes - reserved}

    def _check_limits(self, entry: _Reservation, snapshot: _Snapshot, values: Mapping[str, Any]) -> None:
        entries = [item for item in self._reservations.values() if item.client_id == entry.client_id]
        unseen = [item for item in entries if self._match(item, snapshot.tasks) is None]
        total_limit = max(1, _integer(values.get("common_max_total_tasks"), 500) or 500)
        if len(snapshot.tasks) + len(unseen) + 1 > total_limit:
            raise WebAppError(f"qBittorrent 总任务名额已达到 {total_limit}，包括正在添加和待确认的任务")
        budget = self._physical_budget(entry.client_id, snapshot)
        remaining = budget["available_bytes"] - entry.size_bytes
        minimum = _limit_bytes(values, "common_min_free_space_gb")
        if remaining < minimum:
            raise WebAppError(
                f"真实磁盘空间不足：qBittorrent 实际剩余 {format_bytes(budget['free_bytes'])}"
                f" - 现有任务待下载 {format_bytes(budget['pending_bytes'])}"
                f" - 待确认预留 {format_bytes(budget['reserved_bytes'])}"
                f" - 本种大小 {format_bytes(entry.size_bytes)} = 添加后 {format_bytes(remaining)}"
                f" < 剩余空间下限 {format_bytes(minimum)}"
            )

        brush_size = 0
        site_size = 0
        unfinished = 0
        for task in snapshot.tasks:
            hashes = _task_hashes(task)
            owner = next((row for row in snapshot.owners
                          if str(row.get("qbit_hash") or "").lower() in hashes), None)
            shadow = next((item for item in entries if set(item.info_hashes).intersection(hashes)), None)
            if owner is None and shadow is not None:
                owner = asdict(shadow)
            if owner is None or owner.get("protected") or (
                owner.get("purpose", "brush") == "brush"
                and str(task.get("category", owner.get("category", ""))) != str(owner.get("category", ""))
            ):
                continue
            size = max(_integer(task.get("size")), _integer(owner.get("size_bytes")),
                       shadow.size_bytes if shadow is not None else 0)
            if owner.get("purpose", "brush") == "brush":
                brush_size += size
            if owner.get("site_id") == entry.site_id and owner.get("purpose", "brush") == entry.purpose:
                site_size += size
                unfinished += int(_unfinished(task))
        brush_size += sum(item.size_bytes for item in unseen if item.purpose == "brush")
        site_unseen = [item for item in unseen if item.site_id == entry.site_id and item.purpose == entry.purpose]
        site_size += sum(item.size_bytes for item in site_unseen)
        unfinished += len(site_unseen)
        if entry.purpose == "brush":
            global_limit = _limit_bytes(values, "common_brush_max_space_gb")
            if global_limit and brush_size + entry.size_bytes > global_limit:
                raise WebAppError("所有站点的刷流空间预留已达到总刷流空间上限")
            site_limit = _limit_bytes(values, "brush_max_space_gb")
            unfinished_limit = _integer(values.get("brush_max_unfinished_downloads"), 500)
            if unfinished_limit > 0 and unfinished + 1 > unfinished_limit:
                raise WebAppError(f"本站未完成任务与预留已达到 {unfinished_limit} 个")
        elif entry.purpose == "magic":
            site_limit = _limit_bytes(values, "magic_max_space_gb")
        else:
            site_limit = 0
        if site_limit and site_size + entry.size_bytes > site_limit:
            raise WebAppError("本站任务空间与预留已达到容量上限")

    def sync_existing_brush_task(self, state, task, torrent_id, *, candidate=None) -> bool:
        """Serialize ownership adoption across sites and manual/worker requests."""
        from .brushing.existing import sync_existing_task
        with self._lock:
            return sync_existing_task(
                state, task, torrent_id, candidate=candidate, owners=self.ownership_provider(),
            )

    def submit(
        self, *, values: Mapping[str, Any], qbit: Any, site_id: str, purpose: str,
        torrent_id: str, size_bytes: int, info_hashes: Iterable[str], name: str,
        add: Callable[[], Any], check_cancelled: Callable[[], Any] | None = None,
    ) -> Any:
        hashes = sorted({str(value).strip().lower() for value in info_hashes if str(value).strip()})
        if not hashes or size_bytes <= 0:
            raise WebAppError("添加前必须确认种子哈希和有效文件大小")
        if purpose not in {"brush", "magic", "manual"} or not str(site_id).strip():
            raise WebAppError("下载任务缺少有效的站点归属")
        entry = _Reservation(uuid4().hex, self.client_id(values), str(site_id), purpose,
                             str(torrent_id), int(size_bytes), hashes, str(name))
        if check_cancelled:
            check_cancelled()
        self._refresh(values, qbit)
        with self._lock:
            snapshot = self._snapshots[entry.client_id]
            existing = self._match(entry, snapshot.tasks)
            if existing:
                raise TorrentAlreadyExists(existing)
            for other in self._reservations.values():
                if other.client_id != entry.client_id:
                    continue
                if set(other.info_hashes).intersection(hashes) or (other.site_id == entry.site_id and other.torrent_id == entry.torrent_id):
                    raise WebAppError("该种子正在添加或添加结果尚待确认，暂不重复提交", 409)
            # Ownership can change while the task snapshot is in flight (for
            # example, adopting an existing torrent). Check current owners under
            # the same lock used by adoption before granting a new reservation.
            snapshot.owners = [dict(owner) for owner in self.ownership_provider()
                               if not owner.get("client_id") or owner["client_id"] == entry.client_id]
            self._check_limits(entry, snapshot, values)
            self._reservations[entry.token] = entry
            try:
                self._persist()
            except Exception:
                self._reservations.pop(entry.token, None)
                raise
        try:
            if check_cancelled:
                check_cancelled()
        except BaseException:
            self._release(entry)
            raise
        with self._lock:
            self._active_submissions.add(entry.token)
        try:
            return self._send(entry, values, qbit, name, add)
        finally:
            with self._lock:
                self._active_submissions.discard(entry.token)

    def _send(
        self, entry: _Reservation, values: Mapping[str, Any], qbit: Any,
        name: str, add: Callable[[], Any],
    ) -> Any:
        with self._lock:
            entry.status = "submitting"
            try:
                self._persist()
            except Exception:
                # The request has not been sent. Do not leave an in-memory
                # submitting entry that the operator cannot resolve.
                self._release(entry)
                raise
        try:
            response = add()
            if isinstance(response, str) and response.strip().lower() not in {"", "ok", "ok."} and not response.lstrip().startswith("{"):
                raise ApiError("qBittorrent 拒绝添加种子", upstream_status=400)
        except TorrentAlreadyExists:
            self._release(entry)
            raise
        except Exception as exc:
            with self._lock:
                entry.status = "uncertain"
                self._persist()
            try:
                snapshot = self._refresh(values, qbit)
                matched = self._match(entry, snapshot.tasks)
            except Exception:
                matched = None
            if matched:
                if name and str(matched.get("name") or "") != name:
                    self._release(entry)
                    raise TorrentAlreadyExists(matched) from exc
                with self._lock:
                    entry.status = "accepted"
                    self._persist()
                return "Ok."
            if isinstance(exc, ApiError) and exc.upstream_status is not None and 400 <= exc.upstream_status < 500 and exc.upstream_status != 408:
                self._release(entry)
                raise
            if isinstance(exc, OperationCancelled):
                raise
            raise WebAppError("添加结果暂无法确认，已保留空间和任务名额；请对账，确认不存在并解除预留后重试", 503) from exc
        with self._lock:
            entry.status = "accepted"
            self._persist()
        try:
            self._refresh(values, qbit)
        except Exception:
            pass  # An acknowledged addition stays reserved until visible.
        return response

    def _release(self, entry: _Reservation) -> None:
        with self._lock:
            self._reservations.pop(entry.token, None)
            self._persist()


def add_site_torrent(
    owner: Any, *, qbit: Any, site_driver: Any, values: Mapping[str, Any],
    torrent_id: str, size_bytes: int, category: str, tags: str, name: str,
    purpose: str, save_path: str = "", url: str = "",
    check_cancelled: Callable[[], Any] | None = None,
    size_resolved: Callable[[int], Any] | None = None,
) -> Any:
    """Bridge legacy magic/manual writers to the shared file/hash admission path."""
    admission = getattr(owner, "download_admission", None)
    url = url or site_driver.get_download_url(torrent_id)
    if admission is None:
        # Standalone integrations constructed without WebBackend retain their
        # previous API; WebBackend binds one coordinator to every writer.
        return qbit.add_torrent_url(url, category, tags, name, save_path)
    from .drivers.torrent_metadata import torrent_info_hashes, torrent_size_bytes

    if check_cancelled:
        check_cancelled()
    content = site_driver.download_torrent(url)
    hashes = torrent_info_hashes(content)
    size_bytes = max(size_bytes, torrent_size_bytes(content))
    if size_resolved:
        size_resolved(size_bytes)
    configured = str(values.get("common_torrent_dir", values.get("brush_torrent_dir", "")))
    path = owner.settings.torrent_directory.write(configured, f"admission-{uuid4().hex}.torrent", content)
    try:
        return admission.submit(
            values=values, qbit=qbit,
            site_id=str(getattr(owner, "site_id", None) or values.get("current_site_id") or "mteam-default"),
            purpose=purpose, torrent_id=torrent_id, size_bytes=size_bytes,
            info_hashes=hashes, name=name,
            add=lambda: qbit.add_torrent_file(path, category, tags, name, save_path),
            check_cancelled=check_cancelled,
        )
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
