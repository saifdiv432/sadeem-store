# -*- coding: utf-8 -*-
"""Shared safety, atomic I/O, network retry, archive extraction, and subprocess utilities."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import http.client
import json
import os
import pty
import re
import socket
import stat
import struct
import subprocess
import tarfile
import tempfile
import termios
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Callable, Iterable, Optional

USER_AGENT = "SadeemStore/1.0 (+https://github.com/saifdiv432/sadeem-store)"

TRANSIENT_NETWORK_ERROR_RE = re.compile(
    r"(?:"
    r"i/o timeout|"
    r"getblob|"
    r"dial tcp|"
    r"no such host|"
    r"connection reset|"
    r"reset by peer|"
    r"broken pipe|"
    r"connection refused|"
    r"connection timed out|"
    r"operation timed out|"
    r"timed out|"
    r"timeout was reached|"
    r"temporary failure in name resolution|"
    r"could not resolve host|"
    r"couldn't resolve host|"
    r"couldn't connect to server|"
    r"failed to connect|"
    r"name or service not known|"
    r"tls handshake timeout|"
    r"ssl connect error|"
    r"unexpected eof|"
    r"eof while reading|"
    r"incomplete read|"
    r"incompleteread|"
    r"transfer closed with|"
    r"bytes remaining to read|"
    r"http2:|"
    r"stream error|"
    r"goaway|"
    r"no route to host|"
    r"network is unreachable|"
    r"server misbehaving|"
    r"429\b|"
    r"too many requests|"
    r"500 internal server error|"
    r"502 bad gateway|"
    r"503 service unavailable|"
    r"504 gateway timeout|"
    r"remote end closed connection"
    r")",
    re.IGNORECASE,
)

NETWORK_RETRY_BACKOFF_SECONDS = (3.0, 8.0, 15.0, 30.0, 60.0)


def atomic_write_bytes(path: str, data: bytes, mode: int = 0o644) -> None:
    """Atomically write bytes to path using tempfile + fsync + os.replace."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def atomic_write_text(path: str, text: str, encoding: str = "utf-8", mode: int = 0o644) -> None:
    """Atomically write text to path."""
    atomic_write_bytes(path, text.encode(encoding), mode=mode)


def atomic_write_json(path: str, payload: object, mode: int = 0o644) -> None:
    """Atomically write JSON to path."""
    atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        mode=mode,
    )


def format_bytes(num_bytes: Optional[int]) -> str:
    """Format byte size cleanly for UI display."""
    if num_bytes is None or num_bytes <= 0:
        return "—"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def is_transient_network_error(output: Optional[str]) -> bool:
    """Return True when error text indicates a transient network failure."""
    if not output or not isinstance(output, str):
        return False
    return bool(TRANSIENT_NETWORK_ERROR_RE.search(output))


DEFAULT_CONNECTIVITY_HOSTS: tuple[tuple[str, int], ...] = (
    ("ghcr.io", 443),
    ("dl.flathub.org", 443),
    ("api.github.com", 443),
)


