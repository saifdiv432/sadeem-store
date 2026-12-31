# -*- coding: utf-8 -*-
"""Hardened Hardware Detection, Driver Management (pkexec rpm-ostree), and Secure Boot MOK Backend."""

from __future__ import annotations

import glob
import json
import os
import re
import shlex
import shutil
import subprocess
from typing import Any, Callable, Optional

from i18n import t
from utils import run_streaming_command

VALID_RPM_PKG_RE = re.compile(r"^[a-zA-Z0-9._+-]+$")
INTEL_IPU6_DEVICE_IDS = {"9a19", "465d", "a75d", "7d19", "4e19", "645d", "8a19", "1919"}
FINGERPRINT_VIDS = {"06cb", "27c6", "138a", "04f3", "1c7a", "2808"}
DEDICATED_FINGERPRINT_VIDS = {"138a", "1c7a", "2808"}
SADEEM_MOK_CERT_PATH = "/etc/pki/akmods/certs/sadeem-mok.der"
MOK_CERT_PATH = "/etc/pki/akmods/certs/public_key.der"


def resolve_mok_cert_path() -> str:
    """Return the pre-shipped permanent Sadeem MOK certificate if present, else default akmods path."""
    if os.path.exists(SADEEM_MOK_CERT_PATH):
        return SADEEM_MOK_CERT_PATH
    return MOK_CERT_PATH
SADEEM_IMAGE_REGISTRY_PREFIX = "ghcr.io/saifdiv432/"
SADEEM_BASE_IMAGE_NAME = "sadeem"
SADEEM_NVIDIA_IMAGE_NAME = "sadeem-nvidia"
SADEEM_NVIDIA_580_IMAGE_NAME = "sadeem-nvidia-580xx"
VALID_SADEEM_IMAGE_NAMES = {
    SADEEM_BASE_IMAGE_NAME,
    SADEEM_NVIDIA_IMAGE_NAME,
    SADEEM_NVIDIA_580_IMAGE_NAME,
}


def validate_rpm_package_names(pkgs: list[str]) -> list[str]:
    """Validate RPM package names strictly to prevent CLI flag or shell injection."""
    valid: list[str] = []
    for p in pkgs or []:
        if not isinstance(p, str):
            raise ValueError(f"Invalid package name type: {type(p).__name__}")
        name = p.strip()
        if not name or name.startswith("-") or not VALID_RPM_PKG_RE.fullmatch(name):
            raise ValueError(f"Invalid RPM package name: {p!r}")
        if name not in valid:
            valid.append(name)
    return valid


def parse_lspci_mm_line(line: str) -> Optional[dict[str, str]]:
    """
    Parse a single `lspci -mm` line safely using `shlex.split`, stripping flags like `-r07` `-p00`
    and raw quotes so device/vendor/class names are clean and human-readable.
    """
    raw = (line or "").strip()
    if not raw:
        return None
    try:
        tokens = shlex.split(raw)
    except ValueError:
        return None
    if len(tokens) < 4:
        return None

    slot = tokens[0].strip()
    # Ignore option tokens such as -r07, -p00
    fields = [tok.strip() for tok in tokens[1:] if tok.strip() and not tok.strip().startswith("-")]
    if len(fields) < 3:
        return None

    cls_name = fields[0]
    vendor = fields[1]
    device = fields[2]
    subvendor = fields[3] if len(fields) > 3 else ""
    subdevice = fields[4] if len(fields) > 4 else ""

    # Build concise, readable display name without redundant vendor prefix
    if vendor and vendor.lower() not in device.lower():
        display_name = f"{vendor} {device}".strip()
    else:
        display_name = device or vendor or cls_name

    return {
        "slot": slot,
        "class_name": cls_name,
        "vendor": vendor,
        "device": device,
        "subvendor": subvendor,
        "subdevice": subdevice,
        "name": display_name,
    }


def _read_sysfs_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except Exception:
        return ""


def _read_sysfs_driver(dev_path: str) -> str:
    drv_link = os.path.join(dev_path, "driver")
    try:
        if os.path.islink(drv_link):
            return os.path.basename(os.readlink(drv_link))
    except Exception:
        pass
    return ""


