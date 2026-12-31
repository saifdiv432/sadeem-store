# -*- coding: utf-8 -*-
"""Independent System (rpm-ostree without pkexec) and Firmware (fwupdmgr) update engine."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

from i18n import t
from utils import (
    run_command_with_network_retry,
    run_pty_streaming_command,
    run_streaming_command,
    wait_for_network_recovery,
)

_OSTREE_PCT_RE = re.compile(r"(\d{1,3})(?:\.\d+)?\s*%")
_LAYER_RE = re.compile(
    r"\[(\d+)\s*/\s*(\d+)\]\s*(?:Fetching\s+(?:ostree\s+chunk|layer)|Downloading(?:\s+\S+)?)(?:\s+(\S+))?(?:\s*\(([^)]+)\))?",
    re.IGNORECASE,
)
_BARE_FETCH_RE = re.compile(r"Fetching\s+(?:ostree\s+chunk|layer)\s+(\S+)(?:\s*\(([^)]+)\))?", re.IGNORECASE)
_NEED_RE = re.compile(r"(?:layers|chunks|ostree chunks)\s+needed:\s*(\d+)(?:\s*\(([^)]+)\))?", re.IGNORECASE)
_BRAILLE_PREFIX_RE = re.compile(r"^[\u2800-\u28ff\\|/\-\s]+")
_RECEIVING_RE = re.compile(r"Receiving\s+(?:objects|delta parts):\s*(\d{1,3})%", re.IGNORECASE)
_BYTE_RATIO_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(B|kB|KB|KiB|MB|MiB|GB|GiB)\s*/\s*(\d+(?:\.\d+)?)\s*(B|kB|KB|KiB|MB|MiB|GB|GiB)",
    re.IGNORECASE,
)
_SIZE_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(B|kB|KB|KiB|MB|MiB|GB|GiB)\b", re.IGNORECASE)
_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kB|KB|KiB|MB|MiB|GB|GiB)/s", re.IGNORECASE)


def _unit_to_bytes(val_str: str, unit: str) -> int:
    val = float(val_str)
    u = unit.lower()
    if u in ("gib",):
        return int(val * (1024 ** 3))
    if u in ("gb",):
        return int(val * (1000 ** 3))
    if u in ("mib",):
        return int(val * (1024 ** 2))
    if u in ("mb",):
        return int(val * (1000 ** 2))
    if u in ("kib",):
        return int(val * 1024)
    if u in ("kb",):
        return int(val * 1000)
    return int(val)


def _to_mbps(val_str: str, unit: str) -> float:
    b_per_sec = _unit_to_bytes(val_str, unit)
    return b_per_sec / (1000.0 * 1000.0)


def classify_ostree_transaction(tx: Any) -> str:
    """
    Classify `rpm-ostree status --json` `transaction` field:
      - 'none'     -> no active transaction
      - 'readonly' -> check/metadata refresh (`upgrade --check`, `refresh-md`)
      - 'active'   -> mutating/blocking transaction
    """
    if tx is None or tx == "" or tx == []:
        return "none"
    if isinstance(tx, (list, tuple)):
        tx_text = " ".join(str(x) for x in tx if x is not None).strip().lower()
    else:
        tx_text = str(tx).strip().lower()
    if not tx_text or tx_text == "none":
        return "none"
    if any(k in tx_text for k in ("--check", "refresh-md", "refreshmd")):
        return "readonly"
    return "active"


class OstreeProgressTracker:
    """Monotonic, stateful live progress & stage translator for `rpm-ostree upgrade` output."""

    def __init__(self) -> None:
        self.fraction: float = 0.03
        self.stage: str = "connecting"
        self.message: str = t("updates_stage_connecting")
        self.current_layer: int = 0
        self.total_layers: int = 0
        self.layer_size_str: str = ""
        self.last_chunk_hash: str = ""
        self.downloaded_bytes: int = 0
        self.total_bytes: int = 0
        self.total_download_bytes: int = 0
        self.completed_layer_bytes: int = 0
        self.active_layer_bytes: int = 0
        self._active_layer_key: int = 0
        self.speed_mbps: float = 0.0

    def _advance(self, new_frac: float, message: Optional[str] = None) -> dict[str, Any]:
        self.fraction = max(self.fraction, max(0.0, min(1.0, float(new_frac))))
        if message:
            self.message = message
        return {
            "fraction": self.fraction,
            "stage": self.stage,
            "message": self.message,
            "current_layer": self.current_layer,
            "total_layers": self.total_layers,
            "layer_size": self.layer_size_str,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "speed_mbps": self.speed_mbps,
        }

    def feed_line(self, line: str) -> Optional[dict[str, Any]]:
        clean = (line or "").strip()
        if not clean:
            return None
        low = clean.lower()

        m_spd = _SPEED_RE.search(clean)
        if m_spd:
            self.speed_mbps = _to_mbps(m_spd.group(1), m_spd.group(2))

        m_ratio = _BYTE_RATIO_RE.search(clean)
        if m_ratio:
            self.downloaded_bytes = _unit_to_bytes(m_ratio.group(1), m_ratio.group(2))
            self.total_bytes = _unit_to_bytes(m_ratio.group(3), m_ratio.group(4))

        # Stage 6: Completion
        if any(
            k in low
            for k in (
                "changes queued for next boot",
                'run "systemctl reboot"',
                "systemctl reboot",
                "upgrade complete",
                "transaction complete",
                "no upgrade available",
                "no updates available",
            )
        ):
            self.stage = "complete"
            msg = (
                t("updates_sys_none")
                if ("no upgrade available" in low or "no updates available" in low)
                else t("updates_stage_complete")
            )
            return self._advance(1.0, msg)

        # Stage 5: Staging deployment
        if any(k in low for k in ("staging deployment", "writing deployment", "writing objects", "writing ostree commit", "writing rpmdb", "deploying")):
            self.stage = "staging"
            is_done = "done" in low or "✔" in clean
            return self._advance(0.96 if is_done else 0.92, t("updates_stage_staging"))

        # Stage 4: Pre / Post scripts & kernel/initramfs hooks
        if any(
            k in low
            for k in (
                "running pre",
                "running post",
                "running %post",
                "executing %post",
                "running posttrans",
                "akmod",
                "dracut",
                "initramfs",
                "building kernel modules",
                "regenerating initramfs",
            )
        ):
            self.stage = "scripts"
            is_done = "done" in low or "✔" in clean
            return self._advance(0.90 if is_done else 0.86, t("updates_stage_scripts"))

        # Stage 3: Resolving dependencies & Checking out packages/tree
        if "resolving dependencies" in low:
            self.stage = "resolving"
            is_done = "done" in low or "✔" in clean
            return self._advance(0.77 if is_done else 0.74, t("updates_stage_resolving"))

        is_importing_tree = (
            "importing" in low
            and "ostree-image" not in low
            and "ostree-unverified" not in low
            and "docker://" not in low
        )
        if is_importing_tree or any(
            k in low
            for k in (
                "checking out packages",
                "checking out tree",
                "importing rpm-md",
                "processing packages",
                "applying ",
            )
        ):
            self.stage = "checking_out"
            is_done = "done" in low or "✔" in clean
            return self._advance(0.83 if is_done else 0.79, t("updates_stage_checking_out"))

        # Stage 1: Pulling manifest & metadata
        if any(k in low for k in ("pulling manifest", "scanning metadata", "updating metadata", "enabled rpm-md")):
            if self.stage == "connecting":
                return self._advance(0.06, t("updates_stage_connecting"))
            return None

        # Stage 2: Layers / chunks / objects download -> 0.10 .. 0.72
        m_layer = _LAYER_RE.search(clean)
        m_bare = _BARE_FETCH_RE.search(clean) if not m_layer else None
        m_need = _NEED_RE.search(clean)
        m_rec = _RECEIVING_RE.search(clean)

        if m_layer:
            new_k = max(1, int(m_layer.group(1)))
            if new_k > self._active_layer_key and self.active_layer_bytes > 0:
                self.completed_layer_bytes += self.active_layer_bytes
                self.active_layer_bytes = 0
            self.current_layer = new_k
            self._active_layer_key = new_k
            self.total_layers = max(self.current_layer, int(m_layer.group(2)))
            if m_layer.group(4):
                self.layer_size_str = m_layer.group(4).strip()
                sz_m = _SIZE_TOKEN_RE.search(self.layer_size_str)
                if sz_m:
                    layer_b = _unit_to_bytes(sz_m.group(1), sz_m.group(2))
                    self.active_layer_bytes = layer_b
                    if self.total_bytes == 0:
                        self.total_bytes = layer_b
        elif m_bare:
            ch = m_bare.group(1)
            if ch != self.last_chunk_hash:
                if self.active_layer_bytes > 0:
                    self.completed_layer_bytes += self.active_layer_bytes
                    self.active_layer_bytes = 0
                self.last_chunk_hash = ch
                self.current_layer += 1
                self._active_layer_key = self.current_layer
            if m_bare.group(2):
                self.layer_size_str = m_bare.group(2).strip()
                sz_m = _SIZE_TOKEN_RE.search(self.layer_size_str)
                if sz_m:
                    self.active_layer_bytes = _unit_to_bytes(sz_m.group(1), sz_m.group(2))
        elif m_need:
            self.total_layers = max(1, int(m_need.group(1)))
            self.current_layer = max(1, self.current_layer)
            if m_need.group(2):
                tot_m = _SIZE_TOKEN_RE.search(m_need.group(2))
                if tot_m:
                    self.total_download_bytes = _unit_to_bytes(tot_m.group(1), tot_m.group(2))

        is_dl = (
            m_layer is not None
            or m_bare is not None
            or m_need is not None
            or m_rec is not None
            or any(
                k in low
                for k in (
                    "downloading",
                    "pulling",
                    "fetching",
                    "receiving objects",
                    "receiving delta",
                    "ostree chunk",
                    "layers needed",
                    "chunks needed",
                )
            )
            or (
                self.stage == "downloading"
                and ("%" in clean or _BYTE_RATIO_RE.search(clean) is not None)
            )
        )
        if not is_dl:
            return None

        self.stage = "downloading"
        k = max(1, self.current_layer)
        total = self.total_layers
        m_pct = _OSTREE_PCT_RE.search(clean)

        if total > 0:
            is_done = "done" in low or "✔" in clean
            if is_done and self.active_layer_bytes > 0:
                self.completed_layer_bytes += self.active_layer_bytes
                self.active_layer_bytes = 0

            if self.total_download_bytes > 0:
                if is_done:
                    eff_bytes = self.completed_layer_bytes
                elif m_ratio and self.total_bytes > 0:
                    ratio_f = max(0.0, min(1.0, self.downloaded_bytes / self.total_bytes))
                    eff_bytes = self.completed_layer_bytes + ratio_f * self.active_layer_bytes
                elif m_pct:
                    pct_f = max(0.0, min(1.0, int(m_pct.group(1)) / 100.0))
                    eff_bytes = self.completed_layer_bytes + pct_f * self.active_layer_bytes
                else:
                    eff_bytes = self.completed_layer_bytes
                frac = 0.05 + min(1.0, eff_bytes / self.total_download_bytes) * 0.70
            else:
                layer_start = 0.05 + ((k - 1) / total) * 0.70
                layer_end = 0.05 + (k / total) * 0.70
                if is_done:
                    frac = layer_end
                elif m_ratio and self.total_bytes > 0:
                    ratio_f = max(0.0, min(1.0, self.downloaded_bytes / self.total_bytes))
                    frac = layer_start + ratio_f * (layer_end - layer_start)
                elif m_pct:
                    pct_f = max(0.0, min(1.0, int(m_pct.group(1)) / 100.0))
                    frac = layer_start + pct_f * (layer_end - layer_start)
                else:
                    frac = layer_start
            size_part = f" ({self.layer_size_str})" if self.layer_size_str else ""
            msg = t("updates_stage_fetching_layer", current=k, total=total, size=size_part)
            return self._advance(frac, msg)

        # Unknown layer count: map object/byte percentage smoothly across 0.10 .. 0.72
        if m_rec:
            pct = max(0, min(100, int(m_rec.group(1))))
            frac = 0.10 + (pct / 100.0) * 0.62
        elif m_pct:
            pct = max(0, min(100, int(m_pct.group(1))))
            frac = 0.10 + (pct / 100.0) * 0.62
        elif m_ratio and self.total_bytes > 0:
            ratio_f = max(0.0, min(1.0, self.downloaded_bytes / self.total_bytes))
            frac = 0.10 + ratio_f * 0.62
        else:
            frac = min(0.70, max(0.10, self.fraction + 0.02))
        return self._advance(frac, t("updates_stage_downloading"))


class SystemBackend:
    """Manage atomic OS image updates (rpm-ostree) and firmware updates (fwupdmgr)."""

    def __init__(
        self,
        *,
        cmd_runner: Optional[Callable[[list[str], int], subprocess.CompletedProcess[str]]] = None,
        pty_runner: Optional[
            Callable[[list[str], Optional[Callable[[str, bool], None]], Any], tuple[int, str]]
        ] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._cmd_runner = cmd_runner
        self._pty_runner = pty_runner
        self._sleep_fn = sleep_fn or time.sleep

    def _run_sync(self, argv: list[str], timeout: int = 15) -> subprocess.CompletedProcess[str]:
        if self._cmd_runner is not None:
            return self._cmd_runner(argv, timeout)
        proc_env = os.environ.copy()
        proc_env["LC_ALL"] = "C.UTF-8"
        proc_env.pop("LANGUAGE", None)
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=proc_env,
        )

    def has_rpm_ostree(self) -> bool:
        return self._cmd_runner is not None or self._pty_runner is not None or shutil.which("rpm-ostree") is not None

    def has_fwupdmgr(self) -> bool:
        return self._cmd_runner is not None or shutil.which("fwupdmgr") is not None

    def has_skopeo(self) -> bool:
        return self._cmd_runner is not None or shutil.which("skopeo") is not None

    @staticmethod
    def _parse_oci_ref(raw_ref: str) -> str:
        """Extract bare OCI image reference from an ostree-image-signed/docker:// origin string."""
        ref = str(raw_ref or "").strip()
        if "docker://" in ref:
            return ref.split("docker://", 1)[1].strip()
        return ""

    @staticmethod
    def _collect_local_oci_digests(status_data: dict[str, Any]) -> tuple[str, str, set[str]]:
        """
        Return (oci_image_ref, booted_digest, known_digests) from `rpm-ostree status --json`,
        including booted deployment digest and any staged pending-reboot deployment digest.
        """
        image_ref = ""
        booted_digest = ""
        known_digests: set[str] = set()
        deployments = status_data.get("deployments") or []
        if not isinstance(deployments, list):
            return image_ref, booted_digest, known_digests

        for idx, d in enumerate(deployments):
            if not isinstance(d, dict):
                continue
            ref_dig = str(d.get("container-image-reference-digest") or "").strip()
            if ref_dig:
                known_digests.add(ref_dig)
                if d.get("booted") and not booted_digest:
                    booted_digest = ref_dig
            digest = str(d.get("container-image-reference-digest") or "").strip()
            raw_ref = str(d.get("container-image-reference") or d.get("origin") or "").strip()
            if d.get("booted") is True:
                if not image_ref:
                    image_ref = SystemBackend._parse_oci_ref(raw_ref)
                booted_digest = digest
                if digest:
                    known_digests.add(digest)
            elif d.get("staged") is True:
                if digest:
                    known_digests.add(digest)
        return image_ref, booted_digest, known_digests

    @staticmethod
    def _has_layered_packages(status_data: dict[str, Any]) -> bool:
        """Return True when the booted deployment has layered/local RPM packages."""
        for d in status_data.get("deployments") or []:
            if isinstance(d, dict) and d.get("booted"):
                if (
                    d.get("requested-packages")
                    or d.get("requested-local-packages")
                    or d.get("packages")
                ):
                    return True
        return False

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
        """Return True only when rpm-ostree has an actually staged deployment waiting for reboot."""
        data = self.get_ostree_status_json()
        deployments = data.get("deployments") or []
        if isinstance(deployments, list):
            for d in deployments:
                if isinstance(d, dict) and d.get("staged") is True:
                    return True
        return False

    def get_active_transaction_kind(self) -> str:
        """Inspect `rpm-ostree status --json` transaction state ('none', 'readonly', or 'active')."""
        data = self.get_ostree_status_json()
        return classify_ostree_transaction(data.get("transaction"))

    def is_rpm_ostree_busy(self) -> bool:
        """Return True only when an active mutating `rpm-ostree` transaction is running."""
        return self.get_active_transaction_kind() == "active"

    def _wait_or_cancel_readonly_transaction(self, max_wait_sec: float = 4.0) -> str:
        """If only a read-only check/refresh-md transaction is running, wait briefly or cancel it."""
        kind = self.get_active_transaction_kind()
        if kind != "readonly":
            return kind
        deadline = time.monotonic() + max_wait_sec
        while time.monotonic() < deadline:
            self._sleep_fn(0.4)
            kind = self.get_active_transaction_kind()
            if kind != "readonly":
                return kind
        self.cancel_upgrade()
        self._sleep_fn(0.3)
        return self.get_active_transaction_kind()

    def check_conflict_guard(self) -> str:
        """
        Conflict guard relying strictly on `rpm-ostree status --json`:
          'busy'            -> active mutating rpm-ostree transaction
          'pending_reboot'  -> staged deployment awaiting reboot
          'ready'           -> safe to run system update
        """
        if self.is_rpm_ostree_busy():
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

    def _check_ostree_image_update(
        self,
        *,
        status_data: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Detect OS image updates via `skopeo inspect --no-tags` for OCI images
        (comparing remote Digest vs booted & staged digests), falling back cleanly
        to `rpm-ostree upgrade --check` for non-OCI deployments or when skopeo is absent.
        """
        ostree_available = False
        ostree_target_version = ""
        ostree_changelog: list[str] = []
        check_error = ""

        data = status_data if status_data is not None else self.get_ostree_status_json()
        image_ref, booted_digest, known_digests = self._collect_local_oci_digests(data)
        has_layered = self._has_layered_packages(data)
        skopeo_error = ""

        if image_ref and self.has_skopeo():
            try:
                last_skopeo = {"stdout": "", "stderr": ""}

                def _run_skopeo(_attempt: int) -> tuple[int, str]:
                    r = self._run_sync(
                        ["skopeo", "inspect", "--no-tags", f"docker://{image_ref}"],
                        30,
                    )
                    last_skopeo["stdout"] = r.stdout or ""
                    last_skopeo["stderr"] = r.stderr or ""
                    combined = (last_skopeo["stdout"] + "\n" + last_skopeo["stderr"]).strip()
                    return r.returncode, combined

                rc, out = run_command_with_network_retry(
                    _run_skopeo,
                    lambda: False,
                    wait_fn=lambda d: (self._sleep_fn(min(d, 4.0)), True)[1],
                    backoff_schedule=(2.0, 4.0),
                )
                stdout_text = last_skopeo["stdout"].strip()
                if rc == 0 and stdout_text:
                    json_start = stdout_text.find("{")
                    inspect_data = json.loads(stdout_text[json_start:] if json_start != -1 else stdout_text)
                    remote_digest = str(inspect_data.get("Digest") or "").strip()
                    labels = inspect_data.get("Labels") or {}
                    if not isinstance(labels, dict):
                        labels = {}
                    ver = str(
                        labels.get("org.opencontainers.image.version")
                        or labels.get("version")
                        or ""
                    ).strip()
                    created = str(
                        inspect_data.get("Created")
                        or labels.get("org.opencontainers.image.created")
                        or ""
                    ).strip()
                    created_short = created[:10] if len(created) >= 10 else created
                    linux_ver = str(labels.get("ostree.linux") or "").strip()

                    if remote_digest and remote_digest not in known_digests and known_digests:
                        try:
                            raw_res = self._run_sync(["skopeo", "inspect", "--raw", f"docker://{image_ref}"], 20)
                            raw_stdout = raw_res.stdout or ""
                            if raw_res.returncode == 0 and raw_stdout.strip():
                                raw_sha = f"sha256:{hashlib.sha256(raw_stdout.encode('utf-8')).hexdigest()}"
                                if raw_sha in known_digests:
                                    remote_digest = raw_sha
                                else:
                                    raw_meta = json.loads(raw_stdout)
                                    for mf in (raw_meta.get("manifests") or []):
                                        mdig = str(mf.get("digest") or "").strip()
                                        if mdig and mdig in known_digests:
                                            remote_digest = mdig
                                            break
                        except Exception:
                            pass
                    if remote_digest and known_digests and remote_digest not in known_digests:
                        ostree_available = True
                        if ver and created_short:
                            ostree_target_version = f"{ver} ({created_short})"
                        else:
                            ostree_target_version = ver or created_short
                        ostree_changelog.append(f"Image: {image_ref}")
                        if ver:
                            ostree_changelog.append(f"Version: {ver}")
                        if created_short:
                            ostree_changelog.append(f"Created: {created_short}")
                        if linux_ver:
                            ostree_changelog.append(f"Kernel: {linux_ver}")
                        ostree_changelog.append(f"Remote Digest: {remote_digest}")
                        if booted_digest:
                            ostree_changelog.append(f"Booted Digest: {booted_digest}")
                        return {
                            "available": ostree_available,
                            "target_version": ostree_target_version,
                            "changelog": ostree_changelog,
                            "error": "",
                        }
                    # Base OCI image matches local digest: return directly unless layered RPMs exist
                    # or local digest is missing (fall through to rpm-ostree upgrade --check in those cases).
                    if known_digests and not has_layered:
                        return {
                            "available": False,
                            "target_version": "",
                            "changelog": [],
                            "error": "",
                        }
                else:
                    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
                    skopeo_error = lines[-1] if lines else f"skopeo inspect exited ({rc})"
            except Exception as exc:
                skopeo_error = str(exc)

        # Fallback for non-OCI ostree, layered RPM deployments, missing digests, or when skopeo fails/is unavailable
        try:
            def _run_check(_attempt: int) -> tuple[int, str]:
                r = self._run_sync(["rpm-ostree", "upgrade", "--check"], 60)
                combined = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
                return r.returncode, combined

            rc, out = run_command_with_network_retry(
                _run_check,
                lambda: False,
                wait_fn=lambda d: (self._sleep_fn(min(d, 4.0)), True)[1],
                backoff_schedule=(2.0, 4.0),
            )
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            low = out.lower()
            no_upd = ("no updates available" in low) or ("no upgrade available" in low)
            if rc == 0 and not no_upd:
                avail_markers = (
                    "availableupdate",
                    "upgraded:",
                    "added:",
                    "removed:",
                    "diff:",
                    "available",
                    "version:",
                    "digest:",
                    "timestamp:",
                    "commit:",
                    "new commit",
                )
                for ln in lines:
                    l_low = ln.lower()
                    if any(k in l_low for k in avail_markers):
                        ostree_available = True
                    if l_low.startswith("version:") and not ostree_target_version:
                        ostree_target_version = ln.split(":", 1)[1].strip()
                    ostree_changelog.append(ln)
                if lines and not ostree_available:
                    ostree_available = True
            elif rc != 0 and not no_upd:
                check_error = lines[-1] if lines else (skopeo_error or f"rpm-ostree check exited ({rc})")
        except Exception as exc:
            check_error = str(exc) or skopeo_error

        return {
            "available": ostree_available,
            "target_version": ostree_target_version,
            "changelog": ostree_changelog,
            "error": check_error,
        }

    def check_updates(self) -> dict[str, Any]:
        """Check OCI/rpm-ostree image updates and fwupd firmware updates accurately."""
        self._wait_or_cancel_readonly_transaction(max_wait_sec=2.5)
        status_data = self.get_ostree_status_json()
        guard = self.check_conflict_guard()
        booted = self.get_booted_info()
        ostree_available = False
        ostree_target_version = ""
        ostree_changelog: list[str] = []
        firmware_updates: list[dict[str, str]] = []
        check_error = ""

        if self.has_rpm_ostree() and guard == "ready":
            res_img = self._check_ostree_image_update(status_data=status_data)
            ostree_available = bool(res_img.get("available"))
            ostree_target_version = str(res_img.get("target_version") or "")
            ostree_changelog = list(res_img.get("changelog") or [])
            check_error = str(res_img.get("error") or "")

        if self.has_fwupdmgr():
            try:
                try:
                    self._run_sync(["fwupdmgr", "refresh"], 25)
                except Exception:
                    pass
                res_fw = self._run_sync(["fwupdmgr", "get-updates", "--json"], 20)
                raw_fw = (res_fw.stdout or "").strip()
                json_idx = raw_fw.find("{")
                if res_fw.returncode == 0 and json_idx != -1:
                    fw_data = json.loads(raw_fw[json_idx:])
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
            "ostree_target_version": ostree_target_version,
            "changelog": ostree_changelog[:60],
            "firmware_updates": firmware_updates,
            "has_updates": ostree_available or bool(firmware_updates),
            "check_error": check_error,
            "checked": True,
        }

    def run_system_upgrade(self, task_ctx: Any, *, include_firmware: bool = False) -> dict[str, Any]:
        """Execute `rpm-ostree upgrade` via PTY for live \\r/\\n progress (no pkexec)."""
        self._wait_or_cancel_readonly_transaction(max_wait_sec=4.0)
        guard = self.check_conflict_guard()
        if guard == "busy":
            raise RuntimeError(t("updates_sys_busy_conflict"))
        if guard == "pending_reboot":
            return {"ok": True, "reboot_required": True, "message": t("updates_sys_pending_reboot")}

        tracker = OstreeProgressTracker()
        task_ctx.set_progress(tracker.fraction, message=tracker.message)
        last_logged = {"text": "", "is_cr": False, "ts": 0.0}

        def _on_pty_line(line: str, is_cr: bool) -> None:
            clean = _BRAILLE_PREFIX_RE.sub("", str(line or "")).strip()
            if not clean:
                return
            upd = tracker.feed_line(clean)
            if upd is not None:
                task_ctx.set_progress(
                    upd["fraction"],
                    speed_mbps=upd["speed_mbps"] if upd["speed_mbps"] > 0 else None,
                    downloaded_bytes=upd["downloaded_bytes"] if upd["downloaded_bytes"] > 0 else None,
                    total_bytes=upd["total_bytes"] if upd["total_bytes"] > 0 else None,
                    message=upd["message"],
                )
            if clean == last_logged["text"]:
                return
            now_t = time.monotonic()
            prev = last_logged["text"]
            prev_is_done = bool(prev and prev.endswith("done"))
            if (
                is_cr
                and last_logged["is_cr"]
                and not prev_is_done
                and ("%" in clean)
                and (now_t - last_logged["ts"]) < 0.25
            ):
                return
            replace_prev = bool(
                (is_cr and last_logged["is_cr"] and not prev_is_done)
                or (prev and prev.endswith("...") and clean.startswith(prev) and clean.endswith("done"))
                or (not is_cr and last_logged["is_cr"] and not prev_is_done and prev and clean.endswith("done"))
            )
            last_logged["text"] = clean
            last_logged["is_cr"] = is_cr
            last_logged["ts"] = now_t
            if replace_prev:
                try:
                    task_ctx.log(clean, replace_last=True)
                except TypeError:
                    task_ctx.log(clean)
            else:
                task_ctx.log(clean)

        def _run_once(_attempt: int) -> tuple[int, str]:
            if self._pty_runner is not None:
                return self._pty_runner(["rpm-ostree", "upgrade"], _on_pty_line, task_ctx.cancel_event)
            return run_pty_streaming_command(
                ["rpm-ostree", "upgrade"],
                on_line=_on_pty_line,
                cancel_event=task_ctx.cancel_event,
            )

        def _on_retry(attempt: int, max_attempts: int, delay: float) -> None:
            task_ctx.set_status("retrying", f"{t('queue_status_retrying')} ({attempt}/{max_attempts})")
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
            raise RuntimeError(t("updates_sys_cancelled"))
        if rc != 0:
            err_tail = out.splitlines()[-1].strip() if out.strip() else f"exit {rc}"
            raise RuntimeError(t("updates_sys_failed", detail=err_tail))

        reboot_needed = self.has_pending_reboot() or ("changes queued for next boot" in out.lower())

        if include_firmware and self.has_fwupdmgr() and not task_ctx.is_cancelled():
            task_ctx.set_progress(max(tracker.fraction, 0.97), message=t("updates_stage_firmware"))
            task_ctx.log(t("updates_stage_firmware"))
            if self._cmd_runner is not None:
                res_fw = self._run_sync(["fwupdmgr", "update", "-y", "--no-reboot-check"], 60)
                fw_out = ((res_fw.stdout or "") + "\n" + (res_fw.stderr or "")).strip()
                if res_fw.returncode not in (0, 2):
                    err_fw = fw_out.splitlines()[-1].strip() if fw_out else f"fwupdmgr exit {res_fw.returncode}"
                    if reboot_needed:
                        task_ctx.log(f"[warning] Firmware update skipped after OS upgrade succeeded: {err_fw}")
                    else:
                        raise RuntimeError(t("updates_sys_failed", detail=err_fw))
                if res_fw.returncode == 0 and "successfully installed" in (res_fw.stdout or "").lower():
                    reboot_needed = True
            elif shutil.which("fwupdmgr") is not None:
                rc_fw, out_fw = run_streaming_command(
                    ["fwupdmgr", "update", "-y", "--no-reboot-check"],
                    on_line=task_ctx.log,
                    cancel_event=task_ctx.cancel_event,
                )
                if rc_fw not in (0, 2):
                    err_fw = out_fw.splitlines()[-1].strip() if out_fw.strip() else f"fwupdmgr exit {rc_fw}"
                    if reboot_needed:
                        task_ctx.log(f"[warning] Firmware update skipped after OS upgrade succeeded: {err_fw}")
                    else:
                        raise RuntimeError(t("updates_sys_failed", detail=err_fw))
                if rc_fw == 0 and "successfully installed" in out_fw.lower():
                    reboot_needed = True

        done_msg = t("updates_stage_complete") if reboot_needed else t("updates_sys_none")
        task_ctx.set_progress(1.0, message=done_msg)
        return {"ok": True, "reboot_required": reboot_needed, "message": done_msg}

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

    def run_background_update_check(
        self,
        *,
        flatpak_lister: Optional[Callable[[], list[dict[str, Any]]]] = None,
        extra_app_lister: Optional[Callable[[], list[dict[str, Any]]]] = None,
        check_firmware: bool = False,
        notifier: Optional[Callable[[str, str], None]] = None,
    ) -> dict[str, Any]:
        """
        Quietly check OS image, firmware, Flatpak, and extra app updates for timer notifications.
        Silently exits if any rpm-ostree transaction is active or if a reboot is pending.
        Never computes or displays full OCI container image size.
        """
        status_data = self.get_ostree_status_json()
        if classify_ostree_transaction(status_data.get("transaction")) != "none":
            return {"skipped": "active_transaction", "notified": False}
        if self.has_pending_reboot():
            return {"skipped": "pending_reboot", "notified": False}

        sys_avail = False
        if self.has_rpm_ostree():
            res_img = self._check_ostree_image_update(status_data=status_data)
            sys_avail = bool(res_img.get("available"))
        if check_firmware and not sys_avail:
            try:
                fw_upds = self.list_firmware_updates()
                if fw_upds:
                    sys_avail = True
            except Exception:
                pass

        app_count = 0
        if flatpak_lister is not None:
            try:
                app_count = len(flatpak_lister() or [])
            except Exception:
                app_count = 0
        elif shutil.which("flatpak"):
            try:
                res_fp = self._run_sync(
                    ["flatpak", "remote-ls", "--updates", "--app", "--columns=application"],
                    25,
                )
                if res_fp.returncode == 0 and res_fp.stdout.strip():
                    app_count = len([ln for ln in res_fp.stdout.splitlines() if ln.strip()])
            except Exception:
                app_count = 0

        if extra_app_lister is not None:
            try:
                app_count += len(extra_app_lister() or [])
            except Exception:
                pass

        if not sys_avail and app_count <= 0:
            return {"skipped": "up_to_date", "notified": False}

        title = t("notif_updates_title")
        if sys_avail and app_count > 0:
            body = t("notif_updates_body_both", count=app_count)
        elif sys_avail:
            body = t("notif_updates_body_sys")
        else:
            body = t("notif_updates_body_apps", count=app_count)

        if notifier is not None:
            notifier(title, body)
        else:
            send_store_notification(title, body)

        return {
            "notified": True,
            "sys_avail": sys_avail,
            "app_count": app_count,
            "title": title,
            "body": body,
        }


def build_store_notification_command(title: str, body: str) -> list[str]:
    """Build notify-send command attributed to org.sadeem.Store (متجر سديم)."""
    return [
        "notify-send",
        "-a",
        t("app_title"),
        "-i",
        "org.sadeem.Store",
        "-h",
        "string:desktop-entry:org.sadeem.Store",
        "-u",
        "normal",
        f"--action=default={t('notif_open_updates')}",
        "--",
        title,
        body,
    ]


_DETACHED_NOTIFY_SCRIPT = (
    "import json, subprocess, sys\n"
    "cfg = json.loads(sys.argv[1])\n"
    "proc = subprocess.Popen(cfg['cmd'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)\n"
    "try:\n"
    "    out, _ = proc.communicate(timeout=300)\n"
    "except subprocess.TimeoutExpired:\n"
    "    proc.kill()\n"
    "    proc.wait()\n"
    "    out = ''\n"
    "if (out or '').strip() == 'default':\n"
    "    subprocess.Popen(cfg['target'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)\n"
)


def _resolve_store_launch_command() -> list[str]:
    if os.path.exists("/usr/bin/sadeem-store"):
        return ["/usr/bin/sadeem-store", "--tab=updates"]
    found = shutil.which("sadeem-store")
    if found:
        return [found, "--tab=updates"]
    return [sys.executable, os.path.realpath(sys.argv[0]), "--tab=updates"]


def send_store_notification(title: str, body: str) -> bool:
    """Send desktop notification attributed to org.sadeem.Store that opens --tab=updates."""
    if not shutil.which("notify-send"):
        return False
    try:
        cmd = build_store_notification_command(title, body)
        target_cmd = _resolve_store_launch_command()
        payload = json.dumps({"cmd": cmd, "target": target_cmd})
        subprocess.Popen(
            [sys.executable, "-c", _DETACHED_NOTIFY_SCRIPT, payload],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
        return True
    except Exception:
        return False
