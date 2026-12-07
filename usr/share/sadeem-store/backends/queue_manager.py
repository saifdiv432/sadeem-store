# -*- coding: utf-8 -*-
"""On-demand task queue manager for downloads, installs, and updates (no background daemon)."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class QueueTask:
    task_id: str
    app_id: str
    title: str
    action: str  # install | update | uninstall | cleanup | sys_update | fw_update
    backend: str  # flatpak | github | system
    status: str = "queued"  # queued | running | retrying | done | failed | cancelled
    progress: float = 0.0
    speed_mbps: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    error: str = ""
    reboot_required: bool = False
    logs: list[str] = field(default_factory=list)
    log_seq: int = 0
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _log_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def append_log(self, line: str, *, replace_last: bool = False) -> None:
        if not line:
            return
        with self._log_lock:
            if replace_last and self.logs:
                self.logs[-1] = line
            else:
                self.logs.append(line)
                if len(self.logs) > 500:
                    del self.logs[: len(self.logs) - 500]
            self.log_seq += 1

    def snapshot_logs(self) -> tuple[int, list[str]]:
        """Return a thread-safe (log_seq, logs_copy) snapshot."""
        with self._log_lock:
            return self.log_seq, list(self.logs)


class TaskContext:
    """Handle passed to backend workers to report progress, logs, and cancellation."""

    def __init__(self, task: QueueTask, notify_fn: Callable[[QueueTask], None]) -> None:
        self.task = task
        self._notify_fn = notify_fn

    @property
    def cancel_event(self) -> threading.Event:
        return self.task.cancel_event

    def is_cancelled(self) -> bool:
        return self.task.cancel_event.is_set()

    def set_status(self, status: str, message: str = "") -> None:
        self.task.status = status
        if message:
            self.task.message = message
        self._notify_fn(self.task)

    def set_progress(
        self,
        fraction: Optional[float] = None,
        *,
        speed_mbps: Optional[float] = None,
        downloaded_bytes: Optional[int] = None,
        total_bytes: Optional[int] = None,
        message: Optional[str] = None,
    ) -> None:
        if fraction is not None:
            self.task.progress = max(0.0, min(1.0, float(fraction)))
        if speed_mbps is not None:
            self.task.speed_mbps = max(0.0, float(speed_mbps))
        if downloaded_bytes is not None:
            self.task.downloaded_bytes = max(0, int(downloaded_bytes))
        if total_bytes is not None:
            self.task.total_bytes = max(0, int(total_bytes))
        if message is not None:
            self.task.message = message
        self._notify_fn(self.task)

    def log(self, line: str, *, replace_last: bool = False) -> None:
        self.task.append_log(line, replace_last=replace_last)
        self._notify_fn(self.task)


class QueueManager:
    """Thread-safe in-process download and installation queue."""

    def __init__(self, ui_dispatch: Optional[Callable[[Callable[[], Any]], Any]] = None) -> None:
        self._ui_dispatch = ui_dispatch
        self._tasks: dict[str, QueueTask] = {}
        self._order: list[str] = []
        self._runners: dict[str, tuple[Callable[[TaskContext], dict[str, Any]], Optional[Callable[[QueueTask], None]]]] = {}
        self._q: queue.Queue[Optional[str]] = queue.Queue()
        self._lock = threading.RLock()
        self._listeners: list[Callable[[Optional[QueueTask]], None]] = []
        self._worker: Optional[threading.Thread] = None
        self._stopping = False

    def set_ui_dispatch(self, ui_dispatch: Callable[[Callable[[], Any]], Any]) -> None:
        self._ui_dispatch = ui_dispatch

    def add_listener(self, cb: Callable[[Optional[QueueTask]], None]) -> None:
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[Optional[QueueTask]], None]) -> None:
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _emit(self, task: Optional[QueueTask]) -> None:
        with self._lock:
            listeners = list(self._listeners)
        if not listeners:
            return

        def _deliver() -> bool:
            for cb in listeners:
                try:
                    cb(task)
                except Exception:
                    pass
            return False

        if self._ui_dispatch is not None:
            try:
                self._ui_dispatch(_deliver)
                return
            except Exception:
                pass
        _deliver()

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run_loop, name="sadeem-store-queue", daemon=True)
            self._worker.start()

    def enqueue(
        self,
        *,
        app_id: str,
        title: str,
        action: str,
        backend: str,
        runner: Callable[[TaskContext], dict[str, Any]],
        on_done: Optional[Callable[[QueueTask], None]] = None,
    ) -> QueueTask:
        with self._lock:
            # Prevent duplicate concurrent tasks for the same app_id
            for existing in self._tasks.values():
                if existing.app_id == app_id and existing.status in ("queued", "running", "retrying"):
                    return existing

            task_id = f"{action}:{app_id}:{uuid.uuid4().hex[:8]}"
            task = QueueTask(
                task_id=task_id,
                app_id=app_id,
                title=title,
                action=action,
                backend=backend,
                status="queued",
            )
            self._tasks[task_id] = task
            self._order.append(task_id)
            self._runners[task_id] = (runner, on_done)
            self._ensure_worker()
        self._q.put(task_id)
        self._emit(task)
        return task

    def _run_loop(self) -> None:
        while not self._stopping:
            try:
                task_id = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            if task_id is None:
                break
            with self._lock:
                task = self._tasks.get(task_id)
                entry = self._runners.pop(task_id, None)
            if not task or not entry:
                continue
            runner, on_done = entry

            if task.cancel_event.is_set():
                task.status = "cancelled"
                task.finished_at = time.time()
                self._emit(task)
                continue

            task.status = "running"
            self._emit(task)
            ctx = TaskContext(task, self._emit)
            try:
                result = runner(ctx) or {}
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                else:
                    task.status = "done"
                    task.progress = 1.0
                    task.reboot_required = bool(result.get("reboot_required", False))
                    if result.get("message"):
                        task.message = str(result["message"])
            except Exception as exc:
                if task.cancel_event.is_set():
                    task.status = "cancelled"
                else:
                    task.status = "failed"
                    task.error = str(exc)
                    task.append_log(f"ERROR: {exc}")
            finally:
                task.speed_mbps = 0.0
                task.finished_at = time.time()
                self._emit(task)
                if on_done is not None:
                    def _call_done(t_obj: QueueTask = task, cb: Callable[[QueueTask], None] = on_done) -> bool:
                        try:
                            cb(t_obj)
                        except Exception:
                            pass
                        return False

                    if self._ui_dispatch is not None:
                        try:
                            self._ui_dispatch(_call_done)
                        except Exception:
                            _call_done()
                    else:
                        _call_done()

    def cancel_task(self, task_id: str) -> bool:
        task_ref: Optional[QueueTask] = None
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task.cancel_event.set()
            if task.status == "queued":
                task.status = "cancelled"
                task.finished_at = time.time()
            task_ref = task
        if task_ref and task_ref.backend == "system" and task_ref.action == "sys_update":
            def _cancel_ostree() -> None:
                try:
                    import subprocess
                    subprocess.run(
                        ["rpm-ostree", "cancel"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=10,
                        check=False,
                    )
                except Exception:
                    pass
            threading.Thread(target=_cancel_ostree, daemon=True).start()
        self._emit(task_ref)
        return True

    def clear_finished(self) -> int:
        with self._lock:
            keep: list[str] = []
            removed = 0
            for tid in self._order:
                t = self._tasks.get(tid)
                if t and t.status in ("done", "failed", "cancelled"):
                    self._tasks.pop(tid, None)
                    removed += 1
                else:
                    keep.append(tid)
            self._order = keep
        self._emit(None)
        return removed

    def list_tasks(self) -> list[QueueTask]:
        with self._lock:
            return [self._tasks[tid] for tid in reversed(self._order) if tid in self._tasks]

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1 for t in self._tasks.values() if t.status in ("queued", "running", "retrying")
            )

    def has_active_app(self, app_id: str) -> bool:
        with self._lock:
            return any(
                t.app_id == app_id and t.status in ("queued", "running", "retrying")
                for t in self._tasks.values()
            )

    def shutdown(self) -> None:
        self._stopping = True
        with self._lock:
            for t in self._tasks.values():
                t.cancel_event.set()
        self._q.put(None)
