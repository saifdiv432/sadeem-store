# -*- coding: utf-8 -*-
"""Reusable Sadeem Store GTK4/Libadwaita widgets, CSS, icons, and dialogs."""

from __future__ import annotations

import hashlib
import os
import threading
import urllib.request
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk, Pango

from backends.flatpak_backend import FLATHUB_ICON_BASE, resolve_local_appstream_icon
from i18n import localize_field, t
from utils import USER_AGENT, atomic_write_bytes

MEDIA_CACHE_DIR = os.path.expanduser("~/.cache/sadeem-store/media")
ICON_CACHE_DIR = os.path.expanduser("~/.cache/sadeem-store/icons")
EMBEDDED_ICONS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "icons"))

SADEEM_STORE_CSS = """
.sadeem-gradient-badge {
    background: linear-gradient(135deg, #7a1c33 0%, #115e59 100%);
    border: 2px solid rgba(203, 213, 225, 0.45);
    border-radius: 9999px;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.22);
}
.sadeem-gradient-badge image {
    color: #ffffff;
}
.sadeem-header-title {
    font-size: 22px;
    font-weight: 800;
}
.sadeem-header-subtitle {
    font-size: 13px;
    opacity: 0.82;
}
.sadeem-hero-card {
    background: linear-gradient(135deg, #7a1c33 0%, #4b1530 48%, #115e59 100%);
    border-radius: 18px;
    padding: 22px;
    color: #ffffff;
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.22);
}
.sadeem-hero-slide-0 {
    background: linear-gradient(135deg, #5d1d34 0%, #3a1f3c 52%, #1d4e56 100%);
}
.sadeem-hero-slide-1 {
    background: linear-gradient(135deg, #1b4d5c 0%, #243b55 55%, #4a2346 100%);
}
.sadeem-hero-slide-2 {
    background: linear-gradient(135deg, #2b4c3f 0%, #1e3c4c 55%, #4b233d 100%);
}
.sadeem-hero-slide-3 {
    background: linear-gradient(135deg, #3c2b59 0%, #273752 55%, #165552 100%);
}
.sadeem-hero-slide-4 {
    background: linear-gradient(135deg, #622737 0%, #3e2845 55%, #234d5b 100%);
}
.sadeem-hero-slide-5 {
    background: linear-gradient(135deg, #184e4a 0%, #2a3a50 55%, #5c223b 100%);
}
.sadeem-carousel-nav {
    background-color: rgba(255, 255, 255, 0.14);
    color: #ffffff;
    border-radius: 9999px;
    min-width: 34px;
    min-height: 34px;
}
.sadeem-carousel-nav:hover {
    background-color: rgba(255, 255, 255, 0.26);
}
.sadeem-carousel-dot {
    min-width: 10px;
    min-height: 10px;
    padding: 0;
    border-radius: 9999px;
    background-color: alpha(currentColor, 0.25);
    transition: all 140ms ease;
}
.sadeem-carousel-dot:hover {
    background-color: alpha(currentColor, 0.50);
}
.sadeem-carousel-dot-active {
    min-width: 24px;
    background-color: #7a1c33;
}
.sadeem-hero-badge {
    background-color: rgba(255, 255, 255, 0.18);
    color: #ffffff;
    border-radius: 9999px;
    padding: 3px 10px;
    font-size: 11px;
    font-weight: 700;
}
.sadeem-hero-btn {
    background-color: #ffffff;
    color: #7a1c33;
    font-weight: 700;
    border-radius: 9999px;
    padding: 8px 18px;
}
.sadeem-hero-btn:hover {
    background-color: rgba(255, 255, 255, 0.92);
}
.sadeem-app-card {
    border-radius: 14px;
    padding: 14px;
    border: 1px solid alpha(currentColor, 0.11);
    background-color: alpha(currentColor, 0.03);
    transition: background-color 140ms ease, border-color 140ms ease;
}
.sadeem-app-card:hover {
    background-color: alpha(currentColor, 0.07);
    border-color: rgba(122, 28, 51, 0.45);
}
.sadeem-pill-badge {
    border-radius: 9999px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 700;
}
.sadeem-source-system {
    background-color: rgba(122, 28, 51, 0.18);
    color: #c24162;
    border: 1px solid rgba(122, 28, 51, 0.38);
}
.sadeem-source-github {
    background-color: rgba(17, 94, 89, 0.18);
    color: #2dd4bf;
    border: 1px solid rgba(17, 94, 89, 0.38);
}
.sadeem-source-flatpak {
    background-color: rgba(53, 132, 228, 0.16);
    color: #62a0ea;
    border: 1px solid rgba(53, 132, 228, 0.35);
}
.sadeem-source-distrobox {
    background-color: rgba(145, 65, 172, 0.18);
    color: #c061cb;
    border: 1px solid rgba(145, 65, 172, 0.38);
}
.sadeem-state-installed {
    background-color: rgba(38, 162, 105, 0.16);
    color: #2ec27e;
}
.sadeem-state-update {
    background-color: rgba(229, 165, 10, 0.20);
    color: #e5a50a;
}
.sadeem-install-btn {
    background-color: #7a1c33;
    color: #ffffff;
    font-weight: 700;
    border-radius: 9999px;
    padding: 7px 18px;
}
.sadeem-install-btn:hover {
    background-color: #93223e;
}
.sadeem-fact-card {
    border-radius: 12px;
    padding: 10px 12px;
    border: 1px solid alpha(currentColor, 0.10);
    background-color: alpha(currentColor, 0.03);
}
.sadeem-fact-label {
    font-size: 11px;
    opacity: 0.68;
}
.sadeem-fact-value {
    font-size: 13px;
    font-weight: 700;
}
.sadeem-queue-badge {
    background-color: #7a1c33;
    color: #ffffff;
    border-radius: 9999px;
    padding: 1px 6px;
    font-size: 11px;
    font-weight: 800;
}
.sadeem-chip {
    border-radius: 9999px;
    padding: 5px 14px;
    font-size: 12px;
    font-weight: 600;
}
.sadeem-chip-active {
    background-color: #7a1c33;
    color: #ffffff;
}
.sadeem-screenshot-thumb {
    border-radius: 12px;
    border: 1px solid alpha(currentColor, 0.12);
}
"""

