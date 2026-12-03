# -*- coding: utf-8 -*-
"""Drivers & Hardware scaffold page (full driver engine activates in Stage 2)."""

from __future__ import annotations

import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from i18n import t
from ui.widgets import build_page_header, safe_icon_name


class DriversPage(Gtk.ScrolledWindow):
    """Stage 2-ready hardware & drivers integration view."""

    def __init__(self) -> None:
        super().__init__()
        self.set_vexpand(True)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(940)
        clamp.set_tightening_threshold(640)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        root.set_margin_top(20)
        root.set_margin_bottom(28)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        root.append(
            build_page_header(
                ["video-display-symbolic", "applications-system-symbolic"],
                t("drivers_banner_title"),
                t("drivers_banner_desc"),
            )
        )

        card = Adw.PreferencesGroup()
        row = Adw.ActionRow(
            title=t("drivers_stage2_title"),
            subtitle=t("drivers_stage2_desc"),
        )
        row.set_use_markup(False)
        row.add_prefix(
            Gtk.Image.new_from_icon_name(safe_icon_name(["preferences-system-symbolic", "emblem-system-symbolic"]))
        )
        open_btn = Gtk.Button(label=t("drivers_open_sadeem_system"))
        open_btn.add_css_class("sadeem-install-btn")
        open_btn.set_valign(Gtk.Align.CENTER)
        open_btn.set_sensitive(shutil.which("sadeem-system") is not None)
        open_btn.connect("clicked", self._on_open_sadeem_system)
        row.add_suffix(open_btn)
        card.add(row)
        root.append(card)

        self._hw_group = Adw.PreferencesGroup(title=t("drivers_detected_hw"))
        root.append(self._hw_group)
        self._hw_rows: list[Gtk.Widget] = []
        self._refresh_hw_async()

    def _on_open_sadeem_system(self, _btn: Gtk.Button) -> None:
        if shutil.which("sadeem-system"):
            try:
                subprocess.Popen(
                    ["sadeem-system"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                pass

    def _refresh_hw_async(self) -> None:
        def _worker() -> None:
            devices: list[tuple[str, str]] = []
            if shutil.which("lspci"):
                try:
                    res = subprocess.run(
                        ["lspci", "-mm"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    for line in res.stdout.splitlines():
                        low = line.lower()
                        if any(k in low for k in ("vga", "3d", "display", "network", "wireless", "audio")):
                            parts = [p.strip('"') for p in line.split('" "')]
                            if len(parts) >= 4:
                                devices.append((parts[1], f"{parts[2]} {parts[3]}"))
                except Exception:
                    pass

            def _apply() -> bool:
                for r in self._hw_rows:
                    self._hw_group.remove(r)
                self._hw_rows.clear()
                for cls_name, dev_name in devices[:8]:
                    r = Adw.ActionRow(title=dev_name, subtitle=cls_name)
                    r.set_use_markup(False)
                    r.add_prefix(
                        Gtk.Image.new_from_icon_name(safe_icon_name(["computer-symbolic", "video-display-symbolic"]))
                    )
                    self._hw_group.add(r)
                    self._hw_rows.append(r)
                return False

            GLib.idle_add(_apply)

        threading.Thread(target=_worker, daemon=True).start()
