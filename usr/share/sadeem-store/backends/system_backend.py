# -*- coding: utf-8 -*-
"""Independent System (rpm-ostree without pkexec) and Firmware (fwupdmgr) update engine."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Optional

from utils import (
    run_command_with_network_retry,
    run_streaming_command,
    wait_for_network_recovery,
)

_OSTREE_PCT_RE = re.compile(r"(\d{1,3})\s*%")


class SystemBackend:
    """Manage atomic OS image updates (rpm-ostree) and firmware updates (fwupdmgr)."""

    def __init__(
        self,
        *,
        cmd_runner: Optional[Callable[[list[str], int], subprocess.CompletedProcess[str]]] = None,
    ) -> None:
        self._cmd_runner = cmd_runner

    def _run_sync(self, argv: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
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

    def has_rpm_ostree(self) -> bool:
        return self._cmd_runner is not None or shutil.which("rpm-ostree") is not None

    def has_fwupdmgr(self) -> bool:
        return self._cmd_runner is not None or shutil.which("fwupdmgr") is not None

    def get_ostree_status_json(self) -> dict[str, Any]:
        if not self.has_rpm_ostree():
            return {}
        try:
            res = self._run_sync(["rpm-ostree", "status", "--json"], 10)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def has_pending_reboot(self) -> bool:
        """Return True when rpm-ostree has a staged deployment waiting for reboot."""
        data = self.get_ostree_status_json()
        deployments = data.get("deployments") or []
        if isinstance(deployments, list) and deployments:
            first = deployments[0]
            if isinstance(first, dict) and first.get("booted") is False:
                return True
            for d in deployments:
                if isinstance(d, dict) and d.get("staged") is True:
                    return True
        return False

    def is_sadeem_system_busy(self) -> bool:
        """Check if sadeem-system or sadeem-flatpak-setup.service is actively running."""
        try:
            res = self._run_sync(
                ["systemctl", "is-active", "sadeem-flatpak-setup.service"],
                5,
            )
            if res.stdout.strip().lower() in ("active", "activating"):
                return True
        except Exception:
            pass

        try:
            my_pid = os.getpid()
            res_ps = self._run_sync(["ps", "-eo", "pid,args"], 5)
            for line in res_ps.stdout.splitlines():
                parts = line.strip().split(None, 1)
                if len(parts) < 2 or not parts[0].isdigit():
                    continue
                if int(parts[0]) == my_pid:
                    continue
                cmd = parts[1]
                if "sadeem-system" in cmd and "--background-update-check" not in cmd:
                    # Active sadeem-system GUI/CLI could run conflicting ostree/driver changes
                    # only block if an rpm-ostree transaction or sadeem-updater is active;
                    # still expose conflict if sadeem-updater is running.
                    pass
                if "/usr/bin/sadeem-updater" in cmd or "/usr/bin/sadeem-flatpak-setup" in cmd:
                    return True
        except Exception:
            pass
        return False

    def is_rpm_ostree_busy(self) -> bool:
        """Check if rpm-ostree daemon currently has an active transaction."""
        data = self.get_ostree_status_json()
        if data.get("transaction") is not None:
            return True
        return False

    def check_conflict_guard(self) -> str:
        """
        Return:
          'busy'            -> rpm-ostree or sadeem-system/updater transaction active
          'pending_reboot'  -> staged deployment awaiting reboot
          'ready'           -> safe to run system update
        """
        if self.is_rpm_ostree_busy() or self.is_sadeem_system_busy():
            return "busy"
        if self.has_pending_reboot():
            return "pending_reboot"
        return "ready"

    def get_booted_info(self) -> dict[str, str]:
        data = self.get_ostree_status_json()
        for d in data.get("deployments") or []:
            if isinstance(d, dict) and d.get("booted"):
                meta = d.get("base-commit-meta") or {}
                return {
                    "version": str(d.get("version") or meta.get("version") or ""),
                    "origin": str(d.get("container-image-reference") or d.get("origin") or ""),
                    "digest": str(d.get("container-image-reference-digest") or ""),
                }
        return {"version": "", "origin": "", "digest": ""}

    def check_updates(self) -> dict[str, Any]:
        """Check rpm-ostree image updates and fwupd firmware updates non-destructively."""
        guard = self.check_conflict_guard()
        booted = self.get_booted_info()
        ostree_available = False
        ostree_changelog: list[str] = []
        firmware_updates: list[dict[str, str]] = []

        if self.has_rpm_ostree() and guard == "ready":
            try:
                res = self._run_sync(["rpm-ostree", "upgrade", "--check"], 45)
                out = (res.stdout or "") + "\n" + (res.stderr or "")
                lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
                low = out.lower()
                if "no updates available" not in low and res.returncode == 0:
                    for ln in lines:
                        if any(k in ln.lower() for k in ("upgraded:", "added:", "removed:", "diff:", "available", "version:")):
                            ostree_available = True
                        ostree_changelog.append(ln)
            except Exception:
                pass

        if self.has_fwupdmgr():
            try:
                res_fw = self._run_sync(["fwupdmgr", "get-updates", "--json"], 20)
                if res_fw.returncode == 0 and res_fw.stdout.strip():
                    fw_data = json.loads(res_fw.stdout)
                    for dev in fw_data.get("Devices") or []:
                        releases = dev.get("Releases") or []
                        if releases:
                            rel = releases[0]
                            firmware_updates.append(
                                {
                                    "device": str(dev.get("Name") or "Hardware Device"),
                                    "version": str(rel.get("Version") or ""),
                                    "summary": str(rel.get("Summary") or ""),
                                }
                            )
            except Exception:
                pass

        return {
            "guard": guard,
            "booted": booted,
            "ostree_available": ostree_available,
            "changelog": ostree_changelog[:60],
            "firmware_updates": firmware_updates,
            "has_updates": ostree_available or bool(firmware_updates),
        }

    def run_system_upgrade(self, task_ctx: Any) -> dict[str, Any]:
        """Execute `rpm-ostree upgrade` directly (without pkexec; relies on 49-sadeem-updater.rules)."""
        guard = self.check_conflict_guard()
        if guard == "busy":
            raise RuntimeError("System update blocked: another rpm-ostree or sadeem-system transaction is active")
        if guard == "pending_reboot":
            return {"ok": True, "reboot_required": True, "message": "Pending reboot already staged"}

        def _run_once(_attempt: int) -> tuple[int, str]:
            def _on_line(line: str) -> None:
                task_ctx.log(line)
                m = _OSTREE_PCT_RE.search(line)
                if m:
                    pct = max(0, min(100, int(m.group(1))))
                    task_ctx.set_progress(pct / 100.0)

            return run_streaming_command(
                ["rpm-ostree", "upgrade"],
                on_line=_on_line,
                cancel_event=task_ctx.cancel_event,
            )

        def _on_retry(attempt: int, max_attempts: int, delay: float) -> None:
            task_ctx.set_status("retrying", f"Retry {attempt}/{max_attempts} ({delay:.0f}s)")
            task_ctx.log(f"[network] rpm-ostree interrupted; waiting {delay:.0f}s ({attempt}/{max_attempts})...")

        def _wait(delay: float) -> bool:
            return wait_for_network_recovery(
                cancel_check=task_ctx.is_cancelled,
                backoff_sec=delay,
                cancel_event=task_ctx.cancel_event,
            )

        rc, out = run_command_with_network_retry(
            _run_once,
            task_ctx.is_cancelled,
            on_retry_wait=_on_retry,
            wait_fn=_wait,
        )
        if task_ctx.is_cancelled():
            self.cancel_upgrade()
            raise RuntimeError("System upgrade cancelled")
        if rc != 0:
            raise RuntimeError(f"rpm-ostree upgrade failed ({rc}): {out.splitlines()[-1] if out else ''}")

        reboot_needed = self.has_pending_reboot() or ("changes queued for next boot" in out.lower())

        if self.has_fwupdmgr() and not task_ctx.is_cancelled():
            task_ctx.log("Checking device firmware updates (fwupdmgr)...")
            rc_fw, out_fw = run_streaming_command(
                ["fwupdmgr", "update", "-y", "--no-reboot-check"],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )
            if rc_fw == 0 and "successfully installed" in out_fw.lower():
                reboot_needed = True

        return {"ok": True, "reboot_required": reboot_needed}

    def cancel_upgrade(self) -> bool:
        """Cancel active rpm-ostree transaction directly without pkexec."""
        if not self.has_rpm_ostree():
            return False
        res = self._run_sync(["rpm-ostree", "cancel"], 10)
        return res.returncode == 0

    def cleanup_cache(self) -> bool:
        """Clean pending/metadata rpm-ostree cache directly without pkexec."""
        if not self.has_rpm_ostree():
            return False
        res = self._run_sync(["rpm-ostree", "cleanup", "-m"], 20)
        return res.returncode == 0

    def trigger_reboot(self) -> bool:
        try:
            subprocess.Popen(
                ["systemctl", "reboot"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except Exception:
            return False
