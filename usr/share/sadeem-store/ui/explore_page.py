# -*- coding: utf-8 -*-
"""Explore page: rotating Adw.Carousel banner, 2-row category pills, 2-column grids, and search."""

from __future__ import annotations

from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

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
        self.set_overlay_scrolling(False)
        self.on_open_app = on_open_app
        self.on_select_category = on_select_category
        self._carousel: Optional[Adw.Carousel] = None
        self._carousel_timer_id: Optional[int] = None
        self._carousel_hovered = False

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1060)
        clamp.set_tightening_threshold(720)
        self.set_child(clamp)

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self.root.set_valign(Gtk.Align.START)
        self.root.set_margin_top(16)
        self.root.set_margin_bottom(28)
        self.root.set_margin_start(20)
        self.root.set_margin_end(20)
        clamp.set_child(self.root)

        self._stack = Gtk.Stack()
        self.root.append(self._stack)

        self._home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        self._stack.add_named(self._home_box, "home")

        self._search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self._search_header = Gtk.Label(xalign=0)
        self._search_header.add_css_class("title-2")
        self._search_sub = Gtk.Label(xalign=0)
        self._search_sub.add_css_class("dim-label")
        self._search_box.append(self._search_header)
        self._search_box.append(self._search_sub)

        self._search_flow = self._create_two_col_flow()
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

        self.connect("destroy", lambda *_a: self.stop_carousel_timer())

    def stop_carousel_timer(self) -> None:
        if self._carousel_timer_id is not None:
            try:
                GLib.source_remove(self._carousel_timer_id)
            except Exception:
                pass
            self._carousel_timer_id = None

    def _start_carousel_timer(self) -> None:
        self.stop_carousel_timer()
        if self._carousel is None or self._carousel.get_n_pages() <= 1:
            return

        def _tick() -> bool:
            if self._carousel is None:
                self._carousel_timer_id = None
                return False
            if self._carousel_hovered:
                return True
            n = self._carousel.get_n_pages()
            if n <= 1:
                return True
            cur = int(round(self._carousel.get_position()))
            nxt = (cur + 1) % n
            self._carousel.scroll_to(self._carousel.get_nth_page(nxt), True)
            return True

        self._carousel_timer_id = GLib.timeout_add_seconds(8, _tick)

    def _create_two_col_flow(self) -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(True)
        flow.set_min_children_per_line(2)
        flow.set_max_children_per_line(2)
        flow.set_row_spacing(12)
        flow.set_column_spacing(12)
        return flow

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
        flow = self._create_two_col_flow()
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
        featured_slides: list[dict[str, Any]],
        picks: list[dict[str, Any]],
        popular: list[dict[str, Any]],
        installed_ids: set[str],
        update_ids: set[str],
    ) -> None:
        self._stack.set_visible_child_name("home")
        self.stop_carousel_timer()
        self._carousel = None
        self._clear_box(self._home_box)

        # 1. Rotating Featured Carousel (preferring non-installed apps first)
        ordered_slides = sorted(
            featured_slides,
            key=lambda a: (1 if str(a.get("id", "")) in installed_ids else 0),
        )[:6]
        if ordered_slides:
            self._home_box.append(self._build_carousel_section(ordered_slides))
            self._start_carousel_timer()

        # 2. Quick Categories (clean wrapped FlowBox — zero horizontal scrollbar overlap)
        cat_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        cat_lbl = Gtk.Label(label=t("explore_quick_cats"), xalign=0)
        cat_lbl.add_css_class("title-3")
        cat_section.append(cat_lbl)

        cat_flow = Gtk.FlowBox()
        cat_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        cat_flow.set_homogeneous(True)
        cat_flow.set_min_children_per_line(2)
        cat_flow.set_max_children_per_line(4)
        cat_flow.set_row_spacing(8)
        cat_flow.set_column_spacing(8)
        for cat_id, i18n_key, icon_name in QUICK_CATEGORIES:
            btn = Gtk.Button()
            btn.add_css_class("sadeem-chip")
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            inner.set_halign(Gtk.Align.CENTER)
            inner.append(Gtk.Image.new_from_icon_name(safe_icon_name([icon_name])))
            inner.append(Gtk.Label(label=t(i18n_key)))
            btn.set_child(inner)
            btn.connect("clicked", lambda _b, c=cat_id: self.on_select_category(c))
            cat_flow.insert(btn, -1)
        cat_section.append(cat_flow)
        self._home_box.append(cat_section)

        # 3. Sadeem Picks (hide built-in system apps and place non-installed apps first)
        filtered_picks = [
            a for a in picks
            if a.get("backend") != "system" and str(a.get("id", "")) not in installed_ids
        ]
        if not filtered_picks:
            filtered_picks = [a for a in picks if a.get("backend") != "system"]
        if filtered_picks:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            h = Gtk.Label(label=t("explore_sadeem_picks"), xalign=0)
            h.add_css_class("title-3")
            sub = Gtk.Label(label=t("explore_sadeem_picks_desc"), xalign=0)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            sec.append(h)
            sec.append(sub)
            sec.append(self._make_grid(filtered_picks[:8], installed_ids, update_ids))
            self._home_box.append(sec)

        # 4. Popular on Flathub (non-installed first, 2-column grid)
        filtered_pop = sorted(
            [a for a in popular if a.get("backend") != "system"],
            key=lambda a: (
                1 if str(a.get("id", "")) in installed_ids else 0,
                -int(a.get("popularity_rank") or 0),
            ),
        )
        if filtered_pop:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            h = Gtk.Label(label=t("explore_popular"), xalign=0)
            h.add_css_class("title-3")
            sub = Gtk.Label(label=t("explore_popular_desc"), xalign=0)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            sec.append(h)
            sec.append(sub)
            sec.append(self._make_grid(filtered_pop[:12], installed_ids, update_ids))
            self._home_box.append(sec)

    def _build_carousel_section(self, slides: list[dict[str, Any]]) -> Gtk.Box:
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        carousel = Adw.Carousel()
        carousel.set_allow_mouse_drag(True)
        carousel.set_allow_long_swipes(True)
        carousel.set_spacing(12)
        self._carousel = carousel

        for idx, app in enumerate(slides):
            carousel.append(self._build_hero_slide(app, idx))

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", lambda *_a: setattr(self, "_carousel_hovered", True))
        motion.connect("leave", lambda *_a: setattr(self, "_carousel_hovered", False))
        carousel.add_controller(motion)

        overlay = Gtk.Overlay()
        overlay.set_child(carousel)

        if len(slides) > 1:
            prev_btn = Gtk.Button(
                icon_name=safe_icon_name(["go-previous-symbolic"])
            )
            prev_btn.add_css_class("flat")
            prev_btn.add_css_class("sadeem-carousel-nav")
            prev_btn.set_halign(Gtk.Align.START)
            prev_btn.set_valign(Gtk.Align.CENTER)
            prev_btn.set_margin_start(8)
            prev_btn.connect("clicked", lambda _b: self._step_carousel(-1))
            overlay.add_overlay(prev_btn)

            next_btn = Gtk.Button(
                icon_name=safe_icon_name(["go-next-symbolic"])
            )
            next_btn.add_css_class("flat")
            next_btn.add_css_class("sadeem-carousel-nav")
            next_btn.set_halign(Gtk.Align.END)
            next_btn.set_valign(Gtk.Align.CENTER)
            next_btn.set_margin_end(8)
            next_btn.connect("clicked", lambda _b: self._step_carousel(1))
            overlay.add_overlay(next_btn)

        wrap.append(overlay)

        if len(slides) > 1:
            dots_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            dots_box.set_halign(Gtk.Align.CENTER)
            dots_box.set_margin_top(2)
            dot_btns: list[Gtk.Button] = []

            def _sync_dots(*_a: Any) -> None:
                active_idx = int(round(carousel.get_position()))
                for j, b in enumerate(dot_btns):
                    if j == active_idx:
                        b.add_css_class("sadeem-carousel-dot-active")
                    else:
                        b.remove_css_class("sadeem-carousel-dot-active")

            for i in range(len(slides)):
                dbtn = Gtk.Button()
                dbtn.add_css_class("flat")
                dbtn.add_css_class("sadeem-carousel-dot")
                dbtn.set_valign(Gtk.Align.CENTER)
                dbtn.connect(
                    "clicked",
                    lambda _b, idx=i: carousel.scroll_to(carousel.get_nth_page(idx), True),
                )
                dots_box.append(dbtn)
                dot_btns.append(dbtn)

            carousel.connect("notify::position", _sync_dots)
            _sync_dots()
            wrap.append(dots_box)

        return wrap

    def _step_carousel(self, delta: int) -> None:
        if self._carousel is None:
            return
        n = self._carousel.get_n_pages()
        if n <= 1:
            return
        cur = int(round(self._carousel.get_position()))
        nxt = (cur + delta) % n
        self._carousel.scroll_to(self._carousel.get_nth_page(nxt), True)

    def _build_hero_slide(self, app: dict[str, Any], idx: int) -> Gtk.Box:
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero.add_css_class("sadeem-hero-card")
        hero.add_css_class(f"sadeem-hero-slide-{idx % 6}")
        hero.set_margin_start(36)
        hero.set_margin_end(36)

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
        summary.set_lines(2)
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
        self.stop_carousel_timer()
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
