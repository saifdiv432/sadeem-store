# -*- coding: utf-8 -*-
"""Distrobox container recipe backend (sadeem-box .rpm/.deb + guided DaVinci Resolve)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable, Optional

from db import StoreDB
from utils import (
    atomic_write_json,
    download_file_verified,
    run_command_with_network_retry,
    run_streaming_command,
    safe_extract_zip,
    validate_app_id,
    wait_for_network_recovery,
)

DEFAULT_BASE_DIR = os.path.expanduser("~/.local/share/sadeem-store")
VALID_CONTAINER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")

DAVINCI_DEPS = [
    "mesa-libGLU",
    "libxcrypt-compat",
    "fuse-libs",
    "libcurl",
    "libXrandr",
    "libXinerama",
    "libXcursor",
    "alsa-lib",
    "vulkan-loader",
    "pciutils",
    "apr",
    "apr-util",
    "mesa-dri-drivers",
    "zlib-ng-compat",
]

DAVINCI_AMD_OPENCL_DEPS = [
    "rocm-opencl",
]

DAVINCI_CONFLICTING_LIBS = [
    "libglib-2.0.so*",
    "libgio-2.0.so*",
    "libgmodule-2.0.so*",
    "libgobject-2.0.so*",
    "libpango-1.0.so*",
    "libpangocairo-1.0.so*",
    "libpangoft2-1.0.so*",
]


def find_downloaded_davinci_zip() -> Optional[str]:
    """Scan user Downloads folders for an official Blackmagic DaVinci Resolve Linux .zip archive."""
    search_dirs: list[str] = []
    try:
        from gi.repository import GLib  # type: ignore

        dl = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if dl:
            search_dirs.append(dl)
    except Exception:
        pass
    for fallback in ("~/Downloads", "~/التنزيلات"):
        p = os.path.expanduser(fallback)
        if p not in search_dirs:
            search_dirs.append(p)

    candidates: list[tuple[float, str]] = []
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        try:
            for fn in os.listdir(d):
                low = fn.lower()
                if low.endswith(".zip") and "davinci" in low and "resolve" in low and "linux" in low:
                    fp = os.path.join(d, fn)
                    if os.path.isfile(fp) and os.path.getsize(fp) > 10 * 1024 * 1024:
                        candidates.append((os.path.getmtime(fp), fp))
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]

KNOWN_CONTAINER_DATA_DIRS = {
    "davinci-resolve": ["~/.local/share/DaVinciResolve"],
}


def validate_container_name(name: str) -> str:
    if not isinstance(name, str) or not VALID_CONTAINER_RE.fullmatch(name.strip()):
        raise ValueError(f"Invalid Distrobox container name: {name!r}")
    return name.strip()


def ensure_exported_desktop_wm_class(
    container_name: str,
    export_app: str,
    desktop_dir: Optional[str] = None,
) -> int:
    """Ensure distrobox-exported host .desktop files carry StartupWMClass for GNOME/Wayland icon matching."""
    apps_dir = os.path.abspath(os.path.expanduser(desktop_dir or "~/.local/share/applications"))
    if not os.path.isdir(apps_dir):
        return 0
    prefix = f"{container_name}-"
    base_hint = os.path.basename(str(export_app or "").strip())
    if base_hint.endswith(".desktop"):
        base_hint = base_hint[:-8]
    fixed = 0
    try:
        entries = sorted(os.listdir(apps_dir))
    except OSError:
        return 0
    for fn in entries:
        if not fn.startswith(prefix) or not fn.endswith(".desktop"):
            continue
        orig_stem = fn[len(prefix):-8]
        if base_hint and orig_stem.lower() != base_hint.lower() and base_hint.lower() not in orig_stem.lower():
            continue
        fp = os.path.join(apps_dir, fn)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        in_main = False
        has_wm = False
        insert_idx = len(lines)
        for idx, raw in enumerate(lines):
            s = raw.strip()
            if s.startswith("[") and s.endswith("]"):
                if s == "[Desktop Entry]":
                    in_main = True
                    continue
                if in_main:
                    insert_idx = idx
                    break
            elif in_main and s.startswith("StartupWMClass=") and s.split("=", 1)[1].strip():
                has_wm = True
                break
        if has_wm or not orig_stem:
            continue
        new_lines = lines[:insert_idx] + [f"StartupWMClass={orig_stem}"] + lines[insert_idx:]
        try:
            with open(fp, "w", encoding="utf-8") as f:
                f.write("\n".join(new_lines) + "\n")
            fixed += 1
        except OSError:
            pass
    return fixed


class DistroboxBackend:
    """Manage Distrobox recipe installations, updates, exports, and removals."""

    def __init__(
        self,
        db: StoreDB,
        *,
        base_dir: str = DEFAULT_BASE_DIR,
        cmd_runner: Optional[Callable[[list[str], int], subprocess.CompletedProcess[str]]] = None,
        streaming_runner: Optional[Callable[..., tuple[int, str]]] = None,
    ) -> None:
        self.db = db
        self.base_dir = os.path.abspath(os.path.expanduser(base_dir))
        self.state_file = os.path.join(self.base_dir, "distrobox_installed.json")
        self._cmd_runner = cmd_runner
        self._streaming_runner = streaming_runner or run_streaming_command

    def has_distrobox(self) -> bool:
        return self._cmd_runner is not None or shutil.which("distrobox") is not None

    def _run_sync(self, argv: list[str], timeout: int = 12) -> subprocess.CompletedProcess[str]:
        if self._cmd_runner is not None:
            return self._cmd_runner(argv, timeout)
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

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

    def list_installed(self) -> dict[str, dict[str, Any]]:
        state = self._load_state()
        out: dict[str, dict[str, Any]] = {}
        for aid, entry in state.items():
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            item["backend"] = "distrobox"
            item["source_label"] = "Distrobox"
            out[aid] = item
        return out

    def is_installed(self, app_id: str) -> bool:
        return app_id in self.list_installed()

    def check_updates(self, catalog_apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Check for available package updates inside Distrobox containers for installed rpm/deb recipes."""
        installed = self.list_installed()
        if not installed:
            return []
        by_id = {str(a.get("id")): a for a in catalog_apps}
        updates: list[dict[str, Any]] = []
        # Group installed rpm_deb apps by container_name so we only enter each container once
        by_box: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for aid, entry in installed.items():
            if entry.get("recipe_type") != "rpm_deb":
                continue
            cname = str(entry.get("container_name") or "").strip()
            pkg = str(entry.get("package_name") or "").strip()
            if cname and pkg:
                by_box.setdefault(cname, []).append((aid, entry))
        for cname, entries in by_box.items():
            if not self.container_exists(cname):
                continue
            pkgs = [str(e.get("package_name")) for _, e in entries if e.get("package_name")]
            if not pkgs:
                continue
            try:
                res = self._run_sync(["distrobox", "enter", cname, "--", "dnf", "check-update", "-q", *pkgs], 35)
                # dnf check-update returns 100 when updates are available
                if res.returncode == 100 and res.stdout:
                    avail_lines = res.stdout.splitlines()
                    for aid, entry in entries:
                        pname = str(entry.get("package_name") or "")
                        for ln in avail_lines:
                            parts = ln.split()
                            if parts and parts[0].split(".", 1)[0] == pname:
                                cat_app = by_id.get(aid, {})
                                updates.append({
                                    "id": aid,
                                    "name": cat_app.get("name") or entry.get("name") or aid,
                                    "name_ar": cat_app.get("name_ar") or "",
                                    "backend": "distrobox",
                                    "source_label": "Distrobox",
                                    "new_version": parts[1] if len(parts) > 1 else "latest",
                                    "version": entry.get("version") or "",
                                })
                                break
            except Exception:
                continue
        return updates

    def container_exists(self, container_name: str) -> bool:
        cname = validate_container_name(container_name)
        try:
            res = self._run_sync(["podman", "container", "exists", cname], 10)
            if res.returncode == 0:
                return True
        except Exception:
            pass
        try:
            res2 = self._run_sync(["distrobox", "list", "--no-color"], 10)
            if res2.returncode == 0:
                for line in (res2.stdout or "").splitlines():
                    cols = [c.strip() for c in line.split("|")]
                    if len(cols) >= 2 and cols[1] == cname:
                        return True
        except Exception:
            pass
        return False

    def ensure_container(
        self,
        container_name: str,
        image: str,
        task_ctx: Any,
        *,
        nvidia: Optional[bool] = None,
    ) -> None:
        cname = validate_container_name(container_name)
        if self.container_exists(cname):
            task_ctx.log(f"Using existing Distrobox container '{cname}'.")
            return

        if nvidia is None:
            nvidia = os.path.exists("/sys/module/nvidia")

        argv = ["distrobox", "create", "--name", cname, "--image", image, "--yes"]
        if nvidia:
            argv.append("--nvidia")

        task_ctx.log(f"Creating Distrobox container '{cname}' ({image})...")
        rc, out = self._streaming_runner(argv, on_line=task_ctx.log, cancel_event=task_ctx.cancel_event)
        if rc != 0:
            raise RuntimeError(
                f"Failed to create Distrobox container '{cname}' ({rc}): {out.splitlines()[-1] if out else ''}"
            )

    def _run_in_container(
        self,
        container_name: str,
        cmd_argv: list[str],
        task_ctx: Any,
    ) -> tuple[int, str]:
        cname = validate_container_name(container_name)
        argv = ["distrobox", "enter", cname, "--", *cmd_argv]
        return self._streaming_runner(argv, on_line=task_ctx.log, cancel_event=task_ctx.cancel_event)

    def install_davinci_resolve(
        self,
        app_entry: dict[str, Any],
        zip_path: str,
        task_ctx: Any,
    ) -> dict[str, Any]:
        """Guided DaVinci Resolve installation from the user's downloaded Blackmagic .zip."""
        app_id = str(app_entry.get("id") or "davinci-resolve")
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app_id: {app_id!r}")

        zip_abs = os.path.abspath(os.path.expanduser(zip_path))
        if not os.path.isfile(zip_abs) or not zip_abs.lower().endswith(".zip"):
            raise ValueError("Please select a valid DaVinci Resolve .zip installer archive.")

        meta = app_entry.get("metadata") or {}
        cname = validate_container_name(str(meta.get("container_name") or "davincibox"))
        image = str(meta.get("container_image") or "quay.io/fedora/fedora:45")
        export_app = str(meta.get("export_app") or "davinci-resolve")

        task_ctx.set_progress(0.08)
        self.ensure_container(cname, image, task_ctx)
        task_ctx.set_progress(0.25)

        task_ctx.log("Installing GPU & compatibility runtime dependencies inside container...")
        deps = list(DAVINCI_DEPS)
        rc_deps, out_deps = self._run_in_container(
            cname,
            ["sudo", "dnf", "install", "-y", "--skip-unavailable", *deps],
            task_ctx,
        )
        if rc_deps != 0:
            raise RuntimeError(
                f"Failed installing DaVinci dependencies ({rc_deps}): {out_deps.splitlines()[-1] if out_deps else ''}"
            )
        # Best-effort AMD OpenCL/ROCm support when an AMD GPU is present without NVIDIA
        if not os.path.exists("/sys/module/nvidia") and (
            os.path.exists("/sys/class/kfd") or os.path.exists("/sys/module/amdgpu")
        ):
            task_ctx.log("AMD GPU detected — installing ROCm OpenCL runtime inside davincibox...")
            self._run_in_container(
                cname,
                ["sudo", "dnf", "install", "-y", "--skip-unavailable", *DAVINCI_AMD_OPENCL_DEPS],
                task_ctx,
            )
        task_ctx.set_progress(0.50)

        stage_base = os.path.join(self.base_dir, "tmp")
        os.makedirs(stage_base, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="davinci-", dir=stage_base) as tmpdir:
            task_ctx.log("Extracting Blackmagic archive safely (Zip Slip protected)...")
            safe_extract_zip(zip_abs, tmpdir)

            installer_run: Optional[str] = None
            for root, _dirs, files in os.walk(tmpdir):
                for fn in files:
                    if fn.lower().endswith(".run") and "davinci" in fn.lower():
                        installer_run = os.path.join(root, fn)
                        break
                if installer_run:
                    break
            if not installer_run:
                raise RuntimeError("DaVinci Resolve .run installer was not found inside the selected .zip.")

            os.chmod(installer_run, 0o755)
            task_ctx.set_progress(0.65)
            task_ctx.log(f"Running {os.path.basename(installer_run)} inside {cname}...")
            rc_inst, out_inst = self._run_in_container(
                cname,
                ["sudo", "env", "SKIP_PACKAGE_CHECK=1", installer_run, "-i", "-y"],
                task_ctx,
            )
            if rc_inst != 0:
                raise RuntimeError(
                    f"DaVinci Resolve installer failed ({rc_inst}): {out_inst.splitlines()[-1] if out_inst else ''}"
                )

        task_ctx.set_progress(0.84)
        task_ctx.log("Applying Fedora 45 GLib/Pango compatibility fix for /opt/resolve/libs...")
        lib_patterns = " ".join(DAVINCI_CONFLICTING_LIBS)
        fix_cmd = (
            "if [ -d /opt/resolve/libs ]; then "
            "mkdir -p /opt/resolve/libs/disabled-libraries; "
            f"for p in {lib_patterns}; do "
            "mv -f /opt/resolve/libs/$p /opt/resolve/libs/disabled-libraries/ 2>/dev/null || true; "
            "done; fi"
        )
        self._run_in_container(cname, ["sudo", "sh", "-c", fix_cmd], task_ctx)

        task_ctx.set_progress(0.90)
        task_ctx.log("Exporting DaVinci Resolve desktop launcher (clean name without container suffix)...")
        rc_exp, out_exp = self._run_in_container(
            cname,
            ["distrobox-export", "--app", "/usr/share/applications/com.blackmagicdesign.resolve.desktop", "--export-label", "none"],
            task_ctx,
        )
        if rc_exp != 0:
            rc_exp, out_exp = self._run_in_container(
                cname,
                ["distrobox-export", "--app", export_app, "--export-label", "none"],
                task_ctx,
            )
        if rc_exp != 0:
            task_ctx.log(f"Warning: distrobox-export returned {rc_exp}: {out_exp}")
        else:
            ensure_exported_desktop_wm_class(cname, "com.blackmagicdesign.resolve")
            ensure_exported_desktop_wm_class(cname, export_app)

        state = self._load_state()
        state[app_id] = {
            "id": app_id,
            "name": app_entry.get("name", "DaVinci Resolve"),
            "version": str(app_entry.get("version") or "19"),
            "container_name": cname,
            "export_app": export_app,
            "recipe_type": "davinci_resolve",
            "dedicated_container": True,
        }
        self._save_state(state)
        task_ctx.set_progress(1.0)
        return {"ok": True}

    def install_rpm_deb_recipe(
        self,
        app_entry: dict[str, Any],
        task_ctx: Any,
        *,
        local_package_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Install an external .rpm/.deb recipe cleanly inside sadeem-box."""
        app_id = str(app_entry["id"])
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app_id: {app_id!r}")

        meta = app_entry.get("metadata") or {}
        cname = validate_container_name(str(meta.get("container_name") or "sadeem-box"))
        image = str(meta.get("container_image") or "registry.fedoraproject.org/fedora-toolbox:45")
        pkg_fmt = str(meta.get("package_format") or "rpm").lower()
        export_app = str(meta.get("export_app") or app_id)
        pkg_name = str(meta.get("package_name") or export_app)
        pkg_url = str(meta.get("package_url") or "")

        self.ensure_container(cname, image, task_ctx)
        task_ctx.set_progress(0.25)

        stage_base = os.path.join(self.base_dir, "tmp")
        os.makedirs(stage_base, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix=f"sbox-{app_id}-", dir=stage_base) as tmpdir:
            if local_package_path:
                pkg_file = os.path.abspath(os.path.expanduser(local_package_path))
                if not os.path.isfile(pkg_file):
                    raise FileNotFoundError(f"Package not found: {pkg_file}")
            elif pkg_url:
                ext = ".deb" if pkg_fmt == "deb" else ".rpm"
                pkg_file = os.path.join(tmpdir, f"{app_id}{ext}")
                expected_sha = str(app_entry.get("expected_sha256") or "").strip() or None
                task_ctx.log(f"Downloading {pkg_url}...")
                download_file_verified(
                    pkg_url,
                    pkg_file,
                    expected_sha256=expected_sha,
                    on_progress=lambda dl, tot, spd: task_ctx.set_progress(
                        0.25 + (0.45 * (dl / tot)) if tot > 0 else 0.4,
                        speed_mbps=spd,
                        downloaded_bytes=dl,
                        total_bytes=tot,
                    ),
                    cancel_event=task_ctx.cancel_event,
                )
                if pkg_fmt == "rpm":
                    rc_chk, out_chk = self._run_in_container(cname, ["rpm", "-K", "--nosignature", pkg_file], task_ctx)
                    if rc_chk != 0:
                        raise RuntimeError(
                            f"Downloaded RPM integrity check failed ({rc_chk}): {out_chk.splitlines()[-1] if out_chk else ''}"
                        )
            else:
                raise RuntimeError(f"No package URL or local file provided for {app_id}")

            task_ctx.set_progress(0.75)
            if pkg_fmt == "deb":
                cmd = ["sudo", "apt-get", "install", "-y", pkg_file]
            else:
                cmd = ["sudo", "dnf", "install", "-y", pkg_file]
            rc, out = self._run_in_container(cname, cmd, task_ctx)
            if rc != 0:
                raise RuntimeError(
                    f"Container package install failed ({rc}): {out.splitlines()[-1] if out else ''}"
                )

        rc_exp, _ = self._run_in_container(
            cname,
            ["distrobox-export", "--app", export_app, "--export-label", "none"],
            task_ctx,
        )
        if rc_exp != 0:
            task_ctx.log(f"Warning: distrobox-export for {export_app} returned {rc_exp}")
        else:
            ensure_exported_desktop_wm_class(cname, export_app)

        state = self._load_state()
        state[app_id] = {
            "id": app_id,
            "name": app_entry.get("name", app_id),
            "version": str(app_entry.get("version") or "latest"),
            "container_name": cname,
            "export_app": export_app,
            "package_name": pkg_name,
            "package_format": pkg_fmt,
            "recipe_type": "rpm_deb",
            "dedicated_container": False,
        }
        self._save_state(state)
        task_ctx.set_progress(1.0)
        return {"ok": True}

    def update_app(self, app_entry: dict[str, Any], task_ctx: Any) -> dict[str, Any]:
        app_id = str(app_entry.get("id", ""))
        installed = self.list_installed().get(app_id) or {}
        cname = validate_container_name(
            str(installed.get("container_name") or (app_entry.get("metadata") or {}).get("container_name") or "sadeem-box")
        )

        def _run_once(_attempt: int) -> tuple[int, str]:
            return self._streaming_runner(
                ["distrobox", "upgrade", cname],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )

        rc, out = run_command_with_network_retry(
            _run_once,
            task_ctx.is_cancelled,
            wait_fn=lambda delay: wait_for_network_recovery(
                cancel_check=task_ctx.is_cancelled,
                backoff_sec=delay,
                cancel_event=task_ctx.cancel_event,
            ),
        )
        if rc != 0:
            raise RuntimeError(f"distrobox upgrade {cname} failed ({rc}): {out.splitlines()[-1] if out else ''}")
        return {"ok": True}

    def uninstall(
        self,
        app_id: str,
        delete_data: bool = False,
        task_ctx: Any = None,
    ) -> dict[str, Any]:
        if not validate_app_id(app_id):
            raise ValueError(f"Invalid app_id: {app_id!r}")

        state = self._load_state()
        entry = state.pop(app_id, None) or {}
        cname = str(entry.get("container_name") or "")
        export_app = str(entry.get("export_app") or app_id)

        if cname and VALID_CONTAINER_RE.fullmatch(cname):
            if self.container_exists(cname):
                self._streaming_runner(
                    ["distrobox", "enter", cname, "--", "distrobox-export", "--app", export_app, "--delete"],
                    on_line=(task_ctx.log if task_ctx else None),
                    cancel_event=(task_ctx.cancel_event if task_ctx else None),
                )
                if entry.get("dedicated_container"):
                    self._streaming_runner(
                        ["distrobox", "rm", "-f", cname],
                        on_line=(task_ctx.log if task_ctx else None),
                        cancel_event=(task_ctx.cancel_event if task_ctx else None),
                    )
                elif entry.get("package_name") and validate_app_id(str(entry["package_name"])):
                    rm_cmd = (
                        ["sudo", "apt-get", "remove", "-y", str(entry["package_name"])]
                        if entry.get("package_format") == "deb"
                        else ["sudo", "dnf", "remove", "-y", str(entry["package_name"])]
                    )
                    self._run_in_container(cname, rm_cmd, task_ctx) if task_ctx else self._run_sync(
                        ["distrobox", "enter", cname, "--", *rm_cmd], 30
                    )

        if delete_data:
            for dpat in KNOWN_CONTAINER_DATA_DIRS.get(app_id, []):
                dp = os.path.expanduser(dpat)
                if os.path.isdir(dp):
                    shutil.rmtree(dp, ignore_errors=True)

        self._save_state(state)
        return {"ok": True}

    def launch_app(self, app_entry: dict[str, Any]) -> bool:
        app_id = str(app_entry.get("id", ""))
        entry = self.list_installed().get(app_id)
        if not entry:
            return False
        cname = str(entry.get("container_name") or "sadeem-box")
        export_app = str(entry.get("export_app") or app_id)
        try:
            subprocess.Popen(
                ["distrobox", "enter", cname, "--", export_app],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except Exception:
            return False
