# -*- coding: utf-8 -*-
"""Categories page with wrapped clickable category pills, popularity sort, and 2-column grid."""

from __future__ import annotations

from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import localize_field, t
from ui.widgets import build_app_card

CATEGORIES = [
    ("All", "cat_all"),
    ("Network", "cat_network"),
    ("AudioVideo", "cat_audiovideo"),
    ("Graphics", "cat_graphics"),
    ("Office", "cat_office"),
    ("Development", "cat_development"),
    ("Game", "cat_game"),
    ("Utility", "cat_utility"),
    ("System", "cat_system"),
    ("Education", "cat_education"),
]


class CategoriesPage(Gtk.ScrolledWindow):
    """Browse applications by category with true popularity sorting and 2-column grid."""

    def __init__(
        self,
        *,
        on_open_app: Callable[[dict[str, Any]], None],
        on_refresh_requested: Callable[[], None],
        on_category_changed: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.set_overlay_scrolling(False)
        self.on_open_app = on_open_app
        self.on_refresh_requested = on_refresh_requested
        self.on_category_changed = on_category_changed
        self.selected_category = "All"
        self.sort_mode = "popular"  # popular | name | installed

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1060)
        clamp.set_tightening_threshold(720)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_valign(Gtk.Align.START)
        root.set_margin_top(16)
        root.set_margin_bottom(28)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        title = Gtk.Label(label=t("nav_categories"), xalign=0)
        title.add_css_class("title-2")
        title.set_hexpand(True)
        top_bar.append(title)

        sort_lbl = Gtk.Label(label=t("cat_sort_label"))
        sort_lbl.add_css_class("dim-label")
        top_bar.append(sort_lbl)

        self._sort_dd = Gtk.DropDown.new_from_strings(
            [t("cat_sort_popular"), t("cat_sort_name"), t("cat_sort_installed")]
        )
        self._sort_dd.connect("notify::selected", self._on_sort_changed)
        top_bar.append(self._sort_dd)
        root.append(top_bar)

        # Wrapped FlowBox so zero horizontal scrollbar ever covers category buttons
        chips_flow = Gtk.FlowBox()
        chips_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        chips_flow.set_homogeneous(True)
        chips_flow.set_min_children_per_line(2)
        chips_flow.set_max_children_per_line(5)
        chips_flow.set_row_spacing(8)
        chips_flow.set_column_spacing(8)
        self._chip_btns: dict[str, Gtk.Button] = {}
        for cat_id, i18n_key in CATEGORIES:
            btn = Gtk.Button(label=t(i18n_key))
            btn.add_css_class("sadeem-chip")
            btn.connect("clicked", lambda _b, cid=cat_id: self.set_category(cid))
            chips_flow.insert(btn, -1)
            self._chip_btns[cat_id] = btn
        root.append(chips_flow)

        # 2-column uniform app grid
        self._flow = Gtk.FlowBox()
        self._flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._flow.set_homogeneous(True)
        self._flow.set_min_children_per_line(1)
        self._flow.set_max_children_per_line(2)
        self._flow.set_row_spacing(12)
        self._flow.set_column_spacing(12)
        root.append(self._flow)

        self._update_chip_styles()

    def _on_sort_changed(self, dd: Gtk.DropDown, _pspec: object) -> None:
        idx = dd.get_selected()
        self.sort_mode = ("popular", "name", "installed")[idx] if idx < 3 else "popular"
        self.on_refresh_requested()

    def _update_chip_styles(self) -> None:
        for cid, btn in self._chip_btns.items():
            if cid == self.selected_category:
                btn.add_css_class("sadeem-chip-active")
            else:
                btn.remove_css_class("sadeem-chip-active")

    def set_category(self, category: str) -> None:
        self.selected_category = category or "All"
        self._update_chip_styles()
        self.on_refresh_requested()
        if self.on_category_changed is not None:
            self.on_category_changed(self.selected_category)

    def populate(
        self,
        apps: list[dict[str, Any]],
        installed_ids: set[str],
        update_ids: set[str],
    ) -> None:
        if self.sort_mode == "name":
            ordered = sorted(apps, key=lambda a: (localize_field(a, "name") or "").lower())
        elif self.sort_mode == "installed":
            ordered = sorted(
                apps,
                key=lambda a: (
                    0 if str(a.get("id", "")) in installed_ids else 1,
                    -int(a.get("popularity_rank") or 0),
                    (localize_field(a, "name") or "").lower(),
                ),
            )
        else:
            # True popularity sorting via popularity_rank + verified tie-breaker
            ordered = sorted(
                apps,
                key=lambda a: (
                    -int(a.get("popularity_rank") or 0),
                    0 if a.get("popular") else 1,
                    0 if a.get("verified") else 1,
                    0 if a.get("sadeem_pick") else 1,
                    (localize_field(a, "name") or "").lower(),
                ),
            )

        child = self._flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._flow.remove(child)
            child = nxt

        for app in ordered[:90]:
            aid = str(app.get("id", ""))
            self._flow.insert(
                build_app_card(
                    app,
                    is_installed=(aid in installed_ids),
                    has_update=(aid in update_ids),
                    on_open=self.on_open_app,
                ),
                -1,
            )