_css_installed = False


def ensure_css_loaded() -> None:
    global _css_installed
    if _css_installed:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    prov = Gtk.CssProvider()
    prov.load_from_string(SADEEM_STORE_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display,
        prov,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _css_installed = True


def safe_icon_name(candidates: list[str]) -> str:
    display = Gdk.Display.get_default()
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        for name in candidates:
            if name and theme.has_icon(name):
                return name
    return candidates[-1] if candidates else "application-x-executable-symbolic"


def load_image_async(
    url: str,
    target_image: Gtk.Image,
    width: int,
    height: int,
    *,
    cache_dir: str = MEDIA_CACHE_DIR,
) -> None:
    """Download and cache an image URL in background and set it on target_image safely."""
    if not url or not (url.startswith("https://") or url.startswith("http://")):
        return
    os.makedirs(cache_dir, exist_ok=True)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    ext = ".svg" if url.lower().split("?", 1)[0].endswith(".svg") else ".img"
    cache_path = os.path.join(cache_dir, f"{digest}{ext}")

    def _apply_file(path: str) -> bool:
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, True)
            tex = Gdk.Texture.new_for_pixbuf(pb)
            target_image.set_from_paintable(tex)
            target_image.set_pixel_size(max(width, height))
        except Exception:
            pass
        return False

    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
        GLib.idle_add(_apply_file, cache_path)
        return

    def _worker() -> None:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read(5 * 1024 * 1024)
            if data:
                atomic_write_bytes(cache_path, data)
                GLib.idle_add(_apply_file, cache_path)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def _load_pixbuf_into_image(path: str, img: Gtk.Image, size: int) -> bool:
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
        img.set_from_paintable(Gdk.Texture.new_for_pixbuf(pb))
        return True
    except Exception:
        return False