def is_network_reachable(
    host: Optional[str] = None,
    port: int = 443,
    timeout: float = 3.0,
    hosts: Optional[Iterable[tuple[str, int]]] = None,
) -> bool:
    """Check OS network availability and TCP reachability across multiple endpoints."""
    try:
        from gi.repository import Gio
        monitor = Gio.NetworkMonitor.get_default()
        if monitor is not None and not monitor.get_network_available():
            return False
    except Exception:
        pass
    targets: list[tuple[str, int]] = [(host, port)] if host else list(hosts or DEFAULT_CONNECTIVITY_HOSTS)
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        proxy_val = (os.environ.get(env_key) or "").strip()
        if proxy_val:
            parsed = urllib.parse.urlparse(proxy_val if "://" in proxy_val else f"http://{proxy_val}")
            if parsed.hostname:
                targets.insert(0, (parsed.hostname, parsed.port or 8080))
    for target_host, target_port in targets:
        try:
            with socket.create_connection((target_host, target_port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def wait_for_network_recovery(
    cancel_check: Callable[[], bool],
    probe_fn: Optional[Callable[[], bool]] = None,
    backoff_sec: float = 5.0,
    max_wait_sec: float = 300.0,
    poll_interval: float = 2.0,
    cancel_event: Optional[threading.Event] = None,
    sleep_fn: Optional[Callable[[float], None]] = None,
) -> bool:
    """Wait for backoff + network reachability while responding immediately to cancellation."""
    if probe_fn is None:
        probe_fn = is_network_reachable

    def _sleep_interruptible(duration: float) -> None:
        if duration <= 0:
            return
        if sleep_fn is not None:
            sleep_fn(duration)
            return
        deadline = time.monotonic() + duration
        while True:
            if cancel_check():
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            step = min(0.25, remaining)
            if cancel_event is not None:
                if cancel_event.wait(step):
                    return
            else:
                time.sleep(step)

    _sleep_interruptible(backoff_sec)
    if cancel_check():
        return False

    start = time.monotonic()
    while not probe_fn():
        if cancel_check():
            return False
        if (time.monotonic() - start) >= max_wait_sec:
            return False
        _sleep_interruptible(poll_interval)
        if cancel_check():
            return False
    return not cancel_check()


def run_command_with_network_retry(
    run_fn: Callable[[int], tuple[int, str]],
    is_cancelled_fn: Callable[[], bool],
    on_retry_wait: Optional[Callable[[int, int, float], None]] = None,
    wait_fn: Optional[Callable[[float], bool]] = None,
    backoff_schedule: Iterable[float] = NETWORK_RETRY_BACKOFF_SECONDS,
) -> tuple[int, str]:
    """Execute a command and automatically retry on transient network failures."""
    schedule = tuple(backoff_schedule)
    attempt = 0
    code, out = run_fn(attempt)
    max_attempts = len(schedule)
    while (
        code != 0
        and attempt < max_attempts
        and not is_cancelled_fn()
        and is_transient_network_error(out)
    ):
        attempt += 1
        delay = schedule[attempt - 1]
        if on_retry_wait is not None:
            on_retry_wait(attempt, max_attempts, delay)
        recovered = True
        if wait_fn is not None:
            recovered = bool(wait_fn(delay))
        if is_cancelled_fn() or not recovered:
            break
        code, out = run_fn(attempt)
    return code, out


def run_streaming_command(
    argv: list[str],
    on_line: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    env: Optional[dict[str, str]] = None,
    use_pty: bool = False,
) -> tuple[int, str]:
    """
    Run a command safely without shell=True or preexec_fn.
    Merges stderr into stdout (stderr=subprocess.STDOUT) so no pipe is ever left undrained.
    When use_pty=True, delegates to run_pty_streaming_command for live unbuffered output.
    """
    if use_pty:
        pty_cb = (lambda ln, _cr: on_line(ln)) if on_line is not None else None
        return run_pty_streaming_command(
            argv,
            on_line=pty_cb,
            cancel_event=cancel_event,
            env=env,
        )

    proc_env = os.environ.copy()
    proc_env.setdefault("LC_ALL", "C.UTF-8")
    if env:
        proc_env.update(env)

    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=proc_env,
    )

    lines: list[str] = []
    cancelled = False

    def _watch_cancel() -> None:
        nonlocal cancelled
        if cancel_event is None:
            return
        while proc.poll() is None:
            if cancel_event.wait(0.2):
                cancelled = True
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return

    watcher = None
    if cancel_event is not None:
        watcher = threading.Thread(target=_watch_cancel, daemon=True)
        watcher.start()

    try:
        assert proc.stdout is not None
        for raw_line in iter(proc.stdout.readline, ""):
            line = raw_line.rstrip("\r\n")
            lines.append(line)
            if on_line is not None:
                on_line(line)
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
        rc = proc.wait()

    if cancelled:
        return -15, "\n".join(lines)
    return rc, "\n".join(lines)


_OSC_ESCAPE_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)")
_DCS_ESCAPE_RE = re.compile(r"\x1b[PX^_][^\x1b]*(?:\x1b\\|$)")
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ESC_2BYTE_RE = re.compile(r"\x1b[@-Z\\-_]")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CR_LF_DELIM_RE = re.compile(r"(\r\n|\n|\r)")


def strip_terminal_escapes(text: str) -> str:
    """Strip ANSI CSI, OSC (e.g. progress/title), DCS, 2-byte ESC, and control chars."""
    if not text:
        return ""
    s = _OSC_ESCAPE_RE.sub("", text)
    s = _DCS_ESCAPE_RE.sub("", s)
    s = _ANSI_ESCAPE_RE.sub("", s)
    s = _ESC_2BYTE_RE.sub("", s)
    s = _CTRL_CHARS_RE.sub("", s)
    return s


