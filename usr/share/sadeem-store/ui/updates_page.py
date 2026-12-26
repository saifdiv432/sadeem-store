# -*- coding: utf-8 -*-
"""Updates page: responsive 2-column 4-state cards with live inline progress & logs."""

from __future__ import annotations
import re

from datetime import datetime
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from i18n import localize_field, t
from ui.widgets import safe_icon_name
from utils import format_bytes


class UpdatesPage(Gtk.ScrolledWindow):
    """4-state sequential App & System update cards with inline live progress and logs."""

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
        on_cancel_apps: Optional[Callable[[], None]] = None,
        on_cleanup_flatpak: Optional[Callable[[], None]] = None,
        has_active_app_updates: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.set_overlay_scrolling(False)
        self.on_check_apps = on_check_apps
        self.on_update_all_apps = on_update_all_apps
        self.on_update_single_app = on_update_single_app
        self.on_check_system = on_check_system
        self.on_update_system = on_update_system
        self.on_cancel_system = on_cancel_system
        self.on_cancel_apps = on_cancel_apps or (lambda: None)
        self.on_reboot_now = on_reboot_now
        self.on_cleanup_flatpak = on_cleanup_flatpak
        self._has_active_app_updates = has_active_app_updates

        self._last_checked_str = t("updates_never_checked")
        self._apps_state = "idle"
        self._sys_state = "idle"
        self._apps_checked = False
        self._apps_check_error = ""
        self._sys_info: dict[str, Any] = {}
        self._app_updates: list[dict[str, Any]] = []
        self._last_sys_log_count = 0
        self._last_apps_log_count = 0
        self._sys_keep_log_visible = False
        self._apps_keep_log_visible = False
        self._active_sys_task_id: Optional[str] = None
        self._active_apps_task_id: Optional[str] = None

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1060)
        clamp.set_tightening_threshold(720)
        self.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_valign(Gtk.Align.START)
        root.set_margin_top(12)
        root.set_margin_bottom(24)
        root.set_margin_start(20)
        root.set_margin_end(20)
        clamp.set_child(root)

        # Single clear top reboot banner when a new deployment is staged
        self._reboot_banner = Adw.Banner(title=t("updates_sys_pending_reboot"))
        self._reboot_banner.set_button_label(t("updates_reboot_btn"))
        self._reboot_banner.set_revealed(False)
        self._reboot_banner.connect("button-clicked", lambda _b: self.on_reboot_now())
        root.append(self._reboot_banner)

        # Responsive 2-column grid (wraps vertically on narrow screens)
        columns_flow = Gtk.FlowBox()
        columns_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        columns_flow.set_homogeneous(True)
        columns_flow.set_min_children_per_line(1)
        columns_flow.set_max_children_per_line(2)
        columns_flow.set_row_spacing(14)
        columns_flow.set_column_spacing(16)
        root.append(columns_flow)

        # ------------------------------------------------------------------
        # Card 1: Application Updates (4 sequential states)
        # ------------------------------------------------------------------
        apps_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        apps_card.add_css_class("sadeem-app-card")
        apps_card.set_size_request(320, -1)
        apps_card.set_valign(Gtk.Align.START)

        self._apps_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(t("updates_apps_title"), -1),
            description=GLib.markup_escape_text(t("updates_apps_desc"), -1),
        )
        apps_card.append(self._apps_group)
        self._app_rows: list[Gtk.Widget] = []

        (
            self._apps_progress_box,
            self._apps_stage_lbl,
            self._apps_progress_bar,
            self._apps_log_exp,
            self._apps_log_tv,
        ) = self._build_inline_progress_panel(t("updates_apps_running_desc"))
        apps_card.append(self._apps_progress_box)

        apps_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._apps_primary_btn = Gtk.Button(label=t("updates_apps_check_btn"))
        self._apps_primary_btn.add_css_class("sadeem-install-btn")
        self._apps_primary_btn.connect("clicked", self._on_apps_primary_clicked)
        apps_btns.append(self._apps_primary_btn)

        self._apps_recheck_btn = Gtk.Button(label=t("updates_apps_recheck_btn"))
        self._apps_recheck_btn.add_css_class("sadeem-secondary-btn")
        self._apps_recheck_btn.set_visible(False)
        self._apps_recheck_btn.connect("clicked", lambda _b: self.on_check_apps())
        apps_btns.append(self._apps_recheck_btn)

        self._apps_cancel_btn = Gtk.Button(label=t("updates_sys_cancel"))
        self._apps_cancel_btn.add_css_class("sadeem-destructive-btn")
        self._apps_cancel_btn.set_visible(False)
        self._apps_cancel_btn.connect("clicked", lambda _b: self.on_cancel_apps())
        apps_btns.append(self._apps_cancel_btn)

        apps_card.append(apps_btns)
        columns_flow.insert(apps_card, -1)

        # ------------------------------------------------------------------
        # Card 2: System & Firmware Updates (4 sequential states)
        # ------------------------------------------------------------------
        sys_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        sys_card.add_css_class("sadeem-app-card")
        sys_card.set_size_request(320, -1)
        sys_card.set_valign(Gtk.Align.START)

        self._sys_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(t("updates_sys_title"), -1),
            description=GLib.markup_escape_text(t("updates_sys_desc"), -1),
        )
        sys_card.append(self._sys_group)
        self._sys_rows: list[Gtk.Widget] = []

        (
            self._sys_progress_box,
            self._sys_stage_lbl,
            self._sys_progress_bar,
            self._sys_log_exp,
            self._sys_log_tv,
        ) = self._build_inline_progress_panel(t("updates_sys_running_desc"))
        sys_card.append(self._sys_progress_box)

        sys_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._sys_primary_btn = Gtk.Button(label=t("updates_sys_check_btn"))
        self._sys_primary_btn.add_css_class("sadeem-install-btn")
        self._sys_primary_btn.connect("clicked", self._on_sys_primary_clicked)
        sys_btns.append(self._sys_primary_btn)

        self._sys_recheck_btn = Gtk.Button(label=t("updates_sys_recheck_btn"))
        self._sys_recheck_btn.add_css_class("sadeem-secondary-btn")
        self._sys_recheck_btn.set_visible(False)
        self._sys_recheck_btn.connect("clicked", lambda _b: self.on_check_system())
        sys_btns.append(self._sys_recheck_btn)

        self._sys_cancel_btn = Gtk.Button(label=t("updates_sys_cancel"))
        self._sys_cancel_btn.add_css_class("sadeem-destructive-btn")
        self._sys_cancel_btn.set_visible(False)
        self._sys_cancel_btn.connect("clicked", lambda _b: self.on_cancel_system())
        sys_btns.append(self._sys_cancel_btn)

        self._sys_reboot_btn = Gtk.Button(label=t("updates_reboot_btn"))
        self._sys_reboot_btn.add_css_class("sadeem-install-btn")
        self._sys_reboot_btn.set_visible(False)
        self._sys_reboot_btn.connect("clicked", lambda _b: self.on_reboot_now())
        sys_btns.append(self._sys_reboot_btn)

        sys_card.append(sys_btns)
        columns_flow.insert(sys_card, -1)

        # ------------------------------------------------------------------
        # Summary & Maintenance Card beneath the 2 columns
        # ------------------------------------------------------------------
        self._summary_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(t("updates_summary_title"), -1),
        )
        self._last_check_row = Adw.ActionRow(
            title=t("updates_last_checked", time=self._last_checked_str),
        )
        self._last_check_row.set_use_markup(False)
        self._last_check_row.add_prefix(
            Gtk.Image.new_from_icon_name(safe_icon_name(["document-open-recent-symbolic", "view-refresh-symbolic"]))
        )
        self._summary_group.add(self._last_check_row)

        self._os_summary_row = Adw.ActionRow(
            title=t("updates_os_status"),
            subtitle="Sadeem OS",
        )
        self._os_summary_row.set_use_markup(False)
        self._os_summary_row.add_prefix(
            Gtk.Image.new_from_icon_name(safe_icon_name(["computer-symbolic"]))
        )
        if self.on_cleanup_flatpak is not None:
            clean_btn = Gtk.Button(label=t("updates_cleanup_btn"))
            clean_btn.add_css_class("pill")
            clean_btn.set_valign(Gtk.Align.CENTER)
            clean_btn.connect("clicked", lambda _b: self.on_cleanup_flatpak())
            self._os_summary_row.add_suffix(clean_btn)
        self._summary_group.add(self._os_summary_row)
        root.append(self._summary_group)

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

        # Render initial readiness rows cleanly without conflicting buttons
        self._render_apps_rows(initial=True)
        self._render_sys_rows(initial=True)

    @staticmethod
    def _build_inline_progress_panel(
        default_stage: str,
    ) -> tuple[Gtk.Box, Gtk.Label, Gtk.ProgressBar, Gtk.Expander, Gtk.TextView]:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_visible(False)

        stage_lbl = Gtk.Label(label=default_stage, xalign=0)
        stage_lbl.add_css_class("caption")
        stage_lbl.set_wrap(True)
        box.append(stage_lbl)

        pbar = Gtk.ProgressBar()
        pbar.set_show_text(True)
        pbar.set_fraction(0.0)
        pbar.set_text("0%")
        box.append(pbar)

        exp = Gtk.Expander(label=t("updates_sys_live_log"))
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_monospace(True)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        sc = Gtk.ScrolledWindow()
        sc.set_min_content_height(120)
        sc.set_child(tv)
        exp.set_child(sc)
        box.append(exp)
        return box, stage_lbl, pbar, exp, tv

    def get_apps_state(self) -> str:
        return self._apps_state

    def get_system_state(self) -> str:
        return self._sys_state

    def _mark_checked_now(self) -> None:
        self._last_checked_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._last_check_row.set_title(t("updates_last_checked", time=self._last_checked_str))

    def _on_apps_primary_clicked(self, _btn: Gtk.Button) -> None:
        if self._apps_state == "available":
            self.on_update_all_apps()
        elif self._apps_state == "idle":
            self.on_check_apps()

    def _on_sys_primary_clicked(self, _btn: Gtk.Button) -> None:
        if self._sys_state == "available":
            self.on_update_system()
        elif self._sys_state == "idle":
            self.on_check_system()

    def set_app_checking(self, checking: bool) -> None:
        if self._apps_state == "running":
            return
        self._apps_primary_btn.set_sensitive(not checking)
        self._apps_recheck_btn.set_sensitive(not checking)
        if checking:
            self._apps_primary_btn.set_label(t("updates_apps_checking"))
        else:
            self._apply_apps_button_state()

    def set_system_checking(self, checking: bool) -> None:
        if self._sys_state == "running":
            return
        self._sys_primary_btn.set_sensitive(not checking)
        self._sys_recheck_btn.set_sensitive(not checking)
        if checking:
            self._sys_primary_btn.set_label(t("updates_sys_checking"))
        else:
            self._apply_sys_button_state()

    def _apply_apps_button_state(self) -> None:
        running = self._apps_state == "running"
        available = self._apps_state == "available"
        self._apps_progress_box.set_visible(running or self._apps_keep_log_visible)
        self._apps_cancel_btn.set_visible(running)
        self._apps_primary_btn.set_visible(not running)
        self._apps_primary_btn.set_sensitive(True)
        self._apps_recheck_btn.set_visible(available and not running)
        self._apps_recheck_btn.set_sensitive(True)
        if available:
            self._apps_primary_btn.set_label(t("updates_apps_install_btn"))
        else:
            self._apps_primary_btn.set_label(t("updates_apps_check_btn"))

    def _apply_sys_button_state(self) -> None:
        running = self._sys_state == "running"
        available = self._sys_state == "available"
        reboot_ready = self._sys_state == "reboot_ready"

        self._sys_progress_box.set_visible(running or self._sys_keep_log_visible)
        self._sys_cancel_btn.set_visible(running)
        self._sys_reboot_btn.set_visible(reboot_ready and not running)
        self._sys_primary_btn.set_visible((not running) and (not reboot_ready))
        self._sys_primary_btn.set_sensitive(True)
        self._sys_recheck_btn.set_visible(available and not running)
        self._sys_recheck_btn.set_sensitive(True)

        if available:
            self._sys_primary_btn.set_label(t("updates_sys_install_btn"))
        else:
            self._sys_primary_btn.set_label(t("updates_sys_check_btn"))

    def _render_apps_rows(self, *, initial: bool = False) -> None:
        for r in self._app_rows:
            self._apps_group.remove(r)
        self._app_rows.clear()
        self._app_update_btns: list[Gtk.Button] = []

        if not self._app_updates:
            apps_err = getattr(self, "_apps_check_error", "")
            if apps_err:
                row = Adw.ActionRow(title=f"{t('queue_status_failed')}: {apps_err}")
                row.set_use_markup(False)
                row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
                self._apps_group.add(row)
                self._app_rows.append(row)
                return
            msg = t("updates_never_checked") if initial else t("updates_apps_none")
            icon_candidates = (
                ["system-software-update-symbolic", "view-refresh-symbolic"]
                if initial
                else ["emblem-ok-symbolic", "object-select-symbolic"]
            )
            row = Adw.ActionRow(title=msg)
            row.set_use_markup(False)
            row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(icon_candidates)))
            self._apps_group.add(row)
            self._app_rows.append(row)
            return

        summary_row = Adw.ActionRow(
            title=t("updates_apps_avail", count=len(self._app_updates)),
        )
        summary_row.set_use_markup(False)
        summary_row.add_prefix(
            Gtk.Image.new_from_icon_name(safe_icon_name(["software-update-available-symbolic"]))
        )
        self._apps_group.add(summary_row)
        self._app_rows.append(summary_row)

        partial_err = str(getattr(self, "_apps_check_error", "") or "").strip()
        if partial_err:
            warn_row = Adw.ActionRow(title=partial_err)
            warn_row.set_use_markup(False)
            warn_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
            self._apps_group.add(warn_row)
            self._app_rows.append(warn_row)

        for upd in self._app_updates:
            row = Adw.ActionRow()
            row.set_use_markup(False)
            row.set_title(localize_field(upd, "name") or str(upd.get("id") or ""))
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
            btn.set_sensitive(self._apps_state != "running")
            btn.connect("clicked", lambda _b, u=upd: self.on_update_single_app(u))
            row.add_suffix(btn)
            self._app_update_btns.append(btn)

            self._apps_group.add(row)
            self._app_rows.append(row)

    def _render_sys_rows(self, *, initial: bool = False) -> None:
        for r in self._sys_rows:
            self._sys_group.remove(r)
        self._sys_rows.clear()

        if initial:
            row = Adw.ActionRow(title=t("updates_never_checked"))
            row.set_use_markup(False)
            row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["computer-symbolic", "view-refresh-symbolic"]))
            )
            self._sys_group.add(row)
            self._sys_rows.append(row)
            return

        info = self._sys_info
        guard = str(info.get("guard") or "ready")
        fw_list = info.get("firmware_updates") or []
        check_error = str(info.get("check_error") or "").strip()

        if guard == "pending_reboot":
            st_row = Adw.ActionRow(title=t("updates_sys_pending_reboot"))
            st_row.set_use_markup(False)
            st_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["system-reboot-symbolic", "emblem-ok-symbolic"]))
            )
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        elif guard == "busy":
            st_row = Adw.ActionRow(title=t("updates_sys_busy_conflict"))
            st_row.set_use_markup(False)
            st_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        elif info.get("has_updates"):
            target_ver = str(info.get("ostree_target_version") or "").strip()
            detail = f" ({target_ver})" if target_ver else ""
            st_row = Adw.ActionRow(title=t("updates_sys_avail_detail", detail=detail))
            st_row.set_use_markup(False)
            st_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["software-update-available-symbolic"]))
            )
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        elif check_error:
            st_row = Adw.ActionRow(title=t("updates_sys_check_failed", detail=check_error))
            st_row.set_use_markup(False)
            st_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["dialog-warning-symbolic"])))
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)
        else:
            st_row = Adw.ActionRow(title=t("updates_sys_none"))
            st_row.set_use_markup(False)
            st_row.add_prefix(
                Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic", "object-select-symbolic"]))
            )
            self._sys_group.add(st_row)
            self._sys_rows.append(st_row)

        for fw in fw_list:
            fw_row = Adw.ActionRow(
                title=f"{fw.get('device', 'Hardware')} → {fw.get('version', '')}",
                subtitle=fw.get("summary", ""),
            )
            fw_row.set_use_markup(False)
            fw_row.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name(["drive-harddisk-symbolic"])))
            self._sys_group.add(fw_row)
            self._sys_rows.append(fw_row)

    def set_app_updates(
        self,
        updates: list[dict[str, Any]],
        app_task_active: bool = False,
        check_error: str = "",
    ) -> None:
        self._apps_check_error = str(check_error or "").strip()
        if not self._apps_check_error:
            self._mark_checked_now()
        self._apps_checked = True
        self._app_updates = list(updates or [])
        if app_task_active:
            self._apps_state = "running"
        else:
            self._apps_keep_log_visible = False
            if self._app_updates:
                self._apps_state = "available"
            else:
                self._apps_state = "idle"
        self._render_apps_rows(initial=False)
        self._apply_apps_button_state()

    def set_system_status(self, info: dict[str, Any], sys_task_active: bool = False) -> None:
        self._mark_checked_now()
        self._sys_info = dict(info or {})
        guard = str(self._sys_info.get("guard") or "ready")
        booted = self._sys_info.get("booted") or {}
        changelog = self._sys_info.get("changelog") or []

        if sys_task_active:
            self._sys_state = "running"
        else:
            self._sys_keep_log_visible = False
            if guard == "pending_reboot":
                self._sys_state = "reboot_ready"
            elif guard == "ready" and self._sys_info.get("has_updates"):
                self._sys_state = "available"
            else:
                self._sys_state = "idle"

        self._reboot_banner.set_revealed(self._sys_state == "reboot_ready")
        if booted.get("version"):
            self._os_summary_row.set_subtitle(
                f"Sadeem OS {booted['version']}  •  {booted.get('origin') or ''}".strip(" •")
            )

        self._render_sys_rows(initial=False)
        self._apply_sys_button_state()

        if changelog:
            self._changelog_tv.get_buffer().set_text("\n".join(changelog))
            self._changelog_exp.set_visible(True)
        else:
            self._changelog_exp.set_visible(False)

    @staticmethod
    def _clean_log_lines(raw_logs: list[str]) -> list[str]:
        cleaned: list[str] = []
        last_norm = ""
        for ln in raw_logs:
            norm = re.sub(r"^[\u2800-\u28ff\\|/\-\s]+", "", str(ln or "")).strip()
            if not norm or norm == last_norm:
                continue
            if cleaned and cleaned[-1].endswith("...") and norm.startswith(cleaned[-1]) and norm.endswith("done"):
                cleaned[-1] = norm
            else:
                cleaned.append(norm)
            last_norm = norm
        return cleaned[-120:]

    @classmethod
    def _update_log_view(cls, tv: Gtk.TextView, raw_logs: list[str]) -> None:
        new_text = "\n".join(cls._clean_log_lines(raw_logs))
        if getattr(tv, "_sadeem_last_log_text", None) == new_text:
            return
        tv._sadeem_last_log_text = new_text
        buf = tv.get_buffer()
        buf.set_text(new_text)
        def _scroll_bottom() -> bool:
            try:
                parent = tv.get_parent() if hasattr(tv, "get_parent") else None
                vadj = parent.get_vadjustment() if (parent is not None and hasattr(parent, "get_vadjustment")) else None
                if vadj is not None:
                    vadj.set_value(max(0.0, vadj.get_upper() - vadj.get_page_size()))
                else:
                    end_iter = buf.get_end_iter()
                    tv.scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)
            except Exception:
                pass
            return False

        try:
            end_iter = buf.get_end_iter()
            tv.scroll_to_iter(end_iter, 0.0, False, 0.0, 1.0)
        except Exception:
            pass
        try:
            GLib.idle_add(_scroll_bottom)
        except Exception:
            pass

    def _sync_app_row_buttons(self) -> None:
        sensitive = self._apps_state != "running"
        for btn in getattr(self, "_app_update_btns", []):
            btn.set_sensitive(sensitive)

    def sync_task_progress(self, task: Any, other_app_updates_active: Optional[bool] = None) -> None:
        """Update inline progress bar, percentage, stage description, and live log from QueueTask."""
        if task is None:
            return
        task_id = str(getattr(task, "task_id", "") or "")
        app_id = str(getattr(task, "app_id", "") or "")
        action = str(getattr(task, "action", "") or "")
        status = str(getattr(task, "status", "") or "")
        progress = max(0.0, min(1.0, float(getattr(task, "progress", 0.0) or 0.0)))
        message = str(getattr(task, "message", "") or "").strip()
        error = str(getattr(task, "error", "") or "").strip()
        if hasattr(task, "snapshot_logs"):
            log_sig, logs = task.snapshot_logs()
        else:
            logs = list(getattr(task, "logs", []) or [])
            log_sig = getattr(task, "log_seq", len(logs))
        is_active = status in ("queued", "running", "retrying")
        is_queued = status == "queued"

        pct_str = "…" if is_queued else f"{int(round(progress * 100))}%"
        queued_lbl = t("queue_status_queued")
        if queued_lbl == "queue_status_queued":
            queued_lbl = "Queued — waiting for active operation..."

        if app_id == "sadeem-os-image" or action == "sys_update":
            if is_active:
                if task_id and task_id != self._active_sys_task_id:
                    self._active_sys_task_id = task_id
                    self._last_sys_log_count = 0
                    self._sys_log_tv._sadeem_last_log_text = ""
                    self._sys_log_tv.get_buffer().set_text("")
                    self._sys_log_exp.set_expanded(False)
                self._sys_keep_log_visible = False
                self._sys_state = "running"
                self._apply_sys_button_state()
                self._sys_progress_bar.set_fraction(0.0 if is_queued else progress)
                self._sys_progress_bar.set_text(pct_str)
                self._sys_stage_lbl.set_text(queued_lbl if is_queued else (message or t("updates_sys_running_desc")))
                if log_sig != self._last_sys_log_count:
                    self._last_sys_log_count = log_sig
                    self._update_log_view(self._sys_log_tv, logs)
            else:
                if logs and log_sig != self._last_sys_log_count:
                    self._last_sys_log_count = log_sig
                    self._update_log_view(self._sys_log_tv, logs)
                if status in ("cancelled", "failed"):
                    self._sys_keep_log_visible = True
                    err_detail = error or message or status
                    fail_msg = (
                        t("updates_sys_cancelled")
                        if status == "cancelled"
                        else t("updates_sys_failed", detail=err_detail)
                    )
                    self._sys_stage_lbl.set_text(fail_msg)
                    self._sys_progress_bar.set_text(
                        t("queue_status_cancelled") if status == "cancelled" else t("queue_status_failed")
                    )
                    self._sys_log_exp.set_expanded(True)
                    self._sys_state = "available" if self._sys_info.get("has_updates") else "idle"
                    self._apply_sys_button_state()
                elif status == "done":
                    self._sys_keep_log_visible = False
                    self._last_sys_log_count = 0
                    if self._sys_state == "running":
                        self._sys_state = "available" if self._sys_info.get("has_updates") else "idle"
                        self._apply_sys_button_state()
        elif action == "update" and app_id:
            if is_active:
                if task_id and task_id != self._active_apps_task_id:
                    self._active_apps_task_id = task_id
                    self._last_apps_log_count = 0
                    self._apps_log_tv._sadeem_last_log_text = ""
                    self._apps_log_tv.get_buffer().set_text("")
                    self._apps_log_exp.set_expanded(False)
                self._apps_keep_log_visible = False
                self._apps_state = "running"
                self._apply_apps_button_state()
                self._sync_app_row_buttons()
                self._apps_progress_bar.set_fraction(0.0 if is_queued else progress)
                self._apps_progress_bar.set_text(pct_str)
                self._apps_stage_lbl.set_text(queued_lbl if is_queued else (message or t("updates_apps_running_desc")))
                if log_sig != self._last_apps_log_count:
                    self._last_apps_log_count = log_sig
                    self._update_log_view(self._apps_log_tv, logs)
            else:
                if logs and log_sig != self._last_apps_log_count:
                    self._last_apps_log_count = log_sig
                    self._update_log_view(self._apps_log_tv, logs)
                has_cb = getattr(self, "_has_active_app_updates", None)
                still_active = (
                    other_app_updates_active
                    if other_app_updates_active is not None
                    else (bool(has_cb()) if has_cb is not None else False)
                )
                if status in ("cancelled", "failed"):
                    self._apps_keep_log_visible = True
                    err_detail = error or message
                    fail_msg = (
                        t("queue_status_cancelled")
                        if status == "cancelled"
                        else (f"{t('queue_status_failed')}: {err_detail}" if err_detail else t("queue_status_failed"))
                    )
                    self._apps_stage_lbl.set_text(fail_msg)
                    self._apps_progress_bar.set_text(
                        t("queue_status_cancelled") if status == "cancelled" else t("queue_status_failed")
                    )
                    self._apps_log_exp.set_expanded(True)
                    if not still_active:
                        self._apps_state = "available" if self._app_updates else "idle"
                        self._apply_apps_button_state()
                        self._sync_app_row_buttons()
                elif status == "done":
                    if still_active:
                        self._apps_state = "running"
                        self._apply_apps_button_state()
                        self._sync_app_row_buttons()
                    else:
                        self._apps_keep_log_visible = False
                        self._last_apps_log_count = 0
                        if self._apps_state == "running":
                            self._apps_state = "available" if self._app_updates else "idle"
                            self._apply_apps_button_state()
                            self._sync_app_row_buttons()