def build_app_icon(app: dict[str, Any], size: int = 48) -> Gtk.Image:
    """Build a Gtk.Image from AppStream icon, embedded SVG, theme icon, or cached remote icon_url."""
    img = Gtk.Image()
    img.set_pixel_size(size)
    app_id = str(app.get("id") or "").strip()
    backend = str(app.get("backend") or "flatpak")
    meta = app.get("metadata") or {}
    icon_val = str(app.get("icon") or "").strip()
    fallback = str(app.get("fallback_icon") or meta.get("fallback_icon") or "application-x-executable-symbolic")

    # 1. Explicit file path
    if icon_val and os.path.isfile(icon_val) and _load_pixbuf_into_image(icon_val, img, size):
        return img

    # 2. Local AppStream cached PNG for Flatpak apps
    if backend == "flatpak" and app_id:
        as_icon = resolve_local_appstream_icon(app_id)
        if as_icon and _load_pixbuf_into_image(as_icon, img, size):
            return img

    # 3. Embedded SVG fallback in usr/share/sadeem-store/icons/
    embedded = str(app.get("embedded_icon") or meta.get("embedded_icon") or "").strip()
    embedded_path = os.path.join(EMBEDDED_ICONS_DIR, embedded) if embedded else ""
    if not (embedded_path and os.path.isfile(embedded_path)) and app_id:
        cand_svg = os.path.join(EMBEDDED_ICONS_DIR, f"{app_id}.svg")
        if os.path.isfile(cand_svg):
            embedded_path = cand_svg

    # 4. System IconTheme lookup
    display = Gdk.Display.get_default()
    chosen = ""
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        for cand in (icon_val, app_id):
            if cand and theme.has_icon(cand):
                chosen = cand
                break

    if chosen:
        img.set_from_icon_name(chosen)
    elif embedded_path and os.path.isfile(embedded_path) and _load_pixbuf_into_image(embedded_path, img, size):
        pass
    else:
        img.set_from_icon_name(fallback)

    # 5. Remote icon_url (cached in ~/.cache/sadeem-store/icons/)
    icon_url = str(app.get("icon_url") or "").strip()
    if not icon_url and backend == "flatpak" and app_id and not chosen:
        icon_url = f"{FLATHUB_ICON_BASE}/{app_id}.png"
    if (not chosen) and icon_url:
        load_image_async(icon_url, img, size, size, cache_dir=ICON_CACHE_DIR)
    return img


def build_source_badge(app: dict[str, Any]) -> Gtk.Box:
    """Build source pill + optional verified checkmark badge."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    backend = str(app.get("backend") or "flatpak")
    if backend == "system":
        label_txt = t("badge_source_system")
        css_cls = "sadeem-source-system"
    elif backend == "github":
        label_txt = t("badge_source_github")
        css_cls = "sadeem-source-github"
    elif backend == "distrobox":
        label_txt = t("badge_source_distrobox")
        css_cls = "sadeem-source-distrobox"
    else:
        label_txt = t("badge_source_flatpak")
        css_cls = "sadeem-source-flatpak"

    lbl = Gtk.Label(label=label_txt)
    lbl.add_css_class("sadeem-pill-badge")
    lbl.add_css_class(css_cls)
    box.append(lbl)

    if app.get("verified"):
        ver_icon = Gtk.Image.new_from_icon_name(
            safe_icon_name(["emblem-ok-symbolic", "object-select-symbolic"])
        )
        ver_icon.set_pixel_size(14)
        ver_icon.set_tooltip_text(t("badge_verified"))
        box.append(ver_icon)
    return box


def build_page_header(icon_names: list[str], title: str, subtitle: str) -> Gtk.Box:
    """Sadeem OS signature circular gradient badge header."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
    box.set_margin_bottom(6)

    badge = Gtk.Box()
    badge.set_size_request(56, 56)
    badge.set_halign(Gtk.Align.CENTER)
    badge.set_valign(Gtk.Align.CENTER)
    badge.add_css_class("sadeem-gradient-badge")
    ic = Gtk.Image.new_from_icon_name(safe_icon_name(icon_names))
    ic.set_pixel_size(28)
    ic.set_hexpand(True)
    ic.set_vexpand(True)
    badge.append(ic)
    box.append(badge)

    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    text_box.set_valign(Gtk.Align.CENTER)
    title_lbl = Gtk.Label(label=title, xalign=0)
    title_lbl.add_css_class("sadeem-header-title")
    title_lbl.set_wrap(True)
    sub_lbl = Gtk.Label(label=subtitle, xalign=0)
    sub_lbl.add_css_class("sadeem-header-subtitle")
    sub_lbl.set_wrap(True)
    text_box.append(title_lbl)
    text_box.append(sub_lbl)
    box.append(text_box)
    return box


