# -*- coding: utf-8 -*-
"""Curated Outside-Flathub (External) applications page with calm source filter chips."""

from __future__ import annotations

from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import t
from ui.widgets import build_app_card

EXTERNAL_FILTERS = [
    ("all", "external_filter_all"),
    ("picks", "external_filter_picks"),
    ("gnutux", "external_filter_gnutux"),
    ("distrobox", "external_filter_distrobox"),
]


class ExternalAppsPage(Gtk.ScrolledWindow):
    """Dedicated browse view for curated apps outside Flathub (GitHub, official, GNUTUX, Distrobox)."""

    def __init__(self, *, on_open_app: Callable[[dict[str, Any]], None]) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.set_overlay_scrolling(False)
        self.on_open_app = on_open_app
        self._selected_filter = "all"
        self._apps: list[dict[str, Any]] = []
        self._installed_ids: set[str] = set()
        self._update_ids: set[str] = set()

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1120)
        clamp.set_tightening_threshold(760)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        root.set_valign(Gtk.Align.START)
        root.set_margin_top(12)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        title = Gtk.Label(label=t("nav_external"), xalign=0)
        title.add_css_class("title-2")
        root.append(title)

        hdr_desc = Gtk.Label(label=t("external_banner_desc"), xalign=0)
        hdr_desc.add_css_class("dim-label")
        hdr_desc.set_wrap(True)
        root.append(hdr_desc)

        self._chip_wrap = Gtk.FlowBox()
        self._chip_wrap.set_selection_mode(Gtk.SelectionMode.NONE)
        self._chip_wrap.set_homogeneous(False)
        self._chip_wrap.set_row_spacing(8)
        self._chip_wrap.set_column_spacing(8)
        self._chip_wrap.set_max_children_per_line(8)
        self._chip_buttons: dict[str, Gtk.Button] = {}

        for fid, label_key in EXTERNAL_FILTERS:
            btn = Gtk.Button(label=t(label_key))
            btn.add_css_class("sadeem-chip")
            if fid == self._selected_filter:
                btn.add_css_class("sadeem-chip-active")
            btn.connect("clicked", self._on_filter_clicked, fid)
            self._chip_wrap.insert(btn, -1)
            self._chip_buttons[fid] = btn
        root.append(self._chip_wrap)

        self._flow = Gtk.FlowBox()
        self._flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._flow.set_homogeneous(True)
        self._flow.set_min_children_per_line(2)
        self._flow.set_max_children_per_line(2)
        self._flow.set_row_spacing(12)
        self._flow.set_column_spacing(12)
        root.append(self._flow)

    def _on_filter_clicked(self, _btn: Gtk.Button, fid: str) -> None:
        self.set_filter(fid)

    def set_filter(self, fid: str) -> None:
        self._selected_filter = fid
        for key, btn in self._chip_buttons.items():
            if key == fid:
                btn.add_css_class("sadeem-chip-active")
            else:
                btn.remove_css_class("sadeem-chip-active")
        self._render_cards()

    def _filter_apps(self) -> list[dict[str, Any]]:
        fid = self._selected_filter
        if fid == "picks":
            return [a for a in self._apps if a.get("developer") != "Saleh GNUTUX" and a.get("backend") == "github"]
        if fid == "gnutux":
            return [a for a in self._apps if a.get("developer") == "Saleh GNUTUX"]
        if fid == "distrobox":
            return [a for a in self._apps if a.get("backend") == "distrobox"]
        return list(self._apps)

    def _render_cards(self) -> None:
        child = self._flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._flow.remove(child)
            child = nxt
        for app in self._filter_apps():
            aid = str(app.get("id", ""))
            self._flow.insert(
                build_app_card(
                    app,
                    is_installed=(aid in self._installed_ids),
                    has_update=(aid in self._update_ids),
                    on_open=self.on_open_app,
                ),
                -1,
            )

    def populate(
        self,
        apps: list[dict[str, Any]],
        installed_ids: Optional[set[str]] = None,
        update_ids: Optional[set[str]] = None,
    ) -> None:
        self._apps = list(apps)
        self._installed_ids = set(installed_ids or set())
        self._update_ids = set(update_ids or set())
        self._render_cards()
