# -*- coding: utf-8 -*-
"""Reusable Sadeem Store GTK4/Libadwaita widgets, CSS, icons, and dialogs."""

from __future__ import annotations

import hashlib
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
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
    background: linear-gradient(135deg, @accent_bg_color 0%, #115e59 100%);
    border: 2px solid rgba(203, 213, 225, 0.45);
    border-radius: 9999px;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.22);
}
.sadeem-gradient-badge image {
    color: @accent_fg_color;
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
    background: linear-gradient(135deg, @accent_bg_color 0%, shade(@accent_bg_color, 0.72) 48%, #115e59 100%);
    border-radius: 14px;
    padding: 20px 54px;
    color: @accent_fg_color;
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
    transition: background-color 120ms ease, border-color 120ms ease;
}
.sadeem-carousel-dot:hover {
    background-color: alpha(currentColor, 0.50);
}
.sadeem-carousel-dot-active {
    min-width: 24px;
    background-color: @accent_bg_color;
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
    color: @accent_color;
    font-weight: 700;
    border-radius: 10px;
    padding: 8px 18px;
}
.sadeem-hero-btn:hover {
    background-color: rgba(255, 255, 255, 0.92);
}
.sadeem-app-card {
    border-radius: 12px;
    padding: 12px 14px;
    transition: background-color 140ms ease, border-color 140ms ease;
}
.sadeem-app-card:hover {
    background-color: alpha(currentColor, 0.06);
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
    background-color: @accent_bg_color;
    color: @accent_fg_color;
    font-weight: 700;
    border-radius: 9999px;
    min-height: 36px;
    min-width: 96px;
    padding: 6px 20px;
    border: 1px solid transparent;
    transition: background-color 140ms ease, border-color 140ms ease, filter 140ms ease;
}
.sadeem-install-btn:hover {
    filter: brightness(1.10);
}
.sadeem-secondary-btn {
    background-color: alpha(currentColor, 0.09);
    color: @window_fg_color;
    font-weight: 600;
    border-radius: 9999px;
    min-height: 36px;
    min-width: 96px;
    padding: 6px 20px;
    border: 1px solid alpha(currentColor, 0.14);
    transition: background-color 140ms ease, border-color 140ms ease;
}
.sadeem-secondary-btn:hover {
    background-color: alpha(currentColor, 0.15);
    border-color: alpha(currentColor, 0.22);
}
.sadeem-destructive-btn {
    background-color: alpha(#e01b24, 0.14);
    color: @error_color;
    font-weight: 700;
    border-radius: 9999px;
    min-height: 36px;
    min-width: 96px;
    padding: 6px 20px;
    border: 1px solid alpha(#e01b24, 0.28);
    transition: background-color 140ms ease, border-color 140ms ease;
}
.sadeem-destructive-btn:hover {
    background-color: alpha(#e01b24, 0.24);
    border-color: alpha(#e01b24, 0.42);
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
    background-color: @accent_bg_color;
    color: @accent_fg_color;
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
    background-color: alpha(currentColor, 0.16);
    color: @window_fg_color;
    font-weight: 700;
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


_IMAGE_FETCH_LOCK = threading.Lock()
_IMAGE_FETCH_WAITERS: dict[str, list[Callable[[str], None]]] = {}


def get_cached_image_path(url: str, *, cache_dir: str = ICON_CACHE_DIR) -> str:
    """Return deterministic cache path for a remote image or icon URL."""
    clean = str(url or "").strip()
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:24]
    path_part = clean.split("?", 1)[0].split("#", 1)[0].lower()
    if path_part.endswith(".svg"):
        ext = ".svg"
    elif path_part.endswith(".png"):
        ext = ".png"
    elif path_part.endswith(".webp"):
        ext = ".webp"
    elif path_part.endswith(".jpg") or path_part.endswith(".jpeg"):
        ext = ".jpg"
    elif path_part.endswith(".webp"):
        ext = ".webp"
    else:
        ext = ".img"
    return os.path.join(cache_dir, f"{digest}{ext}")


def _looks_like_valid_image(data: bytes, url: str) -> bool:
    if not data:
        return False
    head = data[:512].lstrip().lower()
    if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
        return False
    if url.lower().split("?", 1)[0].endswith(".svg") or head.startswith(b"<svg") or b"<svg" in head:
        return b"<svg" in head or b"<svg" in data[:4096].lower()
    return True


_TEXTURE_CACHE: "OrderedDict[tuple[str, int, int], Any]" = OrderedDict()
_TEXTURE_CACHE_MAX = 256
_IMAGE_FETCH_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sadeem-img")


def _apply_pixbuf_to_widget(path: str, widget: Any, width: int, height: int) -> bool:
    """Decode local image path (with in-memory Gdk.Texture LRU cache) and apply to widget."""
    try:
        cache_key = (path, width, height)
        tex = _TEXTURE_CACHE.get(cache_key)
        if tex is not None:
            _TEXTURE_CACHE.move_to_end(cache_key)
        else:
            if width > 0 and height > 0:
                # Decode scaled to 2x target bounds so 4K screenshots never bloat _TEXTURE_CACHE RAM
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width * 2, height * 2, True)
                tex = Gdk.Texture.new_for_pixbuf(pb)
            elif not path.lower().endswith(".svg") and hasattr(Gdk.Texture, "new_from_filename"):
                tex = Gdk.Texture.new_from_filename(path)
            else:
                pb = GdkPixbuf.Pixbuf.new_from_file(path)
                tex = Gdk.Texture.new_for_pixbuf(pb)
            _TEXTURE_CACHE[cache_key] = tex
            if len(_TEXTURE_CACHE) > _TEXTURE_CACHE_MAX:
                _TEXTURE_CACHE.popitem(last=False)
        if hasattr(widget, "set_from_paintable"):
            widget.set_from_paintable(tex)
            if hasattr(widget, "set_pixel_size") and width > 0 and width == height:
                widget.set_pixel_size(width)
            return True
        if hasattr(widget, "set_paintable"):
            widget.set_paintable(tex)
            return True
    except Exception:
        return False
    return False


def _load_pixbuf_into_image(path: str, img: Any, size: int) -> bool:
    return _apply_pixbuf_to_widget(path, img, size, size)


def fetch_image_async(
    url: str,
    on_ready: Callable[[str], None],
    *,
    cache_dir: str = MEDIA_CACHE_DIR,
    ui_dispatch: Callable[..., Any] = GLib.idle_add,
    urlopen_fn: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """
    Download and atomically cache a remote image/icon URL in background.
    Invokes `on_ready(cache_path)` on the UI thread immediately on cache hit or completion.
    """
    clean = str(url or "").strip()
    if not (clean.startswith("https://") or clean.startswith("http://")):
        return None
    os.makedirs(cache_dir, exist_ok=True)
    cache_path = get_cached_image_path(clean, cache_dir=cache_dir)

    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 0:
        ui_dispatch(lambda p=cache_path: (on_ready(p), False)[1])
        return cache_path

    def _notify(path: str) -> None:
        ui_dispatch(lambda p=path: (on_ready(p), False)[1])

    with _IMAGE_FETCH_LOCK:
        waiters = _IMAGE_FETCH_WAITERS.get(cache_path)
        if waiters is not None:
            waiters.append(_notify)
            return cache_path
        _IMAGE_FETCH_WAITERS[cache_path] = [_notify]

    open_fn = urlopen_fn or urllib.request.urlopen

    def _worker() -> None:
        pending_callbacks: list[Callable[[str], None]] = []
        ok = False
        try:
            req = urllib.request.Request(clean, headers={"User-Agent": USER_AGENT})
            with open_fn(req, timeout=12) as resp:
                data = resp.read(5 * 1024 * 1024)
            if _looks_like_valid_image(data, clean):
                atomic_write_bytes(cache_path, data)
                ok = True
        except Exception:
            ok = False
        finally:
            with _IMAGE_FETCH_LOCK:
                pending_callbacks = _IMAGE_FETCH_WAITERS.pop(cache_path, [])
        if ok:
            for cb in pending_callbacks:
                try:
                    cb(cache_path)
                except Exception:
                    pass

    _IMAGE_FETCH_POOL.submit(_worker)
    return cache_path


def load_image_async(
    url: str,
    target_widget: Any,
    width: int,
    height: int,
    *,
    cache_dir: str = MEDIA_CACHE_DIR,
    ui_dispatch: Callable[..., Any] = GLib.idle_add,
    urlopen_fn: Optional[Callable[..., Any]] = None,
) -> None:
    """Download and cache an image URL in background and update Gtk.Image or Gtk.Picture."""
    fetch_image_async(
        url,
        lambda path: _apply_pixbuf_to_widget(path, target_widget, width, height),
        cache_dir=cache_dir,
        ui_dispatch=ui_dispatch,
        urlopen_fn=urlopen_fn,
    )


def find_embedded_icon_path(
    app: dict[str, Any],
    *,
    embedded_dir: str = EMBEDDED_ICONS_DIR,
) -> str:
    """Locate local offline fallback icon (.png or .svg) inside embedded icons directory."""
    app_id = str(app.get("id") or "").strip()
    meta = app.get("metadata") or {}
    embedded = str(app.get("embedded_icon") or meta.get("embedded_icon") or "").strip()
    candidates: list[str] = []
    if embedded:
        candidates.append(os.path.join(embedded_dir, embedded))
    if app_id:
        for ext in (".png", ".svg"):
            candidates.append(os.path.join(embedded_dir, f"{app_id}{ext}"))
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.path.getsize(cand) > 0:
            return cand
    return ""


def resolve_app_icon_plan(
    app: dict[str, Any],
    *,
    cache_dir: str = ICON_CACHE_DIR,
    embedded_dir: str = EMBEDDED_ICONS_DIR,
) -> dict[str, Any]:
    """
    Compute icon resolution plan giving cached/remote `icon_url` top priority
    over local/embedded fallback artwork (except local AppStream cache for Flatpak).
    """
    app_id = str(app.get("id") or "").strip()
    backend = str(app.get("backend") or "flatpak")
    meta = app.get("metadata") or {}
    icon_val = str(app.get("icon") or "").strip()
    icon_url = str(app.get("icon_url") or meta.get("icon_url") or "").strip()
    if not icon_url and backend == "flatpak" and app_id:
        icon_url = f"{FLATHUB_ICON_BASE}/{app_id}.png"
    is_http_url = icon_url.startswith("https://") or icon_url.startswith("http://")

    cached_remote = ""
    if is_http_url:
        cand_cache = get_cached_image_path(icon_url, cache_dir=cache_dir)
        if os.path.isfile(cand_cache) and os.path.getsize(cand_cache) > 0:
            cached_remote = cand_cache

    local_appstream = resolve_local_appstream_icon(app_id) if (backend == "flatpak" and app_id) else ""
    explicit_file = icon_val if (icon_val and os.path.isfile(icon_val)) else ""
    embedded_path = find_embedded_icon_path(app, embedded_dir=embedded_dir)
    should_fetch_remote = bool(is_http_url and not cached_remote and not local_appstream)

    return {
        "icon_url": icon_url if is_http_url else "",
        "cached_remote": cached_remote,
        "local_appstream": local_appstream,
        "explicit_file": explicit_file,
        "embedded_path": embedded_path,
        "should_fetch_remote": should_fetch_remote,
        "icon_val": icon_val,
        "app_id": app_id,
        "fallback": str(app.get("fallback_icon") or meta.get("fallback_icon") or "application-x-executable-symbolic"),
    }


def build_app_icon(
    app: dict[str, Any],
    size: int = 48,
    *,
    cache_dir: str = ICON_CACHE_DIR,
    embedded_dir: str = EMBEDDED_ICONS_DIR,
) -> Gtk.Image:
    """
    Build a Gtk.Image giving downloaded `icon_url` (~/.cache/sadeem-store/icons/)
    top priority over any local fallback, updating asynchronously on download completion.
    """
    img = Gtk.Image()
    img.set_pixel_size(size)
    plan = resolve_app_icon_plan(app, cache_dir=cache_dir, embedded_dir=embedded_dir)

    # 1. Top priority: already-cached remote icon from `icon_url`
    if plan["cached_remote"] and _apply_pixbuf_to_widget(plan["cached_remote"], img, size, size):
        return img
    if plan["cached_remote"]:
        # Remove corrupted cache entry so async fetch can refresh cleanly
        try:
            os.unlink(plan["cached_remote"])
            plan["should_fetch_remote"] = True
        except OSError:
            pass

    # 2. Local AppStream cached PNG for Flatpak apps (already official Flathub artwork)
    if plan["local_appstream"] and _apply_pixbuf_to_widget(plan["local_appstream"], img, size, size):
        return img

    # 3. Instant local fallback (shown momentarily until `icon_url` completes, or offline)
    placed_local = False
    if plan["explicit_file"] and _apply_pixbuf_to_widget(plan["explicit_file"], img, size, size):
        placed_local = True
    elif plan["embedded_path"] and _apply_pixbuf_to_widget(plan["embedded_path"], img, size, size):
        placed_local = True

    if not placed_local:
        display = Gdk.Display.get_default()
        chosen = ""
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            for cand in (plan["icon_val"], plan["app_id"]):
                if cand and theme.has_icon(cand):
                    chosen = cand
                    break
        img.set_from_icon_name(chosen or plan["fallback"])

    # 4. Async download from `icon_url` ALWAYS overrides local/theme/embedded fallback when ready
    if plan["should_fetch_remote"] and plan["icon_url"]:
        load_image_async(plan["icon_url"], img, size, size, cache_dir=cache_dir)
    return img


def build_source_badge(app: dict[str, Any]) -> Gtk.Box:
    """Build source pill + optional verified checkmark badge."""
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    backend = str(app.get("backend") or "flatpak")
    if backend == "system":
        label_txt = t("badge_source_system")
        css_cls = "sadeem-source-system"
    elif backend == "github":
        meta = app.get("metadata") or {}
        rel_src = str(app.get("release_source") or meta.get("release_source") or "").strip()
        src_lbl = str(app.get("source_label") or meta.get("source_label") or "").strip()
        if rel_src == "url_regex" and src_lbl and src_lbl.lower() != "github":
            label_txt = src_lbl
        else:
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
    card_btn.add_css_class("card")
    card_btn.add_css_class("sadeem-app-card")
    card_btn.set_hexpand(True)

    root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    root.set_hexpand(True)

    icon = build_app_icon(app, size=48)
    icon.set_valign(Gtk.Align.START)
    root.append(icon)

    info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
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

    supports_delete_data = str(app.get("backend") or "flatpak").lower() == "flatpak"
    chk = Gtk.CheckButton(label=t("uninstall_delete_data")) if supports_delete_data else None
    if chk is not None:
        chk.set_margin_top(8)

    def _handle(response: str) -> None:
        if response == "uninstall":
            on_confirm(chk.get_active() if chk is not None else False)

    if hasattr(Adw, "AlertDialog"):
        dlg = Adw.AlertDialog.new(heading, body)
        if chk is not None:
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
        if chk is not None:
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
