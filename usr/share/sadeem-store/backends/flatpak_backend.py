# -*- coding: utf-8 -*-
"""Flatpak & Flathub backend (AppStream local indexer + Flathub API v2 + flatpak CLI)."""

from __future__ import annotations

import glob
import gzip
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Optional

from db import StoreDB
from i18n import SUPPORTED_LANGS, _match_lang, t
from utils import (
    USER_AGENT,
    run_command_with_network_retry,
    run_pty_streaming_command,
    run_streaming_command,
    strip_terminal_escapes,
    validate_app_id,
    wait_for_network_recovery,
)

FLATHUB_API_BASE = "https://flathub.org/api/v2"
FLATHUB_ICON_BASE = "https://dl.flathub.org/repo/appstream/x86_64/icons/128x128"
APPSTREAM_INDEX_VERSION = "2"


_APPSTREAM_ICON_CACHE: Optional[dict[str, str]] = None


def _get_appstream_icon_map() -> dict[str, str]:
    global _APPSTREAM_ICON_CACHE
    if _APPSTREAM_ICON_CACHE is not None:
        return _APPSTREAM_ICON_CACHE
    mapping: dict[str, str] = {}
    roots = [
        "/var/lib/flatpak/appstream",
        os.path.expanduser("~/.local/share/flatpak/appstream"),
    ]
    for root in roots:
        if not os.path.isdir(root):
            continue
        for size_dir in ("128x128", "64x64"):
            for icon_dir in glob.glob(os.path.join(root, "*", "x86_64", "active", "icons", size_dir)):
                if not os.path.isdir(icon_dir):
                    continue
                try:
                    with os.scandir(icon_dir) as it:
                        for ent in it:
                            if ent.name.endswith(".png") and ent.is_file():
                                aid = ent.name[:-4]
                                if aid not in mapping:
                                    mapping[aid] = ent.path
                except OSError:
                    continue
    _APPSTREAM_ICON_CACHE = mapping
    return mapping


def resolve_local_appstream_icon(app_id: str) -> str:
    """Resolve local AppStream cached icon PNG path if available on disk (O(1) cached lookup)."""
    if not app_id or not validate_app_id(app_id):
        return ""
    return _get_appstream_icon_map().get(app_id, "")

CATEGORY_MAP = {
    "Network": "Network",
    "WebBrowser": "Network",
    "InstantMessaging": "Network",
    "Email": "Network",
    "AudioVideo": "AudioVideo",
    "Audio": "AudioVideo",
    "Video": "AudioVideo",
    "Music": "AudioVideo",
    "Graphics": "Graphics",
    "Photography": "Graphics",
    "2DGraphics": "Graphics",
    "3DGraphics": "Graphics",
    "Office": "Office",
    "WordProcessor": "Office",
    "Spreadsheet": "Office",
    "Development": "Development",
    "IDE": "Development",
    "Game": "Game",
    "Games": "Game",
    "Utility": "Utility",
    "Accessories": "Utility",
    "System": "System",
    "Settings": "System",
    "Education": "Education",
    "Science": "Education",
}

_PCT_RE = re.compile(r"(\d{1,3})\s*%")
_SPEED_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kB|KB|MB|GB|B)/s", re.IGNORECASE)
_SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(B|kB|KB|MB|MiB|GB|GiB|TB)", re.IGNORECASE)
_STEP_ACTION_RE = re.compile(
    r"(?:\b(?:installing|updating|downloading|uninstalling|fetching)\s+|^\s*)(\d{1,3})\s*/\s*(\d{1,3})(?=[…\.\s\u2026]|$)",
    re.IGNORECASE,
)
_UI_PROGRESS_MIN_INTERVAL = 0.10  # ~10 updates/sec max


def parse_size_to_bytes(text: str) -> int:
    """Convert human-readable size strings like '145.2 MB' into integer bytes."""
    if not text or not isinstance(text, str):
        return 0
    m = _SIZE_RE.search(text.replace("\xa0", " ").strip())
    if not m:
        return 0
    val = float(m.group(1).replace(",", "."))
    unit = m.group(2).lower()
    mult = {
        "b": 1,
        "kb": 1000,
        "mb": 1000 * 1000,
        "mib": 1024 * 1024,
        "gb": 1000 * 1000 * 1000,
        "gib": 1024 * 1024 * 1024,
        "tb": 1000 * 1000 * 1000 * 1000,
    }.get(unit, 1)
    return int(val * mult)


def parse_flatpak_step_fraction(line: str) -> Optional[tuple[int, int]]:
    """Extract (current_step, total_steps) from flatpak output like 'Installing 2/4… 40%'."""
    if not line:
        return None
    clean = strip_terminal_escapes(line).strip()
    m = _STEP_ACTION_RE.search(clean)
    if not m:
        return None
    cur = int(m.group(1))
    total = int(m.group(2))
    if 1 <= cur <= total <= 500:
        return cur, total
    return None


