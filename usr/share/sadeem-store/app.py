# -*- coding: utf-8 -*-
"""Main GTK4 / Libadwaita application shell for Sadeem Store (org.sadeem.Store)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from backends.distrobox_backend import DistroboxBackend, find_downloaded_davinci_zip
from backends.drivers_backend import DriversBackend
from backends.flatpak_backend import FLATHUB_ICON_BASE, FlatpakBackend, resolve_local_appstream_icon
from backends.github_backend import GitHubBackend
from backends.queue_manager import QueueManager, QueueTask
from backends.system_backend import SystemBackend
from db import EXTRA_METADATA_KEYS, StoreDB
from i18n import is_rtl, localize_field, t
from ui.categories_page import CategoriesPage
from ui.details_page import DetailsPage
from ui.drivers_page import DriversPage
from ui.explore_page import ExplorePage
from ui.external_apps_page import ExternalAppsPage
from ui.installed_page import InstalledPage
from ui.queue_drawer import QueuePopover
from ui.sadeem_apps_page import SadeemAppsPage
from ui.updates_page import UpdatesPage
from ui.widgets import (
    ICON_CACHE_DIR,
    ensure_css_loaded,
    fetch_image_async,
    safe_icon_name,
    show_uninstall_dialog,
)

from __init__ import __version__

APP_ID = "org.sadeem.Store"
SHARE_DIR = os.path.dirname(os.path.realpath(__file__))
CATALOG_PATH = os.path.join(SHARE_DIR, "catalog.json")


def load_catalog(path: str = CATALOG_PATH) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def flatten_catalog_apps(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten all catalog groups into normalized app dicts with populated metadata."""
    items: list[dict[str, Any]] = []
    if not isinstance(catalog, dict):
        return items
    for key in ("sadeem_apps", "third_party_apps", "distrobox_apps", "flathub_picks"):
        group = catalog.get(key) or []
        if not isinstance(group, list):
            continue
        for entry in group:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            item = dict(entry)
            meta = dict(item.get("metadata") or {})
            for extra_k in EXTRA_METADATA_KEYS:
                if extra_k in item and item[extra_k] not in (None, ""):
                    meta[extra_k] = item[extra_k]
            item["metadata"] = meta
            items.append(item)
    return items