def run_pty_streaming_command(
    argv: list[str],
    on_line: Optional[Callable[[str, bool], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    env: Optional[dict[str, str]] = None,
) -> tuple[int, str]:
    """
    Execute a command attached to a pseudo-TTY so tools like `rpm-ostree` emit
    unbuffered carriage-return (\\r) progress updates live, splitting on both \\r and \\n.
    Calls on_line(line, is_cr) safely without shell=True or preexec_fn.
    """
    proc_env = os.environ.copy()
    proc_env.setdefault("LC_ALL", "C.UTF-8")
    proc_env.setdefault("TERM", "xterm-256color")
    if env:
        proc_env.update(env)

    master_fd, slave_fd = pty.openpty()
    try:
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 140, 0, 0))
    except Exception:
        pass

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            env=proc_env,
        )
    except Exception:
        for fd in (slave_fd, master_fd):
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    os.close(slave_fd)

    lines: list[str] = []
    cancelled = False

    def _watch_cancel() -> None:
        nonlocal cancelled
        if cancel_event is None:
            return
        while proc.poll() is None:
            if cancel_event.wait(0.2):
                cancelled = True
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                return

    watcher = None
    if cancel_event is not None:
        watcher = threading.Thread(target=_watch_cancel, daemon=True)
        watcher.start()

    def _read_stream() -> None:
        stream_buf = ""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                chunk = os.read(master_fd, 4096)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    break
                break
            if not chunk:
                break
            raw_text = chunk.decode("utf-8", errors="replace")
            stream_buf += raw_text

            pos = 0
            for m in _CR_LF_DELIM_RE.finditer(stream_buf):
                seg = stream_buf[pos : m.start()]
                delim = m.group(1)
                pos = m.end()
                is_cr = delim == "\r"
                cleaned = strip_terminal_escapes(seg).strip()
                if cleaned:
                    if (
                        (not is_cr)
                        or ("error:" in cleaned.lower())
                        or is_transient_network_error(cleaned)
                    ):
                        lines.append(cleaned)
                    if on_line is not None:
                        on_line(cleaned, is_cr)
            stream_buf = stream_buf[pos:]

            preview = strip_terminal_escapes(stream_buf).strip()
            if preview and any(
                s in preview for s in ("Fetching", "layers needed", "chunks needed", "%", "...")
            ):
                if on_line is not None:
                    on_line(preview, True)

        if stream_buf.strip():
            cleaned = strip_terminal_escapes(stream_buf).strip()
            if cleaned:
                lines.append(cleaned)
                if on_line is not None:
                    on_line(cleaned, False)

    reader = threading.Thread(target=_read_stream, daemon=True)
    reader.start()
    try:
        rc = proc.wait()
        reader.join(timeout=5)
    finally:
        try:
            os.close(master_fd)
        except OSError:
            pass

    if cancelled:
        return -15, "\n".join(lines)
    return rc, "\n".join(lines)


class DownloadIntegrityError(RuntimeError):
    """Raised when Content-Length or SHA-256 verification fails."""


class DownloadCancelledError(RuntimeError):
    """Raised when user cancels an active download."""


