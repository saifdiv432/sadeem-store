# -*- coding: utf-8 -*-
"""Native Sadeem OS applications page."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import t
from ui.widgets import build_app_card


class SadeemAppsPage(Gtk.ScrolledWindow):
    """Displays official built-in Sadeem OS applications."""

    def __init__(self, *, on_open_app: Callable[[dict[str, Any]], None]) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.on_open_app = on_open_app

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1120)
        clamp.set_tightening_threshold(760)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_margin_top(12)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        hdr_desc = Gtk.Label(label=t("sadeem_banner_desc"), xalign=0)
        hdr_desc.add_css_class("dim-label")
        hdr_desc.set_wrap(True)
        root.append(hdr_desc)

        self._flow = Gtk.FlowBox()
        self._flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._flow.set_homogeneous(True)
        self._flow.set_min_children_per_line(2)
        self._flow.set_max_children_per_line(2)
        self._flow.set_row_spacing(12)
        self._flow.set_column_spacing(12)
        root.append(self._flow)

    def populate(self, apps: list[dict[str, Any]]) -> None:
        child = self._flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._flow.remove(child)
            child = nxt
        for app in apps:
            self._flow.insert(
                build_app_card(app, is_installed=True, on_open=self.on_open_app),
                -1,
            )