def parse_flatpak_progress_line(line: str) -> tuple[Optional[float], Optional[float]]:
    """Extract (progress_fraction, speed_mbps) from a flatpak CLI output line."""
    if not line:
        return None, None
    clean = strip_terminal_escapes(line)
    frac: Optional[float] = None
    speed_mbps: Optional[float] = None

    m_pct = _PCT_RE.search(clean)
    if m_pct:
        pct = max(0, min(100, int(m_pct.group(1))))
        frac = pct / 100.0

    m_spd = _SPEED_RE.search(clean)
    if m_spd:
        val = float(m_spd.group(1).replace(",", "."))
        unit = m_spd.group(2).lower()
        if unit == "b":
            speed_mbps = val / (1024.0 * 1024.0)
        elif unit == "kb":
            speed_mbps = val / 1024.0
        elif unit == "mb":
            speed_mbps = val
        elif unit == "gb":
            speed_mbps = val * 1024.0

    return frac, speed_mbps


class FlatpakProgressTracker:
    """Computes strictly monotonic overall progress across multi-step N/M Flatpak operations."""

    def __init__(self) -> None:
        self.current_step: int = 0
        self.total_steps: int = 0
        self.max_progress: float = 0.0
        self.seen_pct: bool = False
        self.fallback_steps: int = 0
        self.last_speed_mbps: Optional[float] = None

    def feed(self, raw_line: str) -> tuple[str, Optional[float], Optional[float], bool]:
        """Return (clean_line, overall_monotonic_progress, speed_mbps, step_changed)."""
        clean = strip_terminal_escapes(raw_line or "").strip()
        if not clean:
            return "", None, None, False

        step_changed = False
        step = parse_flatpak_step_fraction(clean)
        if step is not None:
            cur, total = step
            if total > self.total_steps:
                self.total_steps = total
            if cur > self.current_step:
                self.current_step = cur
                step_changed = True
            elif self.current_step == 0:
                self.current_step = cur
                step_changed = True

        frac, speed = parse_flatpak_progress_line(clean)
        if speed is not None:
            self.last_speed_mbps = speed

        overall: Optional[float] = None
        if self.total_steps >= 1 and self.current_step >= 1:
            if frac is not None:
                self.seen_pct = True
                overall = ((self.current_step - 1) + frac) / float(self.total_steps)
            elif step_changed:
                overall = (self.current_step - 1) / float(self.total_steps)
        elif frac is not None:
            self.seen_pct = True
            overall = frac
        elif not self.seen_pct:
            low = clean.lower()
            if low.startswith(("updating ", "installing ", "downloading ", "uninstalling ")):
                self.fallback_steps += 1
                overall = min(0.92, 0.14 * self.fallback_steps)

        if overall is not None:
            clamped = max(0.0, min(0.99, overall))
            if clamped < self.max_progress:
                clamped = self.max_progress
            else:
                self.max_progress = clamped
            overall = clamped

        return clean, overall, speed, step_changed


def parse_flatpak_permissions(raw_text: str) -> tuple[str, list[dict[str, str]]]:
    """
    Parse `flatpak info --show-permissions` output into:
      (sandbox_level: 'strict' | 'partial', permissions: [{'key': str, 'detail': str}])
    """
    if not raw_text or not isinstance(raw_text, str):
        return "strict", []

    section = ""
    perms: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    partial = False

    def _add(key: str, detail: str = "", is_broad: bool = False) -> None:
        nonlocal partial
        if is_broad:
            partial = True
        marker = f"{key}:{detail}"
        if marker not in seen_keys:
            seen_keys.add(marker)
            perms.append({"key": key, "detail": detail})

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section != "context" or "=" not in line:
            continue

        key, val_str = line.split("=", 1)
        key = key.strip().lower()
        values = [v.strip() for v in val_str.split(";") if v.strip()]

        if key == "shared":
            for v in values:
                if v == "network":
                    _add("perm_network", "shared=network")
                elif v == "ipc":
                    _add("perm_ipc", "shared=ipc")
        elif key == "sockets":
            for v in values:
                if v == "wayland":
                    _add("perm_wayland", "socket=wayland")
                elif v in ("x11", "fallback-x11"):
                    _add("perm_x11", f"socket={v}", is_broad=(v == "x11"))
                elif v == "pulseaudio":
                    _add("perm_audio", "socket=pulseaudio")
                elif v in ("system-bus", "session-bus"):
                    _add("perm_ipc", f"socket={v}", is_broad=True)
        elif key == "devices":
            for v in values:
                if v == "dri":
                    _add("perm_gpu", "device=dri")
                elif v == "all":
                    _add("perm_devices", "device=all", is_broad=True)
                else:
                    _add("perm_devices", f"device={v}")
        elif key == "filesystems":
            for v in values:
                clean = v
                for suffix in (":ro", ":rw", ":create"):
                    if clean.endswith(suffix):
                        clean = clean[: -len(suffix)]
                        break
                if clean in ("host", "host-os", "host-etc", "/"):
                    _add("perm_host", v, is_broad=True)
                elif clean in ("home", "~"):
                    _add("perm_home", v, is_broad=True)
                elif not clean.startswith("!"):
                    _add("perm_home", v)

    return ("partial" if partial else "strict"), perms


