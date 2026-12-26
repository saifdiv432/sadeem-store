# -*- coding: utf-8 -*-
"""Third-party user-space app engine (~/.local/share/sadeem-store/apps/) powered by GitHub Releases."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from typing import Any, Optional

from db import StoreDB
from utils import (
    USER_AGENT,
    atomic_write_json,
    atomic_write_text,
    download_file_verified,
    safe_extract_tar,
    safe_extract_zip,
    validate_app_id,
)

DEFAULT_BASE_DIR = os.path.expanduser("~/.local/share/sadeem-store")
DEFAULT_APPS_DIR = os.path.join(DEFAULT_BASE_DIR, "apps")
DEFAULT_STATE_FILE = os.path.join(DEFAULT_BASE_DIR, "installed.json")
DEFAULT_DESKTOP_DIR = os.path.expanduser("~/.local/share/applications")
DEFAULT_ICONS_DIR = os.path.expanduser("~/.local/share/icons/hicolor")

KNOWN_APP_DATA_DIRS = {
    "misterDM": ["~/.config/misterdownloadmanager", "~/.local/share/misterdownloadmanager"],
    "zapfast": ["~/.config/zapfast", "~/.local/share/zapfast"],
    "artcraft-launcher": ["~/.config/artcraft-launcher", "~/.local/share/artcraft-launcher"],
    "antigravity": ["~/.config/Antigravity", "~/.local/share/Antigravity"],
    "zen-browser": ["~/.zen", "~/.cache/zen"],
    "zed-editor": ["~/.config/zed", "~/.local/share/zed"],
    "rustdesk": ["~/.config/rustdesk"],
    "bruno": ["~/.config/bruno"],
    "opencode": ["~/.config/opencode", "~/.local/share/opencode"],
    "vscodium": ["~/.config/VSCodium"],
    "appflowy": ["~/.local/share/AppFlowy"],
    "jan": ["~/jan", "~/.config/Jan"],
}

STORE_ICONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icons")


def _has_fuse2() -> bool:
    """Return True if libfuse2 is installed so Type-2 AppImages can mount natively."""
    return any(
        os.path.exists(p)
        for p in (
            "/usr/lib64/libfuse.so.2",
            "/usr/lib/libfuse.so.2",
            "/usr/lib/x86_64-linux-gnu/libfuse.so.2",
        )
    )


def _sh_single_quote(val: str) -> str:
    return "'" + str(val).replace("'", "'\"'\"'") + "'"


def _needs_electron_no_sandbox(app_dir: str) -> bool:
    """Return True if an extracted Electron app has a non-SUID chrome-sandbox helper."""
    sb = os.path.join(app_dir, "chrome-sandbox")
    if not os.path.isfile(sb):
        return False
    try:
        st = os.stat(sb)
        return not (st.st_uid == 0 and bool(st.st_mode & 0o4000))
    except OSError:
        return True


class GitHubBackend:
    """Install, update, and cleanly remove third-party apps from GitHub Releases in user space."""

    def __init__(
        self,
        db: StoreDB,
        *,
        base_dir: str = DEFAULT_BASE_DIR,
        desktop_dir: str = DEFAULT_DESKTOP_DIR,
        icons_dir: str = DEFAULT_ICONS_DIR,
    ) -> None:
        self.db = db
        self.base_dir = os.path.abspath(os.path.expanduser(base_dir))
        self.apps_dir = os.path.join(self.base_dir, "apps")
        self.state_file = os.path.join(self.base_dir, "installed.json")
        self.desktop_dir = os.path.abspath(os.path.expanduser(desktop_dir))
        self.icons_dir = os.path.abspath(os.path.expanduser(icons_dir))

    def _load_state(self) -> dict[str, dict[str, Any]]:
        if not os.path.isfile(self.state_file):
            return {}
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_state(self, state: dict[str, dict[str, Any]]) -> None:
        atomic_write_json(self.state_file, state)

    def _dir_size(self, path: str) -> int:
        if not os.path.exists(path):
            return 0
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for root, _dirs, files in os.walk(path):
            for fn in files:
                fp = os.path.join(root, fn)
                if not os.path.islink(fp):
                    try:
                        total += os.path.getsize(fp)
                    except OSError:
                        pass
        return total

    def list_installed(self) -> dict[str, dict[str, Any]]:
        """Return installed user-space GitHub apps (plus detected system-bundled counterparts)."""
        state = self._load_state()
        result: dict[str, dict[str, Any]] = {}
        for app_id, entry in state.items():
            if not isinstance(entry, dict):
                continue
            app_dir = entry.get("install_dir", "")
            exec_path = entry.get("exec_path", "")
            if exec_path and os.path.exists(exec_path):
                item = dict(entry)
                item["install_size"] = self._dir_size(app_dir)
                item["scope"] = "user"
                item["backend"] = "github"
                result[app_id] = item
        return result

    def is_installed(self, app_entry: dict[str, Any]) -> bool:
        app_id = str(app_entry.get("id", ""))
        if app_id in self.list_installed():
            return True
        sys_bin = app_entry.get("system_binary")
        return bool(sys_bin and os.path.isfile(sys_bin))

    def get_install_scope(self, app_entry: dict[str, Any]) -> str:
        """Return 'user', 'system_bundled', or 'none'."""
        app_id = str(app_entry.get("id", ""))
        if app_id in self.list_installed():
            return "user"
        sys_bin = app_entry.get("system_binary")
        if sys_bin and os.path.isfile(sys_bin):
            return "system_bundled"
        return "none"

    def _github_api_get(self, url: str, cache_key: str, timeout: float = 12.0, *, force_refresh: bool = False) -> Any:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        }
        if force_refresh:
            headers["Cache-Control"] = "no-cache"
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"

        etag, cached_payload, _ = self.db.get_etag(cache_key)
        if etag and not force_refresh:
            headers["If-None-Match"] = etag

        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                payload = json.loads(raw)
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

    def _fetch_text_cached(self, url: str, cache_key: str, timeout: float = 12.0, *, force_refresh: bool = False) -> str:
        headers = {"User-Agent": USER_AGENT}
        if force_refresh:
            headers["Cache-Control"] = "no-cache"
        etag, cached_payload, _ = self.db.get_etag(cache_key)
        if etag and not force_refresh:
            headers["If-None-Match"] = etag

        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
                new_etag = resp.headers.get("ETag", "")
                self.db.set_etag(cache_key, new_etag, {"text": raw})
                return raw
        except urllib.error.HTTPError as exc:
            if cached_payload and isinstance(cached_payload, dict) and cached_payload.get("text"):
                return str(cached_payload["text"])
            if exc.code == 304:
                return ""
            raise
        except Exception:
            if cached_payload and isinstance(cached_payload, dict) and cached_payload.get("text"):
                return str(cached_payload["text"])
            raise

    def resolve_latest_release(self, app_entry: dict[str, Any], *, force_refresh: bool = False) -> dict[str, Any]:
        """Resolve latest release asset URL, version, size, and SHA-256 (GitHub Releases or official url_regex)."""
        fallback_url = str(app_entry.get("fallback_url") or "")
        fallback_ver = str(app_entry.get("version") or "latest")

        if str(app_entry.get("release_source") or "").strip() == "url_regex":
            page_url = str(app_entry.get("release_page_url") or "").strip()
            dl_regex = str(app_entry.get("download_url_regex") or "").strip()
            if page_url and dl_regex:
                try:
                    page_text = self._fetch_text_cached(page_url, cache_key=f"urlre:{page_url}", force_refresh=force_refresh)
                    m = re.search(dl_regex, page_text)
                    if m:
                        dl_url = m.group(0).strip()
                        ver = (m.group(1).strip() if m.lastindex and m.lastindex >= 1 else fallback_ver)
                        return {
                            "version": ver or fallback_ver,
                            "url": dl_url,
                            "asset_name": os.path.basename(dl_url.split("?", 1)[0]) or f"{app_entry.get('id', 'app')}.AppImage",
                            "size": 0,
                            "sha256": str(app_entry.get("expected_sha256") or ""),
                            "notes": "",
                            "published_at": "",
                        }
                except Exception:
                    pass
            return {
                "version": fallback_ver,
                "url": fallback_url,
                "asset_name": os.path.basename(fallback_url.split("?", 1)[0]) if fallback_url else "",
                "size": 0,
                "sha256": str(app_entry.get("expected_sha256") or ""),
                "notes": "",
                "published_at": "",
            }

        repo = str(app_entry.get("repo") or "").strip()
        pattern = str(app_entry.get("asset_regex") or r"(AppImage|tar\.gz|zip)$")

        if repo:
            for endpoint in (
                f"https://api.github.com/repos/{repo}/releases/latest",
                f"https://api.github.com/repos/{repo}/releases",
            ):
                try:
                    data = self._github_api_get(endpoint, cache_key=f"gh:{endpoint}", force_refresh=force_refresh)
                    releases = data if isinstance(data, list) else [data]
                    for rel in releases:
                        if not isinstance(rel, dict):
                            continue
                        tag = str(rel.get("tag_name") or "").lstrip("v").strip()
                        notes = str(rel.get("body") or "").strip()
                        assets = rel.get("assets") or []
                        sha_map: dict[str, str] = {}
                        checksum_assets: list[dict[str, Any]] = []
                        for asset in assets:
                            aname = str(asset.get("name") or "")
                            digest = str(asset.get("digest") or "")
                            if digest.startswith("sha256:"):
                                sha_map[aname] = digest.split(":", 1)[1].strip()
                            if re.search(r"(sha256sums|checksums|\.sha256(\.txt)?$)", aname, re.IGNORECASE):
                                checksum_assets.append(asset)
                        for asset in assets:
                            aname = str(asset.get("name") or "")
                            if re.search(pattern, aname, re.IGNORECASE):
                                dl_url = str(asset.get("browser_download_url") or "")
                                if dl_url:
                                    resolved_sha = sha_map.get(aname, "")
                                    if not resolved_sha and checksum_assets:
                                        resolved_sha = self._lookup_sha256_from_assets(aname, checksum_assets)
                                    return {
                                        "version": tag or fallback_ver,
                                        "url": dl_url,
                                        "asset_name": aname,
                                        "size": int(asset.get("size") or 0),
                                        "sha256": resolved_sha,
                                        "notes": notes,
                                        "published_at": str(rel.get("published_at") or ""),
                                    }
                except Exception:
                    continue

        return {
            "version": fallback_ver,
            "url": fallback_url,
            "asset_name": os.path.basename(fallback_url) if fallback_url else "",
            "size": 0,
            "sha256": str(app_entry.get("expected_sha256") or ""),
            "notes": "",
            "published_at": "",
        }

    def _lookup_sha256_from_assets(self, target_name: str, checksum_assets: list[dict[str, Any]]) -> str:
        """Fetch SHA256SUMS / *.sha256 release asset text and extract matching SHA-256 hex digest."""
        for ca in checksum_assets:
            dl_url = str(ca.get("browser_download_url") or "")
            cname = str(ca.get("name") or "")
            if not dl_url:
                continue
            try:
                req = urllib.request.Request(dl_url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read(256 * 1024).decode("utf-8", errors="replace")
                for line in raw.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    m = re.match(r"^([0-9a-fA-F]{64})(?:\s+\*?(.+))?$", line)
                    if not m:
                        continue
                    digest, fname = m.group(1).lower(), (m.group(2) or "").strip()
                    if fname:
                        if os.path.basename(fname) == target_name:
                            return digest
                    elif cname.lower().startswith(target_name.lower()):
                        return digest
            except Exception:
                continue
        return ""

    def check_updates(self, catalog_apps: list[dict[str, Any]], *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Check installed user-space GitHub apps against latest releases."""
        installed = self.list_installed()
        updates: list[dict[str, Any]] = []
        for app in catalog_apps:
            if app.get("backend") != "github":
                continue
            app_id = str(app["id"])
            if app_id not in installed:
                continue
            cur_ver = str(installed[app_id].get("version") or "").lstrip("v")
            rel = self.resolve_latest_release(app, force_refresh=force_refresh)
            new_ver = str(rel.get("version") or "").lstrip("v")
            if new_ver and cur_ver and new_ver != cur_ver and rel.get("url"):
                updates.append(
                    {
                        "id": app_id,
                        "name": app.get("name", app_id),
                        "current_version": cur_ver,
                        "version": new_ver,
                        "download_size": int(rel.get("size") or 0),
                        "backend": "github",
                    }
                )
        return updates

    def _create_launch_wrapper(
        self,
        app_install_dir: str,
        exec_path: str,
        app_name: str,
        desktop_path: str,
    ) -> str:
        """Create a universal launcher wrapper with CWD, FUSE2 fallback, Electron sandbox fix, and App Doctor."""
        wrapper_path = os.path.join(app_install_dir, "sadeem-launch.sh")
        q_dir = _sh_single_quote(app_install_dir)
        q_bin = _sh_single_quote(exec_path)
        q_name = _sh_single_quote(app_name)
        q_desk = _sh_single_quote(desktop_path)
        is_appimage = exec_path.lower().endswith(".appimage")
        fuse_block = (
            "if [ ! -e /usr/lib64/libfuse.so.2 ] && [ ! -e /usr/lib/libfuse.so.2 ] "
            "&& [ ! -e /usr/lib/x86_64-linux-gnu/libfuse.so.2 ]; then\n"
            "    export APPIMAGE_EXTRACT_AND_RUN=1\n"
            "fi\n"
            if is_appimage
            else ""
        )
        sandbox_block = (
            "EXTRA_ARGS=\"\"\n"
            "if [ -f \"./chrome-sandbox\" ] && [ ! -u \"./chrome-sandbox\" ]; then\n"
            "    EXTRA_ARGS=\"--no-sandbox\"\n"
            "fi\n"
        )
        script = (
            "#!/bin/sh\n"
            f"cd {q_dir} || true\n"
            f"{fuse_block}"
            f"{sandbox_block}"
            "LOGF=$(mktemp /tmp/sadeem-app-err.XXXXXX 2>/dev/null || echo /tmp/sadeem-app-err.log)\n"
            "T0=$(date +%s)\n"
            "if [ -n \"$EXTRA_ARGS\" ]; then\n"
            f"    {q_bin} \"$EXTRA_ARGS\" \"$@\" 2>\"$LOGF\"\n"
            "else\n"
            f"    {q_bin} \"$@\" 2>\"$LOGF\"\n"
            "fi\n"
            "RC=$?\n"
            "T1=$(date +%s)\n"
            "if [ \"$RC\" -ne 0 ] && [ $((T1 - T0)) -le 5 ] && [ -x /usr/bin/sadeem-app-doctor ]; then\n"
            f"    /usr/bin/sadeem-app-doctor --app-name {q_name} --exec-path {q_bin} --desktop-file {q_desk} --exit-code \"$RC\" --log-file \"$LOGF\" &\n"
            "else\n"
            "    rm -f \"$LOGF\" 2>/dev/null || true\n"
            "fi\n"
            "exit $RC\n"
        )
        atomic_write_text(wrapper_path, script, mode=0o755)
        return wrapper_path

    def _create_desktop_entry(
        self,
        app_entry: dict[str, Any],
        exec_path: str,
        icon_value: str,
    ) -> str:
        app_id = str(app_entry["id"])
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app_id: {app_id!r}")
        os.makedirs(self.desktop_dir, exist_ok=True)
        desktop_path = os.path.join(self.desktop_dir, f"sadeem-store-{app_id}.desktop")

        app_dir = os.path.dirname(os.path.abspath(exec_path))
        name = str(app_entry.get("name") or app_id)
        name_ar = str(app_entry.get("name_ar") or name)
        summary = str(app_entry.get("summary") or name)
        summary_ar = str(app_entry.get("summary_ar") or summary)
        categories = str(app_entry.get("desktop_categories") or "Utility;")

        launch_target = self._create_launch_wrapper(app_dir, exec_path, name, desktop_path)

        lines = [
            "[Desktop Entry]",
            "Type=Application",
            f"Name={name}",
            f"Name[ar]={name_ar}",
        ]
        try:
            from catalog_i18n import get_catalog_translation
            from i18n import SUPPORTED_LANGS

            for lang_code in SUPPORTED_LANGS:
                if lang_code in ("en", "ar"):
                    continue
                dk = "zh_CN" if lang_code == "zh" else lang_code
                loc_name = get_catalog_translation(app_id, "name", lang_code)
                if loc_name and loc_name != name:
                    lines.append(f"Name[{dk}]={loc_name}")
        except Exception:
            pass
        lines.extend(
            [
                f"Comment={summary}",
                f"Comment[ar]={summary_ar}",
            ]
        )
        try:
            from catalog_i18n import get_catalog_translation
            from i18n import SUPPORTED_LANGS

            for lang_code in SUPPORTED_LANGS:
                if lang_code in ("en", "ar"):
                    continue
                dk = "zh_CN" if lang_code == "zh" else lang_code
                loc_sum = get_catalog_translation(app_id, "summary", lang_code)
                if loc_sum:
                    lines.append(f"Comment[{dk}]={loc_sum}")
        except Exception:
            pass
        lines.extend(
            [
                f"Path={app_dir}",
                f'Exec="{launch_target}" %U',
                f"Icon={icon_value}",
                "Terminal=false",
                f"Categories={categories}",
                "StartupNotify=true",
            ]
        )
        wm_class = str(app_entry.get("startup_wm_class") or "").strip()
        if wm_class:
            lines.append(f"StartupWMClass={wm_class}")
        lines.append("")
        atomic_write_text(desktop_path, "\n".join(lines), mode=0o644)
        for cmd in (
            (["update-desktop-database", self.desktop_dir] if shutil.which("update-desktop-database") else None),
            (["gtk-update-icon-cache", "-f", "-t", self.icons_dir] if shutil.which("gtk-update-icon-cache") and os.path.isdir(self.icons_dir) else None),
        ):
            if cmd:
                try:
                    subprocess.run(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=8,
                        check=False,
                    )
                except Exception:
                    pass
        return desktop_path

    def _find_extracted_binary(self, root_dir: str, binary_name: str) -> Optional[str]:
        candidates: list[str] = []
        for r, _dirs, files in os.walk(root_dir):
            for fn in files:
                if fn == binary_name:
                    candidates.append(os.path.join(r, fn))
        return candidates[0] if candidates else None

    def _install_extracted_icon(self, root_dir: str, app_entry: dict[str, Any]) -> tuple[str, str]:
        """Install icon from extracted archive, embedded store icons, or remote icon_url (converting webp->png)."""
        from utils import atomic_write_bytes

        app_id = str(app_entry["id"])
        icon_hint = str(app_entry.get("icon") or app_id)
        for ext, subdir in ((".svg", "scalable/apps"), (".png", "128x128/apps")):
            for r, _dirs, files in os.walk(root_dir):
                for fn in files:
                    low = fn.lower()
                    if low.endswith(ext) and (icon_hint.lower() in low or app_id.lower() in low):
                        src = os.path.join(r, fn)
                        dest_dir = os.path.join(self.icons_dir, subdir)
                        os.makedirs(dest_dir, exist_ok=True)
                        dest = os.path.join(dest_dir, f"sadeem-store-{app_id}{ext}")
                        with open(src, "rb") as rf:
                            atomic_write_bytes(dest, rf.read(), mode=0o644)
                        return dest, dest

        # Fallback 1: embedded store icon bundled with sadeem-store
        emb = str(app_entry.get("embedded_icon") or "").strip()
        if emb:
            emb_path = os.path.join(STORE_ICONS_DIR, os.path.basename(emb))
            if os.path.isfile(emb_path) and os.path.getsize(emb_path) > 0:
                ext = ".svg" if emb_path.lower().endswith(".svg") else ".png"
                subdir = "scalable/apps" if ext == ".svg" else "128x128/apps"
                dest_dir = os.path.join(self.icons_dir, subdir)
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, f"sadeem-store-{app_id}{ext}")
                with open(emb_path, "rb") as rf:
                    atomic_write_bytes(dest, rf.read(), mode=0o644)
                return dest, dest

        # Fallback 2: download remote icon_url (handles PNG/SVG/WebP cleanly for AppImages)
        icon_url = str(app_entry.get("icon_url") or "").strip()
        if icon_url.startswith(("https://", "http://")):
            try:
                req = urllib.request.Request(icon_url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw = resp.read(2 * 1024 * 1024)
                if raw and not raw[:64].lstrip().lower().startswith((b"<!doctype", b"<html")):
                    low_url = icon_url.lower().split("?", 1)[0]
                    if low_url.endswith(".svg") or b"<svg" in raw[:512].lower():
                        dest_dir = os.path.join(self.icons_dir, "scalable/apps")
                        os.makedirs(dest_dir, exist_ok=True)
                        dest = os.path.join(dest_dir, f"sadeem-store-{app_id}.svg")
                        atomic_write_bytes(dest, raw, mode=0o644)
                        return dest, dest
                    # Convert WebP/ICO/JPG to PNG if Pillow is available so GNOME Shell renders it crisply
                    if not low_url.endswith(".png"):
                        try:
                            import io
                            from PIL import Image

                            im = Image.open(io.BytesIO(raw)).convert("RGBA")
                            im.thumbnail((256, 256))
                            buf = io.BytesIO()
                            im.save(buf, format="PNG")
                            raw = buf.getvalue()
                        except Exception:
                            pass
                    dest_dir = os.path.join(self.icons_dir, "128x128/apps")
                    os.makedirs(dest_dir, exist_ok=True)
                    dest = os.path.join(dest_dir, f"sadeem-store-{app_id}.png")
                    atomic_write_bytes(dest, raw, mode=0o644)
                    return dest, dest
            except Exception:
                pass

        return icon_hint, ""

    def install_or_update(
        self,
        app_entry: dict[str, Any],
        task_ctx: Any,
        *,
        override_release: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Download, verify (Content-Length + SHA-256), extract safely, and register .desktop."""
        app_id = str(app_entry["id"])
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app identifier: {app_id!r}")

        task_ctx.log(f"Resolving latest release for {app_id}...")
        rel = override_release or self.resolve_latest_release(app_entry)
        url = str(rel.get("url") or "")
        if not url:
            raise RuntimeError(f"No downloadable release URL found for {app_id}")

        version = str(rel.get("version") or app_entry.get("version") or "latest")
        expected_size = int(rel.get("size") or 0) or None
        expected_sha = str(rel.get("sha256") or "") or None
        asset_name = str(rel.get("asset_name") or os.path.basename(url.split("?", 1)[0]) or f"{app_id}.bin")

        os.makedirs(self.apps_dir, exist_ok=True)
        app_install_dir = os.path.realpath(os.path.join(self.apps_dir, app_id))
        apps_root_real = os.path.realpath(self.apps_dir)
        if not app_install_dir.startswith(apps_root_real + os.sep):
            raise ValueError("Resolved install directory escapes apps root")

        with tempfile.TemporaryDirectory(prefix=f"sadeem-gh-{app_id}-") as tmpdir:
            dl_path = os.path.join(tmpdir, asset_name)
            task_ctx.log(f"Downloading {url}...")

            def _on_progress(downloaded: int, total: int, speed_mbps: float) -> None:
                frac = (downloaded / total) if total > 0 else 0.0
                task_ctx.set_progress(
                    frac * 0.85,
                    speed_mbps=speed_mbps,
                    downloaded_bytes=downloaded,
                    total_bytes=total,
                )

            def _on_retry(attempt: int, max_retries: int, delay: float, err: str) -> None:
                task_ctx.set_status("retrying", f"Retry {attempt}/{max_retries}")
                task_ctx.log(f"[network] {err} — retrying in {delay:.0f}s ({attempt}/{max_retries})")

            dl_info = download_file_verified(
                url,
                dl_path,
                expected_sha256=expected_sha,
                expected_size=expected_size,
                on_progress=_on_progress,
                on_retry=_on_retry,
                cancel_event=task_ctx.cancel_event,
            )
            task_ctx.log(f"Verified download: {dl_info['size']} bytes (sha256={dl_info['sha256'][:12]}...)")

            stage_dir = os.path.join(tmpdir, "staged")
            os.makedirs(stage_dir, exist_ok=True)
            low_name = asset_name.lower()

            if low_name.endswith((".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar")):
                task_ctx.log("Extracting tar archive safely...")
                safe_extract_tar(dl_path, stage_dir)
            elif low_name.endswith(".zip"):
                task_ctx.log("Extracting zip archive safely...")
                safe_extract_zip(dl_path, stage_dir)
            elif low_name.endswith(".appimage"):
                bin_base = str(app_entry.get("binary_name") or app_id)
                if not bin_base.lower().endswith(".appimage"):
                    bin_base = f"{bin_base}.AppImage"
                target_bin = os.path.join(stage_dir, bin_base)
                shutil.copy2(dl_path, target_bin)
                os.chmod(target_bin, 0o755)
            else:
                target_bin = os.path.join(stage_dir, str(app_entry.get("binary_name") or app_id))
                shutil.copy2(dl_path, target_bin)
                os.chmod(target_bin, 0o755)

            binary_name = str(app_entry.get("binary_name") or app_id)
            found_bin = self._find_extracted_binary(stage_dir, binary_name)
            if not found_bin:
                # Fallback: pick first executable/largest regular file if AppImage/single binary
                for r, _dirs, files in os.walk(stage_dir):
                    for fn in files:
                        cand = os.path.join(r, fn)
                        if fn.lower().endswith(".appimage") or os.access(cand, os.X_OK):
                            found_bin = cand
                            break
                    if found_bin:
                        break
            if not found_bin:
                raise RuntimeError(f"Executable {binary_name!r} not found in package")

            if os.path.exists(app_install_dir):
                shutil.rmtree(app_install_dir)
            shutil.copytree(stage_dir, app_install_dir, symlinks=True)

            rel_bin = os.path.relpath(found_bin, stage_dir)
            installed_exec = os.path.join(app_install_dir, rel_bin)
            os.chmod(installed_exec, 0o755)

            for extra in app_entry.get("extra_binaries") or []:
                ex_found = self._find_extracted_binary(app_install_dir, str(extra))
                if ex_found:
                    os.chmod(ex_found, 0o755)

            icon_value, icon_file = self._install_extracted_icon(app_install_dir, app_entry)
            desktop_path = self._create_desktop_entry(app_entry, installed_exec, icon_value)

            # Optional post-install user dirs & Flatpak OCI remote (e.g., ArtCraft Launcher on atomic OS)
            for udir in app_entry.get("ensure_user_dirs") or []:
                try:
                    os.makedirs(os.path.expanduser(str(udir)), exist_ok=True)
                except OSError:
                    pass
            fp_remote = app_entry.get("post_install_flatpak_remote")
            if isinstance(fp_remote, dict) and fp_remote.get("name") and fp_remote.get("url") and shutil.which("flatpak"):
                try:
                    task_ctx.log(f"Configuring user Flatpak remote '{fp_remote['name']}'...")
                    subprocess.run(
                        [
                            "flatpak",
                            "remote-add",
                            "--user",
                            "--if-not-exists",
                            str(fp_remote["name"]),
                            str(fp_remote["url"]),
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=25,
                        check=False,
                    )
                except Exception:
                    pass

            state = self._load_state()
            state[app_id] = {
                "id": app_id,
                "name": app_entry.get("name", app_id),
                "version": version,
                "sha256": dl_info["sha256"],
                "install_dir": app_install_dir,
                "exec_path": installed_exec,
                "desktop_file": desktop_path,
                "icon_file": icon_file,
            }
            self._save_state(state)

        self.db.upsert_apps(
            [
                {
                    **app_entry,
                    "version": version,
                    "install_size": self._dir_size(app_install_dir),
                    "releases": [
                        {
                            "version": version,
                            "date": str(rel.get("published_at") or ""),
                            "notes": str(rel.get("notes") or ""),
                        }
                    ],
                }
            ]
        )
        task_ctx.set_progress(1.0)
        task_ctx.log(f"Installed {app_id} v{version} in {app_install_dir}")
        return {"ok": True, "version": version}

    def uninstall(self, app_id: str, delete_data: bool = False, task_ctx: Any = None) -> dict[str, Any]:
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app identifier: {app_id!r}")

        state = self._load_state()
        entry = state.pop(app_id, None) or {}
        apps_root_real = os.path.realpath(self.apps_dir)
        app_dir = os.path.realpath(entry.get("install_dir") or os.path.join(self.apps_dir, app_id))
        if app_dir.startswith(apps_root_real + os.sep) and os.path.exists(app_dir):
            shutil.rmtree(app_dir)

        desktop_file = entry.get("desktop_file") or os.path.join(
            self.desktop_dir, f"sadeem-store-{app_id}.desktop"
        )
        desktop_real = os.path.realpath(desktop_file)
        if desktop_real.startswith(os.path.realpath(self.desktop_dir) + os.sep) and os.path.lexists(desktop_real):
            os.unlink(desktop_real)

        icon_file = entry.get("icon_file", "")
        if icon_file:
            icon_real = os.path.realpath(icon_file)
            if icon_real.startswith(os.path.realpath(self.icons_dir) + os.sep) and os.path.lexists(icon_real):
                os.unlink(icon_real)

        if delete_data:
            for data_pat in KNOWN_APP_DATA_DIRS.get(app_id, []):
                data_path = os.path.expanduser(data_pat)
                if os.path.isdir(data_path):
                    shutil.rmtree(data_path, ignore_errors=True)

        self._save_state(state)
        if task_ctx is not None:
            task_ctx.log(f"Uninstalled {app_id}")
        return {"ok": True}

    def launch_app(self, app_entry: dict[str, Any]) -> bool:
        app_id = str(app_entry.get("id", ""))
        installed = self.list_installed().get(app_id)
        exec_path = None
        desktop_file = ""
        if installed and os.path.isfile(installed.get("exec_path", "")):
            exec_path = installed["exec_path"]
            desktop_file = str(installed.get("desktop_file") or "")
        elif app_entry.get("system_binary") and os.path.isfile(str(app_entry["system_binary"])):
            exec_path = str(app_entry["system_binary"])
        if not exec_path:
            return False
        app_dir = os.path.dirname(os.path.abspath(exec_path))
        wrapper = os.path.join(app_dir, "sadeem-launch.sh")
        try:
            env = os.environ.copy()
            if os.path.isfile(wrapper) and os.access(wrapper, os.X_OK):
                cmd = [wrapper]
            else:
                if exec_path.lower().endswith(".appimage") and not _has_fuse2():
                    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
                cmd = [exec_path]
                if _needs_electron_no_sandbox(app_dir):
                    cmd.append("--no-sandbox")
            subprocess.Popen(
                cmd,
                cwd=app_dir if os.path.isdir(app_dir) else None,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )
            return True
        except Exception:
            return False
