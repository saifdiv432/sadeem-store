# -*- coding: utf-8 -*-
"""Full Hardware & Drivers Management page powered by DriversBackend."""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from backends.drivers_backend import DriversBackend
from backends.queue_manager import QueueManager, QueueTask
from i18n import is_rtl, t
from ui.widgets import safe_icon_name


class DriversPage(Gtk.ScrolledWindow):
    """Compact top-aligned Drivers & Hardware manager with MOK enrollment and pkexec rpm-ostree."""

    def __init__(
        self,
        *,
        drivers_backend: DriversBackend,
        queue_mgr: QueueManager,
        on_reboot_prompt: Callable[[], None],
        on_toast: Callable[[str], None],
        auto_scan: bool = False,
        executor: Optional[Any] = None,
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.set_overlay_scrolling(False)
        self.backend = drivers_backend
        self.queue_mgr = queue_mgr
        self.on_reboot_prompt = on_reboot_prompt
        self.on_toast = on_toast
        self._executor = executor

        self._analysis: dict[str, Any] = {}
        self._rec_checks: list[tuple[dict[str, Any], Gtk.CheckButton]] = []
        self._scanning = False

        clamp = Adw.Clamp()
        clamp.set_maximum_size(960)
        clamp.set_tightening_threshold(640)
        self.set_child(clamp)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._root.set_valign(Gtk.Align.START)
        self._root.set_margin_top(14)
        self._root.set_margin_bottom(28)
        self._root.set_margin_start(20)
        self._root.set_margin_end(20)
        clamp.set_child(self._root)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hdr = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hdr.set_hexpand(True)
        title_lbl = Gtk.Label(label=t("drivers_banner_title"), xalign=0)
        title_lbl.add_css_class("title-2")
        sub_lbl = Gtk.Label(label=t("drivers_banner_desc"), xalign=0)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        sub_lbl.set_wrap(True)
        hdr.append(title_lbl)
        hdr.append(sub_lbl)
        top_row.append(hdr)

        self._rescan_btn = Gtk.Button(label=t("drivers_rescan"))
        self._rescan_btn.add_css_class("flat")
        self._rescan_btn.set_valign(Gtk.Align.CENTER)
        self._rescan_btn.connect("clicked", lambda _b: self.scan_async())
        top_row.append(self._rescan_btn)
        self._root.append(top_row)

        self._content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self._root.append(self._content_box)

        if auto_scan:
            self.scan_async()

    def _clear_content(self) -> None:
        self._rec_checks.clear()
        child = self._content_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._content_box.remove(child)
            child = nxt

    def scan_async(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self._rescan_btn.set_sensitive(False)
        self._clear_content()

        spin_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sp = Gtk.Spinner()
        sp.set_spinning(True)
        spin_row.append(sp)
        spin_row.append(Gtk.Label(label=t("drivers_scanning")))
        self._content_box.append(spin_row)

        def _worker() -> None:
            try:
                data = self.backend.analyze_hardware_and_drivers()
            except Exception:
                data = {"devices": [], "recommendations": [], "firmware_updates": [], "nvidia_state": {}}

            def _apply() -> bool:
                self._scanning = False
                self._rescan_btn.set_sensitive(True)
                self._analysis = data
                self._render()
                return False

            GLib.idle_add(_apply)

        if self._executor is not None:
            self._executor.submit(_worker)
        else:
            threading.Thread(target=_worker, daemon=True).start()

    def _render(self) -> None:
        self._clear_content()
        data = self._analysis
        sb_enabled = bool(data.get("sb_enabled"))
        needs_mok = bool(data.get("needs_mok"))
        nv = data.get("nvidia_state") or {}
        recs = data.get("recommendations") or []
        fw_updates = data.get("firmware_updates") or []
        devices = data.get("devices") or []

        # 1. Secure Boot & MOK Card
        if sb_enabled:
            sb_grp = Adw.PreferencesGroup(title=t("drivers_sb_title"))
            sb_row = Adw.ActionRow(
                title=t("drivers_sb_needs_mok") if needs_mok else t("drivers_sb_enrolled")
            )
            sb_row.set_use_markup(False)
            sb_row.add_prefix(
                Gtk.Image.new_from_icon_name(
                    safe_icon_name(["security-high-symbolic" if not needs_mok else "dialog-warning-symbolic"])
                )
            )
            if needs_mok:
                mok_btn = Gtk.Button(label=t("drivers_mok_enroll_btn"))
                mok_btn.add_css_class("sadeem-install-btn")
                mok_btn.set_valign(Gtk.Align.CENTER)
                mok_btn.connect("clicked", lambda _b: self._open_mok_dialog())
                sb_row.add_suffix(mok_btn)
            sb_grp.add(sb_row)
            self._content_box.append(sb_grp)

        # 2. NVIDIA Prebuilt Image / Active / Inactive / Legacy State
        if nv.get("has_gpu"):
            nv_grp = Adw.PreferencesGroup()
            gpu_label = ", ".join(nv.get("gpu_names") or ["NVIDIA GPU"])
            rec_img = str(nv.get("recommended_image") or "")
            img_tag = str(nv.get("current_image_tag") or "45")
            has_nv_rows = False

            if nv.get("can_switch_prebuilt") and rec_img:
                sw_title = (
                    t("drivers_nvidia_migrate_prebuilt_title", image=f"{rec_img}:{img_tag}")
                    if nv.get("active")
                    else t("drivers_nvidia_prebuilt_title", image=f"{rec_img}:{img_tag}")
                )
                sw_row = Adw.ActionRow(
                    title=sw_title,
                    subtitle=t("drivers_nvidia_prebuilt_desc", gpu=gpu_label),
                )
                sw_row.set_use_markup(False)
                sw_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["video-display-symbolic"])))
                sw_btn = Gtk.Button(label=t("drivers_nvidia_switch_btn"))
                sw_btn.add_css_class("sadeem-install-btn")
                sw_btn.set_valign(Gtk.Align.CENTER)
                layered_to_drop = list(nv.get("layered_pkgs") or [])
                sw_btn.connect(
                    "clicked",
                    lambda _b, img=rec_img, tg=img_tag, drop=layered_to_drop: self._switch_sadeem_image(
                        img, tg, drop
                    ),
                )
                sw_row.add_suffix(sw_btn)
                nv_grp.add(sw_row)
                has_nv_rows = True

            if nv.get("active"):
                active_title = (
                    t("drivers_nvidia_prebuilt_active", image=f"{nv.get('current_image_repo')}:{img_tag}")
                    if nv.get("prebuilt_active")
                    else t("drivers_nvidia_active")
                )
                nv_row = Adw.ActionRow(title=active_title, subtitle=gpu_label)
                nv_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic"])))
                rm_btn = Gtk.Button(
                    label=t("drivers_nvidia_return_base_btn") if nv.get("prebuilt_active") else t("drivers_uninstall_nvidia")
                )
                rm_btn.add_css_class("sadeem-destructive-btn")
                rm_btn.set_valign(Gtk.Align.CENTER)
                if nv.get("prebuilt_active"):
                    rm_btn.connect("clicked", lambda _b, tg=img_tag: self._switch_sadeem_image("sadeem", tg, []))
                else:
                    rm_btn.connect(
                        "clicked",
                        lambda _b, pkgs=list(nv.get("layered_pkgs") or []): self._uninstall_nvidia(pkgs),
                    )
                nv_row.add_suffix(rm_btn)
                nv_row.set_use_markup(False)
                nv_grp.add(nv_row)
                has_nv_rows = True
            elif nv.get("layered_inactive"):
                nv_row = Adw.ActionRow(title=t("drivers_nvidia_inactive"), subtitle=gpu_label)
                nv_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
                fix_btn = Gtk.Button(label=t("drivers_fix_kargs"))
                fix_btn.add_css_class("sadeem-install-btn")
                fix_btn.set_valign(Gtk.Align.CENTER)
                fix_btn.connect("clicked", lambda _b: self._fix_nvidia_kargs())
                nv_row.add_suffix(fix_btn)
                nv_row.set_use_markup(False)
                nv_grp.add(nv_row)
                has_nv_rows = True
            elif nv.get("unsupported"):
                nv_row = Adw.ActionRow(title=t("drivers_nvidia_legacy"), subtitle=gpu_label)
                nv_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["video-display-symbolic"])))
                nv_row.set_use_markup(False)
                nv_grp.add(nv_row)
                has_nv_rows = True

            if has_nv_rows:
                self._content_box.append(nv_grp)

        # 3. Recommended Drivers
        if recs:
            rec_grp = Adw.PreferencesGroup(
                title=t("drivers_rec_title"),
                description=t("drivers_rec_desc"),
            )
            install_btn = Gtk.Button(label=t("drivers_install_selected"))
            install_btn.add_css_class("sadeem-install-btn")
            install_btn.connect("clicked", lambda _b: self._install_selected_drivers())
            rec_grp.set_header_suffix(install_btn)

            for rec in recs:
                row = Adw.ActionRow(
                    title=str(rec.get("title") or ""),
                    subtitle=f"{rec.get('desc', '')}  ({', '.join(rec.get('packages') or [])})",
                )
                row.set_use_markup(False)
                chk = Gtk.CheckButton()
                chk.set_active(bool(rec.get("default_selected", True)))
                chk.set_valign(Gtk.Align.CENTER)
                row.add_prefix(chk)
                rec_grp.add(row)
                self._rec_checks.append((rec, chk))
            self._content_box.append(rec_grp)
        elif not nv.get("layered_inactive"):
            ok_grp = Adw.PreferencesGroup()
            ok_row = Adw.ActionRow(title=t("drivers_all_ok"), subtitle=t("drivers_all_ok_desc"))
            ok_row.set_use_markup(False)
            ok_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic"])))
            ok_grp.add(ok_row)
            self._content_box.append(ok_grp)

        # 4. Firmware Updates
        if fw_updates:
            fw_grp = Adw.PreferencesGroup(title=t("drivers_fw_group"))
            fw_btn = Gtk.Button(label=t("drivers_fw_install"))
            fw_btn.add_css_class("sadeem-install-btn")
            fw_btn.connect("clicked", lambda _b: self._install_firmware())
            fw_grp.set_header_suffix(fw_btn)
            for fw in fw_updates:
                r = Adw.ActionRow(
                    title=f"{fw.get('name', 'Device')} → {fw.get('new_version', '')}",
                    subtitle=fw.get("summary", ""),
                )
                r.set_use_markup(False)
                r.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["drive-harddisk-symbolic"])))
                fw_grp.add(r)
            self._content_box.append(fw_grp)

        # 5. Detected Hardware List (clean lspci -mm + lsusb)
        if devices:
            hw_grp = Adw.PreferencesGroup(title=t("drivers_hw_group"))
            cat_i18n = {
                "gpu": "drivers_cat_gpu",
                "network": "drivers_cat_network",
                "bluetooth": "drivers_cat_bluetooth",
                "audio": "drivers_cat_audio",
                "camera": "drivers_cat_camera",
                "fingerprint": "drivers_cat_fingerprint",
                "sensors": "drivers_cat_sensors",
                "other": "drivers_cat_other",
            }
            for d in devices[:20]:
                cat_lbl = t(cat_i18n.get(d.get("category", "other"), "drivers_cat_other"))
                drv = str(d.get("driver") or "").strip()
                drv_txt = t("drivers_active_drv", driver=drv) if drv else t("drivers_no_drv")
                row = Adw.ActionRow(
                    title=str(d.get("name") or d.get("slot") or "Device"),
                    subtitle=f"{cat_lbl}  •  {drv_txt}",
                )
                row.set_use_markup(False)
                row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["computer-symbolic"])))
                hw_grp.add(row)
            self._content_box.append(hw_grp)

    def _on_driver_task_done(self, task: QueueTask) -> None:
        self.scan_async()
        if task.status == "done":
            self.on_toast(t("toast_drv_done"))
            if task.reboot_required:
                self.on_reboot_prompt()

    def _install_selected_drivers(self) -> None:
        pkgs: list[str] = []
        needs_kargs = False
        needs_akmods = False
        for rec, chk in self._rec_checks:
            if chk.get_active():
                for p in rec.get("packages") or []:
                    if p not in pkgs:
                        pkgs.append(p)
                needs_kargs = needs_kargs or bool(rec.get("needs_nvidia_kargs"))
                needs_akmods = needs_akmods or bool(rec.get("needs_akmods"))
        if not pkgs:
            return
        self.queue_mgr.enqueue(
            app_id="sadeem-drivers",
            title=t("drivers_install_selected"),
            action="install",
            backend="system",
            runner=lambda ctx: self.backend.install_drivers(
                pkgs, ctx, needs_nvidia_kargs=needs_kargs, needs_akmods=needs_akmods
            ),
            on_done=self._on_driver_task_done,
        )

    def _fix_nvidia_kargs(self) -> None:
        self.queue_mgr.enqueue(
            app_id="sadeem-nvidia-kargs",
            title=t("drivers_fix_kargs"),
            action="update",
            backend="system",
            runner=self.backend.fix_nvidia_kargs,
            on_done=self._on_driver_task_done,
        )

    def _switch_sadeem_image(self, target_image: str, image_tag: str, drop_layered: list[str]) -> None:
        self.queue_mgr.enqueue(
            app_id=f"sadeem-rebase-{target_image}",
            title=t("drivers_nvidia_switch_btn"),
            action="sys_update",
            backend="system",
            runner=lambda ctx: self.backend.switch_sadeem_image(
                target_image,
                ctx,
                image_tag=image_tag,
                uninstall_layered_pkgs=drop_layered,
            ),
            on_done=self._on_driver_task_done,
        )

    def _uninstall_nvidia(self, pkgs: list[str]) -> None:
        if not pkgs:
            pkgs = ["akmod-nvidia", "xorg-x11-drv-nvidia", "xorg-x11-drv-nvidia-cuda"]
        self.queue_mgr.enqueue(
            app_id="sadeem-nvidia-uninstall",
            title=t("drivers_uninstall_nvidia"),
            action="uninstall",
            backend="system",
            runner=lambda ctx: self.backend.uninstall_drivers(pkgs, ctx),
            on_done=self._on_driver_task_done,
        )

    def _install_firmware(self) -> None:
        self.queue_mgr.enqueue(
            app_id="sadeem-fwupd",
            title=t("drivers_fw_group"),
            action="fw_update",
            backend="system",
            runner=self.backend.install_firmware_updates,
            on_done=self._on_driver_task_done,
        )

    def _open_mok_dialog(self) -> None:
        parent = self.get_root()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        body = Gtk.Label(label=t("drivers_mok_dialog_body"), xalign=0)
        body.set_wrap(True)
        body.add_css_class("dim-label")
        box.append(body)

        entry = Gtk.PasswordEntry()
        entry.set_show_peek_icon(True)
        entry.set_property("placeholder-text", t("drivers_mok_placeholder"))
        box.append(entry)

        confirm_entry = Gtk.PasswordEntry()
        confirm_entry.set_show_peek_icon(True)
        confirm_entry.set_property("placeholder-text", t("drivers_mok_confirm"))
        box.append(confirm_entry)

        err_lbl = Gtk.Label(label="", xalign=0)
        err_lbl.set_wrap(True)
        err_lbl.add_css_class("error")
        err_lbl.set_visible(False)
        box.append(err_lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.set_halign(Gtk.Align.END)
        cancel_btn = Gtk.Button(label=t("btn_cancel"))
        ok_btn = Gtk.Button(label=t("drivers_mok_confirm"))
        ok_btn.add_css_class("sadeem-install-btn")
        btn_row.append(cancel_btn)
        btn_row.append(ok_btn)
        box.append(btn_row)

        if hasattr(Adw, "Dialog"):
            dlg: Any = Adw.Dialog()
            dlg.set_title(t("drivers_mok_dialog_title"))
            dlg.set_content_width(440)
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(Adw.HeaderBar())
            toolbar.set_content(box)
            dlg.set_child(toolbar)
            close_fn = dlg.close
        else:
            dlg = Adw.Window(
                transient_for=parent,
                modal=True,
                title=t("drivers_mok_dialog_title"),
                default_width=440,
            )
            dlg.set_content(box)
            close_fn = dlg.close

        cancel_btn.connect("clicked", lambda _b: close_fn())

        def _submit(*_a: Any) -> None:
            pw = entry.get_text()
            pw2 = confirm_entry.get_text()
            if len(pw) < 8:
                err_lbl.set_label(t("drivers_mok_dialog_body"))
                err_lbl.set_visible(True)
                return
            if not all(32 <= ord(ch) <= 126 for ch in pw):
                err_lbl.set_label(
                    "يجب كتابة كلمة المرور بأحرف أو أرقام إنجليزية فقط (US-ASCII) لأن شاشة UEFI عند الإقلاع لا تدعم العربية."
                    if is_rtl()
                    else "Password must use English letters/digits (US-ASCII) only because UEFI MOK Manager does not support non-ASCII keyboards at boot."
                )
                err_lbl.set_visible(True)
                return
            if pw != pw2:
                err_lbl.set_label(
                    "كلمتا المرور غير متطابقتين."
                    if is_rtl()
                    else "Passwords do not match."
                )
                err_lbl.set_visible(True)
                return
            close_fn()
            self.queue_mgr.enqueue(
                app_id="sadeem-mok-enroll",
                title=t("drivers_mok_enroll_btn"),
                action="install",
                backend="system",
                runner=lambda ctx, password=pw: self.backend.enroll_mok_key(password, ctx),
                on_done=lambda task: (
                    self.scan_async(),
                    self.on_toast(t("toast_mok_done")) if task.status == "done" else None,
                    self.on_reboot_prompt() if task.status == "done" else None,
                ),
            )

        ok_btn.connect("clicked", _submit)
        entry.connect("activate", lambda *_a: confirm_entry.grab_focus())
        confirm_entry.connect("activate", _submit)

        if hasattr(Adw, "Dialog"):
            dlg.present(parent)
        else:
            dlg.present()