def download_file_verified(
    url: str,
    dest_path: str,
    *,
    expected_sha256: Optional[str] = None,
    expected_size: Optional[int] = None,
    headers: Optional[dict[str, str]] = None,
    on_progress: Optional[Callable[[int, int, float], None]] = None,
    on_retry: Optional[Callable[[int, int, float, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 30.0,
    max_retries: int = 4,
) -> dict[str, object]:
    """
    Download a URL atomically with HTTP Range resume, Content-Length check,
    and optional SHA-256 verification.
    """
    dest_abs = os.path.abspath(dest_path)
    parent = os.path.dirname(dest_abs)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".dl-", suffix=".part", dir=parent)
    os.close(fd)

    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)

    downloaded = 0
    total_expected: Optional[int] = expected_size if expected_size and expected_size > 0 else None
    attempt = 0

    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled")

            cur_headers = dict(req_headers)
            if downloaded > 0:
                cur_headers["Range"] = f"bytes={downloaded}-"

            req = urllib.request.Request(url, headers=cur_headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    cl_hdr = resp.headers.get("Content-Length")
                    cr_hdr = resp.headers.get("Content-Range")

                    if status == 200 and downloaded > 0:
                        # Server ignored Range header; restart from 0 cleanly.
                        downloaded = 0
                        open_mode = "wb"
                    elif status == 206 and downloaded > 0:
                        open_mode = "ab"
                    else:
                        open_mode = "wb"
                        downloaded = 0

                    if cl_hdr and cl_hdr.isdigit():
                        cl_val = int(cl_hdr)
                        if status == 206:
                            if cr_hdr and "/" in cr_hdr:
                                total_str = cr_hdr.rsplit("/", 1)[-1].strip()
                                if total_str.isdigit():
                                    total_expected = int(total_str)
                            if total_expected is None:
                                total_expected = downloaded + cl_val
                        else:
                            total_expected = cl_val

                    last_tick = time.monotonic()
                    bytes_since_tick = 0
                    speed_mbps = 0.0

                    with open(tmp_path, open_mode) as out_f:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise DownloadCancelledError("Download cancelled")
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            out_f.write(chunk)
                            downloaded += len(chunk)
                            bytes_since_tick += len(chunk)

                            now = time.monotonic()
                            dt = now - last_tick
                            if dt >= 0.2:
                                speed_mbps = (bytes_since_tick / (1024.0 * 1024.0)) / dt
                                last_tick = now
                                bytes_since_tick = 0
                                if on_progress is not None:
                                    on_progress(downloaded, total_expected or 0, speed_mbps)

                        out_f.flush()
                        os.fsync(out_f.fileno())

                    if (
                        total_expected is not None
                        and total_expected > 0
                        and downloaded < total_expected
                        and attempt < max_retries
                    ):
                        raise http.client.IncompleteRead(b"", total_expected - downloaded)

                    if on_progress is not None:
                        on_progress(downloaded, total_expected or downloaded, speed_mbps)
                    break

            except DownloadCancelledError:
                raise
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as exc:
                msg = str(exc) or type(exc).__name__
                if isinstance(exc, urllib.error.HTTPError):
                    if exc.code == 416:
                        # Range not satisfiable; reset offset
                        downloaded = 0
                    elif exc.code not in (429, 500, 502, 503, 504):
                        raise
                elif not is_transient_network_error(msg) and not isinstance(
                    exc, (TimeoutError, ConnectionError, urllib.error.URLError, http.client.HTTPException)
                ):
                    raise

                attempt += 1
                if attempt > max_retries:
                    raise

                delay = NETWORK_RETRY_BACKOFF_SECONDS[min(attempt - 1, len(NETWORK_RETRY_BACKOFF_SECONDS) - 1)]
                if on_retry is not None:
                    on_retry(attempt, max_retries, delay, msg)

                ok = wait_for_network_recovery(
                    cancel_check=lambda: cancel_event is not None and cancel_event.is_set(),
                    backoff_sec=delay,
                    cancel_event=cancel_event,
                )
                if not ok:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled")
                    raise

        actual_size = os.path.getsize(tmp_path)
        if total_expected is not None and total_expected > 0 and actual_size != total_expected:
            raise DownloadIntegrityError(
                f"Content-Length mismatch: expected {total_expected} bytes, got {actual_size} bytes"
            )
        if actual_size == 0:
            raise DownloadIntegrityError("Downloaded file is empty (0 bytes)")

        h = hashlib.sha256()
        with open(tmp_path, "rb") as rf:
            while True:
                blk = rf.read(1024 * 1024)
                if not blk:
                    break
                h.update(blk)
        actual_sha = h.hexdigest().lower()

        if expected_sha256:
            norm_expected = expected_sha256.strip().lower()
            if norm_expected.startswith("sha256:"):
                norm_expected = norm_expected.split(":", 1)[1].strip()
            if actual_sha != norm_expected:
                raise DownloadIntegrityError(
                    f"SHA-256 mismatch: expected {norm_expected}, got {actual_sha}"
                )

        os.replace(tmp_path, dest_abs)
        return {"path": dest_abs, "size": actual_size, "sha256": actual_sha}
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


class ArchiveSecurityError(ValueError):
    """Raised when an archive contains path traversal or unsafe link entries."""


def _validate_archive_target(dest_real: str, member_name: str) -> str:
    """Validate that member_name stays strictly inside dest_real."""
    if not member_name or member_name.startswith("/") or member_name.startswith("\\"):
        raise ArchiveSecurityError(f"Unsafe absolute path in archive: {member_name!r}")
    norm = os.path.normpath(member_name)
    if norm == ".." or norm.startswith(".." + os.sep) or os.path.isabs(norm):
        raise ArchiveSecurityError(f"Path traversal detected in archive: {member_name!r}")
    target_real = os.path.realpath(os.path.join(dest_real, norm))
    if target_real != dest_real and not target_real.startswith(dest_real + os.sep):
        raise ArchiveSecurityError(f"Escaping archive path rejected: {member_name!r}")
    return target_real


def safe_extract_tar(archive_path: str, dest_dir: str) -> list[str]:
    """Safely extract a tar/tar.gz/tar.xz archive while blocking Tar Slip and unsafe links."""
    os.makedirs(dest_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    extracted: list[str] = []

    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        for member in members:
            name = member.name
            if name in (".", "./"):
                continue
            target_real = _validate_archive_target(dest_real, name)

            if member.issym() or member.islnk():
                linkname = member.linkname
                if os.path.isabs(linkname):
                    raise ArchiveSecurityError(f"Unsafe absolute link target: {name!r} -> {linkname!r}")
                if member.issym():
                    link_base = os.path.dirname(target_real)
                    resolved_link = os.path.realpath(os.path.join(link_base, linkname))
                else:
                    resolved_link = os.path.realpath(os.path.join(dest_real, linkname))
                if resolved_link != dest_real and not resolved_link.startswith(dest_real + os.sep):
                    raise ArchiveSecurityError(f"Escaping link target rejected: {name!r} -> {linkname!r}")
            elif not (member.isdir() or member.isreg()):
                raise ArchiveSecurityError(f"Unsupported special file in tar archive: {name!r}")

        for member in members:
            if member.name in (".", "./"):
                continue
            target_real = _validate_archive_target(dest_real, member.name)
            if member.isdir():
                os.makedirs(target_real, exist_ok=True)
            elif member.issym():
                os.makedirs(os.path.dirname(target_real), exist_ok=True)
                if os.path.lexists(target_real):
                    os.unlink(target_real)
                os.symlink(member.linkname, target_real)
                extracted.append(target_real)
            elif member.islnk():
                link_target = _validate_archive_target(dest_real, member.linkname)
                os.makedirs(os.path.dirname(target_real), exist_ok=True)
                if os.path.lexists(target_real):
                    os.unlink(target_real)
                os.link(link_target, target_real)
                extracted.append(target_real)
            elif member.isreg():
                os.makedirs(os.path.dirname(target_real), exist_ok=True)
                src_f = tf.extractfile(member)
                if src_f is None:
                    continue
                with src_f:
                    data = src_f.read()
                mode = (member.mode & 0o755) | 0o600
                atomic_write_bytes(target_real, data, mode=mode)
                extracted.append(target_real)

    return extracted


def safe_extract_zip(archive_path: str, dest_dir: str) -> list[str]:
    """Safely extract a zip archive while blocking Zip Slip and symlinks."""
    os.makedirs(dest_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    extracted: list[str] = []

    with zipfile.ZipFile(archive_path, "r") as zf:
        infos = zf.infolist()
        for info in infos:
            if info.filename in ("", ".", "./"):
                continue
            mode_bits = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode_bits):
                raise ArchiveSecurityError(f"Symlink in zip archive rejected: {info.filename!r}")
            _validate_archive_target(dest_real, info.filename)

        for info in infos:
            if info.filename in ("", ".", "./"):
                continue
            target_real = _validate_archive_target(dest_real, info.filename)
            if info.is_dir() or info.filename.endswith("/"):
                os.makedirs(target_real, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target_real), exist_ok=True)
            perm = (info.external_attr >> 16) & 0o755
            mode = (perm | 0o600) if perm else 0o644
            with zf.open(info, "r") as src_f:
                data = src_f.read()
            atomic_write_bytes(target_real, data, mode=mode)
            extracted.append(target_real)

    return extracted


def validate_app_id(app_id: str) -> bool:
    """Validate Flatpak/catalog app identifier (no path traversal or shell metacharacters)."""
    if not app_id or not isinstance(app_id, str):
        return False
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,127}", app_id))