def build_app_card(
    app: dict[str, Any],
    *,
    is_installed: bool = False,
    has_update: bool = False,
    on_open: Optional[Callable[[dict[str, Any]], None]] = None,
) -> Gtk.Button:
    """Create a clickable, responsive app card for FlowBox grids."""
    card_btn = Gtk.Button()
    card_btn.add_css_class("flat")
    card_btn.add_css_class("sadeem-app-card")
    card_btn.set_hexpand(True)

    root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    root.set_hexpand(True)

    icon = build_app_icon(app, size=52)
    icon.set_valign(Gtk.Align.START)
    root.append(icon)

    info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    info.set_hexpand(True)

    top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    title = Gtk.Label(label=localize_field(app, "name") or str(app.get("id", "")), xalign=0)
    title.add_css_class("heading")
    title.set_ellipsize(Pango.EllipsizeMode.END)
    title.set_hexpand(True)
    top_row.append(title)

    backend = app.get("backend", "flatpak")
    if backend == "system":
        st_lbl = Gtk.Label(label=t("badge_builtin"))
        st_lbl.add_css_class("sadeem-pill-badge")
        st_lbl.add_css_class("sadeem-state-installed")
        top_row.append(st_lbl)
    elif has_update:
        st_lbl = Gtk.Label(label=t("badge_update_avail"))
        st_lbl.add_css_class("sadeem-pill-badge")
        st_lbl.add_css_class("sadeem-state-update")
        top_row.append(st_lbl)
    elif is_installed:
        st_lbl = Gtk.Label(label=t("badge_installed"))
        st_lbl.add_css_class("sadeem-pill-badge")
        st_lbl.add_css_class("sadeem-state-installed")
        top_row.append(st_lbl)

    info.append(top_row)

    summary_txt = localize_field(app, "summary") or ""
    summary = Gtk.Label(label=summary_txt, xalign=0)
    summary.add_css_class("dim-label")
    summary.add_css_class("caption")
    summary.set_wrap(True)
    summary.set_lines(2)
    summary.set_ellipsize(Pango.EllipsizeMode.END)
    info.append(summary)

    meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    meta_row.set_margin_top(2)
    meta_row.append(build_source_badge(app))
    info.append(meta_row)

    root.append(info)
    card_btn.set_child(root)

    if on_open is not None:
        card_btn.connect("clicked", lambda _b, a=app: on_open(a))
    return card_btn


def show_uninstall_dialog(
    parent: Optional[Gtk.Window],
    app: dict[str, Any],
    on_confirm: Callable[[bool], None],
) -> None:
    """Present uninstall confirmation dialog with an optional 'delete app data' checkbox."""
    name = localize_field(app, "name") or str(app.get("id", ""))
    heading = t("uninstall_dialog_title", name=name)
    body = t("uninstall_dialog_body")

    chk = Gtk.CheckButton(label=t("uninstall_delete_data"))
    chk.set_margin_top(8)

    def _handle(response: str) -> None:
        if response == "uninstall":
            on_confirm(chk.get_active())

    if hasattr(Adw, "AlertDialog"):
        dlg = Adw.AlertDialog.new(heading, body)
        dlg.set_extra_child(chk)
        dlg.add_response("cancel", t("btn_cancel"))
        dlg.add_response("uninstall", t("uninstall_confirm"))
        dlg.set_response_appearance("uninstall", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda _d, r: _handle(r))
        dlg.present(parent)
    else:
        dlg = Adw.MessageDialog(transient_for=parent, modal=True, heading=heading, body=body)
        dlg.set_extra_child(chk)
        dlg.add_response("cancel", t("btn_cancel"))
        dlg.add_response("uninstall", t("uninstall_confirm"))
        dlg.set_response_appearance("uninstall", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: _handle(r))
        dlg.present()


def show_screenshot_zoom_dialog(parent: Optional[Gtk.Window], url: str, title: str) -> None:
    """Present a zoomable screenshot viewer dialog."""
    toolbar = Adw.ToolbarView()
    hbar = Adw.HeaderBar()
    toolbar.add_top_bar(hbar)

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_vexpand(True)
    scrolled.set_hexpand(True)

    img = Gtk.Image()
    img.set_margin_top(12)
    img.set_margin_bottom(12)
    img.set_margin_start(12)
    img.set_margin_end(12)
    load_image_async(url, img, 960, 600)
    scrolled.set_child(img)
    toolbar.set_content(scrolled)

    if hasattr(Adw, "Dialog"):
        dlg = Adw.Dialog()
        dlg.set_title(title or t("details_screenshot_zoom_title"))
        dlg.set_content_width(880)
        dlg.set_content_height(560)
        dlg.set_child(toolbar)
        dlg.present(parent)
    else:
        win = Adw.Window(
            transient_for=parent,
            modal=True,
            title=title or t("details_screenshot_zoom_title"),
            default_width=880,
            default_height=560,
        )
        win.set_content(toolbar)
        win.present()
