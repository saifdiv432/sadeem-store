# -*- coding: utf-8 -*-
"""Download & installation queue drawer/dialog with speed, size, cancel, and collapsible live log."""

from __future__ import annotations

from typing import Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Pango

from backends.queue_manager import QueueManager, QueueTask
from i18n import t
from ui.widgets import safe_icon_name
from utils import format_bytes


class QueueDrawer:
    """Dialog presenting live download/install/update queue items."""

    def __init__(self, parent: Gtk.Window, queue_mgr: QueueManager) -> None:
        self.parent = parent
        self.queue_mgr = queue_mgr
        self._dlg: Optional[Adw.Dialog] = None
        self._list_box: Optional[Gtk.Box] = None
        self._empty_page: Optional[Adw.StatusPage] = None
        self._scroll: Optional[Gtk.ScrolledWindow] = None
        self._listener_bound = False

    def present(self) -> None:
        if self._dlg is None:
            self._build()
        self.refresh()
        if hasattr(Adw, "Dialog"):
            self._dlg.present(self.parent)
        else:
            self._dlg.present()

    def _build(self) -> None:
        toolbar = Adw.ToolbarView()
        hbar = Adw.HeaderBar()

        clear_btn = Gtk.Button(label=t("queue_clear_finished"))
        clear_btn.connect("clicked", lambda _b: self.queue_mgr.clear_finished())
        hbar.pack_end(clear_btn)
        toolbar.add_top_bar(hbar)

        stack = Gtk.Stack()
        self._stack = stack

        self._empty_page = Adw.StatusPage(
            icon_name=safe_icon_name(["folder-download-symbolic", "document-save-symbolic"]),
            title=t("queue_empty_title"),
            description=t("queue_empty_desc"),
        )
        stack.add_named(self._empty_page, "empty")

        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_vexpand(True)
        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._list_box.set_margin_top(16)
        self._list_box.set_margin_bottom(16)
        self._list_box.set_margin_start(16)
        self._list_box.set_margin_end(16)
        self._scroll.set_child(self._list_box)
        stack.add_named(self._scroll, "list")

        toolbar.set_content(stack)

        if hasattr(Adw, "Dialog"):
            dlg = Adw.Dialog()
            dlg.set_title(t("queue_title"))
            dlg.set_content_width(560)
            dlg.set_content_height(480)
            dlg.set_child(toolbar)
            self._dlg = dlg
        else:
            win = Adw.Window(
                transient_for=self.parent,
                modal=False,
                title=t("queue_title"),
                default_width=560,
                default_height=480,
            )
            win.set_content(toolbar)
            self._dlg = win

        if not self._listener_bound:
            self.queue_mgr.add_listener(self._on_queue_event)
            self._listener_bound = True

    def _on_queue_event(self, _task: Optional[QueueTask]) -> None:
        if self._dlg is not None and self._dlg.get_visible():
            self.refresh()

    def refresh(self) -> None:
        if self._list_box is None:
            return
        child = self._list_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._list_box.remove(child)
            child = nxt

        tasks = self.queue_mgr.list_tasks()
        if not tasks:
            self._stack.set_visible_child_name("empty")
            return

        self._stack.set_visible_child_name("list")
        for task in tasks:
            self._list_box.append(self._build_task_card(task))

    def _build_task_card(self, task: QueueTask) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("sadeem-app-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_lbl = Gtk.Label(label=task.title, xalign=0)
        title_lbl.add_css_class("heading")
        title_lbl.set_hexpand(True)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        top.append(title_lbl)

        status_map = {
            "queued": t("queue_status_queued"),
            "running": t("queue_status_running"),
            "retrying": t("queue_status_retrying"),
            "done": t("queue_status_done"),
            "failed": t("queue_status_failed"),
            "cancelled": t("queue_status_cancelled"),
        }
        status_lbl = Gtk.Label(label=status_map.get(task.status, task.status))
        status_lbl.add_css_class("sadeem-pill-badge")
        if task.status == "done":
            status_lbl.add_css_class("sadeem-state-installed")
        elif task.status in ("failed", "cancelled"):
            status_lbl.add_css_class("sadeem-source-system")
        else:
            status_lbl.add_css_class("sadeem-source-flatpak")
        top.append(status_lbl)

        if task.status in ("queued", "running", "retrying"):
            cancel_btn = Gtk.Button(
                icon_name=safe_icon_name(["process-stop-symbolic", "window-close-symbolic"])
            )
            cancel_btn.add_css_class("flat")
            cancel_btn.set_tooltip_text(t("btn_cancel"))
            cancel_btn.connect("clicked", lambda _b, tid=task.task_id: self.queue_mgr.cancel_task(tid))
            top.append(cancel_btn)

        card.append(top)

        pbar = Gtk.ProgressBar()
        pbar.set_fraction(task.progress if task.status != "done" else 1.0)
        card.append(pbar)

        stats_parts: list[str] = [f"{int(task.progress * 100)}%"]
        if task.speed_mbps > 0:
            stats_parts.append(f"{task.speed_mbps:.2f} MB/s")
        if task.total_bytes > 0:
            stats_parts.append(f"{format_bytes(task.downloaded_bytes)} / {format_bytes(task.total_bytes)}")
        elif task.downloaded_bytes > 0:
            stats_parts.append(format_bytes(task.downloaded_bytes))
        if task.error:
            stats_parts.append(task.error)

        stats_lbl = Gtk.Label(label="  •  ".join(stats_parts), xalign=0)
        stats_lbl.add_css_class("caption")
        stats_lbl.add_css_class("dim-label")
        stats_lbl.set_wrap(True)
        card.append(stats_lbl)

        if task.logs:
            exp = Gtk.Expander(label=t("queue_show_log"))
            tv = Gtk.TextView()
            tv.set_editable(False)
            tv.set_monospace(True)
            tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            tv.get_buffer().set_text("\n".join(task.logs[-80:]))
            sc = Gtk.ScrolledWindow()
            sc.set_min_content_height(110)
            sc.set_child(tv)
            exp.set_child(sc)
            card.append(exp)

        return card