class DriversBackend:
    """Hardware scanner, driver recommender, and hardened pkexec rpm-ostree / MOK executor."""

    def __init__(
        self,
        *,
        cmd_runner: Optional[Callable[[list[str], int], subprocess.CompletedProcess[str]]] = None,
        streaming_runner: Optional[Callable[..., tuple[int, str]]] = None,
    ) -> None:
        self._cmd_runner = cmd_runner
        self._streaming_runner = streaming_runner or run_streaming_command

    def _run_sync(self, argv: list[str], timeout: int = 10) -> subprocess.CompletedProcess[str]:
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

    def get_loaded_modules(self) -> set[str]:
        modules: set[str] = set()
        try:
            with open("/proc/modules", "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split()
                    if parts:
                        mod = parts[0].strip()
                        modules.update((mod, mod.replace("-", "_"), mod.replace("_", "-")))
        except Exception:
            pass
        return modules

    def get_booted_ostree_image(self) -> dict[str, Any]:
        """Inspect booted rpm-ostree container image reference for Sadeem prebuilt NVIDIA variant switching."""
        info: dict[str, Any] = {
            "image_ref": "",
            "repo_name": "",
            "tag": "45",
            "is_sadeem_image": False,
            "is_prebuilt_nvidia": False,
            "layered_nvidia_pkgs": [],
        }
        try:
            res = self._run_sync(["rpm-ostree", "status", "--json"], 10)
            if res.returncode != 0 or not (res.stdout or "").strip():
                return info
            data = json.loads(res.stdout)
            deps = data.get("deployments") or []
            booted = next((d for d in deps if d.get("booted")), deps[0] if deps else None)
            if not isinstance(booted, dict):
                return info
            raw_ref = str(booted.get("container-image-reference") or booted.get("origin") or "").strip()
            info["image_ref"] = raw_ref
            req_pkgs = [str(p).strip() for p in (booted.get("requested-packages") or []) if str(p).strip()]
            info["layered_nvidia_pkgs"] = sorted(
                p for p in req_pkgs if p.startswith(("akmod-nvidia", "xorg-x11-drv-nvidia"))
            )
            m = re.search(r"ghcr\.io/saifdiv432/(sadeem(?:-nvidia(?:-580xx)?)?)(?::([A-Za-z0-9._-]+))?", raw_ref)
            if m:
                repo_name = m.group(1)
                tag = m.group(2) or "45"
                info["repo_name"] = repo_name
                info["tag"] = tag
                info["is_sadeem_image"] = True
                info["is_prebuilt_nvidia"] = repo_name in (SADEEM_NVIDIA_IMAGE_NAME, SADEEM_NVIDIA_580_IMAGE_NAME)
        except Exception:
            pass
        return info

    def get_installed_and_staged_packages(self) -> set[str]:
        pkgs: set[str] = set()
        try:
            res = self._run_sync(["rpm", "-qa", "--qf", "%{NAME}\n"], 10)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if line.strip():
                        pkgs.add(line.strip())
        except Exception:
            pass
        try:
            res2 = self._run_sync(["rpm-ostree", "status", "--json"], 10)
            if res2.returncode == 0 and res2.stdout.strip():
                data = json.loads(res2.stdout)
                for dep in data.get("deployments") or []:
                    for p in (dep.get("requested-packages") or []) + (dep.get("packages") or []):
                        if str(p).strip():
                            pkgs.add(str(p).strip())
        except Exception:
            pass
        return pkgs

    def get_secure_boot_state(self) -> tuple[bool, bool]:
        """Return (sb_enabled, needs_mok_enrollment)."""
        sb_enabled = False
        needs_enrollment = False
        if self._cmd_runner is None and shutil.which("mokutil") is None:
            return False, False
        try:
            res = self._run_sync(["mokutil", "--sb-state"], 6)
            if "secureboot enabled" in (res.stdout or "").lower():
                sb_enabled = True
                cert_path = resolve_mok_cert_path()
                if os.path.exists(cert_path):
                    test_res = self._run_sync(["mokutil", "--test-key", cert_path], 6)
                    if test_res.returncode != 0:
                        needs_enrollment = True
                else:
                    needs_enrollment = True
        except Exception:
            pass
        return sb_enabled, needs_enrollment

    def _is_bridge_or_hub(self, dev: dict[str, Any]) -> bool:
        bus = dev.get("bus", "")
        if bus == "usb":
            vid = dev.get("vendor_id", "").lower()
            dclass = dev.get("device_class", "").lower()
            return vid == "1d6b" or dclass == "09"
        if bus == "pci":
            cid = dev.get("class_id", "").lower()
            name_l = dev.get("name", "").lower()
            if any(k in name_l for k in ("ipu", "imaging", "camera", "mipi", "sensor hub")):
                return False
            if cid.startswith(("05", "06")):
                return True
            if cid in ("0c03", "0c05", "0c80", "0800", "0801", "0802", "0803", "0804", "0880", "0780", "1180"):
                return True
        return False

    def _classify_device(self, dev: dict[str, Any]) -> str:
        bus = dev.get("bus", "")
        cid = dev.get("class_id", "").lower()
        vid = dev.get("vendor_id", "").lower()
        did = dev.get("device_id", "").lower()
        name_l = dev.get("name", "").lower()
        drv_l = dev.get("driver", "").lower()
        iclasses = dev.get("interface_classes", set())

        if bus == "pci":
            if cid.startswith("03") or any(k in name_l for k in ("vga", "3d controller", "display controller")):
                return "gpu"
            if cid.startswith("02") or any(k in name_l for k in ("ethernet", "wi-fi", "wifi", "wireless", "network controller")):
                return "network"
            if (vid == "8086" and did in INTEL_IPU6_DEVICE_IDS) or any(k in name_l for k in ("ipu6", "mipi", "camera")):
                return "camera"
            if cid in ("0403", "0401") or drv_l.startswith("snd_") or "audio" in name_l:
                return "audio"
            if "bluetooth" in name_l or drv_l in ("btusb", "hci_uart"):
                return "bluetooth"
            if "fingerprint" in name_l:
                return "fingerprint"
            return "other"

        if bus == "usb":
            if "fingerprint" in name_l or "biometric" in name_l or vid in DEDICATED_FINGERPRINT_VIDS:
                return "fingerprint"
            if vid in FINGERPRINT_VIDS and any(k in name_l for k in ("finger", "fp", "bio")):
                return "fingerprint"
            if "bluetooth" in name_l or drv_l.startswith("bt") or dev.get("is_bt_iface"):
                return "bluetooth"
            if "0e" in iclasses or drv_l == "uvcvideo" or any(k in name_l for k in ("webcam", "camera")):
                return "camera"
            if "01" in iclasses or drv_l in ("snd-usb-audio", "snd_usb_audio") or any(k in name_l for k in ("audio", "headset", "microphone")):
                return "audio"
            if any(k in name_l for k in ("wi-fi", "wifi", "wireless", "ethernet", "802.11")):
                return "network"
            return "other"

        return "other"

    def scan_pci_devices(self) -> list[dict[str, Any]]:
        """Scan PCI devices combining `lspci -mm` clean names with `lspci -nnk` IDs and drivers."""
        mm_names: dict[str, dict[str, str]] = {}
        try:
            res_mm = self._run_sync(["lspci", "-mm"], 8)
            if res_mm.returncode == 0:
                for ln in res_mm.stdout.splitlines():
                    parsed = parse_lspci_mm_line(ln)
                    if parsed:
                        mm_names[parsed["slot"]] = parsed
        except Exception:
            pass

        devices: list[dict[str, Any]] = []
        try:
            res = self._run_sync(["lspci", "-nnk"], 8)
            current: Optional[dict[str, Any]] = None
            for raw_line in res.stdout.splitlines():
                if not raw_line.strip():
                    continue
                if not raw_line.startswith(("\t", " ")):
                    if current:
                        devices.append(current)
                    m = re.match(
                        r"^([0-9a-fA-F:.]+)\s+([^\[]+)\[([0-9a-fA-F]{4})\]:\s+(.+?)\s+\[([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\]",
                        raw_line.strip(),
                    )
                    if m:
                        slot = m.group(1).strip()
                        sys_slot = slot if slot.count(":") >= 2 else f"0000:{slot}"
                        sys_path = os.path.join("/sys/bus/pci/devices", sys_slot)
                        mm = mm_names.get(slot) or mm_names.get(sys_slot)
                        raw_name = re.sub(r"\(rev\s+[0-9a-fA-F]+\)", "", m.group(4)).strip()
                        clean_name = mm["name"] if mm else raw_name
                        current = {
                            "bus": "pci",
                            "slot": slot,
                            "class_name": mm["class_name"] if mm else m.group(2).strip(),
                            "class_id": m.group(3).lower(),
                            "name": clean_name,
                            "vendor": mm["vendor"] if mm else "",
                            "vendor_id": m.group(5).lower(),
                            "device_id": m.group(6).lower(),
                            "driver": _read_sysfs_driver(sys_path),
                        }
                    else:
                        current = None
                elif current:
                    line = raw_line.strip()
                    if line.startswith("Kernel driver in use:"):
                        current["driver"] = line.split(":", 1)[1].strip()
            if current:
                devices.append(current)
        except Exception:
            pass

        # Fallback if only lspci -mm succeeded (e.g. unit tests)
        if not devices and mm_names:
            for slot, mm in mm_names.items():
                devices.append(
                    {
                        "bus": "pci",
                        "slot": slot,
                        "class_name": mm["class_name"],
                        "class_id": "",
                        "name": mm["name"],
                        "vendor": mm["vendor"],
                        "vendor_id": "",
                        "device_id": "",
                        "driver": "",
                    }
                )

        visible: list[dict[str, Any]] = []
        for d in devices:
            d["category"] = self._classify_device(d)
            if not self._is_bridge_or_hub(d):
                visible.append(d)
        return visible

    def scan_usb_devices(self) -> list[dict[str, Any]]:
        """Scan connected USB devices cleanly via lsusb + sysfs."""
        lsusb_by_busdev: dict[tuple[int, int], str] = {}
        lsusb_by_vidpid: dict[str, str] = {}
        try:
            res = self._run_sync(["lsusb"], 8)
            for line in res.stdout.splitlines():
                m = re.match(
                    r"^Bus\s+(\d+)\s+Device\s+(\d+):\s+ID\s+([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s*(.*)$",
                    line.strip(),
                )
                if m:
                    bus_n, dev_n = int(m.group(1)), int(m.group(2))
                    vid, pid = m.group(3).lower(), m.group(4).lower()
                    desc = m.group(5).strip()
                    if desc:
                        lsusb_by_busdev[(bus_n, dev_n)] = desc
                        lsusb_by_vidpid[f"{vid}:{pid}"] = desc
        except Exception:
            pass

        devices: list[dict[str, Any]] = []
        for dev_path in sorted(glob.glob("/sys/bus/usb/devices/*")):
            vid_f = os.path.join(dev_path, "idVendor")
            pid_f = os.path.join(dev_path, "idProduct")
            if not (os.path.exists(vid_f) and os.path.exists(pid_f)):
                continue
            vid = _read_sysfs_text(vid_f).lower()
            pid = _read_sysfs_text(pid_f).lower()
            dclass = _read_sysfs_text(os.path.join(dev_path, "bDeviceClass")).lower()
            if vid == "1d6b" or dclass == "09":
                continue

            busnum_s = _read_sysfs_text(os.path.join(dev_path, "busnum"))
            devnum_s = _read_sysfs_text(os.path.join(dev_path, "devnum"))
            key = (int(busnum_s), int(devnum_s)) if busnum_s.isdigit() and devnum_s.isdigit() else None
            prod = _read_sysfs_text(os.path.join(dev_path, "product"))
            mfr = _read_sysfs_text(os.path.join(dev_path, "manufacturer"))
            name = (
                (lsusb_by_busdev.get(key) if key else None)
                or lsusb_by_vidpid.get(f"{vid}:{pid}")
                or (f"{mfr} {prod}".strip() if mfr and prod else prod)
                or f"USB Device [{vid}:{pid}]"
            )

            drivers: list[str] = []
            iclasses: set[str] = set()
            is_bt_iface = False
            for iface in sorted(glob.glob(dev_path + ":*")):
                drv = _read_sysfs_driver(iface)
                if drv and drv not in ("usbfs", "hub") and drv not in drivers:
                    drivers.append(drv)
                ic = _read_sysfs_text(os.path.join(iface, "bInterfaceClass")).lower()
                isc = _read_sysfs_text(os.path.join(iface, "bInterfaceSubClass")).lower()
                ip = _read_sysfs_text(os.path.join(iface, "bInterfaceProtocol")).lower()
                if ic:
                    iclasses.add(ic)
                if ic == "e0" and isc == "01" and ip == "01":
                    is_bt_iface = True

            d = {
                "bus": "usb",
                "slot": os.path.basename(dev_path),
                "name": name,
                "vendor_id": vid,
                "device_id": pid,
                "device_class": dclass,
                "interface_classes": iclasses,
                "is_bt_iface": is_bt_iface,
                "driver": ", ".join(drivers),
            }
            d["category"] = self._classify_device(d)
            if not self._is_bridge_or_hub(d):
                devices.append(d)

        return devices

    def check_fwupd_updates(self) -> list[dict[str, str]]:
        updates: list[dict[str, str]] = []
        if self._cmd_runner is None and shutil.which("fwupdmgr") is None:
            return updates
        try:
            res = self._run_sync(["fwupdmgr", "get-updates", "--json"], 15)
            out = (res.stdout or "").strip()
            idx = out.find("{")
            if idx != -1:
                data = json.loads(out[idx:])
                for dev in data.get("Devices") or []:
                    rels = dev.get("Releases") or []
                    if rels:
                        updates.append(
                            {
                                "name": str(dev.get("Name") or "Hardware Device"),
                                "current_version": str(dev.get("Version") or ""),
                                "new_version": str(rels[0].get("Version") or ""),
                                "summary": str(rels[0].get("Summary") or ""),
                            }
                        )
        except Exception:
            pass
        return updates

    def analyze_hardware_and_drivers(self) -> dict[str, Any]:
        """Full hardware scan + driver recommendations + Secure Boot state."""
        pci_devices = self.scan_pci_devices()
        usb_devices = self.scan_usb_devices()
        all_devices = pci_devices + usb_devices
        loaded_modules = self.get_loaded_modules()
        installed_pkgs = self.get_installed_and_staged_packages()
        booted_img = self.get_booted_ostree_image()
        sb_enabled, needs_mok = self.get_secure_boot_state()
        fw_updates = self.check_fwupd_updates()

        nouveau_loaded = "nouveau" in loaded_modules
        layered_nvidia = sorted(
            p for p in installed_pkgs if p.startswith(("akmod-nvidia", "xorg-x11-drv-nvidia"))
        )
        prebuilt_nvidia_active = bool(booted_img.get("is_prebuilt_nvidia"))
        nvidia_active = ("nvidia" in loaded_modules and not nouveau_loaded)
        if not nvidia_active and shutil.which("nvidia-smi"):
            try:
                if self._run_sync(["nvidia-smi"], 5).returncode == 0:
                    nvidia_active = True
            except Exception:
                pass

        nvidia_state: dict[str, Any] = {
            "has_gpu": False,
            "active": False,
            "layered_inactive": False,
            "unsupported": False,
            "layered_pkgs": list(booted_img.get("layered_nvidia_pkgs") or layered_nvidia),
            "gpu_names": [],
            "on_sadeem_image": bool(booted_img.get("is_sadeem_image")),
            "current_image_repo": str(booted_img.get("repo_name") or ""),
            "current_image_tag": str(booted_img.get("tag") or "45"),
            "prebuilt_active": prebuilt_nvidia_active,
            "recommended_image": "",
            "can_switch_prebuilt": False,
        }

        recommendations: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        def _add_rec(
            key: str,
            title: str,
            desc: str,
            packages: list[str],
            category: str,
            *,
            optional: bool = False,
            needs_nvidia_kargs: bool = False,
            needs_akmods: bool = False,
        ) -> None:
            if key in seen_keys:
                return
            missing = [p for p in packages if p not in installed_pkgs]
            if not missing:
                return
            seen_keys.add(key)
            recommendations.append(
                {
                    "key": key,
                    "title": title,
                    "desc": desc,
                    "packages": missing,
                    "category": category,
                    "optional": optional,
                    "default_selected": not optional,
                    "needs_nvidia_kargs": needs_nvidia_kargs,
                    "needs_akmods": needs_akmods or any(p.startswith("akmod-") for p in missing),
                }
            )

        for d in pci_devices:
            if d["category"] == "gpu" and d.get("vendor_id") == "10de":
                nvidia_state["has_gpu"] = True
                nvidia_state["gpu_names"].append(d["name"])
                try:
                    dev_val = int(d.get("device_id") or "0", 16)
                except ValueError:
                    dev_val = 0x2000
                if dev_val and dev_val < 0x1340:
                    nvidia_state["unsupported"] = True
                    target_nv_img = ""
                elif dev_val and dev_val < 0x1E00:
                    target_nv_img = SADEEM_NVIDIA_580_IMAGE_NAME
                else:
                    target_nv_img = SADEEM_NVIDIA_IMAGE_NAME
                if target_nv_img:
                    nvidia_state["recommended_image"] = target_nv_img
                    if nvidia_state["on_sadeem_image"] and nvidia_state["current_image_repo"] != target_nv_img:
                        nvidia_state["can_switch_prebuilt"] = True

                if prebuilt_nvidia_active and (nvidia_active or not nouveau_loaded):
                    nvidia_state["active"] = True
                elif layered_nvidia and nvidia_active:
                    nvidia_state["active"] = True
                elif (layered_nvidia or prebuilt_nvidia_active) and not nvidia_active:
                    nvidia_state["layered_inactive"] = True
                elif target_nv_img == SADEEM_NVIDIA_580_IMAGE_NAME:
                    _add_rec(
                        "nvidia",
                        t("drivers_rec_nvidia_title", name=d["name"]),
                        t("drivers_rec_nvidia_desc"),
                        ["akmod-nvidia-580xx", "xorg-x11-drv-nvidia-580xx-cuda"],
                        "gpu",
                        needs_nvidia_kargs=True,
                        needs_akmods=True,
                    )
                elif target_nv_img == SADEEM_NVIDIA_IMAGE_NAME:
                    _add_rec(
                        "nvidia",
                        t("drivers_rec_nvidia_title", name=d["name"]),
                        t("drivers_rec_nvidia_desc"),
                        ["akmod-nvidia", "xorg-x11-drv-nvidia-cuda"],
                        "gpu",
                        needs_nvidia_kargs=True,
                        needs_akmods=True,
                    )
            elif d["category"] == "gpu" and d.get("vendor_id") == "8086":
                _add_rec(
                    "intel-gpu",
                    t("drivers_rec_intel_title", name=d["name"]),
                    t("drivers_rec_intel_desc"),
                    ["intel-media-driver"],
                    "gpu",
                )
            elif d["category"] == "gpu" and d.get("vendor_id") == "1002":
                _add_rec(
                    "amd-gpu",
                    t("drivers_rec_amd_title", name=d["name"]),
                    t("drivers_rec_amd_desc"),
                    ["mesa-va-drivers-freeworld"],
                    "gpu",
                    optional=True,
                )
            elif d["category"] == "network" and d.get("vendor_id") == "14e4" and not d.get("driver"):
                _add_rec(
                    "broadcom-wl",
                    t("drivers_rec_broadcom_title", name=d["name"]),
                    t("drivers_rec_broadcom_desc"),
                    ["akmod-wl"],
                    "network",
                    needs_akmods=True,
                )
            elif d["category"] == "camera" and d.get("vendor_id") == "8086" and not d.get("driver"):
                _add_rec(
                    "intel-ipu6",
                    t("drivers_rec_ipu6_title", name=d["name"]),
                    t("drivers_rec_ipu6_desc"),
                    ["akmod-intel-ipu6"],
                    "camera",
                    needs_akmods=True,
                )
            elif d["category"] == "audio" and d.get("vendor_id") in ("8086", "1022") and not d.get("driver"):
                _add_rec(
                    "audio-sof",
                    t("drivers_rec_sof_title", name=d["name"]),
                    t("drivers_rec_sof_desc"),
                    ["alsa-sof-firmware"],
                    "audio",
                )

        fp_devs = [d for d in all_devices if d["category"] == "fingerprint"]
        if fp_devs:
            _add_rec(
                "fingerprint",
                t("drivers_rec_fprint_title", name=fp_devs[0]["name"]),
                t("drivers_rec_fprint_desc"),
                ["fprintd", "fprintd-pam"],
                "fingerprint",
            )

        return {
            "devices": all_devices,
            "recommendations": recommendations,
            "firmware_updates": fw_updates,
            "sb_enabled": sb_enabled,
            "needs_mok": needs_mok,
            "nvidia_state": nvidia_state,
        }

    def _prepare_ostree_transaction(self, task_ctx: Any) -> None:
        """Clear or wait briefly for read-only rpm-ostree checks (e.g. refresh-md / --check) before mutating."""
        if not shutil.which("rpm-ostree"):
            return
        try:
            res = self._run_sync(["rpm-ostree", "status", "--json"], 8)
            if res.returncode != 0 or not (res.stdout or "").strip():
                return
            data = json.loads(res.stdout)
            tx = data.get("transaction")
            if not tx:
                return
            tx_text = (" ".join(str(x) for x in tx if x is not None) if isinstance(tx, (list, tuple)) else str(tx)).strip().lower()
            if tx_text and tx_text != "none" and any(k in tx_text for k in ("--check", "refresh-md", "refreshmd")):
                task_ctx.log("Cancelling background rpm-ostree metadata check before driver transaction...")
                self._run_sync(["rpm-ostree", "cancel"], 8)
        except Exception:
            pass

    def install_drivers(
        self,
        packages: list[str],
        task_ctx: Any,
        *,
        needs_nvidia_kargs: bool = False,
        needs_akmods: bool = False,
    ) -> dict[str, Any]:
        """Install validated driver RPMs via `pkexec rpm-ostree` without hiding errors."""
        valid_pkgs = validate_rpm_package_names(packages)
        if not valid_pkgs:
            raise ValueError("No valid driver packages specified")

        self._prepare_ostree_transaction(task_ctx)
        task_ctx.log(f"Installing driver packages via pkexec rpm-ostree: {', '.join(valid_pkgs)}")
        rc, out = self._streaming_runner(
            ["pkexec", "rpm-ostree", "install", "-y", "--idempotent", *valid_pkgs],
            on_line=task_ctx.log,
            cancel_event=task_ctx.cancel_event,
        )
        if rc != 0:
            raise RuntimeError(f"Driver installation failed ({rc}): {out.splitlines()[-1] if out else ''}")

        task_ctx.set_progress(0.75)

        if needs_nvidia_kargs:
            task_ctx.log("Applying NVIDIA kernel arguments...")
            rc_k, out_k = self._streaming_runner(
                [
                    "pkexec",
                    "rpm-ostree",
                    "kargs",
                    "--append-if-missing=rd.driver.blacklist=nouveau",
                    "--append-if-missing=modprobe.blacklist=nouveau",
                    "--append-if-missing=nvidia-drm.modeset=1",
                ],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )
            if rc_k != 0:
                raise RuntimeError(f"Failed to set NVIDIA kargs ({rc_k}): {out_k.splitlines()[-1] if out_k else ''}")

        task_ctx.set_progress(0.95)

        if needs_akmods:
            # On rpm-ostree / Silverblue, akmod-* packages are staged and compiled inside
            # the next-boot deployment during `rpm-ostree install`; invoking `akmods --force`
            # on the currently booted tree before reboot fails when akmods is not yet present.
            task_ctx.log("Kernel module (akmod) staged in next-boot deployment; reboot required to activate.")

        task_ctx.set_progress(1.0)
        return {"ok": True, "reboot_required": True}

    def fix_nvidia_kargs(self, task_ctx: Any) -> dict[str, Any]:
        """Apply NVIDIA kargs and rebuild akmods (when present on booted tree) via pkexec."""
        self._prepare_ostree_transaction(task_ctx)
        rc_k, out_k = self._streaming_runner(
            [
                "pkexec",
                "rpm-ostree",
                "kargs",
                "--append-if-missing=rd.driver.blacklist=nouveau",
                "--append-if-missing=modprobe.blacklist=nouveau",
                "--append-if-missing=nvidia-drm.modeset=1",
            ],
            on_line=task_ctx.log,
            cancel_event=task_ctx.cancel_event,
        )
        if rc_k != 0:
            raise RuntimeError(f"rpm-ostree kargs failed ({rc_k}): {out_k.splitlines()[-1] if out_k else ''}")

        if os.path.exists("/run/ostree-booted"):
            task_ctx.log(
                "Atomic OS detected (/usr is read-only): NVIDIA kernel modules are prebuilt into the image or compiled during rpm-ostree transactions. Skipping local akmods --force."
            )
        elif shutil.which("akmods"):
            rc_ak, out_ak = self._streaming_runner(
                ["pkexec", "akmods", "--force"],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )
            if rc_ak != 0:
                raise RuntimeError(f"akmods failed ({rc_ak}): {out_ak.splitlines()[-1] if out_ak else ''}")

        return {"ok": True, "reboot_required": True}

    def switch_sadeem_image(
        self,
        target_image_name: str,
        task_ctx: Any,
        *,
        image_tag: str = "45",
        uninstall_layered_pkgs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Atomically rebase between Sadeem base and prebuilt NVIDIA images (removing slow layered akmods)."""
        name = str(target_image_name or "").strip()
        if name not in VALID_SADEEM_IMAGE_NAMES:
            raise ValueError(f"Unsupported Sadeem OS image variant: {name!r}")
        tag = str(image_tag or "45").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]+", tag):
            tag = "45"

        self._prepare_ostree_transaction(task_ctx)
        target_ref = f"ostree-image-signed:docker://{SADEEM_IMAGE_REGISTRY_PREFIX}{name}:{tag}"
        argv = ["pkexec", "rpm-ostree", "rebase", target_ref]
        if uninstall_layered_pkgs:
            for pkg in validate_rpm_package_names(uninstall_layered_pkgs):
                argv.append(f"--uninstall={pkg}")

        task_ctx.log(f"Rebasing to prebuilt Sadeem image: {target_ref}")
        task_ctx.set_progress(0.15)
        rc, out = self._streaming_runner(
            argv,
            on_line=task_ctx.log,
            cancel_event=task_ctx.cancel_event,
        )
        if rc != 0:
            raise RuntimeError(f"Image rebase failed ({rc}): {out.splitlines()[-1] if out else ''}")
        task_ctx.set_progress(1.0)
        return {"ok": True, "reboot_required": True}

    def uninstall_drivers(self, packages: list[str], task_ctx: Any, *, remove_nvidia_kargs: bool = True) -> dict[str, Any]:
        """Uninstall validated driver packages via `pkexec rpm-ostree`."""
        valid_pkgs = validate_rpm_package_names(packages)
        if not valid_pkgs:
            raise ValueError("No valid driver packages to uninstall")

        self._prepare_ostree_transaction(task_ctx)
        rc, out = self._streaming_runner(
            ["pkexec", "rpm-ostree", "uninstall", *valid_pkgs],
            on_line=task_ctx.log,
            cancel_event=task_ctx.cancel_event,
        )
        if rc != 0:
            raise RuntimeError(f"Driver uninstall failed ({rc}): {out.splitlines()[-1] if out else ''}")

        if remove_nvidia_kargs:
            rc_k, out_k = self._streaming_runner(
                [
                    "pkexec",
                    "rpm-ostree",
                    "kargs",
                    "--delete-if-present=rd.driver.blacklist=nouveau",
                    "--delete-if-present=modprobe.blacklist=nouveau",
                    "--delete-if-present=nvidia-drm.modeset=1",
                ],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )
            if rc_k != 0:
                raise RuntimeError(f"kargs cleanup failed ({rc_k}): {out_k.splitlines()[-1] if out_k else ''}")

        return {"ok": True, "reboot_required": True}

    def enroll_mok_key(
        self,
        mok_password: str,
        task_ctx: Any,
        *,
        popen_fn: Optional[Callable[..., Any]] = None,
    ) -> dict[str, Any]:
        """
        Enroll akmods Secure Boot MOK key safely:
        - Delivers password strictly over stdin (never in cmdline or shell scripts).
        - Preserves exact password characters without `.strip()`.
        """
        if not isinstance(mok_password, str) or len(mok_password) < 8:
            raise ValueError("MOK password must be at least 8 characters")
        if not all(32 <= ord(ch) <= 126 for ch in mok_password):
            raise ValueError("MOK password must contain only printable US-ASCII English characters/digits (UEFI MOK Manager requirement)")

        cert_path = resolve_mok_cert_path()
        if not os.path.exists(cert_path):
            task_ctx.log("Generating akmods Secure Boot signing key...")
            rc_gen, out_gen = self._streaming_runner(
                ["pkexec", "kmodgenca", "-a"],
                on_line=task_ctx.log,
                cancel_event=task_ctx.cancel_event,
            )
            if rc_gen != 0:
                raise RuntimeError(f"kmodgenca failed ({rc_gen}): {out_gen.splitlines()[-1] if out_gen else ''}")
            cert_path = MOK_CERT_PATH

        task_ctx.log(f"Importing MOK key ({cert_path}) via mokutil...")
        maker = popen_fn or subprocess.Popen
        proc = maker(
            ["pkexec", "mokutil", "--import", cert_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        out, _ = proc.communicate(input=f"{mok_password}\n{mok_password}\n", timeout=60)
        if out:
            for line in out.splitlines():
                task_ctx.log(line)
        if proc.returncode != 0:
            raise RuntimeError(f"mokutil --import failed ({proc.returncode})")
        return {"ok": True, "reboot_required": True}

    def install_firmware_updates(self, task_ctx: Any) -> dict[str, Any]:
        rc, out = self._streaming_runner(
            ["pkexec", "fwupdmgr", "update", "-y", "--no-reboot-check"],
            on_line=task_ctx.log,
            cancel_event=task_ctx.cancel_event,
        )
        if rc not in (0, 2):
            raise RuntimeError(f"fwupdmgr failed ({rc}): {out.splitlines()[-1] if out else ''}")
        return {"ok": True, "reboot_required": (rc == 0)}
