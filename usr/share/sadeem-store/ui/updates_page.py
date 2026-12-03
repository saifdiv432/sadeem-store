# -*- coding: utf-8 -*-
"""Updates page: strictly separated Section 1 (Apps) and Section 2 (System & Firmware)."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import t
from ui.widgets import build_page_header, safe_icon_name
from utils import format_bytes


class UpdatesPage(Gtk.ScrolledWindow):
    """Two completely independent update sections: Apps vs OS Image/Firmware."""

    def __init__(
        self,
        *,
        on_check_apps: Callable[[], None],
        on_update_all_apps: Callable[[], None],
        on_update_single_app: Callable[[dict[str, Any]], None],
        on_check_system: Callable[[], None],
        on_update_system: Callable[[], None],
        on_cancel_system: Callable[[], None],
        on_reboot_now: Callable[[], None],
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.on_check_apps = on_check_apps
        self.on_update_all_apps = on_update_all_apps
        self.on_update_single_app = on_update_single_app
        self.on_check_system = on_check_system
        self.on_update_system = on_update_system
        self.on_cancel_system = on_cancel_system
        self.on_reboot_now = on_reboot_now

        clamp = Adw.Clamp()
        clamp.set_maximum_size(940)
        clamp.set_tightening_threshold(640)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        root.set_margin_top(20)
        root.set_margin_bottom(28)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        root.append(
            build_page_header(
                ["software-update-available-symbolic", "view-refresh-symbolic"],
                t("updates_banner_title"),
                t("updates_banner_desc"),
            )
        )

        # =====================================================================
        # SECTION 1: APPLICATION UPDATES (Flatpak + GitHub, instant)
        # =====================================================================
        self._apps_group = Adw.PreferencesGroup(
            title=t("updates_apps_title"),
            description=t("updates_apps_desc"),
        )
        apps_header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._check_apps_btn = Gtk.Button(label=t("updates_apps_check"))
        self._check_apps_btn.add_css_class("flat")
        self._check_apps_btn.connect("clicked", lambda _b: self.on_check_apps())
        apps_header_btns.append(self._check_apps_btn)

        self._update_apps_btn = Gtk.Button(label=t("updates_apps_btn"))
        self._update_apps_btn.add_css_class("sadeem-install-btn")
        self._update_apps_btn.set_sensitive(False)
        self._update_apps_btn.connect("clicked", lambda _b: self.on_update_all_apps())
        apps_header_btns.append(self._update_apps_btn)

        self._apps_group.set_header_suffix(apps_header_btns)
        root.append(self._apps_group)
        self._app_rows: list[Gtk.Widget] = []

        # =====================================================================
        # SECTION 2: SYSTEM & HARDWARE UPDATES (rpm-ostree + fwupdmgr)
        # =====================================================================
        self._sys_group = Adw.PreferencesGroup(
            title=t("updates_sys_title"),
            description=t("updates_sys_desc"),
        )
        sys_header_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._check_sys_btn = Gtk.Button(label=t("updates_sys_check"))
        self._check_sys_btn.add_css_class("flat")
        self._check_sys_btn.connect("clicked", lambda _b: self.on_check_system())
        sys_header_btns.append(self._check_sys_btn)

        self._cancel_sys_btn = Gtk.Button(label=t("updates_sys_cancel"))
        self._cancel_sys_btn.add_css_class("destructive-action")
        self._cancel_sys_btn.set_visible(False)
        self._cancel_sys_btn.connect("clicked", lambda _b: self.on_cancel_system())
        sys_header_btns.append(self._cancel_sys_btn)

        self._update_sys_btn = Gtk.Button(label=t("updates_sys_btn"))
        self._update_sys_btn.add_css_class("suggested-action")
        self._update_sys_btn.connect("clicked", lambda _b: self.on_update_system())
        sys_header_btns.append(self._update_sys_btn)

        self._sys_group.set_header_suffix(sys_header_btns)
        root.append(self._sys_group)
        self._sys_rows: list[Gtk.Widget] = []

        # Reboot banner row (hidden unless staged/completed)
        self._reboot_banner = Adw.Banner(title=t("updates_sys_pending_reboot"))
        self._reboot_banner.set_button_label(t("updates_reboot_btn"))
        self._reboot_banner.set_revealed(False)
        self._reboot_banner.connect("button-clicked", lambda _b: self.on_reboot_now())
        root.append(self._reboot_banner)

        # System Changelog expander
        self._changelog_exp = Gtk.Expander(label=t("updates_sys_changelog"))
        self._changelog_tv = Gtk.TextView()
        self._changelog_tv.set_editable(False)
        self._changelog_tv.set_monospace(True)
        self._changelog_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sc = Gtk.ScrolledWindow()
        sc.set_min_content_height(140)
        sc.set_child(self._changelog_tv)
        self._changelog_exp.set_child(sc)
        self._changelog_exp.set_visible(False)
        root.append(self._changelog_exp)

    def set_app_updates(self, updates: list[dict[str, Any]]) -> None:
        for r in self._app_rows:
            self._apps_group.remove(r)
        self._app_rows.clear()

        if not updates:
            self._update_apps_btn.set_sensitive(False)
            row = Adw.ActionRow(title=t("updates_apps_none"))
            row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic", "object-select-symbolic"]))
            )
            self._apps_group.add(row)
            self._app_rows.append(row)
            return

        self._update_apps_btn.set_sensitive(True)
        for upd in updates:
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(str(upd.get("name") or upd.get("id")))
            parts = []
            if upd.get("version"):
                parts.append(f"→ v{upd['version']}")
            if upd.get("download_size"):
                parts.append(format_bytes(int(upd["download_size"])))
            parts.append(str(upd.get("backend", "flatpak")).capitalize())
            row.set_subtitle("  •  ".join(parts))

            btn = Gtk.Button(label=t("btn_update"))
            btn.add_css_class("flat")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, u=upd: self.on_update_single_app(u))
            row.add_suffix(btn)

            self._apps_group.add(row)
            self._app_rows.append(row)

    def set_system_status(self, info: dict[str, Any], sys_task_active: bool = False) -> None:
        for r in self._sys_rows:
            self._sys_group.remove(r)
        self._sys_rows.clear()

        guard = str(info.get("guard") or "ready")
        booted = info.get("booted") or {}
        fw_list = info.get("firmware_updates") or []
        changelog = info.get("changelog") or []

        self._cancel_sys_btn.set_visible(sys_task_active)
        self._update_sys_btn.set_sensitive((not sys_task_active) and (guard == "ready"))
        self._reboot_banner.set_revealed(guard == "pending_reboot")

        if booted.get("version"):
            ver_row = Adw.ActionRow(
                title=f"Sadeem OS {booted['version']}",
                subtitle=booted.get("origin") or "",
            )
            ver_row.set_use_markup(False)
            ver_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["computer-symbolic"])))
            self._sys_group.add(ver_row)
            self._sys_rows.append(ver_row)

        if guard == "busy":
            st_row = Adw.ActionRow(title=t("updates_sys_busy_conflict"))
            st_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        elif guard == "pending_reboot":
            st_row = Adw.ActionRow(title=t("updates_sys_pending_reboot"))
            st_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["system-reboot-symbolic"])))
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        elif info.get("has_updates"):
            st_row = Adw.ActionRow(title=t("updates_sys_avail"))
            st_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["software-update-available-symbolic"]))
            )
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        else:
            st_row = Adw.ActionRow(title=t("updates_sys_none"))
            st_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic", "object-select-symbolic"]))
            )
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)

        for fw in fw_list:
            fw_row = Adw.ActionRow(
                title=f"{fw.get('device', 'Firmware')} → {fw.get('version', '')}",
                subtitle=fw.get("summary", ""),
            )
            fw_row.set_use_markup(False)
            fw_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["drive-harddisk-symbolic"])))
            self._sys_group.add(fw_row)
            self._sys_rows.append(fw_row)

        if changelog:
            self._changelog_tv.get_buffer().set_text("\n".join(changelog))
            self._changelog_exp.set_visible(True)
        else:
            self._changelog_exp.set_visible(False)
