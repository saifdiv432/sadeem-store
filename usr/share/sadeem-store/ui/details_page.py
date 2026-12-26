# -*- coding: utf-8 -*-
"""Rich application details page with 5-fact bar, screenshot gallery, and 3 tabs."""

from __future__ import annotations

import os
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from i18n import localize_field, t
from ui.widgets import (
    build_app_icon,
    build_source_badge,
    load_image_async,
    safe_icon_name,
    show_screenshot_zoom_dialog,
)
from utils import format_bytes


class DetailsPage(Adw.NavigationPage):
    """Application details view inside Adw.NavigationView."""

    def __init__(
        self,
        *,
        on_install: Callable[[dict[str, Any]], None],
        on_update: Callable[[dict[str, Any]], None],
        on_uninstall: Callable[[dict[str, Any]], None],
        on_launch: Callable[[dict[str, Any]], None],
        on_open_settings: Optional[Callable[[dict[str, Any]], None]] = None,
        on_cancel_task: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(title="")
        self.on_install = on_install
        self.on_update = on_update
        self.on_uninstall = on_uninstall
        self.on_launch = on_launch
        self.on_open_settings = on_open_settings
        self.on_cancel_task = on_cancel_task
        self._app: Optional[dict[str, Any]] = None
        self._active_task_id: Optional[str] = None
        self._task_box: Optional[Gtk.Box] = None
        self._task_status_lbl: Optional[Gtk.Label] = None
        self._task_progress_bar: Optional[Gtk.ProgressBar] = None
        self._task_cancel_btn: Optional[Gtk.Button] = None

        toolbar = Adw.ToolbarView()
        hbar = Adw.HeaderBar()
        toolbar.add_top_bar(hbar)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        toolbar.set_content(scrolled)
        self.set_child(toolbar)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(980)
        clamp.set_tightening_threshold(680)
        scrolled.set_child(clamp)

        self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._root.set_margin_top(20)
        self._root.set_margin_bottom(28)
        self._root.set_margin_start(20)
        self._root.set_margin_end(20)
        clamp.set_child(self._root)

    def _clear(self) -> None:
        child = self._root.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._root.remove(child)
            child = nxt

    def show_app(
        self,
        app: dict[str, Any],
        *,
        is_installed: bool,
        has_update: bool,
        is_busy: bool = False,
        initial_tab: str = "overview",
        active_task: Any = None,
    ) -> None:
        self._app = app
        self._active_task_id = None
        self._clear()
        title_str = localize_field(app, "name") or str(app.get("id", ""))
        self.set_title(title_str)

        backend = str(app.get("backend") or "flatpak")

        # 1. Header
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        header.append(build_app_icon(app, size=76))

        h_info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        h_info.set_hexpand(True)

        title_lbl = Gtk.Label(label=title_str, xalign=0)
        title_lbl.add_css_class("title-1")
        title_lbl.set_wrap(True)
        h_info.append(title_lbl)

        dev_str = str(app.get("developer") or app.get("source_label") or "")
        if dev_str:
            dev_lbl = Gtk.Label(label=dev_str, xalign=0)
            dev_lbl.add_css_class("dim-label")
            h_info.append(dev_lbl)

        h_info.append(build_source_badge(app))
        header.append(h_info)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_valign(Gtk.Align.CENTER)

        if backend == "system":
            sys_badge = Gtk.Label(label=t("badge_builtin"))
            sys_badge.add_css_class("sadeem-pill-badge")
            sys_badge.add_css_class("sadeem-state-installed")
            actions.append(sys_badge)

            meta = app.get("metadata") or {}
            comp_type = str(app.get("component_type") or meta.get("component_type") or "app")
            runnable = app.get("runnable") if "runnable" in app else meta.get("runnable", True)
            exec_path = str(app.get("exec") or meta.get("exec") or "")
            if comp_type == "extension" and self.on_open_settings is not None:
                cfg_btn = Gtk.Button(label=t("btn_settings"))
                cfg_btn.add_css_class("sadeem-install-btn")
                cfg_btn.connect("clicked", lambda _b, a=app: self.on_open_settings(a))
                actions.append(cfg_btn)
            elif runnable and exec_path and os.path.isfile(exec_path):
                open_btn = Gtk.Button(label=t("btn_open"))
                open_btn.add_css_class("sadeem-install-btn")
                open_btn.connect("clicked", lambda _b, a=app: self.on_launch(a))
                actions.append(open_btn)
        elif is_busy:
            spin = Gtk.Spinner()
            spin.set_spinning(True)
            actions.append(spin)
        elif has_update:
            upd_btn = Gtk.Button(label=t("btn_update"))
            upd_btn.add_css_class("sadeem-install-btn")
            upd_btn.connect("clicked", lambda _b, a=app: self.on_update(a))
            actions.append(upd_btn)

            open_btn = Gtk.Button(label=t("btn_open"))
            open_btn.add_css_class("sadeem-secondary-btn")
            open_btn.connect("clicked", lambda _b, a=app: self.on_launch(a))
            actions.append(open_btn)
        elif is_installed:
            open_btn = Gtk.Button(label=t("btn_open"))
            open_btn.add_css_class("sadeem-install-btn")
            open_btn.connect("clicked", lambda _b, a=app: self.on_launch(a))
            actions.append(open_btn)

            if app.get("scope") != "system_bundled":
                rm_btn = Gtk.Button(label=t("btn_uninstall"))
                rm_btn.add_css_class("sadeem-destructive-btn")
                rm_btn.connect("clicked", lambda _b, a=app: self.on_uninstall(a))
                actions.append(rm_btn)
        else:
            inst_btn = Gtk.Button(label=t("btn_install"))
            inst_btn.add_css_class("sadeem-install-btn")
            inst_btn.connect("clicked", lambda _b, a=app: self.on_install(a))
            actions.append(inst_btn)

        header.append(actions)
        self._root.append(header)

        # 1b. Inline live download/install progress & error banner
        task_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        task_box.add_css_class("card")
        task_box.set_margin_top(2)
        task_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        task_inner.set_margin_top(12)
        task_inner.set_margin_bottom(12)
        task_inner.set_margin_start(14)
        task_inner.set_margin_end(14)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        status_lbl = Gtk.Label(label="", xalign=0)
        status_lbl.set_hexpand(True)
        status_lbl.set_wrap(True)
        top_row.append(status_lbl)

        cancel_btn = Gtk.Button(label=t("btn_cancel"))
        cancel_btn.add_css_class("sadeem-secondary-btn")
        cancel_btn.set_valign(Gtk.Align.CENTER)
        cancel_btn.connect(
            "clicked",
            lambda _b: self.on_cancel_task(self._active_task_id)
            if (self.on_cancel_task and self._active_task_id)
            else None,
        )
        top_row.append(cancel_btn)
        task_inner.append(top_row)

        pbar = Gtk.ProgressBar()
        pbar.set_show_text(True)
        task_inner.append(pbar)

        task_box.append(task_inner)
        task_box.set_visible(False)
        self._root.append(task_box)
        self._task_box = task_box
        self._task_status_lbl = status_lbl
        self._task_progress_bar = pbar
        self._task_cancel_btn = cancel_btn

        if active_task is not None:
            self.sync_task_progress(active_task)

        # 2. Five-fact bar [Size, Version, License, Sandbox, Source]
        facts_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        facts_box.set_homogeneous(True)

        sz_val = int(app.get("install_size") or app.get("download_size") or 0)
        size_txt = format_bytes(sz_val) if sz_val > 0 else (str(app.get("size_str") or "—"))
        ver_txt = str(app.get("version") or "—")
        lic_txt = str(app.get("license") or "—")

        sb_raw = str(app.get("sandbox_level") or "")
        if backend == "system":
            sb_txt = t("details_sandbox_system")
        elif backend == "github":
            sb_txt = t("details_sandbox_userspace")
        elif backend == "distrobox":
            sb_txt = t("details_sandbox_distrobox")
        elif sb_raw == "partial":
            sb_txt = t("details_sandbox_partial")
        else:
            sb_txt = t("details_sandbox_strict")

        meta_src = app.get("metadata") or {}
        rel_src = str(app.get("release_source") or meta_src.get("release_source") or "").strip()
        src_lbl = str(app.get("source_label") or meta_src.get("source_label") or "").strip()
        gh_src_txt = src_lbl if (rel_src == "url_regex" and src_lbl and src_lbl.lower() != "github") else t("badge_source_github")
        src_txt = (
            t("badge_source_system")
            if backend == "system"
            else (
                gh_src_txt
                if backend == "github"
                else (t("badge_source_distrobox") if backend == "distrobox" else t("badge_source_flatpak"))
            )
        )

        for lbl_key, val_txt in (
            ("details_fact_size", size_txt),
            ("details_fact_version", ver_txt),
            ("details_fact_license", lic_txt),
            ("details_fact_sandbox", sb_txt),
            ("details_fact_source", src_txt),
        ):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            card.add_css_class("sadeem-fact-card")
            fl = Gtk.Label(label=t(lbl_key), xalign=0)
            fl.add_css_class("sadeem-fact-label")
            fv = Gtk.Label(label=val_txt, xalign=0)
            fv.add_css_class("sadeem-fact-value")
            fv.set_ellipsize(3)  # END
            card.append(fl)
            card.append(fv)
            facts_box.append(card)
        self._root.append(facts_box)

        # 3. Screenshot gallery with click-to-zoom
        screenshots = app.get("screenshots") or []
        if screenshots:
            sc_scroll = Gtk.ScrolledWindow()
            sc_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            sc_scroll.set_min_content_height(210)
            sc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            for sc_url in screenshots[:6]:
                thumb_btn = Gtk.Button()
                thumb_btn.add_css_class("flat")
                thumb_btn.add_css_class("sadeem-screenshot-thumb")
                img = Gtk.Image()
                img.set_size_request(320, 190)
                load_image_async(str(sc_url), img, 320, 190)
                thumb_btn.set_child(img)
                thumb_btn.connect(
                    "clicked",
                    lambda _b, u=str(sc_url), ttl=title_str: show_screenshot_zoom_dialog(
                        self.get_root(), u, ttl
                    ),
                )
                sc_row.append(thumb_btn)
            sc_scroll.set_child(sc_row)
            self._root.append(sc_scroll)

        # 4. Three organized tabs: Overview | What's New | Permissions & Files
        view_stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(view_stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        self._root.append(switcher)
        self._root.append(view_stack)

        # Tab 1: Overview
        ov_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        ov_box.set_margin_top(12)
        meta = app.get("metadata") or {}
        req_txt = localize_field(app, "requirements") or localize_field(meta, "requirements")
        if req_txt:
            req_grp = Adw.PreferencesGroup()
            req_row = Adw.ActionRow(title=t("davinci_req_badge"), subtitle=req_txt)
            req_row.set_use_markup(False)
            req_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-information-symbolic"]))
            )
            req_grp.add(req_row)
            ov_box.append(req_grp)

        desc_txt = localize_field(app, "description") or localize_field(app, "summary") or ""
        desc_lbl = Gtk.Label(label=desc_txt, xalign=0)
        desc_lbl.set_wrap(True)
        desc_lbl.set_selectable(True)
        ov_box.append(desc_lbl)

        links_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        for url_key, btn_key in (("repo_url", "btn_repo"), ("homepage", "btn_website")):
            u = str(app.get(url_key) or "").strip()
            if u:
                lbtn = Gtk.Button(label=t(btn_key))
                lbtn.add_css_class("pill")
                lbtn.connect("clicked", lambda _b, link=u: self._open_url(link))
                links_row.append(lbtn)
        if links_row.get_first_child() is not None:
            ov_box.append(links_row)
        view_stack.add_titled(ov_box, "overview", t("details_tab_overview"))

        # Tab 2: What's New
        wn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        wn_box.set_margin_top(12)
        releases = app.get("releases") or []
        if releases:
            grp = Adw.PreferencesGroup()
            for rel in releases[:6]:
                if not isinstance(rel, dict):
                    continue
                r_title = f"v{rel.get('version', '')}"
                if rel.get("date"):
                    r_title += f"  ({rel['date'][:10]})"
                row = Adw.ActionRow(
                    title=r_title,
                    subtitle=str(rel.get("notes") or ""),
                )
                row.set_use_markup(False)
                grp.add(row)
            wn_box.append(grp)
        else:
            wn_box.append(Gtk.Label(label=t("details_no_changelog"), xalign=0))
        view_stack.add_titled(wn_box, "whatsnew", t("details_tab_whatsnew"))

        # Tab 3: Permissions & Files
        pf_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        pf_box.set_margin_top(12)
        perm_grp = Adw.PreferencesGroup(title=t("btn_permissions"))
        perms = app.get("permissions") or []
        if backend == "system":
            pr = Adw.ActionRow(title=t("perm_system_core"), subtitle=str(app.get("exec") or ""))
            pr.set_use_markup(False)
            pr.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["security-high-symbolic"])))
            perm_grp.add(pr)
        elif backend == "github":
            pr = Adw.ActionRow(
                title=t("perm_userspace_exec"),
                subtitle=f"~/.local/share/sadeem-store/apps/{app.get('id', '')}",
            )
            pr.set_use_markup(False)
            pr.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["folder-symbolic"])))
            perm_grp.add(pr)
        elif backend == "distrobox":
            cname = str((app.get("metadata") or {}).get("container_name") or "sadeem-box")
            pr = Adw.ActionRow(
                title=t("perm_distrobox_exec", container=cname),
                subtitle=f"Distrobox: {cname}",
            )
            pr.set_use_markup(False)
            pr.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["utilities-terminal-symbolic"])))
            perm_grp.add(pr)
        elif perms:
            for p in perms:
                if not isinstance(p, dict):
                    continue
                pr = Adw.ActionRow(
                    title=t(str(p.get("key") or "")),
                    subtitle=str(p.get("detail") or ""),
                )
                pr.set_use_markup(False)
                pr.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-information-symbolic"])))
                perm_grp.add(pr)
        else:
            pr = Adw.ActionRow(title=t("details_permissions_none"))
            pr.set_use_markup(False)
            pr.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["security-high-symbolic"])))
            perm_grp.add(pr)
        pf_box.append(perm_grp)

        files_grp = Adw.PreferencesGroup(title=t("details_files_title"))
        id_row = Adw.ActionRow(title=t("details_files_id"), subtitle=str(app.get("id") or ""))
        id_row.set_use_markup(False)
        files_grp.add(id_row)
        if app.get("repo"):
            repo_row = Adw.ActionRow(title=t("details_files_repo"), subtitle=str(app["repo"]))
            repo_row.set_use_markup(False)
            files_grp.add(repo_row)
        pf_box.append(files_grp)
        view_stack.add_titled(pf_box, "permissions", t("details_tab_permissions"))

        if initial_tab in ("overview", "whatsnew", "permissions"):
            view_stack.set_visible_child_name(initial_tab)

    def sync_task_progress(self, task: Any) -> None:
        """Update inline progress bar, speed, or error message for the currently shown app."""
        if not self._app or not self._task_box or not self._task_status_lbl or not self._task_progress_bar:
            return
        if str(getattr(task, "app_id", "")) != str(self._app.get("id", "")):
            return

        status = str(getattr(task, "status", ""))
        self._active_task_id = str(getattr(task, "task_id", "")) or None
        self._task_status_lbl.remove_css_class("error")

        if status in ("queued", "running", "retrying"):
            self._task_box.set_visible(True)
            self._task_progress_bar.set_visible(True)
            if self._task_cancel_btn:
                self._task_cancel_btn.set_visible(self.on_cancel_task is not None)
            frac = max(0.0, min(1.0, float(getattr(task, "progress", 0.0) or 0.0)))
            self._task_progress_bar.set_fraction(frac)
            pct = int(round(frac * 100))
            dl_b = int(getattr(task, "downloaded_bytes", 0) or 0)
            tot_b = int(getattr(task, "total_bytes", 0) or 0)
            spd = float(getattr(task, "speed_mbps", 0.0) or 0.0)
            if tot_b > 0:
                self._task_progress_bar.set_text(f"{pct}%  ({format_bytes(dl_b)} / {format_bytes(tot_b)})")
            elif pct > 0:
                self._task_progress_bar.set_text(f"{pct}%")
            else:
                self._task_progress_bar.set_text(t("details_installing_status"))
                self._task_progress_bar.pulse()
            msg = str(getattr(task, "message", "") or "")
            if not msg:
                _seq, logs = task.snapshot_logs() if hasattr(task, "snapshot_logs") else (0, [])
                msg = logs[-1] if logs else t("details_installing_status")
            if spd > 0.05:
                msg = f"{msg}  ·  {spd:.1f} MB/s"
            self._task_status_lbl.set_text(msg)
        elif status == "failed":
            self._task_box.set_visible(True)
            self._task_progress_bar.set_visible(False)
            if self._task_cancel_btn:
                self._task_cancel_btn.set_visible(False)
            err = str(getattr(task, "error", "") or t("details_installing_status"))
            self._task_status_lbl.add_css_class("error")
            self._task_status_lbl.set_text(f"⚠ {err}")
        else:
            self._task_box.set_visible(False)

    def _open_url(self, url: str) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except Exception:
            pass
