# -*- coding: utf-8 -*-
"""Installed applications management page (Open / Permissions / Uninstall with delete data)."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import localize_field, t
from ui.widgets import build_app_icon, build_page_header, build_source_badge, safe_icon_name
from utils import format_bytes


class InstalledPage(Gtk.ScrolledWindow):
    """Displays installed applications with actual sizes, source badges, and quick actions."""

    def __init__(
        self,
        *,
        on_open_app: Callable[[dict[str, Any]], None],
        on_launch_app: Callable[[dict[str, Any]], None],
        on_show_permissions: Callable[[dict[str, Any]], None],
        on_uninstall_app: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.on_open_app = on_open_app
        self.on_launch_app = on_launch_app
        self.on_show_permissions = on_show_permissions
        self.on_uninstall_app = on_uninstall_app

        clamp = Adw.Clamp()
        clamp.set_maximum_size(940)
        clamp.set_tightening_threshold(640)
        self.set_child(clamp)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._root.set_margin_top(20)
        self._root.set_margin_bottom(28)
        self._root.set_margin_start(20)
        self._root.set_margin_end(20)
        clamp.set_child(self._root)

        self._root.append(
            build_page_header(
                ["view-list-symbolic", "application-x-executable-symbolic"],
                t("installed_banner_title"),
                t("installed_banner_desc"),
            )
        )

        self._count_lbl = Gtk.Label(xalign=0)
        self._count_lbl.add_css_class("dim-label")
        self._root.append(self._count_lbl)

        self._group = Adw.PreferencesGroup()
        self._root.append(self._group)
        self._rows: list[Gtk.Widget] = []

        self._empty = Adw.StatusPage(
            icon_name=safe_icon_name(["package-x-generic-symbolic", "folder-symbolic"]),
            title=t("installed_empty_title"),
            description=t("installed_empty_desc"),
        )
        self._empty.set_visible(False)
        self._root.append(self._empty)

    def populate(self, apps: list[dict[str, Any]]) -> None:
        for r in self._rows:
            self._group.remove(r)
        self._rows.clear()

        self._count_lbl.set_text(t("installed_count", count=len(apps)))
        if not apps:
            self._group.set_visible(False)
            self._empty.set_visible(True)
            return

        self._group.set_visible(True)
        self._empty.set_visible(False)

        for app in apps:
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_activatable(True)
            row.set_title(localize_field(app, "name") or str(app.get("id", "")))

            sub_parts: list[str] = []
            ver = str(app.get("version") or "").strip()
            if ver:
                sub_parts.append(f"v{ver}")
            sz = int(app.get("install_size") or 0)
            if sz > 0:
                sub_parts.append(format_bytes(sz))
            elif app.get("size_str"):
                sub_parts.append(str(app["size_str"]))
            row.set_subtitle("  •  ".join(sub_parts))

            row.add_prefix(build_app_icon(app, size=40))
            row.connect("activated", lambda _r, a=app: self.on_open_app(a))

            suffix_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            suffix_box.set_valign(Gtk.Align.CENTER)
            suffix_box.append(build_source_badge(app))

            open_btn = Gtk.Button(label=t("btn_open"))
            open_btn.add_css_class("flat")
            open_btn.connect("clicked", lambda _b, a=app: self.on_launch_app(a))
            suffix_box.append(open_btn)

            perm_btn = Gtk.Button(label=t("btn_permissions"))
            perm_btn.add_css_class("flat")
            perm_btn.connect("clicked", lambda _b, a=app: self.on_show_permissions(a))
            suffix_box.append(perm_btn)

            if app.get("backend") != "system" and app.get("scope") != "system_bundled":
                rm_btn = Gtk.Button(
                    icon_name=safe_icon_name(["user-trash-symbolic", "edit-delete-symbolic"])
                )
                rm_btn.add_css_class("flat")
                rm_btn.add_css_class("destructive-action")
                rm_btn.set_tooltip_text(t("btn_uninstall"))
                rm_btn.connect("clicked", lambda _b, a=app: self.on_uninstall_app(a))
                suffix_box.append(rm_btn)

            row.add_suffix(suffix_box)
            self._group.add(row)
            self._rows.append(row)
