# -*- coding: utf-8 -*-
"""Always-accessible Download & Install Manager popover attached to the top bar button."""

from __future__ import annotations

from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Pango

from backends.queue_manager import QueueManager, QueueTask
from i18n import t
from ui.widgets import safe_icon_name
from utils import format_bytes


class QueuePopover(Gtk.Popover):
    """Crisp Gtk.Popover presenting active/completed downloads, speed, cancel, and collapsible log."""

    def __init__(self, queue_mgr: QueueManager) -> None:
        super().__init__()
        self.queue_mgr = queue_mgr
        self._task_widgets: dict[str, dict[str, Any]] = {}
        self.set_size_request(460, -1)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(14)
        root.set_margin_end(14)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label=t("queue_title"), xalign=0)
        title.add_css_class("title-4")
        title.set_hexpand(True)
        hdr.append(title)

        self._clear_btn = Gtk.Button(label=t("queue_clear_finished"))
        self._clear_btn.add_css_class("flat")
        self._clear_btn.connect("clicked", lambda _b: self.queue_mgr.clear_finished())
        hdr.append(self._clear_btn)
        root.append(hdr)

        root.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        self._empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._empty_box.set_margin_top(18)
        self._empty_box.set_margin_bottom(18)
        self._empty_box.set_halign(Gtk.Align.CENTER)

        empty_icon = Gtk.Image.new_from_icon_name(
            safe_icon_name(["folder-download-symbolic", "document-save-symbolic"])
        )
        empty_icon.set_pixel_size(36)
        empty_icon.add_css_class("dim-label")
        self._empty_box.append(empty_icon)

        empty_title = Gtk.Label(label=t("queue_empty_title"))
        empty_title.add_css_class("heading")
        self._empty_box.append(empty_title)

        empty_desc = Gtk.Label(label=t("queue_empty_desc"))
        empty_desc.add_css_class("caption")
        empty_desc.add_css_class("dim-label")
        empty_desc.set_wrap(True)
        empty_desc.set_max_width_chars(44)
        empty_desc.set_justify(Gtk.Justification.CENTER)
        self._empty_box.append(empty_desc)
        root.append(self._empty_box)

        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_max_content_height(360)
        self._scroll.set_propagate_natural_height(True)
        self._scroll.set_visible(False)

        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._scroll.set_child(self._list_box)
        root.append(self._scroll)

        self.set_child(root)
        self.queue_mgr.add_listener(self._on_queue_event)
        self.connect("map", lambda *_a: self.refresh())

    def _on_queue_event(self, _task: Optional[QueueTask]) -> None:
        if self.get_visible():
            self.refresh()

    def refresh(self) -> None:
        tasks = self.queue_mgr.list_tasks()
        has_tasks = bool(tasks)
        self._empty_box.set_visible(not has_tasks)
        self._scroll.set_visible(has_tasks)
        self._clear_btn.set_sensitive(
            any(tk.status in ("done", "failed", "cancelled") for tk in tasks)
        )

        active_ids = {tk.task_id for tk in tasks}
        for tid in list(self._task_widgets.keys()):
            if tid not in active_ids:
                entry = self._task_widgets.pop(tid)
                self._list_box.remove(entry["card"])

        prev_card: Optional[Gtk.Widget] = None
        for task in tasks:
            entry = self._task_widgets.get(task.task_id)
            if entry is None:
                entry = self._build_task_card_entry(task)
                self._task_widgets[task.task_id] = entry
                self._list_box.insert_child_after(entry["card"], prev_card)
            else:
                self._update_task_card_entry(entry, task)
                self._list_box.reorder_child_after(entry["card"], prev_card)
            prev_card = entry["card"]

    @staticmethod
    def _format_task_stats(task: QueueTask) -> str:
        stats_parts: list[str] = [f"{int(round(task.progress * 100))}%"]
        if task.message:
            stats_parts.append(task.message)
        if task.speed_mbps > 0:
            stats_parts.append(f"{task.speed_mbps:.2f} MB/s")
        if task.total_bytes > 0:
            stats_parts.append(f"{format_bytes(task.downloaded_bytes)} / {format_bytes(task.total_bytes)}")
        elif task.downloaded_bytes > 0:
            stats_parts.append(format_bytes(task.downloaded_bytes))
        if task.error:
            stats_parts.append(task.error)
        return "  •  ".join(stats_parts)

    @staticmethod
    def _apply_status_badge(status_lbl: Gtk.Label, status: str) -> None:
        status_map = {
            "queued": t("queue_status_queued"),
            "running": t("queue_status_running"),
            "retrying": t("queue_status_retrying"),
            "done": t("queue_status_done"),
            "failed": t("queue_status_failed"),
            "cancelled": t("queue_status_cancelled"),
        }
        status_lbl.set_text(status_map.get(status, status))
        for cls in ("sadeem-state-installed", "sadeem-source-system", "sadeem-source-flatpak"):
            status_lbl.remove_css_class(cls)
        if status == "done":
            status_lbl.add_css_class("sadeem-state-installed")
        elif status in ("failed", "cancelled"):
            status_lbl.add_css_class("sadeem-source-system")
        else:
            status_lbl.add_css_class("sadeem-source-flatpak")

    def _build_task_card_entry(self, task: QueueTask) -> dict[str, Any]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("sadeem-app-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_lbl = Gtk.Label(label=task.title, xalign=0)
        title_lbl.add_css_class("heading")
        title_lbl.set_hexpand(True)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        top.append(title_lbl)

        status_lbl = Gtk.Label()
        status_lbl.add_css_class("sadeem-pill-badge")
        top.append(status_lbl)

        cancel_btn = Gtk.Button(
            icon_name=safe_icon_name(["process-stop-symbolic", "window-close-symbolic"])
        )
        cancel_btn.add_css_class("flat")
        cancel_btn.set_tooltip_text(t("btn_cancel"))
        cancel_btn.connect("clicked", lambda _b, tid=task.task_id: self.queue_mgr.cancel_task(tid))
        top.append(cancel_btn)

        card.append(top)

        pbar = Gtk.ProgressBar()
        card.append(pbar)

        stats_lbl = Gtk.Label(xalign=0)
        stats_lbl.add_css_class("caption")
        stats_lbl.add_css_class("dim-label")
        stats_lbl.set_wrap(True)
        card.append(stats_lbl)

        exp = Gtk.Expander(label=t("queue_show_log"))
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_monospace(True)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sc = Gtk.ScrolledWindow()
        sc.set_min_content_height(100)
        sc.set_child(tv)
        exp.set_child(sc)
        exp.set_visible(False)
        card.append(exp)

        entry: dict[str, Any] = {
            "card": card,
            "title_lbl": title_lbl,
            "status_lbl": status_lbl,
            "cancel_btn": cancel_btn,
            "pbar": pbar,
            "stats_lbl": stats_lbl,
            "exp": exp,
            "tv": tv,
            "last_log_seq": -1,
            "last_log_text": "",
        }
        self._update_task_card_entry(entry, task)
        return entry

    def _update_task_card_entry(self, entry: dict[str, Any], task: QueueTask) -> None:
        if entry["title_lbl"].get_text() != task.title:
            entry["title_lbl"].set_text(task.title)
        self._apply_status_badge(entry["status_lbl"], task.status)
        entry["cancel_btn"].set_visible(task.status in ("queued", "running", "retrying"))
        entry["pbar"].set_fraction(task.progress if task.status != "done" else 1.0)
        entry["stats_lbl"].set_text(self._format_task_stats(task))

        if hasattr(task, "snapshot_logs"):
            log_sig, logs = task.snapshot_logs()
        else:
            logs = list(task.logs or [])
            log_sig = getattr(task, "log_seq", len(logs))
        has_logs = bool(logs)
        entry["exp"].set_visible(has_logs)
        if has_logs:
            if log_sig != entry["last_log_seq"]:
                entry["last_log_seq"] = log_sig
                log_text = "\n".join(logs[-80:])
                if log_text != entry["last_log_text"]:
                    entry["last_log_text"] = log_text
                    entry["tv"].get_buffer().set_text(log_text)

    def _build_task_card(self, task: QueueTask) -> Gtk.Box:
        return self._build_task_card_entry(task)["card"]


# Keep QueueDrawer alias for backward compatibility
QueueDrawer = QueuePopover
