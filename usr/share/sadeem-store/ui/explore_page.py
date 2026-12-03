# -*- coding: utf-8 -*-
"""Explore page: featured spotlight, Sadeem picks, quick categories, popular Flatpaks, and search mode."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from i18n import localize_field, t
from ui.widgets import build_app_card, build_app_icon, build_source_badge, safe_icon_name

QUICK_CATEGORIES = [
    ("Network", "cat_network", "network-workgroup-symbolic"),
    ("AudioVideo", "cat_audiovideo", "multimedia-player-symbolic"),
    ("Graphics", "cat_graphics", "applications-graphics-symbolic"),
    ("Office", "cat_office", "x-office-document-symbolic"),
    ("Development", "cat_development", "applications-engineering-symbolic"),
    ("Game", "cat_game", "applications-games-symbolic"),
    ("Utility", "cat_utility", "applications-utilities-symbolic"),
    ("System", "cat_system", "emblem-system-symbolic"),
]


class ExplorePage(Gtk.ScrolledWindow):
    """Explore landing page + live search results presentation."""

    def __init__(
        self,
        *,
        on_open_app: Callable[[dict[str, Any]], None],
        on_select_category: Callable[[str], None],
    ) -> None:
        super().__init__()
        self.set_vexpand(True)
        self.on_open_app = on_open_app
        self.on_select_category = on_select_category

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1120)
        clamp.set_tightening_threshold(760)
        self.set_child(clamp)

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self.root.set_margin_top(20)
        self.root.set_margin_bottom(28)
        self.root.set_margin_start(20)
        self.root.set_margin_end(20)
        clamp.set_child(self.root)

        self._stack = Gtk.Stack()
        self.root.append(self._stack)

        # Home mode
        self._home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self._stack.add_named(self._home_box, "home")

        # Search mode
        self._search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self._search_header = Gtk.Label(xalign=0)
        self._search_header.add_css_class("title-2")
        self._search_sub = Gtk.Label(xalign=0)
        self._search_sub.add_css_class("dim-label")
        self._search_box.append(self._search_header)
        self._search_box.append(self._search_sub)

        self._search_flow = Gtk.FlowBox()
        self._search_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._search_flow.set_homogeneous(True)
        self._search_flow.set_min_children_per_line(1)
        self._search_flow.set_max_children_per_line(3)
        self._search_flow.set_row_spacing(12)
        self._search_flow.set_column_spacing(12)
        self._search_box.append(self._search_flow)

        self._search_empty = Adw.StatusPage(
            icon_name=safe_icon_name(["system-search-symbolic", "edit-find-symbolic"]),
            title=t("search_empty_title"),
            description=t("search_empty_desc"),
        )
        self._search_empty.set_visible(False)
        self._search_box.append(self._search_empty)

        self._stack.add_named(self._search_box, "search")
        self._stack.set_visible_child_name("home")

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _clear_flow(self, flow: Gtk.FlowBox) -> None:
        child = flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            flow.remove(child)
            child = nxt

    def _make_grid(self, apps: list[dict[str, Any]], installed_ids: set[str], update_ids: set[str]) -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_min_children_per_line(1)
        flow.set_max_children_per_line(3)
        flow.set_row_spacing(12)
        flow.set_column_spacing(12)
        for app in apps:
            aid = str(app.get("id", ""))
            card = build_app_card(
                app,
                is_installed=(aid in installed_ids),
                has_update=(aid in update_ids),
                on_open=self.on_open_app,
            )
            flow.insert(card, -1)
        return flow

    def populate_home(
        self,
        *,
        featured: dict[str, Any] | None,
        picks: list[dict[str, Any]],
        popular: list[dict[str, Any]],
        installed_ids: set[str],
        update_ids: set[str],
    ) -> None:
        self._stack.set_visible_child_name("home")
        self._clear_box(self._home_box)

        if featured:
            self._home_box.append(self._build_hero(featured))

        # Quick category chips
        cat_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        cat_lbl = Gtk.Label(label=t("explore_quick_cats"), xalign=0)
        cat_lbl.add_css_class("title-3")
        cat_section.append(cat_lbl)

        chips_scroll = Gtk.ScrolledWindow()
        chips_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        chips_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for cat_id, i18n_key, icon_name in QUICK_CATEGORIES:
            btn = Gtk.Button()
            btn.add_css_class("sadeem-chip")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            inner.append(Gtk.Image.new_from_icon_name(safe_icon_name([icon_name])))
            inner.append(Gtk.Label(label=t(i18n_key)))
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, c=cat_id: self.on_select_category(c))
            chips_row.append(btn)
        chips_scroll.set_child(chips_row)
        cat_section.append(chips_scroll)
        self._home_box.append(cat_section)

        # Sadeem Picks
        if picks:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            h = Gtk.Label(label=t("explore_sadeem_picks"), xalign=0)
            h.add_css_class("title-3")
            sub = Gtk.Label(label=t("explore_sadeem_picks_desc"), xalign=0)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            sec.append(h)
            sec.append(sub)
            sec.append(self._make_grid(picks, installed_ids, update_ids))
            self._home_box.append(sec)

        # Popular on Flathub
        if popular:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            h = Gtk.Label(label=t("explore_popular"), xalign=0)
            h.add_css_class("title-3")
            sub = Gtk.Label(label=t("explore_popular_desc"), xalign=0)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            sec.append(h)
            sec.append(sub)
            sec.append(self._make_grid(popular, installed_ids, update_ids))
            self._home_box.append(sec)

    def _build_hero(self, app: dict[str, Any]) -> Gtk.Box:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero.add_css_class("sadeem-hero-card")

        icon = build_app_icon(app, size=76)
        icon.set_valign(Gtk.Align.CENTER)
        hero.append(icon)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        col.set_hexpand(True)

        top_badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        feat_badge = Gtk.Label(label=t("explore_featured_badge"))
        feat_badge.add_css_class("sadeem-hero-badge")
        top_badges.append(feat_badge)
        top_badges.append(build_source_badge(app))
        col.append(top_badges)

        title = Gtk.Label(label=localize_field(app, "name"), xalign=0)
        title.add_css_class("title-1")
        col.append(title)

        summary = Gtk.Label(label=localize_field(app, "summary"), xalign=0)
        summary.set_wrap(True)
        col.append(summary)

        hero.append(col)

        btn = Gtk.Button(label=t("explore_featured_open"))
        btn.add_css_class("sadeem-hero-btn")
        btn.set_valign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda _b, a=app: self.on_open_app(a))
        hero.append(btn)
        return hero

    def show_search_results(
        self,
        query: str,
        apps: list[dict[str, Any]],
        installed_ids: set[str],
        update_ids: set[str],
    ) -> None:
        self._stack.set_visible_child_name("search")
        self._search_header.set_text(f"{t('search_results_title')}: «{query}»")
        self._search_sub.set_text(t("search_results_count", count=len(apps)))
        self._clear_flow(self._search_flow)

        if not apps:
            self._search_flow.set_visible(False)
            self._search_empty.set_visible(True)
            return

        self._search_empty.set_visible(False)
        self._search_flow.set_visible(True)
        for app in apps:
            aid = str(app.get("id", ""))
            self._search_flow.insert(
                build_app_card(
                    app,
                    is_installed=(aid in installed_ids),
                    has_update=(aid in update_ids),
                    on_open=self.on_open_app,
                ),
                -1,
            )