class FlatpakBackend:
    """Flatpak + Flathub API v2 + Local AppStream indexer."""

    def __init__(self, db: StoreDB) -> None:
        self.db = db
        self.last_updates_error: str = ""

    def has_flatpak(self) -> bool:
        return shutil.which("flatpak") is not None

    def _find_appstream_files(self) -> list[str]:
        patterns = [
            "/var/lib/flatpak/appstream/*/x86_64/active/appstream.xml.gz",
            "/var/lib/flatpak/appstream/*/x86_64/active/appstream.xml",
            os.path.expanduser("~/.local/share/flatpak/appstream/*/x86_64/active/appstream.xml.gz"),
            os.path.expanduser("~/.local/share/flatpak/appstream/*/x86_64/active/appstream.xml"),
        ]
        files: list[str] = []
        for pat in patterns:
            files.extend(glob.glob(pat))
        # Prefer .xml.gz or deduplicate per remote dir
        by_dir: dict[str, str] = {}
        for p in files:
            d = os.path.dirname(p)
            if d not in by_dir or p.endswith(".xml"):
                by_dir[d] = p
        return list(by_dir.values())

    def bootstrap_appstream_if_missing(self, on_done: Optional[Callable[[int], None]] = None) -> bool:
        """If no local appstream.xml(.gz) exists, run `flatpak update --appstream --noninteractive` and re-index."""
        if self._find_appstream_files() or not self.has_flatpak():
            return False

        def _bg() -> None:
            try:
                res = subprocess.run(
                    ["flatpak", "update", "--appstream", "--noninteractive"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
                count = 0
                if res.returncode == 0:
                    count = self.index_local_appstream(force=True)
                if on_done is not None:
                    on_done(count)
            except Exception:
                pass

        import threading
        threading.Thread(target=_bg, daemon=True).start()
        return True

    def index_local_appstream(self, force: bool = False) -> int:
        """Index installed Flatpak remote AppStream XML into SQLite FTS5."""
        paths = self._find_appstream_files()
        if not paths:
            return 0

        newest_mtime = max(os.path.getmtime(p) for p in paths)
        prev_mtime = self.db.get_kv("appstream_mtime", "0")
        prev_ver = self.db.get_kv("appstream_idx_ver", "0")
        if (
            not force
            and str(int(newest_mtime)) == prev_mtime
            and prev_ver == APPSTREAM_INDEX_VERSION
            and self.db.count_apps() > 25
        ):
            return 0

        batch: list[dict[str, Any]] = []
        total = 0

        for path in paths:
            icon_base = os.path.join(os.path.dirname(path), "icons", "128x128")
            if not os.path.isdir(icon_base):
                icon_base = os.path.join(os.path.dirname(path), "icons", "64x64")

            opener: Callable[..., Any] = gzip.open if path.endswith(".gz") else open
            try:
                with opener(path, "rb") as f:
                    context = ET.iterparse(f, events=("end",))
                    for _event, elem in context:
                        if elem.tag != "component":
                            continue
                        comp_type = elem.attrib.get("type", "")
                        if comp_type not in ("desktop-application", "desktop", ""):
                            elem.clear()
                            continue

                        app_id = (elem.findtext("id") or "").strip()
                        if app_id.endswith(".desktop"):
                            app_id = app_id[:-8]
                        if not app_id or not validate_app_id(app_id):
                            elem.clear()
                            continue

                        name = ""
                        name_ar = ""
                        i18n_fields: dict[str, dict[str, str]] = {}
                        search_terms: list[str] = []
                        for n_el in elem.findall("name"):
                            lang = n_el.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", "")
                            txt = (n_el.text or "").strip()
                            if txt:
                                search_terms.append(txt)
                            if not lang and not name:
                                name = txt
                            elif lang:
                                mlang = _match_lang(lang)
                                if mlang == "ar" and not name_ar:
                                    name_ar = txt
                                elif mlang and mlang not in ("en", "ar") and mlang in SUPPORTED_LANGS:
                                    i18n_fields.setdefault(mlang, {}).setdefault("name", txt)

                        summary = ""
                        summary_ar = ""
                        for s_el in elem.findall("summary"):
                            lang = s_el.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", "")
                            txt = (s_el.text or "").strip()
                            if txt:
                                search_terms.append(txt)
                            if not lang and not summary:
                                summary = txt
                            elif lang:
                                mlang = _match_lang(lang)
                                if mlang == "ar" and not summary_ar:
                                    summary_ar = txt
                                elif mlang and mlang not in ("en", "ar") and mlang in SUPPORTED_LANGS:
                                    i18n_fields.setdefault(mlang, {}).setdefault("summary", txt)

                        for kw_el in elem.findall("keywords/keyword"):
                            kw_txt = (kw_el.text or "").strip()
                            if kw_txt:
                                search_terms.append(kw_txt)

                        desc_parts: list[str] = []
                        desc_el = elem.find("description")
                        if desc_el is not None:
                            for p_el in desc_el.findall("p"):
                                lang = p_el.attrib.get("{http://www.w3.org/XML/1998/namespace}lang", "")
                                if not lang and p_el.text:
                                    desc_parts.append(p_el.text.strip())
                        description = "\n\n".join(desc_parts[:6])

                        raw_cats = [
                            (c.text or "").strip()
                            for c in elem.findall("categories/category")
                            if (c.text or "").strip()
                        ]
                        mapped_cats: list[str] = []
                        for rc in raw_cats:
                            mapped = CATEGORY_MAP.get(rc)
                            if mapped and mapped not in mapped_cats:
                                mapped_cats.append(mapped)
                        primary_cat = mapped_cats[0] if mapped_cats else "Utility"

                        icon_name = app_id
                        icon_url = ""
                        for ic in elem.findall("icon"):
                            itype = ic.attrib.get("type", "")
                            itxt = (ic.text or "").strip()
                            if itype == "cached" and itxt:
                                local_ic = os.path.join(icon_base, itxt)
                                if os.path.isfile(local_ic):
                                    icon_name = local_ic
                                    break
                            elif itype == "remote" and itxt and not icon_url:
                                icon_url = itxt
                            elif itype == "stock" and itxt and icon_name == app_id:
                                icon_name = itxt

                        if not icon_name.startswith("/"):
                            resolved_ic = resolve_local_appstream_icon(app_id)
                            if resolved_ic:
                                icon_name = resolved_ic
                        if not icon_url:
                            icon_url = f"{FLATHUB_ICON_BASE}/{app_id}.png"

                        screenshots: list[str] = []
                        for sc in elem.findall("screenshots/screenshot"):
                            img = sc.find("image")
                            if img is not None and img.text:
                                screenshots.append(img.text.strip())

                        releases: list[dict[str, str]] = []
                        version = ""
                        for rel in elem.findall("releases/release")[:5]:
                            ver = rel.attrib.get("version", "").strip()
                            if ver and not version:
                                version = ver
                            notes_el = rel.find("description")
                            notes_txt = ""
                            if notes_el is not None:
                                notes_txt = " ".join(
                                    (p.text or "").strip() for p in notes_el.findall("p")
                                ).strip()
                            if ver:
                                releases.append(
                                    {
                                        "version": ver,
                                        "date": rel.attrib.get("date", ""),
                                        "notes": notes_txt,
                                    }
                                )

                        developer = (elem.findtext("developer_name") or elem.findtext("developer/name") or "").strip()
                        license_str = (elem.findtext("project_license") or "").strip()
                        homepage = ""
                        for u in elem.findall("url"):
                            if u.attrib.get("type") == "homepage" and u.text:
                                homepage = u.text.strip()
                                break

                        verified = False
                        custom_el = elem.find("custom")
                        if custom_el is not None:
                            for val_el in custom_el.findall("value"):
                                if val_el.attrib.get("key") == "flathub::verification::verified" and (val_el.text or "").strip().lower() == "true":
                                    verified = True

                        batch.append(
                            {
                                "id": app_id,
                                "backend": "flatpak",
                                "name": name or app_id,
                                "name_ar": name_ar,
                                "summary": summary,
                                "summary_ar": summary_ar,
                                "description": description,
                                "developer": developer,
                                "license": license_str,
                                "version": version,
                                "category": primary_cat,
                                "categories": mapped_cats or [primary_cat],
                                "icon": icon_name,
                                "icon_url": icon_url,
                                "source_label": "Flathub",
                                "homepage": homepage,
                                "verified": verified,
                                "screenshots": screenshots[:6],
                                "releases": releases,
                                "sandbox_level": "strict",
                                "metadata": ({"i18n": i18n_fields} if i18n_fields else {}),
                                "search_terms": search_terms,
                            }
                        )
                        elem.clear()

                        if len(batch) >= 250:
                            total += self.db.upsert_apps(batch)
                            batch.clear()
            except Exception:
                continue

        if batch:
            total += self.db.upsert_apps(batch)

        self.db.set_kv("appstream_mtime", str(int(newest_mtime)))
        self.db.set_kv("appstream_idx_ver", APPSTREAM_INDEX_VERSION)
        return total

    def _flathub_request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: Optional[dict[str, Any]] = None,
        cache_key: Optional[str] = None,
        timeout: float = 12.0,
    ) -> Any:
        url = f"{FLATHUB_API_BASE}{path}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        etag, cached_payload, _ = self.db.get_etag(cache_key) if cache_key else ("", None, 0.0)
        if etag and method == "GET":
            headers["If-None-Match"] = etag

        data_bytes = None
        if body is not None:
            data_bytes = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
                if cache_key:
                    new_etag = resp.headers.get("ETag", "")
                    self.db.set_etag(cache_key, new_etag, payload)
                return payload
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached_payload is not None:
                return cached_payload
            if cached_payload is not None:
                return cached_payload
            raise
        except Exception:
            if cached_payload is not None:
                return cached_payload
            raise

    def _hits_to_apps(
        self,
        hits: list[Any],
        *,
        base_rank: int = 0,
        mark_popular: bool = False,
    ) -> list[dict[str, Any]]:
        apps: list[dict[str, Any]] = []
        for idx, h in enumerate(hits):
            if not isinstance(h, dict):
                continue
            app_id = str(h.get("app_id") or "").strip()
            if not app_id or not validate_app_id(app_id):
                continue
            cats = [CATEGORY_MAP.get(c, c) for c in (h.get("categories") or [])]
            cat = cats[0] if cats else "Utility"
            verified = bool(h.get("verification_verified"))
            rank = max(1, base_rank - idx * 10 + (50 if verified else 0)) if base_rank > 0 else 0
            local_icon = resolve_local_appstream_icon(app_id) or app_id
            icon_url = str(h.get("icon") or "") or f"{FLATHUB_ICON_BASE}/{app_id}.png"
            apps.append(
                {
                    "id": app_id,
                    "backend": "flatpak",
                    "name": str(h.get("name") or app_id),
                    "summary": str(h.get("summary") or ""),
                    "developer": str(h.get("developer_name") or ""),
                    "category": cat,
                    "categories": cats or [cat],
                    "icon": local_icon,
                    "icon_url": icon_url,
                    "source_label": "Flathub",
                    "verified": verified,
                    "popular": mark_popular,
                    "popularity_rank": rank,
                }
            )
        return apps

    def sync_popular_from_api(self, limit: int = 200) -> list[dict[str, Any]]:
        """Fetch popular, trending, and top category collections from Flathub API v2."""
        collected: list[dict[str, Any]] = []
        for endpoint, cache_key, base_rank, mark_pop in (
            (f"/collection/popular?page=1&per_page={int(limit)}", f"flathub:popular:{limit}", 12000, True),
            ("/collection/trending?page=1&per_page=100", "flathub:trending:100", 8500, True),
        ):
            try:
                data = self._flathub_request(endpoint, cache_key=cache_key)
                hits = data.get("hits", []) if isinstance(data, dict) else []
                apps = self._hits_to_apps(hits, base_rank=base_rank, mark_popular=mark_pop)
                if apps:
                    self.db.upsert_apps(apps)
                    if base_rank == 12000:
                        collected = apps
            except Exception:
                continue

        # Also sync sub-category popularity so AudioVideo/Graphics/Office/Development rank top apps first
        for cat in ("AudioVideo", "Graphics", "Office", "Development", "Network", "Game", "Utility", "System"):
            self.sync_category_from_api(cat, limit=60)

        if collected:
            return collected
        return self.db.list_apps(backend="flatpak", popular_only=True, limit=limit)

    def sync_category_from_api(self, category: str, limit: int = 60) -> list[dict[str, Any]]:
        """Fetch top apps for a Flathub category so 'Most Popular' sorts by true popularity."""
        if not category or category == "All":
            return self.sync_popular_from_api(limit=200)
        flathub_cat = "Game" if category in ("Game", "Games") else category
        try:
            data = self._flathub_request(
                f"/collection/category/{flathub_cat}?page=1&per_page={int(limit)}",
                cache_key=f"flathub:cat:{flathub_cat}:{limit}",
            )
            hits = data.get("hits", []) if isinstance(data, dict) else []
            apps = self._hits_to_apps(hits, base_rank=7000, mark_popular=False)
            if apps:
                self.db.upsert_apps(apps)
            return apps
        except Exception:
            return []

    def fetch_app_details(self, app_id: str) -> Optional[dict[str, Any]]:
        """Enrich app details from Flathub API v2 `/appstream/{app_id}` + local permissions."""
        if not validate_app_id(app_id):
            return self.db.get_app(app_id)
        try:
            data = self._flathub_request(
                f"/appstream/{app_id}",
                cache_key=f"flathub:app:{app_id}",
                timeout=10.0,
            )
            if isinstance(data, dict) and data.get("id"):
                screenshots: list[str] = []
                for sc in data.get("screenshots") or []:
                    if not isinstance(sc, dict):
                        continue
                    sizes = sc.get("sizes") or []
                    if sizes and isinstance(sizes, list):
                        best = sorted(sizes, key=lambda s: int(s.get("width", 0)), reverse=True)[0]
                        if best.get("src"):
                            screenshots.append(str(best["src"]))
                releases: list[dict[str, str]] = []
                version = ""
                for rel in (data.get("releases") or [])[:8]:
                    if not isinstance(rel, dict):
                        continue
                    ver = str(rel.get("version") or "").strip()
                    if ver and not version:
                        version = ver
                    releases.append(
                        {
                            "version": ver,
                            "date": str(rel.get("date") or ""),
                            "notes": re.sub(r"<[^>]+>", "", str(rel.get("description") or "")).strip(),
                        }
                    )
                cats = [CATEGORY_MAP.get(c, c) for c in (data.get("categories") or [])]
                cat = cats[0] if cats else "Utility"
                meta = data.get("metadata") or {}
                perms_raw = ""
                if self.is_installed(app_id):
                    perms_raw = self.get_raw_permissions(app_id)
                sandbox_level, perms = parse_flatpak_permissions(perms_raw)

                update_doc = {
                    "id": app_id,
                    "backend": "flatpak",
                    "name": str(data.get("name") or app_id),
                    "summary": str(data.get("summary") or ""),
                    "description": re.sub(r"<[^>]+>", "", str(data.get("description") or "")).strip(),
                    "developer": str(data.get("developer_name") or ""),
                    "license": str(data.get("project_license") or ""),
                    "version": version,
                    "category": cat,
                    "categories": cats or [cat],
                    "icon": app_id,
                    "icon_url": str(data.get("icon") or ""),
                    "source_label": "Flathub",
                    "homepage": str((data.get("urls") or {}).get("homepage") or ""),
                    "verified": bool(meta.get("flathub::verification::verified")),
                    "screenshots": screenshots[:8],
                    "releases": releases,
                    "sandbox_level": sandbox_level,
                    "permissions": perms,
                }
                self.db.upsert_apps([update_doc])
        except Exception:
            pass
        return self.db.get_app(app_id)

    def search_remote(self, query: str, limit: int = 30) -> list[dict[str, Any]]:
        """Query Flathub API v2 /search and cache results in SQLite FTS5."""
        q = (query or "").strip()
        if not q:
            return []
        try:
            data = self._flathub_request(
                "/search",
                method="POST",
                body={"query": q, "hits_per_page": int(limit)},
                timeout=8.0,
            )
            hits = data.get("hits", []) if isinstance(data, dict) else []
            apps: list[dict[str, Any]] = []
            for h in hits:
                if not isinstance(h, dict):
                    continue
                app_id = str(h.get("app_id") or "").strip()
                if not app_id or not validate_app_id(app_id):
                    continue
                cats = [CATEGORY_MAP.get(c, c) for c in (h.get("categories") or [])]
                cat = cats[0] if cats else "Utility"
                apps.append(
                    {
                        "id": app_id,
                        "backend": "flatpak",
                        "name": str(h.get("name") or app_id),
                        "summary": str(h.get("summary") or ""),
                        "developer": str(h.get("developer_name") or ""),
                        "category": cat,
                        "categories": cats or [cat],
                        "icon": app_id,
                        "icon_url": str(h.get("icon") or ""),
                        "source_label": "Flathub",
                        "verified": bool(h.get("verification_verified")),
                    }
                )
            if apps:
                self.db.upsert_apps(apps)
            return apps
        except Exception:
            return []

    def list_installed(self) -> dict[str, dict[str, Any]]:
        """Return dict keyed by app_id of currently installed Flatpak applications."""
        if not self.has_flatpak():
            return {}
        try:
            res = subprocess.run(
                [
                    "flatpak",
                    "list",
                    "--app",
                    "--columns=application,name,version,origin,installation,size",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode != 0:
                return {}
            installed: dict[str, dict[str, Any]] = {}
            for line in res.stdout.splitlines():
                parts = line.split("\t")
                if not parts or not parts[0].strip():
                    continue
                app_id = parts[0].strip()
                name = parts[1].strip() if len(parts) > 1 else app_id
                version = parts[2].strip() if len(parts) > 2 else ""
                origin = parts[3].strip() if len(parts) > 3 else "flathub"
                installation = parts[4].strip() if len(parts) > 4 else "system"
                size_str = parts[5].strip() if len(parts) > 5 else ""
                installed[app_id] = {
                    "id": app_id,
                    "name": name,
                    "version": version,
                    "origin": origin,
                    "installation": installation,
                    "size_str": size_str,
                    "install_size": parse_size_to_bytes(size_str),
                    "backend": "flatpak",
                    "source_label": "Flathub" if origin == "flathub" else origin,
                }
            return installed
        except Exception:
            return {}

    def is_installed(self, app_id: str) -> bool:
        return app_id in self.list_installed()

    def get_raw_permissions(self, app_id: str) -> str:
        if not self.has_flatpak() or not validate_app_id(app_id):
            return ""
        try:
            res = subprocess.run(
                ["flatpak", "info", "--show-permissions", app_id],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            return res.stdout if res.returncode == 0 else ""
        except Exception:
            return ""

    def get_permissions(self, app_id: str) -> tuple[str, list[dict[str, str]]]:
        return parse_flatpak_permissions(self.get_raw_permissions(app_id))

    def list_updates(self, *, raise_on_error: bool = False) -> list[dict[str, Any]]:
        """List available Flatpak app updates, distinguishing no-updates from CLI/network errors."""
        self.last_updates_error = ""
        if not self.has_flatpak():
            return []
        proc_env = os.environ.copy()
        proc_env["LC_ALL"] = "C.UTF-8"
        proc_env.pop("LANGUAGE", None)

        def _parse_rows(stdout_txt: str) -> list[dict[str, Any]]:
            parsed: list[dict[str, Any]] = []
            for line in (stdout_txt or "").splitlines():
                parts = line.split("\t")
                if not parts or not parts[0].strip():
                    continue
                app_id = parts[0].strip()
                parsed.append(
                    {
                        "id": app_id,
                        "name": parts[1].strip() if len(parts) > 1 else app_id,
                        "version": parts[2].strip() if len(parts) > 2 else "",
                        "origin": parts[3].strip() if len(parts) > 3 else "flathub",
                        "download_size": parse_size_to_bytes(parts[4]) if len(parts) > 4 else 0,
                        "backend": "flatpak",
                    }
                )
            return parsed

        cmd = [
            "flatpak",
            "remote-ls",
            "--updates",
            "--app",
            "--columns=application,name,version,origin,download-size",
        ]
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env=proc_env,
            )
            if res.returncode != 0:
                err_txt = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
                err_lines = [ln.strip() for ln in err_txt.splitlines() if ln.strip()]
                self.last_updates_error = err_lines[-1] if err_lines else f"flatpak remote-ls exited ({res.returncode})"
                if raise_on_error:
                    raise RuntimeError(self.last_updates_error)
                return []
            return _parse_rows(res.stdout)
        except subprocess.TimeoutExpired:
            # Fallback to local cached metadata so slow Flathub summary sync does not blank out updates
            try:
                res_c = subprocess.run(
                    cmd[:3] + ["--cached"] + cmd[3:],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                    env=proc_env,
                )
                if res_c.returncode == 0:
                    self.last_updates_error = t("updates_flatpak_timeout_cached")
                    return _parse_rows(res_c.stdout)
            except Exception:
                pass
            self.last_updates_error = t("updates_flatpak_timeout")
            if raise_on_error:
                raise RuntimeError(self.last_updates_error)
            return []
        except Exception as exc:
            self.last_updates_error = str(exc) or type(exc).__name__
            if raise_on_error:
                raise
            return []

    def _run_flatpak_task(
        self,
        argv: list[str],
        task_ctx: Any,
        *,
        ui_min_interval: float = _UI_PROGRESS_MIN_INTERVAL,
    ) -> tuple[int, str]:
        def _run_once(_attempt: int) -> tuple[int, str]:
            tracker = FlatpakProgressTracker()
            last_cr = False
            last_ui_emit = 0.0
            pending_emit = False

            def _apply_silent(clean: str, replace_prev: bool, overall: Optional[float], speed: Optional[float]) -> None:
                task_obj = getattr(task_ctx, "task", None)
                if task_obj is not None:
                    task_obj.append_log(clean, replace_last=replace_prev)
                    if overall is not None:
                        task_obj.progress = max(task_obj.progress, min(1.0, float(overall)))
                    if speed is not None:
                        task_obj.speed_mbps = max(0.0, float(speed))
                else:
                    try:
                        task_ctx.log(clean, replace_last=replace_prev)
                    except TypeError:
                        task_ctx.log(clean)
                    if overall is not None or speed is not None:
                        task_ctx.set_progress(overall, speed_mbps=speed)

            def _on_line(line: str, is_cr: bool = False) -> None:
                nonlocal last_cr, last_ui_emit, pending_emit
                clean, overall, speed, step_changed = tracker.feed(line)
                if not clean:
                    return
                replace_prev = bool(is_cr and last_cr)
                last_cr = is_cr

                now = time.monotonic()
                should_emit = (not is_cr) or step_changed or (now - last_ui_emit >= ui_min_interval)

                if should_emit:
                    task_obj = getattr(task_ctx, "task", None)
                    if task_obj is not None:
                        # Update fields once, then emit a single coalesced UI notification
                        task_obj.append_log(clean, replace_last=replace_prev)
                        if overall is not None:
                            task_obj.progress = max(task_obj.progress, min(1.0, float(overall)))
                        if speed is not None:
                            task_obj.speed_mbps = max(0.0, float(speed))
                        notify_fn = getattr(task_ctx, "_notify_fn", None)
                        if callable(notify_fn):
                            notify_fn(task_obj)
                    else:
                        try:
                            task_ctx.log(clean, replace_last=replace_prev)
                        except TypeError:
                            task_ctx.log(clean)
                        if overall is not None or speed is not None:
                            task_ctx.set_progress(overall, speed_mbps=speed)
                    last_ui_emit = now
                    pending_emit = False
                else:
                    _apply_silent(clean, replace_prev, overall, speed)
                    pending_emit = True

            rc, out = run_pty_streaming_command(argv, on_line=_on_line, cancel_event=task_ctx.cancel_event)
            if rc == 0:
                task_ctx.set_progress(1.0, speed_mbps=tracker.last_speed_mbps)
            elif pending_emit:
                task_ctx.set_progress(tracker.max_progress, speed_mbps=tracker.last_speed_mbps)
            return rc, out

        def _on_retry(attempt: int, max_attempts: int, delay: float) -> None:
            task_ctx.set_status("retrying", f"Retry {attempt}/{max_attempts} ({delay:.0f}s)")
            task_ctx.log(f"[network] Connection interrupted; retrying ({attempt}/{max_attempts})...")

        def _wait(delay: float) -> bool:
            return wait_for_network_recovery(
                cancel_check=task_ctx.is_cancelled,
                backoff_sec=delay,
                cancel_event=task_ctx.cancel_event,
            )

        return run_command_with_network_retry(
            _run_once,
            task_ctx.is_cancelled,
            on_retry_wait=_on_retry,
            wait_fn=_wait,
        )

    def install_app(self, app_id: str, task_ctx: Any, remote: str = "flathub") -> dict[str, Any]:
        if not validate_app_id(app_id) or not validate_app_id(remote):
            raise ValueError(f"Invalid Flatpak identifier: {app_id!r}")
        rc, out = self._run_flatpak_task(
            ["flatpak", "install", "-y", remote, app_id],
            task_ctx,
        )
        if rc != 0:
            raise RuntimeError(f"flatpak install failed ({rc}): {out.splitlines()[-1] if out else ''}")
        return {"ok": True}

    def update_app(self, app_id: Optional[str], task_ctx: Any) -> dict[str, Any]:
        argv = ["flatpak", "update", "-y"]
        if app_id:
            if not validate_app_id(app_id):
                raise ValueError(f"Invalid Flatpak identifier: {app_id!r}")
            argv.append(app_id)
        rc, out = self._run_flatpak_task(argv, task_ctx)
        if rc != 0:
            raise RuntimeError(f"flatpak update failed ({rc}): {out.splitlines()[-1] if out else ''}")
        return {"ok": True}

    def uninstall_app(self, app_id: str, delete_data: bool, task_ctx: Any) -> dict[str, Any]:
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid Flatpak identifier: {app_id!r}")
        argv = ["flatpak", "uninstall", "-y", "--noninteractive"]
        if delete_data:
            argv.append("--delete-data")
        argv.append(app_id)
        rc, out = self._run_flatpak_task(argv, task_ctx)
        if rc != 0:
            raise RuntimeError(f"flatpak uninstall failed ({rc}): {out.splitlines()[-1] if out else ''}")
        if delete_data:
            var_root = os.path.realpath(os.path.expanduser("~/.var/app"))
            data_dir = os.path.realpath(os.path.join(var_root, app_id))
            if data_dir.startswith(var_root + os.sep) and os.path.isdir(data_dir):
                shutil.rmtree(data_dir, ignore_errors=True)
        return {"ok": True}

    def cleanup_unused(self, task_ctx: Any) -> dict[str, Any]:
        rc, out = self._run_flatpak_task(
            ["flatpak", "uninstall", "--unused", "-y", "--noninteractive"],
            task_ctx,
        )
        if rc != 0:
            raise RuntimeError(f"flatpak cleanup failed ({rc}): {out.splitlines()[-1] if out else ''}")
        return {"ok": True}

    def launch_app(self, app_id: str) -> bool:
        if not self.has_flatpak() or not validate_app_id(app_id):
            return False
        try:
            subprocess.Popen(
                ["flatpak", "run", app_id],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except Exception:
            return False