def seed_catalog_into_db(db: StoreDB, catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """Load catalog.json entries into SQLite FTS5 cache and resolve local AppStream icons."""
    items = flatten_catalog_apps(catalog)
    for item in items:
        if item.get("backend") == "flatpak":
            as_icon = resolve_local_appstream_icon(str(item["id"]))
            if as_icon:
                item["icon"] = as_icon
            if not item.get("icon_url"):
                item["icon_url"] = f"{FLATHUB_ICON_BASE}/{item['id']}.png"
    if items:
        fp_src = json.dumps(catalog, sort_keys=True, ensure_ascii=False).encode("utf-8")
        cat_fp = "v2:" + hashlib.sha256(fp_src).hexdigest()[:16]
        if db.get_kv("catalog_fingerprint") != cat_fp or db.count_apps() < len(items):
            db.upsert_apps(items)
            db.set_kv("catalog_fingerprint", cat_fp)
    return items


def _merge_installed_app(base: dict[str, Any], inst: dict[str, Any]) -> dict[str, Any]:
    """Merge installed backend metadata onto a catalog record without blanking icons."""
    merged = dict(base)
    base_meta = dict(base.get("metadata") or {}) if isinstance(base.get("metadata"), dict) else {}
    for k, v in inst.items():
        if k in ("icon_url", "embedded_icon", "fallback_icon", "icon") and not v and merged.get(k):
            continue
        if k == "metadata" and isinstance(v, dict):
            combined_meta = dict(base_meta)
            combined_meta.update({mk: mv for mk, mv in v.items() if mv not in (None, "")})
            merged["metadata"] = combined_meta
            continue
        merged[k] = v
    if "metadata" not in merged and base_meta:
        merged["metadata"] = base_meta
    return merged


def _setup_icon_theme() -> None:
    """Register local repo/system icon directories and set default Sadeem Store window icon."""
    try:
        Gtk.Window.set_default_icon_name("org.sadeem.Store")
    except Exception:
        pass
    display = Gdk.Display.get_default()
    if display is None:
        return
    theme = Gtk.IconTheme.get_for_display(display)
    local_icons = os.path.abspath(os.path.join(SHARE_DIR, "..", "icons"))
    for path in (
        local_icons,
        os.path.join(local_icons, "hicolor", "scalable", "apps"),
        "/usr/share/icons/hicolor/scalable/apps",
    ):
        if os.path.isdir(path):
            theme.add_search_path(path)


class SadeemStoreWindow(Adw.ApplicationWindow):
    """Main Sadeem Store window with NavigationSplitView, always-open search, and queue popover."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=t("app_title"))
        self.set_default_size(1220, 780)
        self.set_size_request(360, 480)

        _setup_icon_theme()
        ensure_css_loaded()
        self._apply_direction()

        self.db = StoreDB()
        self.catalog = load_catalog()
        self.catalog_items = seed_catalog_into_db(self.db, self.catalog)
        self._catalog_by_id: dict[str, dict[str, Any]] = {
            str(item["id"]): dict(item) for item in self.catalog_items if item.get("id")
        }

        self.flatpak = FlatpakBackend(self.db)
        self.github = GitHubBackend(self.db)
        self.distrobox = DistroboxBackend(self.db)
        self.drivers = DriversBackend()
        self.system = SystemBackend()
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sadeem-store")
        self.queue_mgr = QueueManager(ui_dispatch=GLib.idle_add)
        self.queue_mgr.add_listener(self._on_queue_changed)

        self._installed_flatpaks: dict[str, dict[str, Any]] = {}
        self._installed_github: dict[str, dict[str, Any]] = {}
        self._installed_distrobox: dict[str, dict[str, Any]] = {}
        self._app_updates: list[dict[str, Any]] = []
        self._sys_status: dict[str, Any] = {}
        self._built_pages: dict[str, Gtk.Widget] = {}
        self._page_factories: dict[str, Callable[[], Gtk.Widget]] = {}
        self._drivers_scanned = False
        self._tab_dirty = {"installed": True, "sadeem": True, "external": True, "categories": True}
        self._last_updates_auto_check: Optional[float] = None
        self._checking_apps = False
        self._recheck_apps_pending = False
        self._checking_sys = False
        self._source_filter = "all"  # all | flatpak | github | distrobox | system
        self._verified_only = False
        self._active_nav = "explore"
        self._search_timer_id: Optional[int] = None
        self._current_detail_app: Optional[dict[str, Any]] = None
        self._closing = False

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self._build_ui()
        self._setup_shortcuts()
        self.connect("close-request", self._on_close_request)

        self._refresh_views_async()
        self._bootstrap_async()

    def _submit_bg(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        if self._closing:
            return
        try:
            self._executor.submit(fn, *args, **kwargs)
        except RuntimeError:
            pass

    @property
    def _sadeem_page(self) -> SadeemAppsPage:
        return self._ensure_page("sadeem")  # type: ignore[return-value]

    @property
    def _external_page(self) -> ExternalAppsPage:
        return self._ensure_page("external")  # type: ignore[return-value]

    @property
    def _categories_page(self) -> CategoriesPage:
        return self._ensure_page("categories")  # type: ignore[return-value]

    @property
    def _installed_page(self) -> InstalledPage:
        return self._ensure_page("installed")  # type: ignore[return-value]

    @property
    def _updates_page(self) -> UpdatesPage:
        return self._ensure_page("updates")  # type: ignore[return-value]

    @property
    def _drivers_page(self) -> DriversPage:
        return self._ensure_page("drivers")  # type: ignore[return-value]

    def _apply_direction(self) -> None:
        direction = Gtk.TextDirection.RTL if is_rtl() else Gtk.TextDirection.LTR
        Gtk.Widget.set_default_direction(direction)

    def _build_ui(self) -> None:
        self._split = Adw.NavigationSplitView()
        self._toast_overlay.set_child(self._split)
        if hasattr(Adw, "Breakpoint"):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
            bp.add_setter(self._split, "collapsed", True)
            self.add_breakpoint(bp)

        sidebar_toolbar = Adw.ToolbarView()
        sb_header = Adw.HeaderBar()
        sb_title = Adw.WindowTitle(title=t("app_title"), subtitle="")
        sb_header.set_title_widget(sb_title)
        sidebar_toolbar.add_top_bar(sb_header)

        self._sidebar_list = Gtk.ListBox()
        self._sidebar_list.add_css_class("navigation-sidebar")
        self._sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)

        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        nav_items = [
            ("explore", "nav_explore", ["compass-symbolic", "system-search-symbolic"]),
            ("sadeem", "nav_sadeem", ["sadeem-logo", "start-here-symbolic"]),
            ("external", "nav_external", ["applications-internet-symbolic", "globe-symbolic", "network-workgroup-symbolic"]),
            ("categories", "nav_categories", ["view-grid-symbolic"]),
            ("installed", "nav_installed", ["view-list-symbolic"]),
            ("updates", "nav_updates", ["software-update-available-symbolic"]),
            ("drivers", "nav_drivers", ["video-display-symbolic"]),
        ]
        for nav_id, label_key, icon_cands in nav_items:
            row = Gtk.ListBoxRow()
            row._nav_id = nav_id  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(10)
            box.set_margin_bottom(10)
            box.set_margin_start(10)
            box.set_margin_end(10)
            box.append(Gtk.Image.new_from_icon_name(safe_icon_name(icon_cands)))
            lbl = Gtk.Label(label=t(label_key), xalign=0)
            lbl.set_hexpand(True)
            box.append(lbl)
            row.set_child(box)
            self._sidebar_list.append(row)
            self._nav_rows[nav_id] = row

        self._sidebar_list.select_row(self._nav_rows["explore"])
        self._sidebar_list.connect("row-selected", self._on_nav_selected)

        sb_scroll = Gtk.ScrolledWindow()
        sb_scroll.set_child(self._sidebar_list)
        sidebar_toolbar.set_content(sb_scroll)

        sidebar_page = Adw.NavigationPage(title=t("app_title"), child=sidebar_toolbar)
        self._split.set_sidebar(sidebar_page)

        self._nav_view = Adw.NavigationView()
        content_page = Adw.NavigationPage(title=t("app_title"), child=self._nav_view)
        self._split.set_content(content_page)

        browse_toolbar = Adw.ToolbarView()
        hbar = Adw.HeaderBar()
        browse_toolbar.add_top_bar(hbar)

        search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        search_box.set_hexpand(True)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text(t("search_placeholder"))
        self._search_entry.set_hexpand(True)
        self._search_entry.set_size_request(200, -1)
        self._search_entry.connect("search-changed", self._on_search_changed)
        search_box.append(self._search_entry)

        filter_btn = Gtk.MenuButton()
        filter_btn.set_icon_name(safe_icon_name(["funnel-symbolic", "view-filter-symbolic", "preferences-other-symbolic"]))
        filter_btn.set_tooltip_text(t("filter_btn_tooltip"))
        filter_btn.set_popover(self._build_filter_popover())
        search_box.append(filter_btn)

        hbar.set_title_widget(search_box)

        # Always-working Gtk.MenuButton + QueuePopover for Download Manager
        self._queue_popover = QueuePopover(self.queue_mgr)
        self._queue_btn = Gtk.MenuButton()
        self._queue_btn.add_css_class("flat")
        self._queue_btn.set_tooltip_text(t("queue_btn_tooltip"))
        self._queue_btn.set_popover(self._queue_popover)
        q_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        q_inner.append(Gtk.Image.new_from_icon_name(safe_icon_name(["folder-download-symbolic"])))
        self._queue_badge = Gtk.Label(label="0")
        self._queue_badge.add_css_class("sadeem-queue-badge")
        self._queue_badge.set_visible(False)
        q_inner.append(self._queue_badge)
        self._queue_btn.set_child(q_inner)
        hbar.pack_end(self._queue_btn)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name(safe_icon_name(["open-menu-symbolic"]))
        menu_model = Gio.Menu()
        menu_model.append(t("menu_sources"), "win.sources")
        menu_model.append(t("menu_cleanup"), "win.cleanup-flatpak")
        menu_model.append(t("menu_refresh"), "win.refresh-catalog")
        menu_model.append(t("menu_about"), "win.about")
        menu_btn.set_menu_model(menu_model)
        hbar.pack_end(menu_btn)

        self._register_window_actions()

        self._page_stack = Gtk.Stack()
        self._page_stack.set_transition_type(Gtk.StackTransitionType.NONE)

        self._explore_page = ExplorePage(
            on_open_app=self.open_app_details,
            on_select_category=self._jump_to_category,
        )
        self._built_pages["explore"] = self._explore_page
        self._page_stack.add_named(self._explore_page, "explore")

        self._page_factories = {
            "explore": lambda: self._explore_page,
            "sadeem": lambda: SadeemAppsPage(on_open_app=self.open_app_details),
            "external": lambda: ExternalAppsPage(on_open_app=self.open_app_details),
            "categories": lambda: CategoriesPage(
                on_open_app=self.open_app_details,
                on_refresh_requested=self._refresh_categories_async,
                on_category_changed=self._sync_category_async,
            ),
            "installed": lambda: InstalledPage(
                on_open_app=self.open_app_details,
                on_launch_app=self.launch_app,
                on_show_permissions=lambda a: self.open_app_details(a, initial_tab="permissions"),
                on_uninstall_app=self.prompt_uninstall_app,
                on_open_settings=self.open_app_settings,
            ),
            "updates": lambda: UpdatesPage(
                on_check_apps=self.check_app_updates_async,
                on_update_all_apps=self.update_all_apps,
                on_update_single_app=self.update_single_app,
                on_check_system=self.check_system_updates_async,
                on_update_system=self.start_system_update,
                on_cancel_system=self.cancel_system_update,
                on_cancel_apps=self.cancel_app_updates,
                on_reboot_now=self.prompt_reboot,
                on_cleanup_flatpak=self._cleanup_unused_flatpaks,
                has_active_app_updates=self._has_active_app_updates,
            ),
            "drivers": lambda: DriversPage(
                drivers_backend=self.drivers,
                queue_mgr=self.queue_mgr,
                on_reboot_prompt=self.prompt_reboot,
                on_toast=self._show_toast,
                auto_scan=False,
                executor=self._executor,
            ),
        }

        browse_toolbar.set_content(self._page_stack)
        self._browse_nav_page = Adw.NavigationPage(title=t("app_title"), child=browse_toolbar)
        self._nav_view.push(self._browse_nav_page)

        self._details_page = DetailsPage(
            on_install=self.install_app,
            on_update=self.update_single_app,
            on_uninstall=self.prompt_uninstall_app,
            on_launch=self.launch_app,
            on_open_settings=self.open_app_settings,
            on_cancel_task=self.queue_mgr.cancel_task,
        )

    def _build_filter_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        lbl = Gtk.Label(label=t("filter_source_title"), xalign=0)
        lbl.add_css_class("heading")
        box.append(lbl)

        first_chk: Optional[Gtk.CheckButton] = None
        for src_id, i18n_key in (
            ("all", "filter_all"),
            ("flatpak", "filter_flathub"),
            ("github", "filter_github"),
            ("distrobox", "filter_distrobox"),
            ("system", "filter_sadeem"),
        ):
            chk = Gtk.CheckButton(label=t(i18n_key))
            if first_chk is None:
                first_chk = chk
            else:
                chk.set_group(first_chk)
            if src_id == self._source_filter:
                chk.set_active(True)
            chk.connect("toggled", self._on_source_filter_toggled, src_id)
            box.append(chk)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_top(4)
        sep.set_margin_bottom(4)
        box.append(sep)

        ver_chk = Gtk.CheckButton(label=t("filter_verified_only"))
        ver_chk.set_active(self._verified_only)
        ver_chk.connect("toggled", self._on_verified_toggled)
        box.append(ver_chk)

        pop.set_child(box)
        return pop

    def _on_source_filter_toggled(self, chk: Gtk.CheckButton, src_id: str) -> None:
        if chk.get_active():
            self._source_filter = src_id
            self._apply_search_or_refresh()

    def _on_verified_toggled(self, chk: Gtk.CheckButton) -> None:
        self._verified_only = chk.get_active()
        self._apply_search_or_refresh()

    def _register_window_actions(self) -> None:
        for name, cb in (
            ("sources", lambda *_a: self._show_sources_dialog()),
            ("cleanup-flatpak", lambda *_a: self._cleanup_unused_flatpaks()),
            ("refresh-catalog", lambda *_a: self._refresh_catalog_action()),
            ("about", lambda *_a: self._show_about_dialog()),
            ("focus-search", lambda *_a: self._focus_search()),
        ):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", cb)
            self.add_action(act)

    def _setup_shortcuts(self) -> None:
        ctrl = Gtk.ShortcutController()
        ctrl.set_scope(Gtk.ShortcutScope.MANAGED)
        trig = Gtk.ShortcutTrigger.parse_string("<Control>k")
        act = Gtk.CallbackAction.new(lambda *_a: (self._focus_search(), True)[1])
        ctrl.add_shortcut(Gtk.Shortcut.new(trig, act))
        for accel in ("<Control>q", "<Control>w"):
            ctrl.add_shortcut(
                Gtk.Shortcut.new(
                    Gtk.ShortcutTrigger.parse_string(accel),
                    Gtk.CallbackAction.new(lambda *_a: (self.close(), True)[1]),
                )
            )
        self.add_controller(ctrl)

    def _focus_search(self) -> None:
        if self._nav_view.get_visible_page() != self._browse_nav_page:
            self._nav_view.pop_to_page(self._browse_nav_page)
        self._page_stack.set_visible_child_name("explore")
        self._sidebar_list.select_row(self._nav_rows["explore"])
        self._search_entry.grab_focus()

    def _ensure_page(self, nav_id: str) -> Gtk.Widget:
        """Lazily build secondary pages only on first access (0ms startup & instant switching)."""
        norm = str(nav_id or "explore").strip().lower()
        if norm not in self._page_factories:
            norm = "explore"
        if norm in self._built_pages:
            return self._built_pages[norm]
        widget = self._page_factories[norm]()
        self._built_pages[norm] = widget
        self._page_stack.add_named(widget, norm)
        return widget

    def set_active_tab(self, tab_name: str) -> None:
        """Select a main navigation tab cleanly."""
        norm = str(tab_name or "").strip().lower()
        if norm not in self._nav_rows:
            norm = "explore"
        if self._nav_view.get_visible_page() != self._browse_nav_page:
            self._nav_view.pop_to_page(self._browse_nav_page)
        row = self._nav_rows[norm]
        if self._sidebar_list.get_selected_row() is not row:
            self._sidebar_list.select_row(row)
        else:
            self._activate_nav(norm)

    def _should_auto_check_updates(self, now: Optional[float] = None) -> bool:
        """Return True on first visit (including <5m uptime) or after 300s since last successful check."""
        cur = time.monotonic() if now is None else now
        return self._last_updates_auto_check is None or (cur - self._last_updates_auto_check) > 300.0

    def _activate_nav(self, nav_id: str) -> None:
        self._active_nav = nav_id
        self._ensure_page(nav_id)
        if self._nav_view.get_visible_page() != self._browse_nav_page:
            self._nav_view.pop_to_page(self._browse_nav_page)
        self._page_stack.set_visible_child_name(nav_id)
        if nav_id != "explore":
            self._explore_page.stop_carousel_timer()
        if nav_id == "updates":
            if self._should_auto_check_updates():
                self.check_app_updates_async()
                self.check_system_updates_async()
        elif nav_id == "installed":
            if self._tab_dirty.get("installed", True):
                self._tab_dirty["installed"] = False
                # Populate immediately from already-fetched memory state (0ms, no blank flash)
                self._installed_page.populate(self._build_installed_merged_list())
                if not self._installed_flatpaks and not self._installed_github:
                    self._refresh_installed_async()
        elif nav_id == "sadeem":
            if self._tab_dirty.get("sadeem", True):
                self._tab_dirty["sadeem"] = False
                self._refresh_sadeem_async()
        elif nav_id == "external":
            if self._tab_dirty.get("external", True):
                self._tab_dirty["external"] = False
                self._refresh_external_async()
        elif nav_id == "categories":
            if self._tab_dirty.get("categories", True):
                self._tab_dirty["categories"] = False
                self._refresh_categories_async()
        elif nav_id == "drivers" and not self._drivers_scanned:
            self._drivers_scanned = True
            self._drivers_page.scan_async()

    def _on_nav_selected(self, _lb: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]) -> None:
        if row is None:
            return
        nav_id = getattr(row, "_nav_id", "explore")
        self._activate_nav(nav_id)

    def _jump_to_category(self, category: str) -> None:
        self._sidebar_list.select_row(self._nav_rows["categories"])
        self._categories_page.set_category(category)

    def _sync_category_async(self, category: str) -> None:
        def _worker() -> None:
            self.flatpak.sync_category_from_api(category, limit=30)
            self._refresh_categories_async()

        self._submit_bg(_worker)

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
        self._search_timer_id = GLib.timeout_add(180, self._perform_search_timeout)

    def _perform_search_timeout(self) -> bool:
        self._search_timer_id = None
        self._apply_search_or_refresh()
        return False

    def _apply_search_or_refresh(self) -> None:
        q = (self._search_entry.get_text() or "").strip()
        if not q:
            self._refresh_all_views()
            return

        if self._nav_view.get_visible_page() != self._browse_nav_page:
            self._nav_view.pop_to_page(self._browse_nav_page)
        self._page_stack.set_visible_child_name("explore")
        self._sidebar_list.select_row(self._nav_rows["explore"])

        src_filter = self._source_filter
        ver_only = self._verified_only

        def _search_worker(query_str: str = q) -> None:
            local_hits = self.db.search_apps(
                query_str,
                backend=src_filter,
                verified_only=ver_only,
                limit=60,
            )
            inst_ids = self._all_installed_ids()
            upd_ids = self._all_update_ids()

            def _apply_local() -> bool:
                if (self._search_entry.get_text() or "").strip() == query_str and not self._closing:
                    self._explore_page.show_search_results(
                        query_str,
                        local_hits,
                        inst_ids,
                        upd_ids,
                    )
                return False

            GLib.idle_add(_apply_local)

            if src_filter in ("all", "flatpak") and len(query_str) >= 2:
                remote = self.flatpak.search_remote(query_str, limit=20)
                if not remote or self._closing:
                    return
                db_hits = self.db.search_apps(
                    query_str,
                    backend=src_filter,
                    verified_only=ver_only,
                    limit=60,
                )
                merged = self._merge_remote_search_results(
                    db_hits,
                    remote,
                    verified_only=ver_only,
                    limit=60,
                )
                inst_ids_after = self._all_installed_ids()
                upd_ids_after = self._all_update_ids()

                def _update_ui() -> bool:
                    if (self._search_entry.get_text() or "").strip() == query_str and not self._closing:
                        self._explore_page.show_search_results(
                            query_str,
                            merged,
                            inst_ids_after,
                            upd_ids_after,
                        )
                    return False

                GLib.idle_add(_update_ui)

        self._submit_bg(_search_worker)

    def _merge_remote_search_results(
        self,
        local_hits: list[dict[str, Any]],
        remote_hits: list[dict[str, Any]],
        *,
        verified_only: bool = False,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        """Merge local FTS5 results with remote Flathub /search hits without dropping semantic matches."""
        merged = list(local_hits)
        seen_ids = {str(a.get("id", "")) for a in merged if a.get("id")}
        for r in remote_hits:
            rid = str(r.get("id") or "")
            if not rid or rid in seen_ids:
                continue
            if verified_only and not r.get("verified"):
                continue
            doc = self.db.get_app(rid) or r
            if verified_only and not doc.get("verified"):
                continue
            merged.append(doc)
            seen_ids.add(rid)
        return merged[:limit]

    @staticmethod
    def _is_system_app_present(app: dict[str, Any]) -> bool:
        """Check whether a system-bundled component is actually present on disk."""
        check_paths = app.get("check_paths") or []
        if check_paths:
            return any(os.path.exists(str(p)) for p in check_paths)
        exe = str(app.get("exec") or "").strip()
        if exe:
            return os.path.exists(exe) or bool(shutil.which(os.path.basename(exe)))
        return True

    def _all_installed_ids(self) -> set[str]:
        ids = (
            set(self._installed_flatpaks.keys())
            | set(self._installed_github.keys())
            | set(self._installed_distrobox.keys())
        )
        for app in self.catalog_items:
            if app.get("backend") == "system" and self._is_system_app_present(app):
                ids.add(str(app["id"]))
            elif app.get("backend") == "github" and self.github.is_installed(app):
                ids.add(str(app["id"]))
        return ids

    def _all_update_ids(self) -> set[str]:
        return {str(u.get("id")) for u in self._app_updates if u.get("id")}

    def _bootstrap_async(self) -> None:
        def _worker() -> None:
            try:
                if self._closing:
                    return
                # Immediately detect installed Flatpak/GitHub/Distrobox apps so Sadeem Picks
                # filters already-installed apps right away without waiting on Flathub API sync.
                self._installed_flatpaks = self.flatpak.list_installed()
                self._installed_github = self.github.list_installed()
                self._installed_distrobox = self.distrobox.list_installed()
                try:
                    self.github.sync_installed_desktop_entries(self.catalog_items)
                except Exception:
                    pass
                if not self._closing:
                    GLib.idle_add(self._refresh_all_views)

                for item in self.catalog_items:
                    if item.get("backend") != "flatpak" and item.get("icon_url"):
                        fetch_image_async(
                            str(item["icon_url"]),
                            lambda _p: None,
                            cache_dir=ICON_CACHE_DIR,
                        )
                n_idx = self.flatpak.index_local_appstream(force=False)
                if n_idx == 0 and self.flatpak.db.count_apps() <= 35:
                    self.flatpak.bootstrap_appstream_if_missing(
                        on_done=lambda _c: (
                            GLib.idle_add(self._refresh_all_views) if not self._closing else None
                        )
                    )
                if self._closing:
                    return
                n_pop = self.flatpak.sync_popular_from_api(limit=200)
                if self._closing:
                    return
                if (n_idx or 0) > 0 or (n_pop or 0) > 0:
                    GLib.idle_add(self._refresh_all_views)
            except Exception:
                pass

        self._submit_bg(_worker)

    def _refresh_installed_async(self) -> None:
        def _worker() -> None:
            self._installed_flatpaks = self.flatpak.list_installed()
            self._installed_github = self.github.list_installed()
            self._installed_distrobox = self.distrobox.list_installed()
            if not self._closing:
                self._refresh_views_async()

        self._submit_bg(_worker)

    def _refresh_sadeem_async(self) -> None:
        def _worker() -> None:
            apps = self.db.list_apps(backend="system", limit=40)
            if not self._closing:
                GLib.idle_add(lambda a=apps: (self._sadeem_page.populate(a), False)[1] if "sadeem" in self._built_pages else False)

        self._submit_bg(_worker)

    def _list_external_apps(self) -> list[dict[str, Any]]:
        gh_apps = self.db.list_apps(backend="github", limit=120)
        dbox_apps = self.db.list_apps(backend="distrobox", limit=60)
        combined = gh_apps + dbox_apps
        combined.sort(key=lambda a: (int(a.get("popularity_rank") or 0), str(a.get("name") or "")), reverse=True)
        return combined

    def _refresh_external_async(self) -> None:
        def _worker() -> None:
            apps = self._list_external_apps()
            inst_ids = self._all_installed_ids()
            upd_ids = self._all_update_ids()
            if not self._closing:
                GLib.idle_add(
                    lambda a=apps, i=inst_ids, u=upd_ids: (
                        self._external_page.populate(a, i, u),
                        False,
                    )[1]
                    if "external" in self._built_pages
                    else False
                )

        self._submit_bg(_worker)

    def _refresh_categories_async(self) -> None:
        if "categories" not in self._built_pages:
            return
        selected_cat = self._categories_page.selected_category
        src_filter = self._source_filter
        ver_only = self._verified_only

        def _worker() -> None:
            apps = self.db.list_apps(
                backend=src_filter,
                category=selected_cat,
                verified_only=ver_only,
                limit=120,
            )
            inst_ids = self._all_installed_ids()
            upd_ids = self._all_update_ids()
            if not self._closing:
                GLib.idle_add(
                    lambda a=apps, i=inst_ids, u=upd_ids: (
                        self._categories_page.populate(a, i, u),
                        False,
                    )[1]
                    if "categories" in self._built_pages
                    else False
                )

        self._submit_bg(_worker)

    def _build_installed_merged_list(self) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()

        for aid, inst in self._installed_github.items():
            base = _merge_installed_app(self.db.get_app(aid) or {}, inst)
            base["scope"] = "user"
            merged.append(base)
            seen.add(aid)

        for aid, inst in self._installed_distrobox.items():
            if aid in seen:
                continue
            base = _merge_installed_app(self.db.get_app(aid) or {}, inst)
            base["scope"] = "container"
            merged.append(base)
            seen.add(aid)

        for app in self.catalog_items:
            aid = str(app.get("id", ""))
            if app.get("backend") == "github" and aid not in seen and self.github.is_installed(app):
                copy_app = dict(app)
                copy_app["scope"] = "system_bundled"
                merged.append(copy_app)
                seen.add(aid)

        for aid, inst in self._installed_flatpaks.items():
            if aid in seen:
                continue
            base = _merge_installed_app(self.db.get_app(aid) or {}, inst)
            merged.append(base)
            seen.add(aid)

        for app in self.catalog_items:
            if app.get("backend") == "system" and str(app["id"]) not in seen and self._is_system_app_present(app):
                merged.append(dict(app))
                seen.add(str(app["id"]))

        return merged

    def _refresh_views_async(self) -> None:
        src_filter = self._source_filter
        ver_only = self._verified_only
        built = set(self._built_pages.keys())

        def _worker() -> None:
            inst_ids = self._all_installed_ids()
            upd_ids = self._all_update_ids()

            slide_ids = self.catalog.get("carousel_featured_ids") or [
                "com.obsproject.Studio",
                "org.blender.Blender",
                "org.kde.krita",
                "org.localsend.localsend_app",
                "md.obsidian.Obsidian",
                "davinci-resolve",
            ]
            slides = [d for sid in slide_ids if (d := self.db.get_app(str(sid)))]
            picks = self.db.list_apps(
                backend=src_filter,
                verified_only=ver_only,
                sadeem_pick_only=True,
                limit=20,
            )
            popular = self.db.list_apps(
                backend=src_filter,
                verified_only=ver_only,
                popular_only=True,
                limit=24,
            )
            if not popular:
                popular = self.db.list_apps(
                    backend="flatpak" if src_filter == "all" else src_filter,
                    verified_only=ver_only,
                    limit=24,
                )

            sadeem_apps = self.db.list_apps(backend="system", limit=40) if "sadeem" in built else []
            external_apps = self._list_external_apps() if "external" in built else []
            installed_merged = self._build_installed_merged_list() if "installed" in built else []

            def _apply() -> bool:
                if self._closing:
                    return False
                if not (self._search_entry.get_text() or "").strip():
                    self._explore_page.populate_home(
                        featured_slides=slides,
                        picks=picks,
                        popular=popular,
                        installed_ids=inst_ids,
                        update_ids=upd_ids,
                    )
                if "sadeem" in self._built_pages and sadeem_apps:
                    self._sadeem_page.populate(sadeem_apps)
                if "external" in self._built_pages and external_apps:
                    self._external_page.populate(external_apps, inst_ids, upd_ids)
                if "categories" in self._built_pages:
                    self._refresh_categories_async()
                if "installed" in self._built_pages and installed_merged:
                    self._installed_page.populate(installed_merged)
                if self._current_detail_app is not None and self._nav_view.get_visible_page() == self._details_page:
                    aid = str(self._current_detail_app.get("id", ""))
                    fresh = self.db.get_app(aid) or self._current_detail_app
                    self._populate_details_state(fresh)
                return False

            GLib.idle_add(_apply)

        self._submit_bg(_worker)

    def _refresh_all_views(self) -> None:
        self._refresh_views_async()

    def _refresh_categories_page(self) -> None:
        self._refresh_categories_async()

    def _refresh_installed_page(self) -> None:
        if "installed" not in self._built_pages:
            return
        self._submit_bg(
            lambda: (
                m := self._build_installed_merged_list(),
                GLib.idle_add(
                    lambda data=m: (self._installed_page.populate(data), False)[1]
                    if "installed" in self._built_pages
                    else False
                ),
            )
        )

    def _with_catalog_defaults(self, app: dict[str, Any]) -> dict[str, Any]:
        """Merge authoritative catalog.json fields under a DB record so install/release metadata is never lost."""
        aid = str(app.get("id", ""))
        cat_base = self._catalog_by_id.get(aid)
        if not cat_base:
            return dict(app)
        merged = dict(cat_base)
        for k, v in app.items():
            if k == "metadata" and isinstance(v, dict):
                comb_meta = dict(cat_base.get("metadata") or {})
                comb_meta.update({mk: mv for mk, mv in v.items() if mv not in (None, "")})
                merged["metadata"] = comb_meta
            elif v not in (None, ""):
                merged[k] = v
        return merged

    def _latest_task_for_app(self, aid: str) -> Optional[QueueTask]:
        latest: Optional[QueueTask] = None
        for tk in self.queue_mgr.list_tasks():
            if tk.app_id == aid and tk.status in ("queued", "running", "retrying", "failed"):
                latest = tk
        return latest

    def _populate_details_state(self, app: dict[str, Any], initial_tab: str = "overview") -> None:
        aid = str(app.get("id", ""))
        enriched = self._with_catalog_defaults(app)
        if aid in self._installed_flatpaks:
            enriched = _merge_installed_app(enriched, self._installed_flatpaks[aid])
        elif aid in self._installed_github:
            enriched = _merge_installed_app(enriched, self._installed_github[aid])
        elif aid in self._installed_distrobox:
            enriched = _merge_installed_app(enriched, self._installed_distrobox[aid])
        elif enriched.get("backend") == "github":
            enriched["scope"] = self.github.get_install_scope(enriched)

        inst_ids = self._all_installed_ids()
        upd_ids = self._all_update_ids()
        self._details_page.show_app(
            enriched,
            is_installed=(aid in inst_ids),
            has_update=(aid in upd_ids),
            is_busy=self.queue_mgr.has_active_app(aid),
            initial_tab=initial_tab,
            active_task=self._latest_task_for_app(aid),
        )

    def open_app_details(self, app: dict[str, Any], initial_tab: str = "overview") -> None:
        self._current_detail_app = app
        self._populate_details_state(app, initial_tab=initial_tab)
        if self._nav_view.get_visible_page() != self._details_page:
            self._nav_view.push(self._details_page)

        aid = str(app.get("id", ""))
        backend = str(app.get("backend") or "flatpak")

        def _enrich_worker() -> None:
            updated = None
            if backend == "flatpak":
                updated = self.flatpak.fetch_app_details(aid)
            elif backend == "github":
                rel = self.github.resolve_latest_release(app)
                if rel and rel.get("version"):
                    doc = dict(app)
                    doc["version"] = rel["version"]
                    if rel.get("size"):
                        doc["download_size"] = int(rel["size"])
                    if rel.get("notes"):
                        doc["releases"] = [
                            {
                                "version": rel["version"],
                                "date": rel.get("published_at", ""),
                                "notes": rel["notes"],
                            }
                        ]
                    self.db.upsert_apps([doc])
                    updated = self.db.get_app(aid)

            if updated:
                def _apply() -> bool:
                    if (
                        self._current_detail_app
                        and str(self._current_detail_app.get("id")) == aid
                        and self._nav_view.get_visible_page() == self._details_page
                    ):
                        self._current_detail_app = updated
                        self._populate_details_state(updated, initial_tab=initial_tab)
                    return False

                GLib.idle_add(_apply)

        if backend in ("flatpak", "github"):
            threading.Thread(target=_enrich_worker, daemon=True).start()

    def _open_davinci_guided_dialog(self, app: dict[str, Any]) -> None:
        """2-step guided DaVinci Resolve installer (Blackmagic page + local .zip selection)."""
        meta = app.get("metadata") or {}
        dl_url = str(meta.get("download_page_url") or "https://www.blackmagicdesign.com/products/davinciresolve")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(16)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)

        intro = Gtk.Label(label=t("davinci_guided_desc"), xalign=0)
        intro.set_wrap(True)
        intro.add_css_class("dim-label")
        box.append(intro)

        grp = Adw.PreferencesGroup()

        detected_row = Adw.ActionRow(title=t("davinci_detected_title"))
        detected_row.set_use_markup(False)
        install_now_btn = Gtk.Button(label=t("davinci_install_now"))
        install_now_btn.add_css_class("sadeem-install-btn")
        install_now_btn.set_valign(Gtk.Align.CENTER)
        detected_row.add_suffix(install_now_btn)
        detected_state: dict[str, Optional[str]] = {"path": None}
        grp.add(detected_row)

        step1_row = Adw.ActionRow(
            title=t("davinci_step1_title"),
            subtitle=t("davinci_step1_desc"),
        )
        step1_row.set_use_markup(False)
        open_dl_btn = Gtk.Button(label=t("davinci_open_download"))
        open_dl_btn.add_css_class("pill")
        open_dl_btn.set_valign(Gtk.Align.CENTER)
        open_dl_btn.connect("clicked", lambda _b: Gio.AppInfo.launch_default_for_uri(dl_url, None))
        step1_row.add_suffix(open_dl_btn)
        grp.add(step1_row)

        step2_row = Adw.ActionRow(
            title=t("davinci_step2_title"),
            subtitle=t("davinci_step2_desc"),
        )
        step2_row.set_use_markup(False)
        step2_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        step2_actions.set_valign(Gtk.Align.CENTER)
        rescan_btn = Gtk.Button(label=t("davinci_rescan"))
        rescan_btn.add_css_class("pill")
        choose_btn = Gtk.Button(label=t("davinci_choose_zip"))
        choose_btn.add_css_class("sadeem-install-btn")
        step2_actions.append(rescan_btn)
        step2_actions.append(choose_btn)
        step2_row.add_suffix(step2_actions)
        grp.add(step2_row)

        def _refresh_detected(*_args: Any) -> None:
            found = find_downloaded_davinci_zip()
            detected_state["path"] = found
            if found:
                detected_row.set_subtitle(os.path.basename(found))
                detected_row.set_visible(True)
            else:
                detected_row.set_visible(False)

        _refresh_detected()
        rescan_btn.connect("clicked", _refresh_detected)

        box.append(grp)

        if hasattr(Adw, "Dialog"):
            dlg: Any = Adw.Dialog()
            dlg.set_title(t("davinci_guided_title"))
            dlg.set_content_width(540)
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(Adw.HeaderBar())
            toolbar.set_content(box)
            dlg.set_child(toolbar)
            close_fn = dlg.close
        else:
            dlg = Adw.Window(
                transient_for=self,
                modal=True,
                title=t("davinci_guided_title"),
                default_width=540,
            )
            dlg.set_content(box)
            close_fn = dlg.close

        def _on_zip_picked(zip_path: str) -> None:
            close_fn()
            name = localize_field(app, "name") or "DaVinci Resolve"

            def _done(task: QueueTask) -> None:
                self._refresh_installed_async()
                if task.status == "done":
                    self._show_toast(t("toast_installed", name=name))

            self.queue_mgr.enqueue(
                app_id=str(app["id"]),
                title=f"{t('btn_install')}: {name}",
                action="install",
                backend="distrobox",
                runner=lambda ctx, zp=zip_path: self.distrobox.install_davinci_resolve(app, zp, ctx),
                on_done=_done,
            )
            self._queue_btn.popup()

        def _choose_clicked(_btn: Gtk.Button) -> None:
            file_dlg = Gtk.FileDialog()
            file_dlg.set_title(t("davinci_choose_zip"))
            flt = Gtk.FileFilter()
            flt.set_name(t("davinci_zip_filter"))
            flt.add_pattern("*.zip")
            flt_store = Gio.ListStore.new(Gtk.FileFilter)
            flt_store.append(flt)
            file_dlg.set_filters(flt_store)

            def _cb(dialog_obj: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
                try:
                    gfile = dialog_obj.open_finish(res)
                    if gfile and gfile.get_path():
                        _on_zip_picked(gfile.get_path())
                except Exception:
                    pass

            file_dlg.open(self, None, _cb)

        choose_btn.connect("clicked", _choose_clicked)
        install_now_btn.connect(
            "clicked",
            lambda _b: _on_zip_picked(detected_state["path"]) if detected_state["path"] else None,
        )

        if hasattr(Adw, "Dialog"):
            dlg.present(self)
        else:
            dlg.present()

    def install_app(self, app: dict[str, Any]) -> None:
        app = self._with_catalog_defaults(app)
        aid = str(app.get("id", ""))
        name = localize_field(app, "name") or aid
        backend = str(app.get("backend") or "flatpak")
        meta = app.get("metadata") or {}

        if backend == "distrobox" and meta.get("guided_installer"):
            self._open_davinci_guided_dialog(app)
            return

        def _runner(ctx: Any) -> dict[str, Any]:
            if backend == "github":
                return self.github.install_or_update(app, ctx)
            if backend == "distrobox":
                return self.distrobox.install_rpm_deb_recipe(app, ctx)
            return self.flatpak.install_app(aid, ctx)

        def _done(task: QueueTask) -> None:
            self._refresh_installed_async()
            if task.status == "done":
                self._show_toast(t("toast_installed", name=name))
            elif task.status == "failed":
                err = str(task.error or "Unknown error")
                self._show_toast(t("toast_install_failed", name=name, error=err))

        task = self.queue_mgr.enqueue(
            app_id=aid,
            title=f"{t('btn_install')}: {name}",
            action="install",
            backend=backend,
            runner=_runner,
            on_done=_done,
        )
        if (
            self._current_detail_app
            and str(self._current_detail_app.get("id")) == aid
            and self._nav_view.get_visible_page() == self._details_page
        ):
            self._populate_details_state(app)
            self._details_page.sync_task_progress(task)
        self._refresh_all_views()

    def update_single_app(self, app_or_upd: dict[str, Any]) -> None:
        aid = str(app_or_upd.get("id", ""))
        app = self._with_catalog_defaults(self.db.get_app(aid) or app_or_upd)
        name = localize_field(app, "name") or aid
        backend = str(app.get("backend") or "flatpak")

        def _runner(ctx: Any) -> dict[str, Any]:
            if backend == "github":
                return self.github.install_or_update(app, ctx)
            if backend == "distrobox":
                return self.distrobox.update_app(app, ctx)
            return self.flatpak.update_app(aid, ctx)

        def _done(task: QueueTask) -> None:
            if task.status == "done":
                self._refresh_installed_async()
                self.check_app_updates_async()
                self._show_toast(t("toast_updated", name=name))
            elif task.status == "failed":
                err = str(task.error or "Unknown error")
                self._show_toast(t("toast_install_failed", name=name, error=err))

        task = self.queue_mgr.enqueue(
            app_id=aid,
            title=f"{t('btn_update')}: {name}",
            action="update",
            backend=backend,
            runner=_runner,
            on_done=_done,
        )
        if (
            self._current_detail_app
            and str(self._current_detail_app.get("id")) == aid
            and self._nav_view.get_visible_page() == self._details_page
        ):
            self._populate_details_state(app)
            self._details_page.sync_task_progress(task)

    def update_all_apps(self) -> None:
        fp_updates = [u for u in self._app_updates if u.get("backend") == "flatpak"]
        other_updates = [u for u in self._app_updates if u.get("backend") != "flatpak"]

        if fp_updates:
            self.queue_mgr.enqueue(
                app_id="flatpak-all",
                title=t("updates_apps_title"),
                action="update",
                backend="flatpak",
                runner=lambda ctx: self.flatpak.update_app(None, ctx),
                on_done=lambda tk: (
                    (self._refresh_installed_async(), self.check_app_updates_async())
                    if tk.status == "done"
                    else None
                ),
            )
        for u in other_updates:
            self.update_single_app(u)

    def prompt_uninstall_app(self, app: dict[str, Any]) -> None:
        def _on_confirm(delete_data: bool) -> None:
            aid = str(app.get("id", ""))
            name = localize_field(app, "name") or aid
            backend = str(app.get("backend") or "flatpak")

            def _runner(ctx: Any) -> dict[str, Any]:
                if backend == "github":
                    return self.github.uninstall(aid, delete_data=delete_data, task_ctx=ctx)
                if backend == "distrobox":
                    return self.distrobox.uninstall(aid, delete_data=delete_data, task_ctx=ctx)
                return self.flatpak.uninstall_app(aid, delete_data=delete_data, task_ctx=ctx)

            def _done(task: QueueTask) -> None:
                self._refresh_installed_async()
                if task.status == "done":
                    self._show_toast(t("toast_uninstalled", name=name))

            self.queue_mgr.enqueue(
                app_id=aid,
                title=f"{t('btn_uninstall')}: {name}",
                action="uninstall",
                backend=backend,
                runner=_runner,
                on_done=_done,
            )

        show_uninstall_dialog(self, app, _on_confirm)

    def open_app_settings(self, app: dict[str, Any]) -> None:
        meta = app.get("metadata") or {}
        cmd = app.get("settings_cmd") or meta.get("settings_cmd")
        if isinstance(cmd, list) and cmd:
            try:
                subprocess.Popen(
                    [str(x) for x in cmd],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except Exception:
                pass
        self._show_toast(t("toast_launch_failed", name=localize_field(app, "name") or str(app.get("id", ""))))

    def launch_app(self, app: dict[str, Any]) -> None:
        aid = str(app.get("id", ""))
        name = localize_field(app, "name") or aid
        backend = str(app.get("backend") or "flatpak")
        ok = False
        if backend == "flatpak":
            ok = self.flatpak.launch_app(aid)
        elif backend == "github":
            ok = self.github.launch_app(app)
        elif backend == "distrobox":
            ok = self.distrobox.launch_app(app)
        elif backend == "system":
            exe = str(app.get("exec") or "")
            if exe and os.path.isfile(exe):
                try:
                    subprocess.Popen(
                        [exe],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    ok = True
                except Exception:
                    ok = False
        if not ok:
            self._show_toast(t("toast_launch_failed", name=name))

    def _has_active_app_updates(self) -> bool:
        return any(
            tk.action == "update" and tk.status in ("queued", "running", "retrying")
            for tk in self.queue_mgr.list_tasks()
        )

    def check_app_updates_async(self) -> None:
        if self._checking_apps:
            self._recheck_apps_pending = True
            return
        self._checking_apps = True
        self._recheck_apps_pending = False
        if "updates" in self._built_pages:
            self._updates_page.set_app_checking(True)

        def _worker() -> None:
            apps_active = False
            fp_err = ""
            should_recheck = False
            fp_upds: list[dict[str, Any]] = []
            gh_upds: list[dict[str, Any]] = []
            dbox_upds: list[dict[str, Any]] = []
            try:
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=3) as pool:
                    fut_fp = pool.submit(self.flatpak.list_updates)
                    fut_gh = pool.submit(self.github.check_updates, self.catalog_items, force_refresh=True)
                    fut_db = pool.submit(self.distrobox.check_updates, self.catalog_items)
                    try:
                        fp_upds = fut_fp.result() or []
                    except Exception as exc_fp:
                        fp_err = str(exc_fp)
                    else:
                        fp_err = str(getattr(self.flatpak, "last_updates_error", "") or "")
                    try:
                        gh_upds = fut_gh.result() or []
                    except Exception:
                        gh_upds = []
                    try:
                        dbox_upds = fut_db.result() or []
                    except Exception:
                        dbox_upds = []
                self._app_updates = fp_upds + gh_upds + dbox_upds
                apps_active = self._has_active_app_updates()
            except Exception as exc:
                fp_err = str(exc)
                apps_active = self._has_active_app_updates()
            finally:
                self._checking_apps = False
                should_recheck = bool(self._recheck_apps_pending and not self._closing)
                self._recheck_apps_pending = False
            if not self._closing:
                GLib.idle_add(
                    lambda: (
                        (
                            self._updates_page.set_app_checking(False),
                            self._updates_page.set_app_updates(
                                self._app_updates,
                                apps_active,
                                check_error=fp_err,
                            ),
                        )
                        if "updates" in self._built_pages
                        else None,
                        False,
                    )[-1]
                )
                self._refresh_views_async()
                if should_recheck:
                    GLib.idle_add(lambda: (self.check_app_updates_async(), False)[1])

        self._submit_bg(_worker)

    def check_system_updates_async(self) -> None:
        if self._checking_sys:
            return
        self._checking_sys = True
        if "updates" in self._built_pages:
            self._updates_page.set_system_checking(True)

        def _worker() -> None:
            active = False
            try:
                status = self.system.check_updates()
                self._sys_status = status
                if status.get("checked") and not status.get("check_error"):
                    self._last_updates_auto_check = time.monotonic()
                active = self.queue_mgr.has_active_app("sadeem-os-image")
            except Exception as exc:
                self._sys_status = {
                    "guard": "ready",
                    "booted": {},
                    "ostree_available": False,
                    "ostree_target_version": "",
                    "changelog": [],
                    "firmware_updates": [],
                    "has_updates": False,
                    "check_error": str(exc),
                    "checked": False,
                }
            finally:
                self._checking_sys = False
            if not self._closing:
                GLib.idle_add(
                    lambda: (
                        (self._updates_page.set_system_checking(False), self._updates_page.set_system_status(self._sys_status, active))
                        if "updates" in self._built_pages
                        else None,
                        False,
                    )[-1]
                )

        self._submit_bg(_worker)

    def start_system_update(self) -> None:
        def _done(task: QueueTask) -> None:
            if task.status == "done":
                self.check_system_updates_async()
                if task.reboot_required:
                    self.prompt_reboot()

        task = self.queue_mgr.enqueue(
            app_id="sadeem-os-image",
            title=t("updates_sys_title"),
            action="sys_update",
            backend="system",
            runner=self.system.run_system_upgrade,
            on_done=_done,
        )
        self._updates_page.sync_task_progress(task)

    def cancel_app_updates(self) -> None:
        for task in self.queue_mgr.list_tasks():
            if task.action == "update" and task.status in ("queued", "running", "retrying"):
                self.queue_mgr.cancel_task(task.task_id)

    def cancel_system_update(self) -> None:
        for task in self.queue_mgr.list_tasks():
            if task.app_id == "sadeem-os-image" and task.status in ("queued", "running", "retrying"):
                self.queue_mgr.cancel_task(task.task_id)
        threading.Thread(target=self.system.cancel_upgrade, daemon=True).start()

    def prompt_reboot(self) -> None:
        heading = t("updates_reboot_title")
        body = t("updates_reboot_body")
        if hasattr(Adw, "AlertDialog"):
            dlg = Adw.AlertDialog.new(heading, body)
            dlg.add_response("cancel", t("btn_cancel"))
            dlg.add_response("reboot", t("updates_reboot_btn"))
            dlg.set_response_appearance("reboot", Adw.ResponseAppearance.SUGGESTED)
            dlg.connect("response", lambda _d, r: self.system.trigger_reboot() if r == "reboot" else None)
            dlg.present(self)
        else:
            dlg = Adw.MessageDialog(transient_for=self, modal=True, heading=heading, body=body)
            dlg.add_response("cancel", t("btn_cancel"))
            dlg.add_response("reboot", t("updates_reboot_btn"))
            dlg.connect("response", lambda _d, r: self.system.trigger_reboot() if r == "reboot" else None)
            dlg.present()

    def _cleanup_unused_flatpaks(self) -> None:
        self._show_toast(t("toast_cleanup_started"))
        self.queue_mgr.enqueue(
            app_id="flatpak-unused",
            title=t("menu_cleanup"),
            action="cleanup",
            backend="flatpak",
            runner=self.flatpak.cleanup_unused,
        )

    def _refresh_catalog_action(self) -> None:
        def _worker() -> None:
            self.flatpak.index_local_appstream(force=True)
            self.flatpak.sync_popular_from_api(limit=200)
            self._installed_flatpaks = self.flatpak.list_installed()
            self._installed_github = self.github.list_installed()
            self._installed_distrobox = self.distrobox.list_installed()
            self._refresh_views_async()
            GLib.idle_add(lambda: (self._show_toast(t("toast_cache_refreshed")), False)[1])

        self._submit_bg(_worker)

    def _show_sources_dialog(self) -> None:
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()
        grp = Adw.PreferencesGroup(title=t("sources_dialog_title"))
        for title_k, desc_k, icon_name in (
            ("sources_flathub_title", "sources_flathub_desc", "network-server-symbolic"),
            ("sources_github_title", "sources_github_desc", "applications-internet-symbolic"),
            ("sources_system_title", "sources_system_desc", "emblem-system-symbolic"),
        ):
            r = Adw.ActionRow(title=t(title_k), subtitle=t(desc_k))
            r.set_use_markup(False)
            r.add_prefix(Gtk.Image.new_from_icon_name(safe_icon_name([icon_name])))
            r.add_suffix(Gtk.Image.new_from_icon_name(safe_icon_name(["emblem-ok-symbolic"])))
            grp.add(r)
        page.add(grp)
        toolbar.set_content(page)

        if hasattr(Adw, "Dialog"):
            dlg = Adw.Dialog()
            dlg.set_title(t("sources_dialog_title"))
            dlg.set_content_width(480)
            dlg.set_content_height(360)
            dlg.set_child(toolbar)
            dlg.present(self)
        else:
            win = Adw.Window(
                transient_for=self,
                modal=True,
                title=t("sources_dialog_title"),
                default_width=480,
                default_height=360,
            )
            win.set_content(toolbar)
            win.present()

    def _show_about_dialog(self) -> None:
        if hasattr(Adw, "AboutDialog"):
            dlg = Adw.AboutDialog(
                application_name=t("app_title"),
                application_icon="org.sadeem.Store",
                version=__version__,
                developer_name="Sadeem OS",
                license_type=Gtk.License.GPL_3_0,
                comments=t("about_comments"),
                website="https://github.com/saifdiv432/sadeem-store",
            )
            dlg.present(self)
        else:
            win = Adw.AboutWindow(
                transient_for=self,
                application_name=t("app_title"),
                application_icon="org.sadeem.Store",
                version=__version__,
                developer_name="Sadeem OS",
                license_type=Gtk.License.GPL_3_0,
                comments=t("about_comments"),
                website="https://github.com/saifdiv432/sadeem-store",
            )
            win.present()

    def _on_queue_changed(self, task: Optional[QueueTask]) -> None:
        count = self.queue_mgr.active_count()
        self._queue_badge.set_text(str(count))
        self._queue_badge.set_visible(count > 0)
        if task is not None and "updates" in self._built_pages:
            self._updates_page.sync_task_progress(
                task,
                other_app_updates_active=self._has_active_app_updates(),
            )
        if (
            task is not None
            and self._current_detail_app is not None
            and str(self._current_detail_app.get("id", "")) == task.app_id
            and self._nav_view.get_visible_page() == self._details_page
        ):
            if task.status in ("done", "failed", "cancelled"):
                fresh = self.db.get_app(task.app_id) or self._current_detail_app
                self._populate_details_state(fresh)
            self._details_page.sync_task_progress(task)

    def _show_toast(self, text: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(text))

    def _on_close_request(self, *_args: Any) -> bool:
        if not getattr(self, "_force_closing", False) and self.queue_mgr.active_count() > 0:
            heading = t("close_active_ops_title")
            body = t("close_active_ops_body")
            stay_lbl = t("close_active_ops_stay")
            quit_lbl = t("close_active_ops_quit")
            if hasattr(Adw, "AlertDialog"):
                dlg = Adw.AlertDialog.new(heading, body)
                dlg.add_response("stay", stay_lbl)
                dlg.add_response("quit", quit_lbl)
                dlg.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
                dlg.set_default_response("stay")
                dlg.set_close_response("stay")

                def _on_resp(_d: Any, resp: str) -> None:
                    if resp == "quit":
                        self._force_closing = True
                        self.close()

                dlg.connect("response", _on_resp)
                dlg.present(self)
                return True
        self._closing = True
        self._explore_page.stop_carousel_timer()
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.queue_mgr.shutdown()
        self.db.close()
        return False


def _parse_tab_arg(args: list[str]) -> Optional[str]:
    for i, a in enumerate(args):
        if a.startswith("--tab=") or a.startswith("--page="):
            return a.split("=", 1)[1].strip().lower()
        if a in ("--tab", "--page") and i + 1 < len(args):
            return args[i + 1].strip().lower()
    return None


class SadeemStoreApp(Adw.Application):
    """Adw.Application entry class with CLI --tab= routing."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._pending_tab: Optional[str] = None

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = SadeemStoreWindow(self)
        if self._pending_tab:
            win.set_active_tab(self._pending_tab)
            self._pending_tab = None
        win.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()
        tab = _parse_tab_arg(args)
        if tab:
            self._pending_tab = tab
        self.activate()
        return 0

    def do_shutdown(self) -> None:
        for win in list(self.get_windows()):
            executor = getattr(win, "_executor", None)
            if executor is not None:
                try:
                    executor.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
        Adw.Application.do_shutdown(self)


def main(argv: Optional[list[str]] = None) -> int:
    args = list(argv if argv is not None else sys.argv)
    if "--check-background" in args:
        sb = SystemBackend()
        db = StoreDB()
        try:
            fp = FlatpakBackend(db)
            gh = GitHubBackend(db)
            cat_items = flatten_catalog_apps(load_catalog())
            sb.run_background_update_check(
                flatpak_lister=fp.list_updates,
                extra_app_lister=lambda: gh.check_updates(cat_items),
                check_firmware=True,
            )
        finally:
            db.close()
        return 0
    app = SadeemStoreApp()
    return app.run(args)


if __name__ == "__main__":
    sys.exit(main())
